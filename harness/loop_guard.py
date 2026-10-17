"""自循环闸门：同一轮里「同一个工具 + 同一套参数」重复到第 3 次，直接拒绝。

为什么需要：模型（包括我自己）卡住时有个很稳定的失败模式——同一个检索换个写法再搜一遍，
命中位置一模一样、结论也没变，但每一轮都「看起来在推进」。提示词里写「不要重复检索」没用：
规则是静态的，循环是动态的。能拦住的只有工具层。

做法：以 (轮标识, 工具名, 规范化参数哈希) 为签名计数。放行 MAX_ALLOWED 次，之后拒绝，
并把「该换哪个维度」写进拒绝理由。任何写工具落盘后 epoch +1、所有签名计数归零——因为
「状态变了，重查一遍」是正当的（改了代码要重跑同一条命令就属于这类），不能误伤。

边界（别当成万能的）：
- 只管得到经 harness 的工具（core.execute_tool）与本地工具（agent.execute_local_tool）。
  两边按 tool_owner 分流，同一次调用不会被数两遍。
- 参数序列化失败、开关关闭、内部异常 → 一律放行。闸门绝不能成为故障源。
- 拒绝的是「完全相同的参数」。改一个参数就是新调用，闸门不拦——所以它拦不住
  「不停换关键词搜同一件事」这种更隐蔽的空转，那还得靠判断力。
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger("harness.loop_guard")

BASE_DIR = Path(__file__).resolve().parent.parent

MAX_ALLOWED = 2     # 同一轮同一个调用放行几次；第 MAX_ALLOWED+1 次起拒绝
KEEP_TURNS = 8      # 内存里保留最近几轮的计数，更早的自动过期

# 轮询型工具：天生要重复调用（等任务跑完、等服务起来），不拦
_EXEMPT = frozenset({
    "plan_show", "plan_history", "plan_update", "context_read",
    "harness_task_status", "harness_task_list",
    "sub_agent_status", "sub_agents_list",
    "system_check", "todo_list", "todo_get", "sched_list", "easel_check",
})

# 落盘类工具：执行完即「状态变了」→ 所有签名计数归零
_STATE_CHANGING = frozenset({
    "code_edit", "code_append", "code_create_file", "code_patch",
})

_lock = threading.Lock()
_epoch = 0
# turn_id -> {签名: (已调用次数, 记录时的 epoch)}
_counters: "OrderedDict[str, Dict[str, Tuple[int, int]]]" = OrderedDict()


# ---------------- 开关 ----------------

def _enabled() -> bool:
    """开关：settings.json -> agent.loop_guard（默认开启）。"""
    try:
        fp = BASE_DIR / "settings.json"
        if fp.is_file():
            cfg = json.loads(fp.read_text(encoding="utf-8"))
            return bool((cfg.get("agent") or {}).get("loop_guard", True))
    except Exception:
        pass
    return True


def _max_allowed() -> int:
    """放行上限：settings.json -> agent.loop_guard_max（默认 2）。"""
    try:
        fp = BASE_DIR / "settings.json"
        if fp.is_file():
            cfg = json.loads(fp.read_text(encoding="utf-8"))
            v = (cfg.get("agent") or {}).get("loop_guard_max")
            if v is not None:
                return max(1, int(v))
    except Exception:
        pass
    return MAX_ALLOWED


def _turn_key() -> str:
    """轮标识。取不到（后台流程/单测）就落到同一个桶里，宁可严一点。"""
    try:
        from harness import turn_snapshot

        t = turn_snapshot.current_turn()
    except Exception:
        t = ""
    return str(t or "").strip() or "no-turn"


# ---------------- 签名 ----------------

def _sig(tool_name: str, arguments: Any) -> Optional[str]:
    """规范化签名：参数按键排序序列化后取哈希。无法序列化 → None（放行）。"""
    try:
        raw = json.dumps(arguments if isinstance(arguments, dict) else {},
                         sort_keys=True, ensure_ascii=False, default=str)
    except Exception:
        return None
    h = hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:12]
    return f"{tool_name}#{h}"


def _brief(tool_name: str, arguments: Any, limit: int = 160) -> str:
    try:
        raw = json.dumps(arguments, ensure_ascii=False, default=str)
    except Exception:
        raw = repr(arguments)
    raw = " ".join(str(raw).split())
    if len(raw) > limit:
        raw = raw[:limit] + "…"
    return f"{tool_name}({raw})"


def _deny_text(tool_name: str, arguments: Any, n: int) -> str:
    return (
        f"⛔ 自循环闸门：本轮第 {n} 次「同一个工具 + 同一套参数」调用已拒绝 —— "
        f"{_brief(tool_name, arguments)}\n"
        f"（放行上限 {_max_allowed()} 次。重复同样的调用不会产生新信息，只是把时间烧掉。）\n"
        "换维度再动：\n"
        "- 要正文 → code_read 读命中位置的原文（路径:起-止）\n"
        "- 要关系 → code_locate / code_graph 看定义与调用方\n"
        "- 要事实 → shell_run / code_verify 跑一次拿真实输出\n"
        "- 目标可能变了 → 停下问用户，别自己猜\n"
        "确实需要原样重发（批量/流程内合法重复）→ 参数里加 \"_repeat_ok\": true；\n"
        "刚改过代码要重跑同一条命令 → 让写工具先落盘一次，计数会自动归零。"
    )


# ---------------- 闸门 ----------------

def check(tool_name: str, arguments: Any) -> Optional[str]:
    """放行返回 None；拦截返回给模型看的拒绝理由。"""
    name = str(tool_name or "")
    if not name or name in _EXEMPT:
        return None
    if isinstance(arguments, dict) and arguments.get("_repeat_ok"):
        return None
    if not _enabled():
        return None
    sig = _sig(name, arguments)
    if sig is None:
        return None
    global _epoch
    turn = _turn_key()
    with _lock:
        bucket = _counters.setdefault(turn, {})
        _counters.move_to_end(turn)
        while len(_counters) > KEEP_TURNS:
            _counters.popitem(last=False)
        n, seen_epoch = bucket.get(sig, (0, _epoch))
        if seen_epoch != _epoch:
            n = 0                      # 期间有写工具落盘 → 状态变了，重新计数
        n += 1
        bucket[sig] = (n, _epoch)
        if n <= _max_allowed():
            return None
    logger.warning("自循环闸门拦截第 %d 次重复调用: %s", n, _brief(name, arguments))
    return _deny_text(name, arguments, n)


def after(tool_name: str) -> None:
    """工具执行成功后的钩子：写工具落盘 → epoch +1，所有签名重新计数。"""
    if str(tool_name or "") not in _STATE_CHANGING:
        return
    global _epoch
    with _lock:
        _epoch += 1


# ---------------- 调试/测试 ----------------

def stats() -> Dict[str, Any]:
    with _lock:
        return {
            "epoch": _epoch,
            "turns": {t: {s: v[0] for s, v in b.items()} for t, b in _counters.items()},
        }


def reset() -> None:
    """清空计数（测试与手工排障用）。"""
    global _epoch
    with _lock:
        _counters.clear()
        _epoch = 0
