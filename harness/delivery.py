# -*- coding: utf-8 -*-
"""本轮交付契约：把「改了什么、验没验、证据在哪」变成机器可读的状态。

解决的问题：
- 编辑轮结束后没有验证回执，最终答复却默认「已完成」；
- 建议验证只是提示，模型可以忽略，用户看不到「未验证」；
- 任务账本使用率极低，长任务缺少可审计的交付记录。

工作方式：
- begin() 在轮开始时建一份内存契约；
- note_tool() 在每次工具执行后记账（落盘改动 / 验证回执）；
- 第一次落盘改动时自动建 source=auto 的任务（复用 task_context）；
- 轮末在最终答复里追加「未验证」脚注，并自动收单（有证据→验收通过；
  无证据→force 关闭并留痕），避免任务堆积又能审计。
"""
from __future__ import annotations

import hashlib
import os
import re
import threading
import time

from . import task_context

# 视为「写文件」的工具；不同工具的参数键不完全一致，统一在 _extract_paths 里兼容。
EDIT_TOOLS = {
    "code_edit", "file_write", "file_edit", "write_file", "apply_patch",
    "patch_file", "code_patch", "multi_edit", "str_replace",
}

_PATH_KEYS = ("path", "file", "files", "file_path", "filename", "target")
_LIST_KEYS = ("files", "paths", "edits", "changes")
# 这些参数可能是一个逗号/换行分隔的字符串（code_edit 支持 files="a.py,b.py"），
# 不拆开就会被当成一个不存在的路径，复核直接误判。
_SPLIT_KEYS = ("files", "paths")

# 只有明显的失败标记才把验证回执判为失败。用正则而不是子串：
# 子串 "failed" 会把 "0 failed" 判成失败（假阴性比漏判更坏——它会让模型
# 反复重跑已经通过的验证）。先抹掉「0 failed / 0 errors」再匹配。
_ZERO_FAIL_RE = re.compile(r"\b0\s+(?:failed|failures?|errors?)\b", re.I)
_FAIL_RES = (
    re.compile(r"traceback \(most recent call last\)", re.I),
    re.compile(r"\bmodulenotfounderror\b", re.I),
    re.compile(r"\bsyntaxerror\b", re.I),
    re.compile(r"❌"),
    re.compile(r"\bexit code\s*[:=]?\s*[1-9]\d*", re.I),
    re.compile(r"退出码\s*[:：]?\s*[1-9]\d*"),
    re.compile(r"\bfailed\b", re.I),
    re.compile(r"\berror:", re.I),
    re.compile(r"(?m)^\s*error\b", re.I),
)

# 修复闭环：验证失败后强制「改 → 重验」的最大轮数（settings.json ->
# agent.repair_max_attempts 可覆盖，0 表示关闭）。
# 为什么要它：验证失败此前只让最终答复多一行「未验证」脚注——模型可以照常收工，
# 长任务于是停在「测试红了但嘴上说完成」。这里把失败变成一次强制返工：把失败
# 摘录回灌，要求它改完重跑同一条命令；次数用尽或原地重复才停，并把任务留开。
DEFAULT_REPAIR_ATTEMPTS = 2
# 失败摘录：头尾都留。pytest 的失败点常在尾部汇总，而报错类型/首个异常在头部。
_FAIL_EXCERPT_HEAD = 400
_FAIL_EXCERPT_TAIL = 800
# 语法/编译级失败：这类失败意味着「本轮把代码写坏了」，可以安全回滚到轮前快照；
# 测试失败不能回滚——它可能是仓库里既有的红，回滚会误删正确改动。
_SYNTAX_FAIL_RE = re.compile(
    r"SyntaxError|IndentationError|TabError|invalid syntax|"
    r"unexpected indent|unexpected EOF|unexpected character after line continuation",
    re.I)

_LOCK = threading.RLock()
_STATES = {}
_MAX_STATES = 64


def _now() -> float:
    return time.time()


def _clip(text, cap: int = 180) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= cap else s[:cap - 1] + "…"


def _extract_paths(args) -> list:
    """从工具参数里尽量稳定地抽出被修改的文件路径。"""
    if not isinstance(args, dict):
        return []
    out = []

    # shell 写文件：命令里的重定向 / tee / sed -i / Set-Content 目标同样要记账，
    # 否则 `echo x > a.py` 这类改动会完全绕过验证提示与独立复核。
    cmd = args.get("command") or args.get("cmd")
    if isinstance(cmd, str) and cmd.strip():
        try:
            from .shell_write import targets as _sh_targets
            out.extend(p.replace("\\", "/") for p in _sh_targets(cmd))
        except Exception:
            pass

    def _add(v, split: bool = False):
        if not isinstance(v, str) or not v.strip():
            return
        parts = re.split(r"[,\n]", v) if split else [v]
        for part in parts:
            p = part.strip().replace("\\", "/")
            if p:
                out.append(p)

    for k in _PATH_KEYS:
        _add(args.get(k), k in _SPLIT_KEYS)
    for k in _LIST_KEYS:
        v = args.get(k)
        if isinstance(v, list):
            for item in v:
                if isinstance(item, str):
                    _add(item, k in _SPLIT_KEYS)
                elif isinstance(item, dict):
                    for kk in _PATH_KEYS:
                        _add(item.get(kk), kk in _SPLIT_KEYS)
    seen = set()
    uniq = []
    for p in out:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq[:20]


def _looks_failed(result) -> bool:
    text = _ZERO_FAIL_RE.sub("", str(result or ""))
    return any(r.search(text) for r in _FAIL_RES)


def _fail_excerpt(result, cap: int = _FAIL_EXCERPT_HEAD + _FAIL_EXCERPT_TAIL) -> str:
    """失败输出摘录：短则原样，长则「头 + 尾」。

    只留头会把 pytest 最后的失败汇总切掉，模型看到的是中间过程；
    只留尾又会丢掉首个异常类型。两边都留才能支撑「定位到具体失败点」。
    """
    s = str(result or "").strip()
    if len(s) <= cap:
        return s
    tail = _FAIL_EXCERPT_TAIL
    head = max(cap - tail, 0)
    return s[:head] + "\n...\n" + s[-tail:]


def _fail_sig(item) -> str:
    """失败指纹：同一命令 + 同一段失败输出 = 模型没有真正推进。"""
    label = str((item or {}).get("label") or "")
    excerpt = str((item or {}).get("excerpt") or "")[:600]
    return hashlib.sha1(f"{label}\n{excerpt}".encode("utf-8", "replace")).hexdigest()[:16]


def _project_root() -> str:
    """工作根：进入项目后就是项目根，否则退回大白自己的安装目录。

    复核要回答「改动真的落盘了吗」，路径基准错了会把正常改动误判成不存在；
    进入项目后相对路径属于项目，不属于大白目录。
    """
    try:
        from harness.project_session import project_root
        r = project_root()
        if r:
            return r
    except Exception:
        pass
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _abs_path(path: str, root: str = "") -> str:
    """把工具参数里的路径解析成可核对的绝对路径。

    复核要回答「改动真的落盘了吗」，而工具参数里的路径可能是相对 `root` 的
    （子智能体在 worktree 里改文件时很常见）。不带着 root 解析，复核就会把
    正常改动误判成「文件不存在」。
    """
    p = str(path or "").strip()
    if not p:
        return ""
    p = p.replace("\\", "/")
    if os.path.isabs(p):
        return os.path.normpath(p)
    base = str(root or "").strip() or _project_root()
    return os.path.normpath(os.path.join(base, p))


def suggest_commands(paths) -> list:
    """按文件类型给出最小验证命令，最多 3 条。"""
    paths = [p for p in (paths or []) if p]
    cmds = []
    py = [p for p in paths if p.endswith(".py")]
    js = [p for p in paths if p.endswith((".js", ".jsx", ".mjs", ".cjs"))]
    ts = [p for p in paths if p.endswith((".ts", ".tsx"))]
    go = [p for p in paths if p.endswith(".go")]
    rs = [p for p in paths if p.endswith(".rs")]
    jsonf = [p for p in paths if p.endswith(".json")]

    root = _project_root()
    if py:
        tests_dir = os.path.join(root, "tests")
        # 优先定向测试：本仓库全量 pytest 要 6 分钟，预算紧张时全量会把
        # 修复时间挤掉。存在 tests/test_<文件名>.py 就先跑它。
        targeted = []
        for p in py:
            stem = os.path.splitext(os.path.basename(p))[0]
            cand = os.path.join("tests", f"test_{stem}.py")
            if os.path.exists(os.path.join(root, cand)):
                targeted.append(cand.replace("\\", "/"))
        has_tests = os.path.isdir(tests_dir) or any(
            os.path.exists(os.path.join(root, f)) for f in ("pytest.ini", "pyproject.toml", "tox.ini")
        )
        if targeted:
            cmds.append("python -m pytest -q " + " ".join(targeted[:3]))
        elif has_tests:
            cmds.append("python -m pytest -q")
        cmds.append(f"python -m py_compile {py[0]}")
    if ts:
        cmds.append("npx tsc --noEmit")
    elif js:
        cmds.append(f"node --check {js[0]}")
    if go:
        cmds.append("go test ./...")
    if rs:
        cmds.append("cargo check")
    if jsonf and not cmds:
        cmds.append(f"python -m json.tool {jsonf[0]}")

    seen = set()
    uniq = []
    for c in cmds:
        if c not in seen:
            seen.add(c)
            uniq.append(c)
    return uniq[:3]


def begin(turn_id: str, goal: str, mode: str = "", auto_task: bool = False) -> None:
    if not turn_id:
        return
    with _LOCK:
        _STATES[turn_id] = {
            "goal": str(goal or ""),
            "mode": mode or "",
            "auto_task": bool(auto_task),
            "started": _now(),
            "edit_calls": 0,
            "edits": {},
            "resolved": {},
            "last_edit_t": 0.0,
            "receipts": [],
            "last_fail": None,
            "repair_attempts": 0,
            "repair_sig": "",
            "repair_edit_t": 0.0,
            "repair_exhausted": False,
            "unverified_attempts": 0,
            "unverified_exhausted": False,
            "task_id": "",
            "task_result": "",
            "kept_open": False,
            "finalized": False,
        }
        if len(_STATES) > _MAX_STATES:
            for k in sorted(_STATES, key=lambda x: _STATES[x].get("started") or 0)[:-_MAX_STATES]:
                _STATES.pop(k, None)


def _state(turn_id: str):
    return _STATES.get(turn_id)


def note_tool(turn_id: str, tool_name: str, arguments, success: bool,
              result, is_edit: bool = False, is_verify: bool = False) -> None:
    """工具执行后记账。is_edit / is_verify 由主循环判定，避免这里重复解析 DSL。"""
    st = _state(turn_id)
    if not st:
        return
    with _LOCK:
        if is_edit:
            st["edit_calls"] += 1
            st["last_edit_t"] = _now()
            paths = _extract_paths(arguments)
            root = str((arguments or {}).get("root") or (arguments or {}).get("cwd") or "") \
                if isinstance(arguments, dict) else ""
            for p in paths:
                st["edits"][p] = st["edits"].get(p, 0) + 1
                st["resolved"][p] = _abs_path(p, root)
            if not paths:
                st["edits"]["(未识别路径)"] = st["edits"].get("(未识别路径)", 0) + 1
            if st["auto_task"] and not st["task_id"]:
                try:
                    tid = task_context.auto_open(st["goal"], kind="code")
                    if tid:
                        st["task_id"] = tid
                except Exception:
                    pass
        if is_verify:
            args = arguments if isinstance(arguments, dict) else {}
            label = str(args.get("command") or args.get("cmd") or args.get("path")
                        or args.get("file") or tool_name or "verify")
            ok = bool(success) and not _looks_failed(result)
            _t = _now()
            st["receipts"].append({
                "tool": tool_name,
                "label": _clip(label, 120),
                "ok": ok,
                "detail": _clip(result, 200),
                "t": _t,
            })
            st["receipts"] = st["receipts"][-5:]
            # 失败单独留一份「可回灌」的完整摘录：修复闭环要拿它去定位失败点，
            # receipts 里的 detail 只留 200 字，喂给模型等于让它猜。
            if not ok:
                st["last_fail"] = {
                    "tool": tool_name,
                    "label": _clip(label, 200),
                    "excerpt": _fail_excerpt(result),
                    "t": _t,
                    "kind": "syntax" if _SYNTAX_FAIL_RE.search(str(result or "")) else "",
                }
            else:
                # 这条成功回执宣告失败已解决，旧的失败摘录不能再触发返工。
                st["last_fail"] = None


def _edited_paths(st) -> list:
    return [p for p in st.get("edits") or {} if p != "(未识别路径)"]


def _has_ok_receipt(st) -> bool:
    """只认「最后一次改动之后」的成功回执。

    旧口径只看有没有成功回执，于是「改 A → 验证 → 再改 B」会被判成已验证，
    B 从未被验证这件事就消失了。回执必须晚于最后一次落盘改动才算数。
    """
    last_edit = float(st.get("last_edit_t") or 0)
    return any(r.get("ok") and float(r.get("t") or 0) >= last_edit
               for r in (st.get("receipts") or []))


def _latest_ok_receipt(st):
    last_edit = float(st.get("last_edit_t") or 0)
    hits = [r for r in (st.get("receipts") or [])
            if r.get("ok") and float(r.get("t") or 0) >= last_edit]
    return hits[-1] if hits else None


def repair_needed(turn_id: str) -> dict:
    """本轮是否处于「验证失败且尚未修复」状态。返回 {} 表示不需要返工。

    三类不算：
      · 没有落盘改动 —— 不是交付轮；
      · 最后一次改动之后已有成功回执 —— 已经验证通过；
      · 失败发生在上一次改动之前 —— 那是旧失败，模型已改过，等它重新验证即可。

    另外给出 stalled：与上一次注入的失败指纹相同、且期间没有任何新改动，
    说明「再催一次」也不会推进，应立即停止而不是白烧一轮。
    """
    st = _state(turn_id)
    if not st or not st.get("edit_calls"):
        return {}
    with _LOCK:
        if _has_ok_receipt(st):
            return {}
        fail = st.get("last_fail")
        if not isinstance(fail, dict):
            return {}
        last_edit = float(st.get("last_edit_t") or 0)
        if float(fail.get("t") or 0) < last_edit:
            return {}
        sig = _fail_sig(fail)
        attempts = int(st.get("repair_attempts") or 0)
        stalled = bool(attempts
                       and sig == str(st.get("repair_sig") or "")
                       and last_edit <= float(st.get("repair_edit_t") or 0))
        return {
            "attempts": attempts,
            "sig": sig,
            "stalled": stalled,
            "label": str(fail.get("label") or ""),
            "excerpt": str(fail.get("excerpt") or ""),
            "kind": str(fail.get("kind") or ""),
            "paths": _edited_paths(st)[:8],
        }


def repair_prompt(turn_id: str, limit: int = DEFAULT_REPAIR_ATTEMPTS) -> str:
    """生成返工指令并记一次尝试。返回空串表示当前不需要返工。"""
    info = repair_needed(turn_id)
    if not info:
        return ""
    st = _state(turn_id)
    if not st:
        return ""
    with _LOCK:
        st["repair_attempts"] = int(info.get("attempts") or 0) + 1
        st["repair_sig"] = info.get("sig") or ""
        st["repair_edit_t"] = float(st.get("last_edit_t") or 0)
        attempt = int(st["repair_attempts"])
    paths = "、".join(info.get("paths") or []) or "（未识别到具体文件）"
    excerpt = info.get("excerpt") or "（未捕获到输出）"
    return (
        f"【验证未通过 · 自动返工 {attempt}/{max(int(limit or 0), 1)}】\n"
        f"失败的验证命令：{info.get('label') or '（未知）'}\n"
        f"失败输出：\n{excerpt}\n\n"
        f"本轮改动文件：{paths}\n\n"
        "现在不要结束本轮，也不要向用户交付「已完成」。按顺序做：\n"
        "1. 从上面的失败输出定位到具体失败点（文件:行号 / 断言 / 报错类型），"
        "不要凭印象改；\n"
        "2. 只做「让这条验证通过」所需的最小改动，不要顺手重构或扩大范围；\n"
        "3. 改完立刻重跑同一条验证命令，确认它真的通过——没重跑就不算修完；\n"
        "4. 如果判断这个失败与本轮改动无关（缺依赖 / 环境 / 既有问题），"
        "不要为了让它变绿去改代码：给出证据（命令与输出）并说明真实原因。"
    )


def repair_give_up(turn_id: str) -> str:
    """返工次数用尽或原地重复时，给出结构化诊断（直接进最终答复）。"""
    st = _state(turn_id)
    if not st:
        return ""
    with _LOCK:
        st["repair_exhausted"] = True
        fail = st.get("last_fail") or {}
        attempts = int(st.get("repair_attempts") or 0)
    if not isinstance(fail, dict) or not fail.get("label"):
        return ""
    paths = "、".join(_edited_paths(st)[:5]) or "（未识别到具体文件）"
    return (
        "\n\n【验证未通过 · 已停止自动返工】\n"
        f"- 验证命令：{fail.get('label')}\n"
        f"- 最近失败输出：{_clip(fail.get('excerpt'), 300)}\n"
        f"- 本轮改动文件：{paths}\n"
        f"- 自动返工：{attempts} 次仍未通过\n"
        "- 任务保持打开、未按完成交付。建议下一步：先按上面的失败点修正，"
        "再重跑该验证；若属于环境/既有问题，先修环境或单独立项，不要硬改业务代码。"
    )


def verify_command_hint(turn_id: str) -> str:
    st = _state(turn_id)
    if not st or not st.get("edit_calls") or _has_ok_receipt(st):
        return ""
    cmds = suggest_commands(_edited_paths(st))
    if not cmds:
        return ""
    return "\n\n验证建议（同轮执行，别只口述）：\n" + "\n".join(f"- {c}" for c in cmds)


def unverified_needed(turn_id: str) -> dict:
    """本轮有落盘改动、但没有成功验证，也没有可返工的具体失败。

    这与 repair_needed 不同：repair_needed 处理“验证跑了但红了”；这里处理更常见的
    “改完直接准备交付，根本没跑验证”。后者以前只加脚注并强制关任务，导致账本把
    半成品记成已结束。
    """
    st = _state(turn_id)
    if not st or not st.get("edit_calls") or _has_ok_receipt(st):
        return {}
    if isinstance(st.get("last_fail"), dict):
        return {}
    return {
        "attempts": int(st.get("unverified_attempts") or 0),
        "paths": _edited_paths(st)[:8],
        "commands": suggest_commands(_edited_paths(st)),
    }


def unverified_prompt(turn_id: str, limit: int = 1) -> str:
    """收尾前强制补一次验证；只催有限的次数，之后明确停留未完成状态。"""
    info = unverified_needed(turn_id)
    st = _state(turn_id)
    if not info or not st:
        return ""
    with _LOCK:
        st["unverified_attempts"] = int(info.get("attempts") or 0) + 1
        attempt = int(st["unverified_attempts"])
    paths = "、".join(info.get("paths") or []) or "（未识别到具体文件）"
    commands = info.get("commands") or []
    cmd_text = ("\n可直接运行：\n" + "\n".join(f"- {c}" for c in commands)) if commands else ""
    return (
        f"【交付前验证未完成 {attempt}/{max(int(limit or 0), 1)}】\n"
        f"本轮已经改动文件：{paths}，但还没有检测到成功验证回执。现在不要结束本轮，"
        "也不要向用户说已完成。\n"
        "按改动类型跑一次能证伪修改的验证：Python 用 pytest / py_compile，"
        "TS/JS 用 tsc / node --check / npm test，服务或界面则启动真实入口并检查关键行为。"
        f"{cmd_text}\n"
        "跑完根据退出码与输出判断；若确实无法在当前环境验证，必须执行一次能证明该结论的"
        "检查（例如设备/依赖/权限探测），并在交付里明确写清未覆盖的部分。"
    )


def unverified_give_up(turn_id: str) -> str:
    """补验机会用尽后的最终说明；任务由 finalize 保持打开。"""
    st = _state(turn_id)
    if not st:
        return ""
    with _LOCK:
        st["unverified_exhausted"] = True
    return footnote(turn_id)


def footnote(turn_id: str) -> str:
    """最终答复脚注：有改动但无成功验证回执时显式告知用户。"""
    st = _state(turn_id)
    if not st or not st.get("edit_calls") or _has_ok_receipt(st):
        return ""
    paths = _edited_paths(st)
    names = "、".join(p.rsplit("/", 1)[-1] for p in paths[:3]) or "目标文件"
    more = f" 等 {len(paths)} 个文件" if len(paths) > 3 else ""
    note = f"\n\n【未验证】本轮修改了 {names}{more}，但没有检测到成功的验证回执，先别把它当成已完成。"
    cmds = suggest_commands(paths)
    if cmds:
        note += "\n可先运行：" + "；".join(cmds) + "。"
    return note


# ---- 端到端验收：单测/类型检查绿 ≠ 产物能跑 ----
# 分类只用于「提醒与催促」，绝不据此否定一次真实的测试回执。
_UNIT_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:pytest|py_compile|compileall|unittest|tsc|mypy|ruff|"
    r"eslint|jest|vitest|cargo\s+(?:check|test)|go\s+(?:test|vet)|dotnet\s+build)"
    r"(?![A-Za-z0-9_])", re.I)
_E2E_RE = re.compile(
    r"curl|wget|localhost|127\.0\.0\.1|uvicorn|gunicorn|streamlit\s+run|"
    r"npm\s+run\s+(?:start|dev|serve)|node\s+\S+\.(?:js|mjs|cjs)|"
    r"python(?:\.exe)?\s+(?:tools|scripts|examples|bin)[/\\]|--e2e|smoke|"
    r"playwright|selenium", re.I)


def receipt_kind(label) -> str:
    """验证回执分类：e2e（真跑一次产物）/ unit（单测、类型检查）/ other。"""
    s = str(label or "")
    if _E2E_RE.search(s):
        return "e2e"
    if _UNIT_RE.search(s):
        return "unit"
    return "other"


def needs_e2e(turn_id: str) -> bool:
    """本轮有成功回执、但全部是单测/类型检查，没有真跑一次产物。"""
    st = _state(turn_id)
    if not st or not st.get("edit_calls"):
        return False
    with _LOCK:
        if not _has_ok_receipt(st):
            return False
        last_edit = float(st.get("last_edit_t") or 0)
        hits = [r for r in (st.get("receipts") or [])
                if r.get("ok") and float(r.get("t") or 0) >= last_edit]
        return bool(hits) and not any(receipt_kind(r.get("label")) == "e2e" for r in hits)


def e2e_note(turn_id: str) -> str:
    """端到端缺失的最终答复脚注（补催过仍未跑时使用）。"""
    st = _state(turn_id)
    if not st:
        return ""
    labels = [str(r.get("label") or "") for r in (st.get("receipts") or []) if r.get("ok")][-2:]
    have = "、".join(_clip(x, 40) for x in labels if x)
    return ("\n\n【端到端未验证】本轮只有单元测试/类型检查回执"
            + (f"（{have}）" if have else "")
            + "，没有真跑一次产物。测试绿不等于用户能用：建议补一次真实入口验证"
              "（启动服务/调用接口/运行主流程并检查产物）。")


def metrics(turn_id: str) -> dict:
    st = _state(turn_id)
    if not st:
        return {}
    paths = _edited_paths(st)
    ok = _has_ok_receipt(st)
    return {
        "delivery_edit_calls": st.get("edit_calls") or 0,
        "delivery_edited_files": len(paths),
        "verify_receipts": len(st.get("receipts") or []),
        "verified_edit": bool(ok),
        "unverified_edit": bool(st.get("edit_calls") and not ok),
        "delivery_task": st.get("task_id") or "",
        "delivery_task_result": st.get("task_result") or "",
        "delivery_open": bool(st.get("kept_open")),
        "repair_attempts": int(st.get("repair_attempts") or 0),
        "repair_exhausted": bool(st.get("repair_exhausted")),
        "unverified_nudges": int(st.get("unverified_attempts") or 0),
        "unverified_exhausted": bool(st.get("unverified_exhausted")),
    }


def snapshot(turn_id: str) -> dict:
    st = _state(turn_id)
    if not st:
        return {}
    return {
        "goal": _clip(st.get("goal"), 300),
        "task_id": st.get("task_id") or "",
        "edited_files": _edited_paths(st)[:20],
        "resolved_files": [st["resolved"].get(p) or p for p in _edited_paths(st)][:20],
        "edit_calls": st.get("edit_calls") or 0,
        "verify_receipts": len(st.get("receipts") or []),
        "verified_edit": bool(_has_ok_receipt(st)),
        "repair_attempts": int(st.get("repair_attempts") or 0),
        "unverified_attempts": int(st.get("unverified_attempts") or 0),
    }


def restore(turn_id: str, snap) -> None:
    """从断点恢复交付契约，避免续跑后把已做过的验证误判为「未验证」。"""
    st = _state(turn_id)
    if not st or not isinstance(snap, dict):
        return
    with _LOCK:
        if snap.get("goal"):
            st["goal"] = str(snap["goal"])
        if snap.get("task_id"):
            st["task_id"] = str(snap["task_id"])
        try:
            st["edit_calls"] = max(int(snap.get("edit_calls") or 0), st.get("edit_calls") or 0)
        except Exception:
            pass
        try:
            st["repair_attempts"] = max(int(snap.get("repair_attempts") or 0),
                                        int(st.get("repair_attempts") or 0))
        except Exception:
            pass
        try:
            st["unverified_attempts"] = max(
                int(snap.get("unverified_attempts") or 0),
                int(st.get("unverified_attempts") or 0))
        except Exception:
            pass
        for p in snap.get("edited_files") or []:
            if isinstance(p, str) and p:
                st["edits"].setdefault(p, 1)
        for p, rp in zip(snap.get("edited_files") or [], snap.get("resolved_files") or []):
            if isinstance(p, str) and isinstance(rp, str) and rp:
                st["resolved"].setdefault(p, rp)
        if snap.get("verified_edit") and not st["receipts"]:
            st["receipts"] = [{
                "tool": "checkpoint",
                "label": "断点续跑前已验证",
                "ok": True,
                "detail": "",
                "t": _now(),
            }]


def finalize(turn_id: str, stop_reason: str = "", review_verdict: str = "") -> dict:
    """轮末收单：有验证回执 → 验收通过；没有 → 保持打开等待补验。

    以下情况都不能关：
    - 本轮被预算/死循环护栏提前掐断：任务其实没做完，关了就是账本说谎；
    - 独立复核给出 fail（或有 warn 且无回执）：证据不足以验收；
    - 有落盘改动但没有成功验证回执：半成品不能靠 force 记成 done。
    这些情况都保留任务为打开状态，下一轮继续做，避免「每轮一个新任务」的碎片化。
    """
    st = _state(turn_id)
    if not st or st.get("finalized"):
        return metrics(turn_id)
    st["finalized"] = True
    tid = st.get("task_id") or ""
    if not tid:
        return metrics(turn_id)
    ok = _has_ok_receipt(st)
    keep_open = (str(stop_reason or "") in ("budget", "loop", "max_rounds", "verify_failed")
                 or str(review_verdict or "") == "fail")
    try:
        if keep_open:
            why = {
                "budget": "本轮预算用尽，任务未完成，保持打开待续跑",
                "loop": "本轮触发死循环护栏，任务未完成，保持打开",
                "max_rounds": "本轮工具轮数用尽，任务未完成，保持打开",
                "verify_failed": "验证未通过且自动返工未收敛，任务保持打开待修",
            }.get(str(stop_reason or ""), "复核证据不足，任务保持打开待补验证")
            st["kept_open"] = True
            st["task_result"] = task_context.auto_hold(tid, why)
        elif ok:
            r = _latest_ok_receipt(st)
            evidence = f"{r.get('tool')} / {r.get('label')} → {r.get('detail')}"
            st["task_result"] = task_context.auto_finish(tid, evidence=evidence)
        else:
            # 没有验证回执不是“完成”，也不能靠 force 把半成品记成 done。
            # 保持打开，下一次继续时摘要里会看到待续原因与未通过的判据。
            st["kept_open"] = True
            st["task_result"] = task_context.auto_hold(
                tid, "轮末未取得验证回执，任务保持打开待补验")
    except Exception as exc:
        st["task_result"] = f"auto_finish 失败：{exc}"
    return metrics(turn_id)


def reset(turn_id: str) -> None:
    with _LOCK:
        _STATES.pop(turn_id, None)
