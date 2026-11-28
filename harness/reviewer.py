# -*- coding: utf-8 -*-
"""交付前独立复核（fresh-context reviewer）。

要解决的问题：主智能体的自我评价会跟着对话历史走——它「记得自己刚验证过」，
于是不再核对文件是否真的存在、验证回执是否覆盖了本轮改动。长任务里最贵的
错误不是做错，而是**做错了还声称完成**。

做法：只拿四样事实做一次冷启动复核——
    目标 / 改动清单 / 验证回执 / 最终答复
不共享主对话历史，所以不会替自己找理由。

成本约束：默认只跑确定性检查（零额外 LLM 调用），只在有落盘改动时才复核；
settings.json -> agent.review.llm=true 才额外花一次小模型调用。
"""
from __future__ import annotations

import json
import os

from . import delivery as _delivery

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEFAULTS = {
    "enabled": True,
    "llm": False,
    "max_notes": 5,
}

_VERDICTS = ("pass", "warn", "fail")


def _cfg() -> dict:
    cfg = dict(DEFAULTS)
    try:
        with open(os.path.join(BASE, "settings.json"), "r", encoding="utf-8") as f:
            raw = (json.load(f).get("agent") or {}).get("review") or {}
        if isinstance(raw, dict):
            for k in cfg:
                if k in raw:
                    cfg[k] = raw[k]
    except Exception:
        pass
    cfg["enabled"] = bool(cfg.get("enabled"))
    cfg["llm"] = bool(cfg.get("llm"))
    try:
        cfg["max_notes"] = max(1, min(10, int(cfg.get("max_notes") or 5)))
    except Exception:
        cfg["max_notes"] = 5
    return cfg


def _resolve(path: str) -> str:
    p = str(path or "").strip()
    if not p:
        return ""
    if not os.path.isabs(p):
        p = os.path.join(BASE, p)
    return os.path.normpath(p)


def deterministic(turn_id: str) -> dict:
    """零成本复核：改动是否真的落盘、验证回执是否与改动匹配。"""
    snap = _delivery.snapshot(turn_id)
    if not snap or not snap.get("edit_calls"):
        return {"verdict": "skipped", "notes": [], "checked": False, "llm": False}
    files = [p for p in (snap.get("resolved_files") or snap.get("edited_files") or []) if p]
    notes = []
    missing = [p for p in files if p and not os.path.exists(_resolve(p))]
    if missing:
        notes.append("改动清单里的这些文件现在不存在（改错了路径/被删了？）："
                     + "、".join(missing[:5]))
    if not snap.get("verified_edit"):
        notes.append("本轮有落盘改动，但没有检测到成功的验证回执（命令/测试/编译任一）")
    if missing:
        verdict = "fail"
    elif notes:
        verdict = "warn"
    else:
        verdict = "pass"
    return {"verdict": verdict, "notes": notes, "checked": True, "llm": False}


def _prompt(snap: dict, reply: str) -> str:
    files = "\n".join(f"- {p}" for p in (snap.get("resolved_files")
                                         or snap.get("edited_files") or [])[:12]) or "（无）"
    return (
        "你是一个独立复核员，只看证据，不替任何人找理由。\n"
        f"【本轮目标】{snap.get('goal') or '（未记录）'}\n"
        f"【落盘改动】改动调用 {snap.get('edit_calls')} 次，涉及文件：\n{files}\n"
        f"【验证回执】{snap.get('verify_receipts') or 0} 条，"
        f"{'有成功的验证' if snap.get('verified_edit') else '没有成功的验证'}\n"
        f"【最终答复】{(reply or '')[:1200]}\n\n"
        "判断这份答复是否可以直接交付。只输出 JSON，不要解释：\n"
        '{"verdict":"pass|warn|fail","notes":["最多3条，指出具体缺口"]}\n'
        "规则：没有验证回执就不能 pass；答复声称完成但证据不足记 warn；"
        "改动文件不存在或与目标明显不符记 fail。"
    )


def _parse(text: str) -> dict:
    s = str(text or "")
    i, j = s.find("{"), s.rfind("}")
    if i < 0 or j <= i:
        return {}
    try:
        data = json.loads(s[i:j + 1])
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    v = str(data.get("verdict") or "").strip().lower()
    if v not in _VERDICTS:
        return {}
    notes = data.get("notes")
    if isinstance(notes, str):
        notes = [notes]
    if not isinstance(notes, list):
        notes = []
    return {"verdict": v, "notes": [str(n)[:200] for n in notes if str(n).strip()]}


async def review(turn_id: str, llm_fn=None, reply: str = "") -> dict:
    """跑一次复核，返回 {verdict, notes, checked, llm, metrics}。

    llm_fn: async (prompt) -> str；只在 agent.review.llm=true 且有改动时调用。
    任何异常都降级为确定性结果——复核绝不能成为交付链路的故障源。
    """
    cfg = _cfg()
    if not cfg["enabled"]:
        return {"verdict": "skipped", "notes": [], "checked": False, "llm": False,
                "metrics": {"review_verdict": "skipped", "review_checked": False}}
    try:
        base = deterministic(turn_id)
    except Exception:
        return {"verdict": "skipped", "notes": [], "checked": False, "llm": False,
                "metrics": {"review_verdict": "skipped", "review_checked": False}}
    if base["verdict"] == "skipped":
        return dict(base, metrics={"review_verdict": "skipped", "review_checked": False})
    if cfg["llm"] and llm_fn is not None:
        try:
            snap = _delivery.snapshot(turn_id)
            got = _parse(await llm_fn(_prompt(snap or {}, reply)))
            if got:
                base = {"verdict": got["verdict"], "notes": got["notes"] or base["notes"],
                        "checked": True, "llm": True}
        except Exception:
            pass
    notes = (base.get("notes") or [])[:cfg["max_notes"]]
    base["notes"] = notes
    base["metrics"] = {
        "review_verdict": base["verdict"],
        "review_notes": len(notes),
        "review_checked": bool(base.get("checked")),
        "review_llm": bool(base.get("llm")),
    }
    return base


def note(result: dict) -> str:
    """把复核结论变成最终答复脚注：只在 warn / fail 时出现，避免正常轮次刷存在感。"""
    v = str((result or {}).get("verdict") or "")
    if v not in ("warn", "fail"):
        return ""
    head = "【复核未通过】" if v == "fail" else "【复核存疑】"
    items = [str(n) for n in (result.get("notes") or []) if str(n).strip()]
    if not items:
        return ""
    body = "\n".join("- " + n for n in items[:5])
    return f"\n\n{head}（独立冷启动核对，未参考本轮对话）：\n{body}"
