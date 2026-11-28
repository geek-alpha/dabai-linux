# -*- coding: utf-8 -*-
"""工具调度：依赖感知并行 + 只读结果缓存。

【为什么要这个模块】
agent.py 已经支持「同一轮多个工具并行」（asyncio.gather），但那是**无差别**并行：
把只读的 code_read 和写文件的 code_edit 一视同仁地扔进同一批。这有两个问题：

  1. **危险**：两个写工具若落在同一路径上，会互相覆盖——后写的把先写的成果吃掉。
     这不是理论风险，是真实踩过的坑（同一文件并行编辑，第一处改动凭空消失）。
  2. **浪费**：只读工具被写工具拖住，明明互不相干却要一起等。

而「提速」的另一个大头是**重复读**：agent.py 专门统计了 eff_re_reads（同一轮里
完全相同的工具+参数再次出现），说明模型重读同一文件是常态。每一次重读都是一次
真实的磁盘 IO + 一次可能的慢搜索，而文件内容在这期间根本没变。

【本模块只做两件事，各对应一个问题】
  plan(pending)   → 把待执行工具切成「批内可安全并行」的批次：
                    只读一批并行跑；写工具按资源键分桶，同键必分属不同批。
  ReadCache       → 只读结果缓存：带 path 的按文件 mtime 校验（跨轮安全），
                    不带 path 的只在同一 epoch 内有效（写操作后立刻失效）。

【安全边界（宁可慢，不可错）】
  · 判定不出资源键的写工具 → 独占一批，绝不同批并行。
  · 任何写工具执行后 → 缓存 epoch +1，无 path 的缓存立即全失效。
  · 缓存命中失败（文件被外部改动）→ 视为未命中，照常执行。
  · 本模块任何异常都不向上抛：调度失败就退化成「全部串行」，缓存失败就当没有缓存。
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger("harness.tool_sched")

# ---------- 只读工具：可任意并行，且结果可缓存 ----------
# 判据只有一条：这个工具**不改变磁盘上任何东西**。不满足就不许进这个集合。
READONLY_TOOLS = frozenset({
    # 代码检索 / 阅读
    "code_search", "code_list_files", "code_read", "code_locate",
    "code_analyze", "code_deps", "read_lines", "read_json", "symbols",
    "search_text", "list_files", "find_file",
    # git 只读
    "git_status", "git_diff", "git_log", "git_blame",
    "code_git_status", "code_git_diff", "code_git_log", "code_git_blame",
    # 本机只读
    "sys_find", "sys_recent", "sys_locate", "system_check",
    # 工作区只读
    "workspace_get", "workspace_roots", "workspace_list",
    "workspaces_list", "wt_list", "wt_status", "wt_diff",
})

# ---------- 可缓存的只读工具：纯文件读取，结果只取决于磁盘内容 ----------
# code_search / code_locate 这类不带 path 的也放进来，但它们只在同 epoch 内有效。
CACHEABLE_TOOLS = frozenset({
    "code_read", "read_lines", "read_json", "code_list_files", "list_files",
    "symbols", "code_locate", "code_analyze", "code_deps",
    "search_text", "code_search", "find_file",
    "git_status", "git_diff", "git_log",
})

# 路径类参数的候选键名：不同工具叫法不同，挨个试
_PATH_KEYS = ("path", "file", "target", "root", "file_path", "filepath", "dir")

# ---------- shell 命令级只读判定 ----------
# 为什么往下拆一层：本模块原来的口径是「判不出资源键 → 独占」，于是 shell_run 一律
# 独占一批。shell_run 是使用率最高的工具，这一条判定直接决定并行机制是否真的生效。
# 实测代价：同一轮发 4 个互不相干的只读诊断命令，串行 12.7s，并行只要 3s。
#
# 判据只有一条：这条命令会不会改变磁盘/系统状态。会 → 独占；不会 → 可与其它只读并行。
# 方向永远保守：认不出的程序、认不出的 git 子命令、带重定向/提权的命令，一律判「写」。
_SHELL_TOOL_NAMES = frozenset({"shell_run", "run_shell", "shell", "bash", "sh"})

# 明确不改变任何状态的程序。只放真正只读的：sort(-o 会写)、tee、awk(print>file)、
# sed(-i 就地改)、find(-delete/-exec) 这些都有写路径，一律不放进来。
_SHELL_RO_PROGS = frozenset({
    "dir", "ls", "tree", "pwd", "cd", "echo",
    "type", "cat", "head", "tail", "more", "less",
    "findstr", "grep", "rg", "ack", "ag", "where", "which", "whereis", "locate",
    "wc", "md5sum", "sha1sum", "sha256sum",
    "diff", "fc", "uniq", "cut", "jq", "xxd", "od", "hexdump", "stat", "file",
    "tasklist", "ps", "top", "free", "df", "du", "whoami", "hostname", "ver",
    "systeminfo", "netstat", "ipconfig", "ping", "nslookup", "tracert", "pathping",
    "date", "env", "printenv", "set", "uname", "id", "groups",
})

# git 只有这几个子命令只读；add/commit/push/checkout/reset/clean/stash 等照旧判写
_GIT_RO_SUBS = frozenset({
    "status", "diff", "log", "show", "branch", "remote", "rev-parse", "blame",
    "ls-files", "ls-tree", "describe", "tag", "shortlog", "reflog", "cat-file",
    "whatchanged", "config", "grep", "show-ref",
})

_SHELL_SPLIT_RE = re.compile(r"&&|\|\||[;|&\n]")
# 重定向(<>)、提权/改环境/改注册表：出现即判写。2>&1 这类本进程重定向先剥掉再判。
_SHELL_REDIR_STRIP_RE = re.compile(r"\d?>&\d")
_SHELL_WRITE_RE = re.compile(r"[<>]|\bsudo\b|\bsetx\b")

# ---------- python 解释器命令的只读判定 ----------
# 为什么要往这一层挖：大白自己的高频命令几乎都是 `venv\Scripts\python.exe -c "..."`
# 探查或 `python tools/xxx.py`。上一版把 python 一律判写，于是 shell 并行的命中率≈0——
# 机制写好了、测试全绿，真实墙钟纹丝不动（实测 4 条探查命令仍串行 11.9s）。
# 判据：只认 `-c` 内联代码，且代码里看不出写迹象；脚本文件 / -m 模块内容不可知，判写。
_PY_INTERP_RE = re.compile(r"^(?:python|python3|py)(?:\.exe)?$", re.I)
_PY_WRITE_HINTS = re.compile(
    r"open\s*\([^)]*['\"][rwxa+]{1,3}['\"]"          # open(...,'w') / 'a' / 'x'
    r"|write_text|write_bytes|\.unlink\s*\(|\.mkdir\s*\(|\.touch\s*\("
    r"|\.rename\s*\(|\.replace\s*\(|rmtree|copyfile|copy2|\.write\s*\("
    r"|shutil\.|subprocess|os\.system|os\.popen|os\.remove|os\.unlink"
    r"|os\.rmdir|os\.mkdir|os\.makedirs|os\.rename|os\.chmod|os\.environ\s*\["
    r"|pip\s+install",
    re.I,
)

# 判定不出资源键时使用的「独占」键：带这个键的调用必须单独一批
EXCLUSIVE = ("*",)


def _python_readonly(parts: Sequence[str]) -> bool:
    """python 解释器命令是否只读：只认 `-c` 内联代码，且代码里看不出写操作。

    脚本文件（python tools/x.py）和 -m 模块的内容在这里看不到，一律判写——
    误判成只读的代价是两条写命令并行、数据被覆盖；漏判的代价只是慢一点。
    """
    for i in range(1, len(parts)):
        tok = parts[i]
        if tok == "-c":
            code = " ".join(parts[i + 1:])
            return bool(code.strip()) and not _PY_WRITE_HINTS.search(code)
        if tok == "-m" or tok.startswith("-m"):
            return False
        if not tok.startswith("-"):
            return False
    return False


def shell_readonly(command: Any) -> bool:
    """这条 shell 命令是否只读（不改磁盘/系统状态）。

    保守三原则：认不出的程序 → 写；认不出的 git 子命令 → 写；含重定向/提权 → 写。
    用 && / || / ; / | 连接的每一段都必须过判，任何一段是写 → 整条判写。

    例外只有一处：`python -c "<代码>"` 的代码体本身含 `;` / `|` 这类合法的 Python 语法，
    不能被当成分隔符切碎（切碎后每段都是「认不出的程序」，整条就被误判成写）。
    所以先按 && / || 切粗段，含 `-c` 的 python 粗段整体交给 _python_readonly。
    """
    cmd = str(command or "").strip()
    if not cmd:
        return False
    probe = _SHELL_REDIR_STRIP_RE.sub("", cmd)
    if _SHELL_WRITE_RE.search(probe):
        return False
    for chunk in re.split(r"&&|\|\|", probe):
        head = chunk.split()
        if not head:
            continue
        head_prog = os.path.basename(head[0]).lower()
        if head_prog.endswith(".exe"):
            head_prog = head_prog[:-4]
        if _PY_INTERP_RE.match(head_prog):
            if not _python_readonly(head):
                return False
            continue
        for seg in _SHELL_SPLIT_RE.split(chunk):
            parts = seg.split()
            if not parts:
                continue
            prog = os.path.basename(parts[0]).lower()
            if prog.endswith(".exe"):
                prog = prog[:-4]
            if _PY_INTERP_RE.match(prog):
                if not _python_readonly(parts):
                    return False
            elif prog == "git":
                sub = ""
                for tok in parts[1:]:
                    if not tok.startswith("-"):
                        sub = tok.lower()
                        break
                if sub not in _GIT_RO_SUBS:
                    return False
            elif prog not in _SHELL_RO_PROGS:
                return False
    return True


def is_readonly(tool_name: str, args: Any = None) -> bool:
    """是否只读工具。未知工具一律视为「非只读」——保守优先。

    两级判定：
      · 工具名在 READONLY_TOOLS 里 → 只读（这些工具本身没有任何写路径）。
      · shell 类工具且给了 args → 下沉到命令级判定（shell_readonly）。
        不传 args 时 shell 一律按「非只读」处理：缓存等调用方拿不到命令内容，
        宁可漏掉一次缓存/一次并行，也不能在写命令上暗示「可以并行」。
    """
    name = str(tool_name or "")
    if name in READONLY_TOOLS:
        return True
    if args is not None and name in _SHELL_TOOL_NAMES:
        cmd = ""
        if isinstance(args, dict):
            cmd = str(args.get("command") or args.get("cmd") or "")
        return shell_readonly(cmd)
    return False


def _norm_path(p: Any) -> Optional[str]:
    """规范化路径用于比较：绝对化 + 统一大小写（Windows 路径不区分大小写）。"""
    if not p or not isinstance(p, (str, os.PathLike)):
        return None
    try:
        s = str(p).strip()
        if not s:
            return None
        return os.path.normcase(os.path.abspath(s))
    except Exception:
        return None


def resource_key(tool_name: str, args: Any) -> Tuple:
    """写工具的资源键：**同键的调用必须串行**，否则会互相覆盖。

    能判定出目标路径 → 用路径做键（不同文件的写可以并行）。
    判定不出 → 返回 EXCLUSIVE，独占一批（宁可慢，不可错）。
    """
    if not isinstance(args, dict):
        return EXCLUSIVE
    for k in _PATH_KEYS:
        got = _norm_path(args.get(k))
        if got:
            return ("path", got)
    # 能枚举出多个路径的（如 code_patch 的 files）→ 用排序后的路径集合做键
    for k in ("files", "paths"):
        v = args.get(k)
        if isinstance(v, str) and v.strip():
            parts = [_norm_path(x) for x in v.replace("\n", ",").split(",")]
            parts = sorted(x for x in parts if x)
            if parts:
                return ("paths", tuple(parts))
    # 影响面未知（shell 命令可能改任何东西）→ 独占
    return EXCLUSIVE


def plan(pending: Sequence[Tuple[int, str, Any]]) -> List[List[Tuple[int, str, Any]]]:
    """把待执行工具切成批次，批内可安全并行、批间必须串行。

    Args:
        pending: [(下标, 工具名, 参数)] —— 下标用于把结果对回原始顺序。

    Returns:
        批次列表。只读工具永远在第一批（它们彼此无冲突）；
        写工具按资源键分桶，同键必分属不同批次。

    出错时返回 [[每一项单独成批]]，即完全串行——降级但正确。
    """
    try:
        items = list(pending or [])
        if len(items) <= 1:
            return [[it] for it in items]

        readonly = [it for it in items if is_readonly(it[1], it[2])]
        writers = [it for it in items if not is_readonly(it[1], it[2])]

        batches: List[List[Tuple[int, str, Any]]] = []
        if readonly:
            batches.append(readonly)   # 只读之间无冲突，整批并行

        # 写工具：按资源键分桶，同键不能落在同一批
        buckets: List[Tuple[set, List]] = []
        for it in writers:
            key = resource_key(it[1], it[2])
            for keys, bucket in buckets:
                if key not in keys:
                    keys.add(key)
                    bucket.append(it)
                    break
            else:
                buckets.append(({key}, [it]))

        for keys, bucket in buckets:
            if EXCLUSIVE in keys:
                # 独占键：每个单独一批，不与他人并行
                batches.extend([it] for it in bucket)
            else:
                batches.append(bucket)
        return batches
    except Exception as e:  # 调度只是优化，绝不能成为故障源
        logger.warning("[tool_sched] plan 失败，退化为完全串行: %s", e)
        return [[it] for it in (pending or [])]


def has_write_conflict(pending: Sequence[Tuple[int, str, Any]]) -> bool:
    """这一轮里是否存在「必须串行」的写操作（同键或独占）。

    供调用方快速判断：没有冲突就沿用原有的整批并行，有冲突才走分批路径。
    """
    try:
        writers = [it for it in (pending or []) if not is_readonly(it[1], it[2])]
        if len(writers) <= 1:
            return False
        seen = set()
        for it in writers:
            key = resource_key(it[1], it[2])
            if key == EXCLUSIVE or key in seen:
                return True
            seen.add(key)
        return False
    except Exception:
        return True   # 判定不了就当作有冲突（保守）


# ============================================================
#  只读结果缓存
# ============================================================

def _stat_sig(tool_name: str, args: Any) -> Optional[Tuple]:
    """取「结果有效性签名」：文件类工具用 mtime+size，取不到就返回 None。

    签名一致 ⇒ 磁盘内容没变过 ⇒ 缓存结果依然成立。
    """
    if not isinstance(args, dict):
        return None
    sigs = []
    for k in _PATH_KEYS:
        p = args.get(k)
        if not p or not isinstance(p, (str, os.PathLike)):
            continue
        try:
            st = os.stat(str(p))
            sigs.append((_norm_path(p), st.st_mtime_ns, st.st_size))
        except OSError:
            sigs.append((_norm_path(p), None, None))   # 文件不存在也是一种「状态」
    return tuple(sigs) if sigs else None


class ReadCache:
    """只读工具结果缓存。

    两种有效性口径，按工具是否有 path 参数自动选择：
      · 有 path → mtime+size 签名一致即可用（跨轮安全，外部改动会自动失效）
      · 无 path → 只在同一 epoch 内有效（任何写操作都会把 epoch 推进，立即失效）

    Args:
        ttl: 条目存活秒数（默认 90s，够覆盖一轮密集探索，又不至于拿到太旧的东西）
        maxsize: 最多缓存多少条（超出按插入顺序淘汰最早的）
    """

    def __init__(self, ttl: float = 90.0, maxsize: int = 128):
        # 下限 0.1s 而不是 1s：留出可测试的空间（单测用 0.2s 验证过期逻辑）
        self.ttl = max(0.1, float(ttl))
        self.maxsize = max(8, int(maxsize))
        self._data: Dict[str, Tuple[float, int, Optional[Tuple], Any]] = {}
        self._epoch = 0
        self.hits = 0
        self.misses = 0

    # ---------- 内部 ----------
    @staticmethod
    def _key(tool_name: str, args: Any) -> str:
        try:
            return tool_name + "|" + json.dumps(args, sort_keys=True, ensure_ascii=False,
                                                default=str)
        except Exception:
            return ""

    # ---------- 对外 ----------
    @property
    def epoch(self) -> int:
        return self._epoch

    def invalidate(self) -> None:
        """写操作后调用：推进 epoch。

        只推进、不清空——因为两类条目的失效条件不同：
          · 无 path（搜索类）→ epoch 变了即失效（写操作可能改变搜索结果）
          · 有 path（读取类）→ 继续用 mtime 自证。写操作若真改了那个文件，
            mtime 自然变了，会自动失效；没改就说明缓存依然成立，不该白跑一次。
        """
        self._epoch += 1

    def get(self, tool_name: str, args: Any):
        """命中返回 (result, success)，否则 None。"""
        if str(tool_name) not in CACHEABLE_TOOLS:
            return None
        k = self._key(tool_name, args)
        if not k:
            return None
        item = self._data.get(k)
        if item is None:
            self.misses += 1
            return None
        ts, epoch, sig, value = item
        # 过期
        if time.monotonic() - ts > self.ttl:
            self._data.pop(k, None)
            self.misses += 1
            return None
        # 有效性：有签名比签名，无签名比 epoch
        if sig is not None:
            if _stat_sig(tool_name, args) != sig:
                self._data.pop(k, None)
                self.misses += 1
                return None
        elif epoch != self._epoch:
            self._data.pop(k, None)
            self.misses += 1
            return None
        self.hits += 1
        return value

    def put(self, tool_name: str, args: Any, result: Any, success: bool) -> None:
        """写入缓存。只缓存成功的、且结果不为空的小结果（大结果缓存收益低、占内存）。"""
        try:
            if not success or result is None:
                return
            if str(tool_name) not in CACHEABLE_TOOLS:
                return
            text = result if isinstance(result, str) else str(result)
            if not text or len(text) > 200_000:   # 200KB 以上不缓存
                return
            k = self._key(tool_name, args)
            if not k:
                return
            if len(self._data) >= self.maxsize:
                # 按插入顺序淘汰最早的
                oldest = next(iter(self._data), None)
                if oldest:
                    self._data.pop(oldest, None)
            self._data[k] = (time.monotonic(), self._epoch,
                             _stat_sig(tool_name, args), (result, True))
        except Exception as e:
            logger.debug("[tool_sched] 缓存写入失败（忽略）: %s", e)

    def stats(self) -> Dict[str, Any]:
        total = self.hits + self.misses
        return {
            "hits": self.hits,
            "misses": self.misses,
            "hit_rate": round(self.hits / total, 3) if total else None,
            "size": len(self._data),
            "epoch": self._epoch,
        }


# 进程级单例：缓存要跨轮才有价值，每次新建等于没有
_CACHE: Optional[ReadCache] = None


def get_cache() -> ReadCache:
    global _CACHE
    if _CACHE is None:
        _CACHE = ReadCache()
    return _CACHE
