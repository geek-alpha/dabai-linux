# -*- coding: utf-8 -*-
"""通用子智能体（General Sub-Agents）—— 主智能体把任意复杂任务下发给独立子智能体，
与 DSH 的 subagent 分工模型对应，是对 media_workers 的一般化：

- 主智能体调用 sub_agent_spawn(task=...) → 这里登记一个子智能体（worker）并立即
  返回任务中心条目；worker 在后台跑自己的「LLM 思考 + 工具执行」循环，不阻塞主对话；
- 可同时大量分派：每个 worker 任务不同、互不影响；全局并发有上限（默认 4，
  settings.json -> agent.sub_max_concurrent 可调），超出并发自动排队执行；
- worker 的进度/日志/结果实时写入任务中心（channel=sub），完成后通过 report 回调
  反馈给主智能体（由 server 转成「子智能体汇报」，主智能体得知后向用户转述）；
- 工具：与主智能体共用 harness 技能/插件路由 + 本地工具兜底；
  子智能体工具列表里排除 sub_agent_* 自身，防止无限递归下发。

与媒体子智能体的区别：media_workers 靠前端播放事件驱动完成（等待类任务），
这里是自驱动的通用执行类任务（LLM+工具直到得出结果）。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

logger = logging.getLogger("sub_agents")

# 状态机
ST_QUEUED = "queued"
ST_RUNNING = "running"
ST_DONE = "done"
ST_ERROR = "error"
ST_CANCELLED = "cancelled"

_STATUS_LABEL = {
    ST_QUEUED: "排队中",
    ST_RUNNING: "执行中",
    ST_DONE: "已完成",
    ST_ERROR: "出错",
    ST_CANCELLED: "已取消",
}

# 子智能体工具 schema 的字符上限（兜底）。技能涨到几百个时，全能力 worker 的
# tools 数组不能无限膨胀（当前 212 个工具 ≈ 106k 字符，已超主智能体 80k 上限）。
# 超限只砍「档案/项目白名单之外的技能」；code_ops 等基本生存技能与基础工具永不掉。
# 可用 settings.json -> subagents.max_tools_chars 覆盖。
DEFAULT_MAX_TOOLS_CHARS = 120000

# 交付报告（借鉴 dsh 的 Report stage）：只回自由文本，主控没法机械判断「它是要我做决定、
# 还是失败了、还是做完可用」，只能整段读一遍再猜。让子智能体末行固定打一个标签，主控直接分桶。
RP_READY = "ready"
RP_BLOCKED = "blocked"
RP_FAILED = "failed"
RP_DROPPED = "dropped"
_REPORT_LINE_RE = re.compile(
    r"^[ \t>*_`-]*REPORT[ \t]*[:：][ \t]*[*_`]*[ \t]*(ready|blocked|failed|dropped)[ \t]*"
    r"[|｜:：\-—]?[ \t]*(.*)$",
    re.I | re.M)


def parse_report(text: str) -> dict:
    """从子智能体的最终结论里取出交付阶段标签。

    取最后一条匹配：提示词里写了格式示例，模型转述规则时常把示例一起打出来，
    认第一条会把示例当成结论。
    """
    out = {"stage": "", "summary": "", "detail": "", "question": ""}
    if not text:
        return out
    hits = list(_REPORT_LINE_RE.finditer(text))
    if not hits:
        return out
    m = hits[-1]
    out["stage"] = m.group(1).lower()
    parts = [p.strip() for p in re.split(r"[|｜]", m.group(2) or "") if p.strip()]
    if parts:
        out["summary"] = parts[0][:200]
    if len(parts) > 1:
        out["detail"] = " | ".join(parts[1:])[:400]
    if out["stage"] == RP_BLOCKED:
        out["question"] = (out["summary"] or out["detail"])[:200]
    return out


# 报告里点名的交付物：只认「带目录分隔符 + 已知扩展名」的 token。
# 放宽到裸文件名会把正文里的 settings.json、v1.2 也当成产物——误报比漏报更糟：
# 主控会因此把一份合格报告判成 blocked，白白多一轮复核。
_CLAIM_EXT = frozenset({
    "py", "pyi", "js", "mjs", "cjs", "ts", "tsx", "jsx", "vue", "svelte",
    "go", "java", "rs", "rb", "php", "c", "h", "cc", "cpp", "hpp", "cs",
    "swift", "kt", "scala", "lua", "r", "sql", "sh", "ps1", "bat", "cmd",
    "json", "yaml", "yml", "toml", "ini", "cfg", "conf", "env",
    "md", "txt", "csv", "tsv", "html", "htm", "css", "scss", "less",
    "png", "jpg", "jpeg", "gif", "svg", "webp", "pdf",
    "docx", "xlsx", "pptx", "mp4",
})
_CLAIM_TOKEN_RE = re.compile(r"[^\s`'\"“”‘’()\[\]{}<>，。；;、|]+")


def claimed_paths(text: str, base: str = "") -> list:
    """结论里声称产出的文件（绝对路径、normcase、去重）。

    这是「子智能体说做完了」到「主控能验收」之间的机械对齐：报告可以写得
    很漂亮而磁盘上什么都没落盘，抽查点名的文件是否存在是最便宜的反谎判据。
    相对路径按 base（通常是工作区）解析。
    """
    out, seen = [], set()
    root = str(base or "")
    for tok in _CLAIM_TOKEN_RE.findall(str(text or "")):
        t = tok.strip().strip(".,:：!?)）】》」\"'")
        t = re.sub(r"^file:///", "", t, flags=re.I)
        if "://" in t:
            continue
        t = re.sub(r":\d+(?:-\d+)?$", "", t)      # foo.py:12 → foo.py
        if not re.search(r"[\\/]", t):
            continue
        base_name = os.path.basename(t)
        if "." not in base_name or base_name.rsplit(".", 1)[-1].lower() not in _CLAIM_EXT:
            continue
        try:
            p = t
            if root and not os.path.isabs(p):
                p = os.path.join(root, p)
            p = os.path.normcase(os.path.abspath(p))
        except Exception:
            continue
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def missing_claimed_files(text: str, base: str = "") -> list:
    """报告点名、但磁盘上不存在的文件。"""
    out = []
    for p in claimed_paths(text, base):
        try:
            if os.path.exists(p):
                continue
        except OSError:
            pass
        out.append(p)
    return out


MAX_CONCURRENT = 4          # 全局并发上限（超出排队），可经 settings.json -> agent.sub_max_concurrent 覆盖
MAX_ROUNDS = 0             # 单 worker 最大「思考+工具」轮次（0=不限制，与主智能体一致），可经 settings.json -> agent.sub_max_tool_rounds 覆盖
MAX_RUNTIME = 2 * 60 * 60       # 单 worker 最长运行时间（秒），防悬挂（默认 2 小时）
SUB_MAX_EST_TOKENS = 600000  # 单 worker 预估 token 预算（防烧钱），可经 settings.json -> agent.sub_max_est_tokens 覆盖
_MAX_WORKERS = 120          # 注册表上限
MAX_ACCEPTANCE = 12         # 单 worker 契约里的验收判据上限（与 task_context 同口径）

# 审计落盘：注册表在内存里，进程一重启就查不到 worker 干过什么（只剩产物文件 mtime 可反推）。
_HIST_FILE = Path(__file__).resolve().parent / "data" / "sub_agents.jsonl"
_HIST_MAX_BYTES = 2 * 1024 * 1024   # 超过就截断
_HIST_KEEP = 200                    # 截断/回灌保留的条数


def _hist_trim() -> None:
    """文件超限时只保留最近 _HIST_KEEP 行，防无限增长。"""
    try:
        if _HIST_FILE.stat().st_size <= _HIST_MAX_BYTES:
            return
        keep = _HIST_FILE.read_text(encoding="utf-8").splitlines()[-_HIST_KEEP:]
        _HIST_FILE.write_text("\n".join(keep) + "\n", encoding="utf-8")
    except Exception as e:
        logger.warning("[SubAgent] 审计截断失败: %s", e)


def _hist_record(worker, event: str, note: str = "") -> None:
    """把 worker 的一次状态变更追加进审计日志（data/sub_agents.jsonl）。

    失败只告警、不抛——审计绝不能成为执行链路的故障源。
    """
    try:
        rec = {
            "id": worker.id,
            "kind": worker.kind,
            "title": worker.title,
            "task": worker.task[:600],
            "profile": worker.profile,
            "status": worker.status,
            "status_label": worker.status_label,
            "event": event,
            "note": note[:300],
            "created_at": int(worker.created_at * 1000),
            "updated_at": int(worker.updated_at * 1000),
            "ts": time.time(),
            "result": worker.result[-1500:],
            "error": worker.error[:600],
            "stop_reason": worker.stop_reason,
            "tool_calls_used": worker.tool_calls_used,
            "acceptance": (worker.contract or {}).get("acceptance") or [],
        }
        _HIST_FILE.parent.mkdir(parents=True, exist_ok=True)
        with _HIST_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        _hist_trim()
    except Exception as e:
        logger.warning("[SubAgent] 审计落盘失败: %s", e)


def _norm_contract(extra) -> dict:
    """子智能体交付契约归一化：acceptance（逐条可验收的判据）+ budget（工具调用/时长）。

    为什么要有契约：子智能体从前只收一段任务文本，交回来的是一段自由结论，
    主控无法机械判断「它到底做完了没有、凭什么说做完了」。契约把验收判据和
    预算显式写进 worker，并在它超预算/原地打转时如实报 failed，而不是悄悄
    把「被预算掐断」记成「已完成」。
    """
    ex = extra if isinstance(extra, dict) else {}
    raw = ex.get("contract")
    c = raw if isinstance(raw, dict) else {}
    acc = c.get("acceptance") if c.get("acceptance") is not None else ex.get("acceptance")
    items = []
    if isinstance(acc, list):
        for item in acc:
            if isinstance(item, dict):
                text = str(item.get("text") or item.get("name") or "").strip()
            else:
                text = str(item or "").strip()
            if text:
                items.append(text[:200])
            if len(items) >= MAX_ACCEPTANCE:
                break

    def _pos_int(v) -> int:
        try:
            n = int(float(v))
            return n if n > 0 else 0
        except Exception:
            return 0

    budget = c.get("budget") if isinstance(c.get("budget"), dict) else c
    secs = _pos_int(budget.get("max_seconds"))
    if not secs and budget.get("max_minutes"):
        try:
            secs = _pos_int(float(budget.get("max_minutes") or 0) * 60)
        except Exception:
            secs = 0
    return {
        "acceptance": items,
        "max_tool_calls": _pos_int(budget.get("max_tool_calls")),
        "max_seconds": secs,
    }


def _contract_prompt(contract: dict) -> str:
    """给 worker 的契约声明：验收判据 + 预算 + 报告证据要求。"""
    acc = (contract or {}).get("acceptance") or []
    calls = (contract or {}).get("max_tool_calls") or 0
    secs = (contract or {}).get("max_seconds") or 0
    if not (acc or calls or secs):
        return ""
    lines = ["【交付契约（主控按此验收，必须逐条回应）】"]
    if acc:
        lines.append("验收判据：")
        lines += [f"  {i}. {a}" for i, a in enumerate(acc, 1)]
        lines.append("最终 REPORT 行的证据段要逐条给出判据证据（文件:行号 / 命令输出 / 测试结果）；"
                     "没做到就报 blocked 或 failed，不许报 ready。")
        lines.append("主控会抽查报告里点名的文件是否真实存在：没落盘却报 ready 会被直接判为未完成。")
    if calls or secs:
        bits = []
        if calls:
            bits.append(f"最多 {calls} 次工具调用")
        if secs:
            bits.append(f"最长 {secs // 60} 分钟")
        lines.append("预算：" + "，".join(bits) + "；超出会提前停止并标记未完成。")
    return "\n".join(lines)


def _project_contract_text() -> str:
    """把主控任务账本里的项目级约定注入 worker：目录结构、接口、验收命令。

    并行子智能体最常见的失败不是不会写代码，而是接口对不上：A 建 users.py、
    B 建 user.py；A 返回 dict、B 按对象取属性。主控在 task_open 里写下的
    layout/verify 就是这个项目的「共同语言」，派发时自动带上，比让每个
    worker 自己猜可靠得多。读不到任务就返回空串（不影响单发任务）。
    """
    try:
        from harness import task_context as tc
        task = tc.current_task()
    except Exception:
        return ""
    if not task:
        return ""
    bits = []
    try:
        from harness.project_session import context as _pctx
        _root = str((_pctx() or {}).get("root") or "")
    except Exception:
        _root = ""
    if _root:
        bits.append(f"代码根：{_root}（相对路径默认落在这里；如需显式指定，"
                    f"调用 code_*/shell_run 时传 root=\"{_root}\"）")
    goal = str(task.get("goal") or "").strip()
    if goal:
        bits.append("目标：" + goal[:300])
    acc = [str(a.get("text") or a) for a in (task.get("acceptance") or [])][:8]
    if acc:
        bits.append("验收判据：\n" + "\n".join(f"  {i}. {a}" for i, a in enumerate(acc, 1)))
    layout = str(task.get("layout") or "").strip()
    if layout:
        bits.append("目录/接口约定（必须遵守，与并行的其它子智能体共用同一套）：\n"
                    + layout[:800])
    verify = str(task.get("verify") or "").strip()
    if verify:
        bits.append("验收命令：" + verify[:300]
                    + "\n完成前自己跑一遍，把输出写进 REPORT 证据段。")
    if not bits:
        return ""
    return "【项目契约（主控下发，与其它子智能体共用）】\n" + "\n".join(bits)


def _contract_stop(reason: str, detail: str) -> str:
    """预算/护栏提前停止时的收尾文本：必须带 REPORT: failed，防止被当成「已完成」。

    这是本模块最关键的一处口径：从前 token 超限、原地打转、轮次用尽都是
    直接 return 一段说明，parse_report 找不到 REPORT 行 → 主控按「已完成」转述，
    用户看到的是「做完了」，实际是「被掐断」。
    """
    detail = str(detail or reason)[:160]
    return (f"（{detail}）\n\n"
            f"REPORT: failed | {detail} | 任务被提前终止（stop_reason={reason}），"
            "未完成；主控需复核或拆小任务后重派")


def _max_rounds() -> int:
    """读取子智能体最大轮次（settings.json -> agent.sub_max_tool_rounds）。

    0 / 负数表示不限制（与主智能体 max_tool_rounds 语义一致），默认 MAX_ROUNDS=0。
    """
    try:
        from agent import load_config
        v = int(load_config().get("agent", {}).get("sub_max_tool_rounds", MAX_ROUNDS) or MAX_ROUNDS)
        return v if v > 0 else 0
    except Exception:
        return MAX_ROUNDS


def _max_concurrent() -> int:
    """全局并发上限（settings.json -> agent.sub_max_concurrent），默认 MAX_CONCURRENT=4。"""
    try:
        from agent import load_config
        v = int(load_config().get("agent", {}).get("sub_max_concurrent", MAX_CONCURRENT) or MAX_CONCURRENT)
        return v if v > 0 else MAX_CONCURRENT
    except Exception:
        return MAX_CONCURRENT


def _max_est_tokens() -> int:
    """单 worker 上下文 token 预算（settings.json -> agent.sub_max_est_tokens）。

    默认 SUB_MAX_EST_TOKENS（60 万），量的是**当前上下文**而不是累计消耗。
    """
    try:
        from agent import load_config
        v = int(load_config().get("agent", {}).get("sub_max_est_tokens", SUB_MAX_EST_TOKENS) or SUB_MAX_EST_TOKENS)
        return v if v > 0 else SUB_MAX_EST_TOKENS
    except Exception:
        return SUB_MAX_EST_TOKENS


# 上下文保留：最近多少条消息完整交给 LLM（约 30 轮工具往返）
_KEEP_RECENT_MESSAGES = 60
# 更早消息的字符上限：保留结论，砍掉大段工具输出
_OLD_MESSAGE_CAP = 600
# 单工具执行超时兜底（秒）；正常走 agent.tool_exec_config，与主智能体同口径
_TOOL_TIMEOUT_FALLBACK = 30.0


def _fit_context(messages: list) -> list:
    """给 LLM 的消息视图：system + 最近若干条完整 + 更早的压成片段。

    从前这里是 `messages[-120:]` 硬切：第 121 条之前的**全部**历史（含任务中途的
    关键发现、已确认的路径与结论）直接消失。长任务的典型症状就是「干到一半开始
    失忆」——反复重读同一批文件、重新探索走过的路，越干越慢还烧 token。
    这是最典型的吃力不讨好：省了 token，赔上的是整个任务的效率。

    现在不丢信息：更早的消息仍在（结论、路径、判断都留着），只把长内容压短。
    压缩只改 content 长度，不动 role / tool_calls 结构，function-calling 校验不受影响。
    """
    if len(messages) <= _KEEP_RECENT_MESSAGES + 1:
        return messages
    head = messages[0]
    older = messages[1:-_KEEP_RECENT_MESSAGES]
    out = [head]
    for m in older:
        c = str(m.get("content") or "")
        if len(c) > _OLD_MESSAGE_CAP:
            # 必须复制：直接改会污染原始历史，压缩就变成永久丢失
            m = dict(m)
            m["content"] = c[:_OLD_MESSAGE_CAP] + "…【已压缩】"
        out.append(m)
    out.extend(messages[-_KEEP_RECENT_MESSAGES:])
    return out


def _plan_batches(pending):
    """把本轮工具切成可安全并行的批次（harness.tool_sched.plan）。

    与主智能体共用同一个调度器：只读一批并行，写工具按资源键分桶、同键必分属不同批。
    调度器不可用/出错 → 返回 None，调用方退回串行（宁可慢，不可错）。
    """
    try:
        from harness.tool_sched import plan
        return plan(pending) or None
    except Exception as e:
        logger.warning("[SubAgent] 分批调度失败，本轮退回串行: %s", e)
        return None


def _get_cache():
    """只读工具结果缓存（harness.tool_sched）。拿不到就当没有缓存，绝不成为故障源。"""
    try:
        from harness.tool_sched import get_cache
        return get_cache()
    except Exception:
        return None


def _result_fp(result) -> str:
    """工具结果指纹。优先复用主智能体的实现，保证两处判据口径一致。

    各写一份迟早漂移（一边改了截断策略、另一边没改，判据就悄悄分叉），
    所以这里以 agent._result_fp 为单一来源，导入失败才用本地等价实现兜底。
    """
    try:
        from agent import _result_fp as _rf
        return _rf(result)
    except Exception:
        try:
            s = result if isinstance(result, str) else str(result)
            return hashlib.blake2b(s.encode("utf-8", "replace"),
                                   digest_size=8).hexdigest()
        except Exception:
            return "?"


# 死循环判据：连续 N 轮「调用相同 且 结果指纹也相同」才算原地打转。
# 只看调用会把合理轮询误杀——同一个进度查询工具连调 3 轮、结果
# 10% → 30% → 60% 明明在推进，却会被直接硬停（原实现正是如此）。
# 子智能体是后台任务、用户不在场，停错了要重新派，所以宁可多给一次机会。
LOOP_SAME_ROUNDS = 4
LOOP_HINT = (
    "【循环提醒】你连续几轮调用了相同的工具、且拿到完全相同的结果，"
    "说明这样下去不会有新信息。请立即换一种方法/工具/参数，"
    "或直接基于已有信息给出结论；如果确实卡住无法推进，就说明卡点后结束。"
)


def _note_round(recent_rounds: list, fps: list, results: dict, order) -> bool:
    """记录本轮「调用指纹 + 结果指纹」，返回是否已构成原地打转。

    单独成函数是为了可测：这是「误杀合理轮询」与「放过真死循环」之间唯一的
    分界线。它出错的方式很隐蔽——不报错，只是任务莫名中断（误杀）或者白烧
    几十轮（漏判），所以两边都必须有独立用例钉住。

    判据要求**调用和结果同时重复**：结果在变的重复调用是正常轮询
    （等生成进度、等构建完成），绝不能拦。
    """
    sigs = tuple(_result_fp(results.get(i)) for i in order)
    recent_rounds.append((tuple(tuple(x) for x in fps), sigs))
    del recent_rounds[:-LOOP_SAME_ROUNDS]
    if len(recent_rounds) >= LOOP_SAME_ROUNDS:
        return all(r == recent_rounds[0] for r in recent_rounds)
    return False


def _fit_result(tool_name: str, text) -> str:
    """子智能体侧的工具结果截断：与主智能体同口径，且必须自描述。

    为什么不能裸砍：原实现是 `str(result)[:8000]`，砍完不留一个字。worker 读
    skills/code_ops/skill.json（25268 字符）时，8000 之后的 shell_run / code_append
    定义被整段丢掉，模型却以为「文件就长这样」——于是反复重跑同一条命令，
    4 轮同指纹触发原地打转检测被硬停，整轮零产出（2026-09-22 第 15 轮实测）。
    复用主智能体的 _fit_tool_result：长结果工具放宽到 16000、普通工具 2000，
    截断处写明缺了多少、怎么拿剩下的。
    """
    try:
        from agent import _fit_tool_result
        return _fit_tool_result(str(text or ""), tool_name)
    except Exception:
        return str(text or "")[:8000]



def _mandate_gate(horizon, readonly: bool = False) -> tuple:
    """子智能体动手前的授权门禁，返回 (放行?, 强度, 拒绝原因)。

    为什么拦在这一层：spawn 是所有派活路径（工具调用 / 批量派发 / 定时任务）的
    唯一收口。拦在工具层只会漏掉别的入口——这正是 dsh 把 Mandate 放在执行边界而非
    提示词里的理由。没绑定长期项目 = 主人当场点的活，放行；绑定但只有 observe
    的，只能派只读调研，不能派写任务的活。
    """
    pid = str(horizon or "").strip()
    if not pid:
        return True, "", ""
    try:
        from tools.long_horizon import gate
    except Exception as e:
        return False, "", f"授权台账读不出来（{e}），无凭据不动手"
    return gate(pid, "read" if readonly else "write")


# 只读授权（observe）下子代理不许调的工具。比 agent._SCOPE_MUTATING_TOOLS 严：
# 那份集合故意排除 shell_run（只读诊断常态，宁可漏报），但门禁漏一个就等于没有。
_READONLY_DENIED_TOOLS = frozenset({
    "code_edit", "code_create_file", "code_append", "code_patch", "code_undo_turn",
    "shell_run", "delegate_agent_task", "sub_agent_spawn", "harness_flow_submit",
    "harness_flow_dsl_submit", "image_gen_create", "sched_add", "sched_remove",
    "todo_create", "todo_update", "todo_delete", "linux_gpio", "linux_notify",
    "music_play", "switch_character_model", "appearance_set",
})


def _blocked_tool(worker, name: str) -> str:
    """只读授权下拦截写工具，返回拒绝文本；不该拦的返回空串。"""
    if not (worker.extra or {}).get("mandate_readonly"):
        return ""
    if name not in _READONLY_DENIED_TOOLS:
        return ""
    pid = (worker.extra or {}).get("horizon") or ""
    return (f"被授权门禁拦截：{pid} 当前只有 observe（只观察）强度，本次子代理是只读任务，"
            f"不能调用 {name}。把结论写成建议汇报，或在 mandate 授权后再动手。")



def _mandate_boundary_text() -> str:
    """给子智能体的授权边界声明：哪些长期项目它只能读、不能改。

    子智能体是新会话，看不见主对话里的授权上下文；不显式声明，它会把「台账里有
    这个项目」当成「我可以改这个项目」。
    """
    try:
        from tools.long_horizon import strengths_map
        m = strengths_map()
    except Exception:
        return ""
    if not m:
        return ""
    auto = [k for k, (st, _w) in m.items() if st == "auto"]
    other = [k for k, (st, _w) in m.items() if st != "auto"]
    lines = ["【授权边界（mandate）】"]
    if other:
        lines.append("以下长期项目你没被授权动手，只能读、只能汇报，不许改："
                     + "、".join(other))
    if auto:
        lines.append("可以动手的：" + "、".join(auto))
    if not auto:
        lines.append("当前没有任何项目被授权动手——你的交付物是分析和建议，不是改动。")
    return "\n".join(lines)


def _load_profile(pid: str) -> Optional[dict]:
    """读智能体档案。未指定 / 不存在 / 读盘失败 → None（退回全能力通用执行者）。

    档案是「增强」不是「依赖」：档案坏了、文件被删了，子智能体照样得能干活。
    """
    pid = str(pid or "").strip()
    if not pid:
        return None
    try:
        from agent_profiles import get_profile
        p = get_profile(pid)
        if p is None:
            logger.warning("[SubAgent] 档案 %s 不存在，退回全能力通用执行者", pid)
        return p
    except Exception as e:
        logger.warning("[SubAgent] 档案加载失败（%s），退回全能力通用执行者: %s", pid, e)
        return None


def _tool_timeout(tool_name: str) -> float:
    """单工具执行超时（秒）。与主智能体共用 agent.tool_exec_config，口径一致不漂移。"""
    try:
        from agent import tool_exec_config
        return float(tool_exec_config(tool_name).get("timeout") or _TOOL_TIMEOUT_FALLBACK)
    except Exception:
        return _TOOL_TIMEOUT_FALLBACK


# 单次 LLM 调用的硬超时（秒）：与 harness.runtime 默认 llm_timeout 一致。
# openai 客户端默认 600s，配上 3 次重试最坏能挂半小时——而子智能体全程占着
# 全局并发槽位（默认只有 4 个），一个卡住的 worker 等于四分之一产能停摆。
_LLM_TIMEOUT = 180.0


def _reasoning_placeholder(messages: list) -> list:
    """给 assistant 消息补非空 reasoning_content 占位。

    为什么还需要第二级：报错文本要求的是必须 passed back，空串未必被上游算作
    「回传」。占位文本会进 prompt（白付一点 token），所以只在补空串仍被拒时才用。
    """
    return [{**m, "reasoning_content": "（历史思考已省略）"}
            if isinstance(m, dict) and m.get("role") == "assistant" else m
            for m in messages]


def _record_usage(resp) -> None:
    """把子智能体的 LLM 用量记进 harness 台账（渠道 sub_agent）。

    从前这里把 usage 直接丢了：主智能体每轮都记账，子智能体却完全不入账。
    子智能体是「可大量分派」的，消耗可能比主对话还大——不入账等于成本不可见，
    用户也就无从判断一次大规模并行到底值不值。记账失败绝不影响主流程。
    """
    try:
        u = getattr(resp, "usage", None)
        if u is None:
            return
        p = int(getattr(u, "prompt_tokens", 0) or 0)
        c = int(getattr(u, "completion_tokens", 0) or 0)
        t = int(getattr(u, "total_tokens", 0) or 0)
        if not (p or c or t):
            return
        from agent import _get_runtime
        runtime = _get_runtime()
        if runtime is None:
            return
        ch = int(getattr(u, "prompt_cache_hit_tokens", 0) or 0)
        cm = int(getattr(u, "prompt_cache_miss_tokens", 0) or 0)
        runtime.record_usage("sub_agent", p, c, t, cache_hit=ch, cache_miss=cm)
    except Exception:
        pass


def _inject_user_inputs(messages: list, extra: Optional[dict]) -> int:
    """把 extra["user_inputs"] 逐条追成独立的 user 消息，返回注入条数。

    为什么不能拼进 worker.task：拼进去它就退回成「任务书里的一段背景」，
    模型可以把它当参考绕过（实测就是被当参考）。独立 user 消息才与主人原话同级。
    """
    if not isinstance(extra, dict):
        return 0
    n = 0
    for item in (extra.get("user_inputs") or []):
        txt = str(item or "").strip()
        if not txt:
            continue
        messages.append({"role": "user", "content": txt})
        n += 1
    return n


SUB_SYSTEM = (
    "你是一个被主智能体派出的子智能体，负责独立完成一项具体任务。\n"
    "规则：\n"
    "1. 需要实时信息、查文件/网页、计算或执行操作时，调用可用工具完成，不要凭空编造；\n"
    # 2/3 原为两条（「互不依赖要并发」+「有依赖才串行」），是同一件事的正反面。
    # 合并后腾出的位置给了「先读齐再动手」——子智能体最常见的浪费是读一个改一个，
    # 每一步都等一次 LLM 往返。判据同样改成可操作的「写参数时要不要另一个的结果」。
    "2. 并行优先：写这个调用的参数时不需要另一个调用的结果，就把它们放在同一轮一起发"
    "（同时读多个文件、同时搜多个关键词、边跑测试边读下一个文件），系统会并行执行——"
    "一个一个发等于白等好几倍时间；只有参数依赖上一步结果时才必须分开；\n"
    "3. 先把要用的信息并发读齐再动手，不要读一个改一个；\n"
    "4. 读过的内容不要重复读（跨轮也一样）：结论留在上下文里直接引用，"
    "只有它刚被改过或要确认最新状态时才重读；\n"
    "5. 任务完成或无法继续时，停止调用工具，直接用简洁的中文输出最终结果/结论；\n"
    "6. 输出要可直接使用：结论、关键数字或文件路径，不要客套话；\n"
    "7. 你有与主智能体相同的全部工具能力（含技能说明书），长任务可连续多轮调用工具，"
    "没有轮数限制；遇到反爬/失败自动换思路重试，不要轻易放弃；\n"
    "8. 最后一条消息的末行是一行交付报告，格式 `REPORT: <stage> | <一句话结论> | <证据>`，"
    "stage 只能填 ready（做完、可直接验收）/ blocked（卡在只有人能定的问题上，第一段就写那个问题）/ "
    "failed（没做成，写清卡点）/ dropped（查明无需动手）。"
    "这一行是给主控机械识别的，正文里不要提前写，也不要改格式。"
)


class SubAgent:
    """一个通用子智能体（一次独立的「LLM+工具」自主执行委托）。"""

    __slots__ = (
        "id", "kind", "title", "task", "status", "logs", "result", "error",
        "ws", "owner", "extra", "created_at", "updated_at",
        "task_ref", "loop_task", "watchdog", "cancelled", "profile", "report",
        "contract", "tool_calls_used", "stop_reason",
    )

    def __init__(self, task: str, title: str, ws, owner=None, extra: Optional[dict] = None,
                 profile: str = ""):
        self.id = "agent-" + uuid.uuid4().hex[:10]
        self.kind = "general"
        self.title = (title or task)[:120]
        self.task = task[:4000]
        self.status = ST_QUEUED
        self.logs: list[str] = []
        self.result = ""
        self.error = ""
        self.ws = ws
        self.owner = owner
        self.extra = extra or {}
        self.profile = str(profile or "").strip()   # 智能体档案 id（""=全能力通用执行者）
        self.report: dict = {}          # parse_report 解析出的交付阶段；没打 REPORT 行时为空
        self.contract: dict = _norm_contract(self.extra)  # 验收判据 + 工具/时长预算
        self.tool_calls_used: int = 0   # 本 worker 累计工具调用数（契约预算记账）
        self.stop_reason: str = ""      # 提前终止原因：token/loop/max_rounds/tool_budget/time_budget
        self.created_at = time.time()
        self.updated_at = time.time()
        self.task_ref: Any = None        # 任务中心镜像 Task
        self.loop_task: Optional[asyncio.Task] = None
        self.watchdog: Optional[asyncio.Task] = None
        self.cancelled: bool = False

    @property
    def status_label(self) -> str:
        return _STATUS_LABEL.get(self.status, self.status)

    def snapshot(self, full: bool = False) -> dict:
        base = {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "task": self.task,
            "status": self.status,
            "status_label": self.status_label,
            "profile": self.profile,
            "report": dict(self.report),
            "acceptance_count": len((self.contract or {}).get("acceptance") or []),
            "tool_calls_used": self.tool_calls_used,
            "stop_reason": self.stop_reason,
            "created_at": int(self.created_at * 1000),
            "updated_at": int(self.updated_at * 1000),
        }
        if full:
            base.update({
                "logs": list(self.logs[-20:]),
                "result": self.result,
                "error": self.error,
                "extra": self.extra,
                "contract": dict(self.contract or {}),
                "task_ref_id": self.task_ref.id if self.task_ref else "",
            })
        return base


class SubAgentManager:
    """通用子智能体注册表：spawn / 并发池 / 自主执行循环 / 汇报回调 + 任务中心镜像。"""

    def __init__(self) -> None:
        self._workers: dict[str, SubAgent] = {}
        self._lock = asyncio.Lock()
        self._sem = asyncio.Semaphore(_max_concurrent())
        self._report_handler: Optional[Callable[[SubAgent, str], Awaitable[Any]]] = None
        self._event_handler: Optional[Callable[[str, SubAgent], Awaitable[Any]]] = None
        self._client = None
        self._client_model = ""
        self._tools: Optional[list] = None
        self._tools_key: tuple = ()                # 基础工具集对应的项目/技能签名
        self._tools_cache: dict[tuple, list] = {}   # (档案 id, 项目签名) → 过滤后工具集
        self._history: list[dict] = []            # 重启前跑过的 worker（每个 id 只留最后一次状态）
        self._load_history()

    def _load_history(self) -> None:
        """启动时回灌审计日志，让重启后仍能查到上一批 worker 干了什么。"""
        try:
            if not _HIST_FILE.exists():
                return
            latest: dict[str, dict] = {}
            lines = _HIST_FILE.read_text(encoding="utf-8").splitlines()[-_HIST_KEEP * 3:]
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                wid = rec.get("id")
                if wid:
                    latest[wid] = rec
            # 重启那一刻还在跑/排队的 worker 已随旧进程消失，状态却停在 running/queued，
            # 回灌后会被当成「正在干活」（实测 8 个僵尸占满面板）——一律改判为已中断。
            for rec in latest.values():
                if rec.get("status") in (ST_QUEUED, ST_RUNNING):
                    rec["status"] = ST_CANCELLED
                    rec["status_label"] = "已中断（进程重启）"
            self._history = sorted(latest.values(), key=lambda r: r.get("ts", 0))
            logger.info("[SubAgent] 回灌审计历史 %d 条", len(self._history))
        except Exception as e:
            logger.warning("[SubAgent] 审计历史读取失败: %s", e)

    def set_report_handler(self, handler) -> None:
        """设置「worker 完成/出错 → 反馈主智能体」的汇报回调（server 注入）。"""
        self._report_handler = handler

    def set_event_handler(self, handler) -> None:
        """设置注册表事件回调（spawn/running/done/error/cancelled），供 UI 推送。"""
        self._event_handler = handler

    # ---------- 注册 / 查询 ----------

    async def spawn(self, ws, owner, task: str, title: str = "",
                    extra: Optional[dict] = None, profile: str = "") -> SubAgent:
        """派出一个通用子智能体（立即返回，后台自主执行，可大量并行分派）。

        profile：智能体档案 id（见 agent_profiles.py）——决定这个 worker 的系统提示词、
        可用技能/工具与可用模型。留空 = 全能力通用执行者（与旧行为完全一致）。
        """
        task = str(task or "").strip()
        if not task:
            raise ValueError("子智能体任务内容不能为空")
        worker = SubAgent(task, title, ws, owner, extra, profile)
        ex = worker.extra or {}
        readonly = bool(ex.get("mandate_readonly"))
        ok, _st, reason = _mandate_gate(ex.get("horizon"), readonly)
        if not ok:
            # 拒绝也要登记成一条能查的失败记录：只抛异常的话，主智能体看到的是
            # 「派出去了但没动静」，查不到是授权没过。
            async with self._lock:
                self._workers[worker.id] = worker
            await self._mirror_create(worker)
            hint = ""
            try:
                from tools.long_horizon import gate_hint
                hint = gate_hint((worker.extra or {}).get("horizon"))
            except Exception:
                pass
            await self._finish(worker, ST_ERROR,
                               error=f"授权门禁拦截：{reason}。{hint}".strip())
            return worker
        async with self._lock:
            self._workers[worker.id] = worker
            if len(self._workers) > _MAX_WORKERS:
                asyncio.ensure_future(self._sweep())
        await self._mirror_create(worker)
        # 立刻按真实状态同步任务中心：子智能体可能还在并发池排队（queued），
        # 不能因为镜像创建就显示成「执行中」；也让「任务中心能否反映后台真实进度」可验证。
        await self._mirror_set_status(worker, worker.status)
        await self._emit("spawn", worker)
        # 总体看护：超时自动取消，防悬挂
        worker.watchdog = asyncio.ensure_future(self._watchdog(worker.id))
        worker.loop_task = asyncio.ensure_future(self._run(worker))
        logger.info("[SubAgent] 派出《%s》→ [%s]", worker.title, worker.id)
        _hist_record(worker, "spawn")
        return worker

    def get(self, worker_id: str) -> Optional[SubAgent]:
        return self._workers.get(worker_id)

    def active(self) -> list[SubAgent]:
        return [w for w in self._workers.values()
                if w.status in (ST_QUEUED, ST_RUNNING)]

    def list(self, limit: int = 80) -> list[dict]:
        ordered = sorted(self._workers.values(),
                         key=lambda w: w.created_at, reverse=True)
        out = [w.snapshot(full=False) for w in ordered[:limit]]
        if len(out) < limit:
            seen = {w.id for w in self._workers.values()}
            for rec in reversed(self._history):      # 历史按时间正序存，取最近的排前面
                if len(out) >= limit:
                    break
                if rec.get("id") in seen:
                    continue
                out.append(dict(rec, restored=True))
        return out

    def active_text(self, limit: int = 8) -> str:
        """给主智能体看的「正在干活的子进程」摘要（注入每轮对话动态状态）。"""
        run = [w for w in self._workers.values() if w.status == ST_RUNNING]
        queued = [w for w in self._workers.values() if w.status == ST_QUEUED]
        # blocked 的 worker 已经结束了，不进 run 列表——只看「在跑」等于看不见它的问题，
        # 主控会一直当它在忙。限 30 分钟窗口，免得几小时前的旧提问每轮重复占上下文。
        now = time.time()
        wait = [w for w in self._workers.values()
                if (w.report or {}).get("stage") == RP_BLOCKED
                and now - w.updated_at < 1800]
        if not run and not queued and not wait:
            return ""
        head = f"【子智能体运行中（{len(run)} 个执行，{len(queued)} 个排队"
        if wait:
            head += f"，{len(wait)} 个等你决定"
        lines = [head + "）】"]
        for w in run[:limit]:
            lines.append(f"🧠 任务「{w.title}」[{w.id}] 执行中")
        for w in queued[:3]:
            lines.append(f"   ⏳（排队中）「{w.title}」[{w.id}]")
        for w in wait[:3]:
            q = (w.report or {}).get("question") or (w.report or {}).get("summary") or ""
            lines.append(f"❓ 任务「{w.title}」[{w.id}] 等你决定：{q[:120]}")
        return "\n".join(lines)

    # ---------- 异步并发池执行 ----------

    async def _run(self, worker: SubAgent) -> None:
        try:
            async with self._sem:            # 并发池：超出上限排队等待
                await self._set_status(worker, ST_RUNNING)
                result = await self._run_loop(worker)
                await self._finish(worker, ST_DONE, result=result)
        except asyncio.CancelledError:
            worker.cancelled = True
            await self._finish(worker, ST_CANCELLED, error="已被取消")
        except Exception as e:
            await self._finish(worker, ST_ERROR,
                               error=f"{e.__class__.__name__}: {e}")

    async def _run_loop(self, worker: SubAgent) -> str:
        prof = _load_profile(worker.profile)
        client, model = self._get_client(prof)
        tools = self._tool_defs(prof, worker.task)
        # 与主智能体对齐：注入 harness 技能/插件说明书，让子智能体知道全部能力怎么用
        sys_content = SUB_SYSTEM
        active_skills: set = set()
        try:
            from agent_profiles import system_prompt_for, active_skills_for
            active_skills = set(active_skills_for(prof))
            role_prompt = system_prompt_for(prof)
            if role_prompt:
                sys_content += ("\n\n【你的角色与纪律（本次任务的专项要求，"
                                "与上面的通用规则冲突时以本节为准）】\n" + role_prompt)
        except Exception as e:
            logger.warning("[SubAgent] 档案提示词注入失败（忽略）: %s", e)
        try:
            from agent import get_harness_prompt_extras
            # 子智能体是新会话，无已激活技能 → 未激活的 on_demand 技能不逐条常驻，
            # 只汇总技能名清单，与主智能体「摘要与工具注册同步」保持一致。
            # 带档案时把该档案的技能视作「已激活」：说明书只注入相关技能，更聚焦也更省 token。
            # 任务检索命中的技能同样视作已激活，否则 worker 拿到工具却看不到说明书。
            extras = get_harness_prompt_extras(
                active_skills | set(self._task_skills(worker.task)))
            if extras:
                sys_content += "\n\n【技能说明书（与主智能体相同）】\n" + extras
        except Exception:
            pass
        boundary = _mandate_boundary_text()
        if boundary:
            sys_content += "\n\n" + boundary
        messages = [
            {"role": "system", "content": sys_content},
            {"role": "user", "content": worker.task},
        ]
        _ui_n = _inject_user_inputs(messages, worker.extra)
        if _ui_n:
            logger.info("[SubAgent] 用户端输入已注入《%s》[%s]：%d 条",
                        worker.title, worker.id, _ui_n)
        # 交付契约：验收判据 / 预算写进 worker 自己的任务书，它才知道「怎样算完成」。
        _contract_text = _contract_prompt(worker.contract)
        if _contract_text:
            messages.append({"role": "user", "content": _contract_text})
        _proj_text = _project_contract_text()
        if _proj_text:
            messages.append({"role": "user", "content": _proj_text})
        rounds = 0
        max_rounds = _max_rounds()          # 0 = 不限制（与主智能体一致）
        max_est_tokens = _max_est_tokens()
        max_tool_calls = int((worker.contract or {}).get("max_tool_calls") or 0)
        max_seconds = int((worker.contract or {}).get("max_seconds") or 0)
        started = time.monotonic()
        est_tokens_used = 0
        # 死循环防护：记录每轮的「调用指纹 + 结果指纹」，两者都重复才算原地打转。
        # 只看调用会把合理轮询误杀（详见 LOOP_SAME_ROUNDS 处的说明）。
        recent_rounds: list = []
        loop_warned = False
        empty_retried = False
        while max_rounds <= 0 or rounds < max_rounds:
            if max_seconds and time.monotonic() - started > max_seconds:
                worker.stop_reason = "time_budget"
                await self._mirror_log(
                    worker, f"超过契约时长 {max_seconds}s，提前停止并标记未完成")
                return _contract_stop(
                    "time_budget", f"超过契约时长 {max_seconds}s，任务未完成")
            rounds += 1
            await self._mirror_log(worker, f"第 {rounds} 轮思考…")
            # 上下文视图：system + 最近 60 条完整 + 更早的压成片段（不再硬切丢弃）
            llm_messages = _fit_context(messages)
            # token 估算走 memory.estimate_tokens（与主智能体同一口径）。
            # 从前是每轮把整个消息列表 json.dumps 一遍再除以 3——120 条消息每轮全量
            # 序列化，纯浪费，而且对中文的估算偏差比正主还大。
            # 量的是「当前上下文」而不是累计消耗：累计会让长任务几轮就误判超预算提前停。
            try:
                from memory import estimate_tokens
                est_tokens_used = sum(
                    estimate_tokens(str(m.get("content") or "")) for m in llm_messages)
            except Exception:
                est_tokens_used = 0
            if est_tokens_used > max_est_tokens:
                worker.stop_reason = "token_budget"
                await self._mirror_log(
                    worker, f"已超出预估 token 预算（约 {est_tokens_used}），提前停止")
                return _contract_stop(
                    "token_budget",
                    f"超出预估 token 预算（约 {est_tokens_used}），为控制成本提前停止")
            msg = await self._llm_call(client, model, llm_messages, tools)
            choice = msg.choices[0].message
            content = (choice.content or "").strip()
            tool_calls = choice.tool_calls or []

            if not tool_calls:
                # 空正文不是「没结论」，是上游只回了思考没回正文。直接 return 会让整轮
                # （分钟级、几十次调用）在账本上记成「无产出」，却查不出原因。
                # 补一次点名要结论的重试，只补一次——模型持续空回时不能无限循环。
                if not content and not empty_retried:
                    empty_retried = True
                    logger.warning("[SubAgent] 模型返回空正文（无 tool_calls），补一次要结论的重试：《%s》",
                                   worker.title)
                    messages.append({
                        "role": "user",
                        "content": "上一轮没有任何文字输出。请直接用文字给出结论：做了什么、"
                                   "证据是什么、下一步是什么，不要再调用工具。",
                    })
                    continue
                return content or "（子智能体没有给出结论）"

            # 记录本轮工具调用（OpenAI 格式：assistant 消息必须带 tool_calls 原样回传）
            serialized = []
            fps = []
            for tc in tool_calls:
                serialized.append({
                    "id": tc.id or "",
                    "type": "function",
                    "function": {
                        "name": tc.function.name or "",
                        "arguments": tc.function.arguments or "{}",
                    },
                })
                fps.append((tc.function.name or "",
                            re.sub(r"\s+", "", tc.function.arguments or "{}")))
            messages.append({"role": "assistant", "content": content,
                             "tool_calls": serialized})

            # 同轮工具分批并行：只读一批并行跑，写按资源键串行（与主智能体同一调度器）。
            # 从前是一个一个 await——模型即使一轮要读 5 个文件，也要等 5 次串行往返；
            # 子智能体本来就是为了加速大型任务才存在，内部却比主智能体还慢。
            parsed: list = []
            for idx, tc in enumerate(tool_calls):
                raw = tc.function.arguments or "{}"
                try:
                    args = json.loads(raw) if raw.strip() else {}
                except Exception:
                    args = {}
                if not isinstance(args, dict):
                    args = {}
                parsed.append((idx, tc.function.name or "", args))

            results = await self._execute_calls(worker, parsed)
            worker.tool_calls_used += len(tool_calls)

            # 结果必须按模型给出的原顺序回填，tool_call_id 一一对应
            for idx, tc in enumerate(tool_calls):
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id or "",
                    "content": results.get(idx, "（工具结果丢失）"),
                })

            if max_tool_calls and worker.tool_calls_used >= max_tool_calls:
                worker.stop_reason = "tool_budget"
                await self._mirror_log(
                    worker, f"已达契约工具预算（{worker.tool_calls_used}/{max_tool_calls}），提前停止")
                return _contract_stop(
                    "tool_budget",
                    f"已达契约工具预算 {max_tool_calls} 次，任务未完成")

            # 原地打转检测：调用和结果都重复才算数。第一次只提醒（给模型自纠的
            # 机会），提醒后仍不收敛才停——子智能体是后台任务、用户不在场，
            # 停错了得重新派，所以宁可多给一次机会，也不轻易判死。
            if _note_round(recent_rounds, fps, results, range(len(tool_calls))):
                if not loop_warned:
                    loop_warned = True
                    await self._mirror_log(
                        worker, f"连续 {LOOP_SAME_ROUNDS} 轮调用相同且结果一致，"
                                "疑似原地打转，已提醒换思路")
                    messages.append({"role": "system", "content": LOOP_HINT})
                else:
                    await self._mirror_log(
                        worker, f"提醒后仍在重复（连续 {LOOP_SAME_ROUNDS} 轮无新信息），已停止")
                    worker.stop_reason = "loop_guard"
                    return _contract_stop(
                        "loop_guard",
                        f"连续 {LOOP_SAME_ROUNDS} 轮调用相同工具且结果完全一致，原地打转已停止")
        worker.stop_reason = "max_rounds"
        return _contract_stop("max_rounds", f"达到最大轮次 {max_rounds} 轮，未能完成全部意图")

    async def _execute_calls(self, worker: SubAgent, parsed: list) -> dict:
        """分批执行同一轮的全部工具调用，返回 {下标: 结果文本}。

        只读一批并行、写工具按资源键串行（harness.tool_sched.plan），
        与主智能体同一套调度语义。

        单独成方法是为了可测：并行度这种东西必须能被测到——
        否则「以为并行了」和「真的并行了」没有任何区别。
        """
        batches = _plan_batches(parsed) or [[p] for p in parsed]
        results: dict = {}
        for batch in batches:
            if len(batch) == 1:
                i, n, a = batch[0]
                results[i] = await self._run_one_tool(worker, n, a)
                continue
            outs = await asyncio.gather(
                *(self._run_one_tool(worker, n, a) for _i, n, a in batch))
            for (i, _n, _a), out in zip(batch, outs):
                results[i] = out
        return results

    async def _run_one_tool(self, worker: SubAgent, name: str, args: dict) -> str:
        """执行单个工具：只读缓存 → 带超时执行 → 写操作推进缓存 epoch。

        与主智能体 _supervised_tool_stream 同一套语义（缓存 / 超时 / 失效），
        区别只在于子智能体没有流式通道，所以不产出心跳、只在任务中心记日志。

        超时是必须的：从前这里直接 await，一个卡住的工具能把整个子智能体拖到
        2 小时看门狗才被杀——期间这个 worker 一直占着并发槽位空转，
        而并发槽位是全局稀缺资源（默认只有 4 个）。
        """
        # 项目上下文总线：子智能体与主智能体用同一个项目根（显式传 root 时不覆盖），
        # 否则派出去的 worker 会把相对路径写到大白自己的目录里。
        try:
            from harness.project_session import with_root as _wr
            args = _wr(name, args)
        except Exception:
            pass
        cache = _get_cache()
        denied = _blocked_tool(worker, name)
        if denied:
            await self._mirror_log(worker, f"⛔ 授权门禁拒绝 {name}")
            return denied
        if cache is not None:
            hit = cache.get(name, args)
            if hit is not None:
                await self._mirror_log(worker, f"命中缓存 {name} {str(args)[:50]}")
                return _fit_result(name, hit[0])

        await self._mirror_log(worker, f"调用工具 {name} {str(args)[:60]}")
        timeout = _tool_timeout(name)
        ok = True
        try:
            from harness import file_lock as _flock
        except Exception:
            _flock = None

        async def _call():
            return await asyncio.wait_for(self._execute_tool(name, args), timeout=timeout)

        try:
            # 与主智能体/其他 worker 的文件写锁互斥，避免并发改同一文件互相覆盖。
            if _flock is not None and _flock.needs_lock(name, args):
                try:
                    async with _flock.write_lock(name, args, owner=worker.id,
                                                 wait_timeout=min(60.0, timeout)):
                        result = await _call()
                except _flock.LockBusy as e:
                    result, ok = f"工具 {name} 未执行：{e}", False
            else:
                result = await _call()
        except (asyncio.TimeoutError, TimeoutError):
            result, ok = f"工具 {name} 执行超时（{timeout:.0f}s），已中止本次调用", False
        except asyncio.CancelledError:
            raise
        except Exception as e:
            result, ok = f"工具 {name} 执行失败：{e.__class__.__name__}: {e}", False

        if cache is not None:
            try:
                from harness.tool_sched import is_readonly
                if is_readonly(name):
                    cache.put(name, args, result, ok)
                else:
                    # 写操作：搜索结果类（无 path）的缓存立即失效
                    cache.invalidate()
            except Exception:
                pass

        text = _fit_result(name, result)
        await self._mirror_log(worker, f"  {name} → {text[:120]}")
        return text

    async def _execute_tool(self, name: str, arguments: dict) -> str:
        # harness 技能/插件路由（与主智能体一致）
        try:
            from harness import get_harness
            result, source = await get_harness().execute_tool(name, arguments)
            if result is not None:
                return result
        except Exception as e:
            return f"工具执行失败：{e.__class__.__name__}: {e}"
        # 本地工具兜底
        try:
            from agent import execute_local_tool
            return await execute_local_tool(name, arguments)
        except Exception as e:
            return f"工具执行失败：{e.__class__.__name__}: {e}"

    async def _llm_call(self, client, model, messages, tools):
        """带瞬态重试的 LLM 调用（429/5xx/网络抖动/网关抽风 400，退避重试）。

        单次调用有硬超时：客户端默认 600s，加多次重试最坏能挂很久，
        而子智能体全程占着全局并发槽位（默认 4 个）——卡住一个等于产能少 1/4。
        超时属于瞬时错误，retry_async 会正常退避重试。

        重试预算按「上游抽风能持续多久」定，不按次数：6 次 × 指数退避
        （2/4/8/16/30s，封顶 30s）≈ 60s 窗口。2026-09-26 实测的网关 400
        （body 只有 model 名、无错误说明）在 19:59 让一轮任务 13 秒内判死，
        而 1 分钟后同形状请求就正常——3 次 ≈ 6s 的窗口根本驮不过去。
        """
        # 兜底：保证 role=tool 消息带 tool_call_id（与主智能体同一规范函数），
        # 否则发给 OpenAI 兼容提供方会被 400（missing field tool_call_id）
        try:
            from agent import _normalize_tool_rounds
            messages = _normalize_tool_rounds(messages)
        except Exception:
            pass

        # 输出预算与主智能体同口径：子智能体的典型任务就是写文件/生成代码，
        # 硬编码 4096 很容易把长参数截断 → JSON 不完整 → 解析失败 → 白烧一整轮。
        try:
            from agent import _tool_max_tokens
            budget = int(_tool_max_tokens())
        except Exception:
            budget = 4096

        async def _one(max_tokens: int, msgs=None):
            return await asyncio.wait_for(
                client.chat.completions.create(
                    model=model, messages=messages if msgs is None else msgs,
                    tools=tools, tool_choice="auto",
                    max_tokens=max_tokens, temperature=0.3, stream=False),
                timeout=_LLM_TIMEOUT)

        try:
            from harness.core import retry_async
            resp = await retry_async(lambda: _one(budget), attempts=6, backoff=2.0)
        except Exception as e:
            from agent import _is_reasoning_echo_error
            if _is_reasoning_echo_error(e):
                # thinking 渠道要求 assistant 回传 reasoning_content，而子智能体自产的
                # assistant 从不带该字段（_run_loop 里 messages.append 只写 content +
                # tool_calls）→ 整轮 400。400 不是瞬态错误，原来会直接抛，把一轮几十次
                # 调用的任务判死；与主智能体同构自愈：补空串 → 仍拒则补非空占位。
                resp = await self._retry_reasoning_echo(_one, budget, messages, e)
            else:
                from harness.core import is_transient_error
                if not is_transient_error(e):
                    # 确定性错误（402 余额不足 / 401 鉴权 / 400 参数）降 max_tokens 再试必然
                    # 同样失败，只是白烧一次请求，还把真因埋进「重试耗尽」的日志里——
                    # 实测 402 读起来像网络抖动，排查时被误导。
                    raise
                # 重试耗尽后的最后一搏：降 max_tokens 再试一次。
                # 必须留日志——否则「这次结论为什么只有半截」永远查不出来
                # （1024 tokens 很容易把结论截断，而失败原因被完全吞掉）。
                logger.warning("[SubAgent] LLM 调用重试耗尽（%s: %s），降级为单次小预算调用",
                               e.__class__.__name__, e)
                resp = await _one(1024)
        _record_usage(resp)
        return resp

    async def _retry_reasoning_echo(self, one, budget: int, messages, err):
        """reasoning_content 回传缺失的自愈：补空串 → 仍被拒则补非空占位。

        两级都试过仍被拒才把原错抛出：绝不吞掉别的 400（判据由
        agent._is_reasoning_echo_error 统一持有，避免两处口径漂移）。
        """
        from agent import _ensure_reasoning_echo, _is_reasoning_echo_error
        for patched, label in ((_ensure_reasoning_echo(messages), "补空串"),
                               (_reasoning_placeholder(messages), "补占位文本")):
            try:
                logger.warning("[SubAgent] thinking 渠道要求回传 reasoning_content，%s后重发: %s",
                               label, err)
                return await one(budget, patched)
            except Exception as e:
                if not _is_reasoning_echo_error(e):
                    raise
                err = e
        raise err

    def _get_client(self, profile: Optional[dict] = None):
        from agent import _build_llm_client, load_config
        cfg = load_config()
        model = str(cfg.get("model") or "").strip()
        if self._client is None or self._client_model != model:
            self._client = _build_llm_client(
                str(cfg.get("base_url") or ""), str(cfg.get("api_key") or ""))
            self._client_model = model or "x-preview-f-free"
        # 档案可覆盖模型名（同一 base_url/api_key，只换模型）——
        # 比如给「调查员」配便宜快的模型，给「核心开发」配最强的模型
        override = str((profile or {}).get("model") or "").strip()
        return self._client, (override or self._client_model)

    # ---------- 工具表收敛 ----------

    def _project_sig(self) -> tuple:
        """当前项目上下文签名（id + skills_allow）：项目切换后工具集必须重算。"""
        try:
            from harness import project_session as _ps

            ctx = _ps.context()
            return (str(ctx.get("id") or ""), tuple(ctx.get("skills_allow") or []))
        except Exception:
            return ("", ())

    def _max_tools_chars(self) -> int:
        """子智能体工具 schema 的字符预算（settings.json -> subagents.max_tools_chars）。"""
        try:
            from agent import load_config

            v = int(load_config().get("subagents", {}).get(
                "max_tools_chars", DEFAULT_MAX_TOOLS_CHARS) or DEFAULT_MAX_TOOLS_CHARS)
            return max(20000, v)
        except Exception:
            return DEFAULT_MAX_TOOLS_CHARS

    @staticmethod
    def _tools_chars(tools) -> int:
        try:
            return len(json.dumps(tools, ensure_ascii=False))
        except Exception:
            return 0

    @staticmethod
    def _dedup(tools) -> list:
        """按工具名去重，保持首次出现顺序（顺序稳定，裁剪结果才可复现）。"""
        out, seen = [], set()
        for t in tools or []:
            name = str((t.get("function") or {}).get("name") or "")
            if not name or name in seen:
                continue
            seen.add(name)
            out.append(t)
        return out

    def _enabled_skill_names(self) -> list:
        """全部启用技能名（按名称排序：预算裁剪的顺序必须可复现）。"""
        try:
            from harness import get_harness

            return sorted(
                str(x.get("name") or "") for x in get_harness().skills.list_info()
                if x.get("enabled") and not x.get("broken") and x.get("name"))
        except Exception as e:
            logger.warning("[SubAgent] 读取技能清单失败: %s", e)
            return []

    def _skill_specs(self, names) -> list:
        """按技能名取完整工具定义（无论披露级别；禁用/损坏技能返回空）。"""
        out = []
        try:
            from harness import get_harness

            h = get_harness()
            for name in names:
                out.extend(h.skills.tool_specs_for(str(name)) or [])
        except Exception as e:
            logger.warning("[SubAgent] 读取技能工具失败: %s", e)
        return out

    def _tools_base(self) -> list:
        """基础工具：内置/插件工具 + 基本生存技能 + 项目白名单技能。

        为什么不再无条件塞全部技能：技能涨到几百个时，每个 worker 的 tools 数组会
        先在这里爆掉（实测 212 个工具 ≈ 106k 字符，已超主智能体 80k 上限）。
        全能力场景（无档案）由 `_tool_defs` 在预算内补技能；有档案时只补档案技能。
        项目 skills_allow 非空时按白名单过滤，与主智能体口径一致。
        """
        try:
            from agent_profiles import SKILLS_DIR

            mtime = SKILLS_DIR.stat().st_mtime_ns
        except Exception:
            mtime = 0
        key = (self._project_sig(), mtime)
        if self._tools is not None and self._tools_key == key:
            return self._tools

        base: list = []
        always = ("code_ops",)
        try:
            from agent import load_local_tools
            from agent_profiles import ALWAYS_SKILLS, all_skill_tools

            always = tuple(ALWAYS_SKILLS) or always
            skill_names = all_skill_tools()
            raw = [t for t in load_local_tools()
                   if not (t.get("function") or {}).get("name", "").startswith("sub_agent_")]
            # 技能工具由下面的白名单重新装配：load_local_tools 里的 full 技能可能
            # 不在项目白名单内，不能原样留下（否则白名单形同虚设）。
            base = [t for t in raw
                    if str((t.get("function") or {}).get("name") or "") not in skill_names]
        except Exception as e:
            logger.warning("[SubAgent] 工具列表加载失败: %s", e)

        allow = list(self._project_sig()[1])
        picked = list(always)
        picked += [n for n in allow if n not in picked]
        tools = self._dedup(base + self._skill_specs(picked))
        self._tools = tools
        self._tools_key = key
        return tools

    def _task_skill_limit(self) -> int:
        """派活时按任务检索的技能数上限（settings.json -> subagents.task_skill_limit）。"""
        try:
            from agent import load_config

            v = int(load_config().get("subagents", {}).get("task_skill_limit", 8) or 8)
            return max(1, min(v, 50))
        except Exception:
            return 8

    def _task_skills(self, task: str) -> list:
        """按任务描述挑技能（与 skill_find 同一套本地检索，不额外调 LLM）。"""
        q = str(task or "").strip()
        if not q:
            return []
        try:
            from harness import get_harness

            return get_harness().skills.match(q, self._task_skill_limit())
        except Exception as e:
            logger.warning("[SubAgent] 任务技能检索失败（忽略）: %s", e)
            return []

    def _tool_defs(self, profile: Optional[dict] = None, task: str = "") -> list:
        """按「基础工具 > 生存技能 > 档案/项目白名单技能 > 任务命中技能」收敛工具表。

        - 项目 skills_allow 非空时是硬边界（子智能体没有 skill_help 动态激活，
          名单外技能的工具不能常驻）；
        - 档案声明的技能优先保留；
        - 档案没写技能（全能力 worker）时，按任务描述检索 top-K 技能，不再铺全部；
          检索零命中才退回「全部技能」兜底（无法判断时宁可多给，别让 worker 没工具）；
        - 超过字符预算时，从优先级最低的技能开始跳过（生存技能永不掉）。
        """
        base = list(self._tools_base())
        sig = self._project_sig()
        matched = self._task_skills(task)
        key = (str((profile or {}).get("id") or ""), sig, self._tools_key, tuple(matched))
        if key in self._tools_cache:
            return self._tools_cache[key]

        try:
            from agent_profiles import ALWAYS_SKILLS, active_skills_for, resolve_tools
        except Exception as e:
            logger.warning("[SubAgent] 档案工具过滤失败，退回基础工具: %s", e)
            self._tools_cache[key] = base
            return base

        allow = list(sig[1])
        enabled = self._enabled_skill_names()
        declared = active_skills_for(profile) or []
        if allow:
            # 项目白名单是硬边界：生存技能 + 白名单内的档案技能 + 白名单，
            # 档案声明的名单外技能、任务命中的名单外技能都不得常驻。
            order = list(ALWAYS_SKILLS) + [s for s in declared if s in allow] + allow
            pool = [s for s in dict.fromkeys(order) if s in enabled]
        elif declared:
            pool = [s for s in dict.fromkeys(list(declared) + matched) if s in enabled]
        elif matched:
            # 全能力 worker：只补任务命中的技能
            pool = [s for s in dict.fromkeys(list(ALWAYS_SKILLS) + matched) if s in enabled]
        else:
            # 检索零命中：无法判断需要什么，退回全部技能（仍受预算约束）
            pool = [s for s in ALWAYS_SKILLS if s in enabled]
            pool += [s for s in enabled if s not in pool]

        known = {str((t.get("function") or {}).get("name") or "") for t in base}
        max_chars = self._max_tools_chars()
        merged = list(base)
        chars = self._tools_chars(base)
        for sname in pool:
            add = self._dedup([
                t for t in self._skill_specs([sname])
                if str((t.get("function") or {}).get("name") or "") not in known
                and str((t.get("function") or {}).get("name") or "") != ""
            ])
            if not add:
                continue
            add_chars = self._tools_chars(add)
            # 生存技能不参与预算裁剪：宁可超预算，也不能让 worker 失去基本行动力
            if sname not in ALWAYS_SKILLS and chars + add_chars > max_chars:
                continue
            merged.extend(add)
            chars += add_chars
            known.update(str((t.get("function") or {}).get("name") or "") for t in add)

        # 项目白名单技能与任务命中技能都算「本次允许」：不能被档案的技能列表二次筛掉
        extra = list(dict.fromkeys(allow + matched))
        out = (resolve_tools(profile, merged, extra_skills=extra)
               if profile else merged)
        self._tools_cache[key] = out
        return out

    # ---------- 取消 / 终态 ----------

    async def cancel(self, worker_id: str, reason: str = "") -> Optional[SubAgent]:
        """取消一个子智能体（排队中/执行中均可；静默，不汇报）。"""
        async with self._lock:
            worker = self.get(worker_id)
            if worker is None or worker.status in (ST_DONE, ST_ERROR, ST_CANCELLED):
                return worker
            if worker.loop_task is not None and not worker.loop_task.done():
                worker.loop_task.cancel()
            if worker.watchdog is not None:
                worker.watchdog.cancel()
            worker.cancelled = True
            _hist_record(worker, "cancel", reason)
            return worker

    async def _finish(self, worker: SubAgent, status: str, *,
                      result: str = "", error: str = "") -> None:
        worker.status = status
        worker.updated_at = time.time()
        if result:
            worker.result = result[:4000]
            worker.report = parse_report(worker.result)
        # 契约兜底：带了验收判据却没按格式交证据的，不能按「已完成」汇报。
        # 这是「子智能体说做完了」与「主控能验收」之间的最后一道对齐。
        if (status == ST_DONE and (worker.contract or {}).get("acceptance")
                and not (worker.report or {}).get("stage")):
            acc = worker.contract.get("acceptance") or []
            worker.report = {
                "stage": RP_BLOCKED,
                "summary": "未按交付契约提交逐条验收证据",
                "detail": "验收判据：" + "；".join(a[:80] for a in acc[:6]),
                "question": "子智能体没有给出逐条证据，需主控复核后再采信",
            }
        # 证据抽查：报 ready 且带验收判据时，报告点名的文件必须真的在磁盘上。
        # 全部落空的典型情形是「描述得很完整、其实一步没落盘」——主控若整段
        # 采信，就是把子智能体的谎报原样转述给用户。
        if (status == ST_DONE and (worker.report or {}).get("stage") == RP_READY
                and (worker.contract or {}).get("acceptance")):
            base = worker.ws if isinstance(worker.ws, str) else ""
            claims = claimed_paths(worker.result or "", base)
            missing = [p for p in claims if not os.path.exists(p)]
            if claims and len(missing) == len(claims):
                worker.report = {
                    "stage": RP_BLOCKED,
                    "summary": "交付证据不成立：报告点名的文件都不存在",
                    "detail": "查无此文件：" + "；".join(missing[:5]),
                    "question": "报告声称产出的文件在磁盘上找不到，需主控复核后再采信",
                }
        if error:
            worker.error = error[:2000]
            worker.logs.append(f"✗ {error[:200]}")
        if worker.watchdog is not None:
            worker.watchdog.cancel()
            worker.watchdog = None
        _hist_record(worker, status)
        await self._mirror_finish(worker, status, result or error)
        await self._emit(status, worker)
        logger.info("[SubAgent] 「%s」→ %s", worker.title, worker.status_label)
        if status == ST_DONE:
            body = (result or "").strip()
            summary = body.split("\n")[0][:160] if body else "（无输出）"
            rp = worker.report or {}
            stage = rp.get("stage") or ""
            if stage == RP_BLOCKED:
                report = (f"任务《{worker.title}》卡住了，需要你决定："
                          f"{rp.get('question') or summary}")
            elif stage == RP_FAILED:
                report = f"任务《{worker.title}》没做成：{rp.get('summary') or summary}"
            elif stage == RP_DROPPED:
                report = (f"任务《{worker.title}》查明无需动手："
                          f"{rp.get('summary') or summary}")
            else:
                report = f"任务《{worker.title}》已完成：{summary}"
            # 只给首行摘要会导致主智能体「知道完成了，却不知道结论是什么」，
            # 还得回头查一次——把正文一并带上，一次汇报即可转述。
            if stage in (RP_BLOCKED, RP_FAILED, RP_DROPPED):
                if rp.get("detail"):
                    report += f"\n{rp['detail']}"
            elif len(body) > len(summary):
                report += (f"\n—— 子智能体结论全文（截断至 1500 字；"
                           f"更长内容用 sub_agent_status(worker_id=\"{worker.id}\") 取）——\n"
                           + body[:1500])
        elif status == ST_ERROR:
            report = f"任务《{worker.title}》出错了：{error[:160]}"
        else:
            report = ""
        if report and self._report_handler is not None and worker.ws is not None:
            try:
                await self._report_handler(worker, report)
            except Exception as e:
                logger.warning("[SubAgent] 汇报回调出错: %s", e)

    async def _set_status(self, worker: SubAgent, status: str) -> None:
        worker.status = status
        worker.updated_at = time.time()
        _hist_record(worker, "status")
        await self._mirror_set_status(worker, status)
        await self._emit(status, worker)

    async def _emit(self, event: str, worker: SubAgent) -> None:
        if self._event_handler is None or worker.ws is None:
            return
        try:
            await self._event_handler(event, worker)
        except Exception as e:
            logger.warning("[SubAgent] 事件推送失败: %s", e)

    # ---------- 超时看护 ----------

    async def _watchdog(self, worker_id: str) -> None:
        try:
            await asyncio.sleep(MAX_RUNTIME)
            worker = self.get(worker_id)
            if worker is not None and worker.status in (ST_QUEUED, ST_RUNNING):
                if worker.loop_task is not None:
                    worker.loop_task.cancel()
                logger.warning("[SubAgent] 「%s」运行超时，自动取消", worker.title)
        except asyncio.CancelledError:
            pass

    # ---------- 任务中心镜像 ----------

    async def _mirror_create(self, worker: SubAgent) -> None:
        try:
            from task_orchestrator import get_orchestrator
            title = f"子智能体：「{worker.title}」"
            worker.task_ref = await get_orchestrator().create(
                kind="sub-agent",
                title=title,
                ws=worker.ws,
                brief=worker.task,
                confirm=False,
                channel="sub",
                extra={"worker_id": worker.id},
                auto_run=False,   # 状态由子智能体自己镜像，排队≠执行中
            )
        except Exception as e:
            worker.task_ref = None
            logger.warning("[SubAgent] 任务中心镜像创建失败: %s", e)

    async def _mirror_log(self, worker: SubAgent, text: str) -> None:
        if worker.task_ref is None:
            return
        try:
            from task_orchestrator import get_orchestrator
            worker.logs.append(text[:500])
            await get_orchestrator().add_log(worker.task_ref, text[:500])
        except Exception:
            pass

    async def _mirror_set_status(self, worker: SubAgent, status: str) -> None:
        if worker.task_ref is None:
            return
        try:
            from task_orchestrator import (
                get_orchestrator, STATUS_QUEUED, STATUS_RUNNING,
            )
            await get_orchestrator().set_status(
                worker.task_ref,
                STATUS_RUNNING if status == ST_RUNNING else STATUS_QUEUED,
            )
        except Exception:
            pass

    async def _mirror_finish(self, worker: SubAgent, status: str, tail: str) -> None:
        if worker.task_ref is None:
            return
        try:
            from task_orchestrator import (
                get_orchestrator, STATUS_DONE, STATUS_ERROR, STATUS_CANCELLED,
            )
            orch = get_orchestrator()
            if status == ST_DONE:
                # 契约提前终止 / 未交证据：任务中心不能记「已完成」，
                # 否则 UI 与主控收到的 REPORT failed 互相矛盾。
                stage = (worker.report or {}).get("stage")
                if worker.stop_reason or stage in (RP_FAILED, RP_BLOCKED):
                    await orch.set_error(
                        worker.task_ref,
                        tail or f"子智能体未完成（{worker.stop_reason or stage}）")
                else:
                    await orch.set_result(worker.task_ref, tail or "子智能体已完成", STATUS_DONE)
            elif status == ST_ERROR:
                await orch.set_error(worker.task_ref, tail or "子智能体执行出错")
            else:
                await orch.set_status(worker.task_ref, STATUS_CANCELLED)
                if tail:
                    await orch.add_step(worker.task_ref, f"（{tail[:200]}）")
        except Exception as e:
            logger.warning("[SubAgent] 任务中心镜像更新失败: %s", e)

    async def _sweep(self) -> None:
        stale = [w for w in self._workers.values()
                 if w.status not in (ST_QUEUED, ST_RUNNING)]
        stale.sort(key=lambda w: w.updated_at, reverse=True)
        for w in stale[_MAX_WORKERS // 2:]:
            self._workers.pop(w.id, None)


_sub_agents: Optional[SubAgentManager] = None


def get_sub_agents() -> SubAgentManager:
    global _sub_agents
    if _sub_agents is None:
        _sub_agents = SubAgentManager()
    return _sub_agents
