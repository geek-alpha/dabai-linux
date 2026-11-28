# -*- coding: utf-8 -*-
"""通用子智能体技能 —— 主智能体把任意复杂任务下发给独立子智能体并行处理。

- sub_agent_spawn 返回 __sub_agent_spawn__ 标记 → server 用 ws/state 登记
  子智能体并立即开始后台自主执行（LLM 思考 + 工具调用），完成后汇报主智能体；
- sub_agents_list / sub_agent_status / sub_agent_cancel 直接操作子智能体注册表。
"""
from __future__ import annotations

import json


def _sa():
    from sub_agents import get_sub_agents
    return get_sub_agents()


def _err(msg: str) -> str:
    return json.dumps({"ok": False, "error": msg}, ensure_ascii=False)


def _detect_horizon(args: dict, task: str) -> str:
    """任务绑定的长期项目：显式参数优先，其次从任务文本里认领。

    为什么要自动认领：门禁不能依赖模型每次都记得传参——它忘传两次，门禁就等于不存在。
    多个 id 同时命中取最长（比如 dsh-crew 与 dsh），避免前缀撞车认错项目。
    """
    pid = str(args.get("horizon") or "").strip()
    if pid:
        return pid
    try:
        from tools.long_horizon import strengths_map
        ids = list(strengths_map())
    except Exception:
        return ""
    hits = [i for i in ids if i and i in task]
    return max(hits, key=len) if hits else ""


def _norm_acceptance(raw) -> list:
    """验收判据归一化：字符串或 {text} 都收，最多 12 条（与主控任务账本同口径）。"""
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        text = str((item or {}).get("text") if isinstance(item, dict) else item or "").strip()
        if text:
            out.append(text[:200])
        if len(out) >= 12:
            break
    return out


def sub_agent_spawn(args: dict) -> str:
    task = str(args.get("task") or "").strip()
    if not task:
        return _err("需要 task 参数：要交给子智能体完成的具体任务（越具体越好）。")
    title = str(args.get("title") or "").strip()[:60]
    note = str(args.get("note") or "").strip()[:200]
    profile = str(args.get("profile") or "").strip()
    horizon = _detect_horizon(args, task)
    readonly = bool(args.get("readonly") or args.get("read_only"))
    acceptance = _norm_acceptance(args.get("acceptance"))
    budget = args.get("budget") if isinstance(args.get("budget"), dict) else {}
    if not budget:
        budget = {"max_tool_calls": args.get("max_tool_calls"),
                  "max_seconds": args.get("max_seconds")}
    budget = {k: v for k, v in budget.items() if v}
    who = ""
    if profile:
        try:
            from agent_profiles import get_profile
            p = get_profile(profile)
            if p is None:
                return _err(f"没有智能体档案 {profile}（agent_profile_list 可查）；"
                            "留空 profile 则用全能力通用执行者。")
            who = f"（档案 {p['id']} {p['name']}）"
        except Exception as e:
            return _err(f"档案加载失败：{e}")
    return json.dumps({
        "__sub_agent_spawn__": True,
        "task": task,
        "title": title or task[:40],
        "note": note,
        "profile": profile,
        "horizon": horizon,
        "mandate_readonly": readonly,
        "contract": {"acceptance": acceptance, "budget": budget},
        "message": f"已下发子智能体{who}：「{title or task[:40]}」。子智能体在后台自主执行，"
                   "做完会自动向你汇报；可用 sub_agents_list 随时查看有哪些子进程在干活。"
        + (f"（验收判据 {len(acceptance)} 条，按证据汇报）" if acceptance else "")
        + (f"（绑定长期项目 {horizon}，只读模式）" if readonly and horizon else ""),
    }, ensure_ascii=False)


def _fmt_worker(w: dict) -> str:
    prof = w.get("profile") or ""
    rp = w.get("report") or {}
    stage = rp.get("stage") or ""
    return (f"- [{w['status_label']}] 任务「{w['title']}」[{w['id']}]"
            + (f"｜档案 {prof}" if prof else "")
            + (f"｜{stage}：{rp.get('summary', '')[:80]}" if stage else ""))


def sub_agents_list(args: dict) -> str:
    """子智能体行踪总览。默认只列在跑的；all=true 列最近全部（含已完成/失败/已取消）。"""
    try:
        items = _sa().list(80)
    except Exception as e:
        return _err(f"子智能体注册表不可用: {e}")
    active = [w for w in items if w["status"] in ("queued", "running")]
    done = [w for w in items if w["status"] not in ("queued", "running")]
    if args.get("all") or args.get("include_finished"):
        if not items:
            return "子智能体注册表为空（还没派过活）。"
        lines = [f"最近 {len(items)} 个子智能体（新→旧；"
                 "用 sub_agent_status(worker_id) 看单个的进度日志与结果）："]
        lines.extend(_fmt_worker(w) for w in items)
        return "\n".join(lines)
    if not active:
        out = "当前没有正在运行的通用子智能体（可以随时用 sub_agent_spawn 下发新任务）。"
        if done:
            out += ("\n最近结束的：" + "、".join(
                f"「{w['title']}」[{w['id']}] {w['status_label']}" for w in done[:5])
                + "\n（完整行踪 sub_agents_list(all=true)；单个详情 sub_agent_status(worker_id)）")
        return out
    lines = [f"当前有 {len(active)} 个子智能体在忙（并发上限 8，超出自动排队）："]
    lines.extend(_fmt_worker(w) for w in active)
    if done:
        lines.append(f"（另有 {len(done)} 个已结束/已取消：sub_agents_list(all=true) 看全量）")
    return "\n".join(lines)


def sub_agent_status(args: dict) -> str:
    wid = str(args.get("worker_id") or "").strip()
    if not wid:
        return _err("需要 worker_id（sub_agents_list 可查）。")
    try:
        w = _sa().get(wid)
    except Exception as e:
        return _err(f"查询失败: {e}")
    if w is None:
        return _err(f"子智能体 {wid} 不存在或已被清理。")
    s = w.snapshot(full=True)
    lines = [f"🧠 子智能体 [{s['id']}]：「{s['title']}」—— {s['status_label']}",
             f"任务：{s['task'][:200]}"]
    _c = s.get("contract") or {}
    if _c.get("acceptance"):
        lines.append(f"交付契约：{len(_c['acceptance'])} 条验收判据（结论需逐条证据）")
        lines += [f"  □ {a[:120]}" for a in _c["acceptance"][:6]]
    if _c.get("max_tool_calls") or _c.get("max_seconds"):
        lines.append(f"预算：工具 {s.get('tool_calls_used', 0)}/{_c.get('max_tool_calls') or '不限'}"
                     + (f"，时长上限 {int(_c['max_seconds']) // 60} 分钟" if _c.get("max_seconds") else ""))
    if s.get("stop_reason"):
        lines.append(f"⚠ 提前终止：{s['stop_reason']}（本次未完成，不能按已完成采信）")
    if s.get("profile"):
        lines.insert(1, f"档案：{s['profile']}（决定它的提示词/技能/工具/模型）")
    rp = s.get("report") or {}
    if rp.get("stage"):
        lines.append(f"交付报告：{rp['stage']}｜{rp.get('summary', '')[:200]}")
        if rp.get("detail"):
            lines.append(f"  依据：{rp['detail'][:300]}")
    logs = s.get("logs") or []
    if logs:
        lines.append("进度：")
        lines.extend(f"  · {x[:120]}" for x in logs[-6:])
    if s.get("result"):
        lines.append(f"结果：{s['result'][:300]}")
    if s.get("error"):
        lines.append(f"错误：{s['error'][:300]}")
    if s.get("task_ref_id"):
        lines.append(f"任务中心条目：{s['task_ref_id']}")
    return "\n".join(lines)


def sub_agent_cancel(args: dict) -> str:
    wid = str(args.get("worker_id") or "").strip()
    if not wid:
        return _err("需要 worker_id（sub_agents_list 可查）。")
    reason = str(args.get("reason") or "").strip() or "用户要求收回"
    try:
        w = _sa().get(wid)
        if w is None:
            return _err(f"子智能体 {wid} 不存在或已结束。")
        await_me = _sa().cancel(wid, reason)
        if await_me is None:
            return _err(f"子智能体 {wid} 已处于终态。")
        return f"已收回子智能体 [{wid}]（「{w.title}」，{reason}）。"
    except Exception as e:
        return _err(f"取消失败: {e}")


HANDLERS = {
    "sub_agent_spawn": sub_agent_spawn,
    "sub_agents_list": sub_agents_list,
    "sub_agent_status": sub_agent_status,
    "sub_agent_cancel": sub_agent_cancel,
}
