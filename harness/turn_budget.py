# -*- coding: utf-8 -*-
"""轮级预算：给一个对话轮装上 token / 墙钟 / 工具调用三道刹车。

设计目标（对应长任务的两个老毛病）：
- 无限膨胀：主循环默认不限轮，长任务能跑到上百轮、成本不可控；
- 不会收口：预算快用完时仍继续扩展，最后没时间验证和交付。

阈值从 settings.json 的 agent.budget 读取，0 / null 表示该项不设限。
达到 warn_ratio 时注入「收口指令」，达到 100% 时硬停并让调用方保存断点，
用户说「继续」可以接着跑。
"""
from __future__ import annotations

import json
import os
import time

_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEFAULTS = {
    "max_prompt_tokens": 8_000_000,
    "max_seconds": 5400,
    "max_tool_calls": 200,
    "warn_ratio": 0.8,
}


def _load_limits() -> dict:
    cfg = dict(DEFAULTS)
    try:
        with open(os.path.join(_BASE, "settings.json"), "r", encoding="utf-8") as f:
            raw = (json.load(f).get("agent") or {}).get("budget") or {}
        if isinstance(raw, dict):
            for k in cfg:
                if k in raw:
                    cfg[k] = raw[k]
    except Exception:
        pass
    for k in ("max_prompt_tokens", "max_seconds", "max_tool_calls"):
        try:
            v = cfg.get(k)
            cfg[k] = None if v in (0, None, "") else float(v)
        except Exception:
            cfg[k] = DEFAULTS[k]
    try:
        cfg["warn_ratio"] = min(0.99, max(0.5, float(cfg.get("warn_ratio") or 0.8)))
    except Exception:
        cfg["warn_ratio"] = DEFAULTS["warn_ratio"]
    return cfg


def _fmt_tokens(n: float) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.0f}K"
    return str(int(n))


def _fmt_secs(n: float) -> str:
    n = int(n)
    if n >= 3600:
        return f"{n // 3600}h{(n % 3600) // 60:02d}m"
    return f"{n // 60}m{n % 60:02d}s"


class TurnBudget:
    """一轮对话的预算账本；线程内单实例使用即可。"""

    def __init__(self, limits: dict = None, clock=time.monotonic):
        self._clock = clock
        self.limits = dict(DEFAULTS if limits is None else limits)
        self.started = clock()
        self.prompt_tokens = 0
        self.tool_calls = 0
        self.warned = False

    # ---------------- 记账 ----------------
    def note_prompt_tokens(self, n) -> None:
        try:
            self.prompt_tokens += max(0, int(n or 0))
        except Exception:
            pass

    def note_tool_call(self, n: int = 1) -> None:
        self.tool_calls += max(0, int(n or 0))

    def restore(self, used: dict) -> None:
        """断点续跑：把上一段已消耗的预算接上，否则「继续」等于重新领一份全额预算。

        取 max 而不是覆盖：同一次续跑可能被调用两次（轮初 + 恢复点），
        不能让第二次把更大的已用量改小。
        """
        if not isinstance(used, dict):
            return
        try:
            self.prompt_tokens = max(self.prompt_tokens, int(used.get("prompt_tokens") or 0))
        except Exception:
            pass
        try:
            self.tool_calls = max(self.tool_calls, int(used.get("tool_calls") or 0))
        except Exception:
            pass
        try:
            secs = max(0, int(used.get("seconds") or 0))
            if secs:
                self.started = self._clock() - secs
        except Exception:
            pass

    def elapsed(self) -> float:
        return max(0.0, self._clock() - self.started)

    # ---------------- 判定 ----------------
    def _ratios(self) -> dict:
        out = {}
        limits = self.limits
        if limits.get("max_prompt_tokens"):
            out["tokens"] = self.prompt_tokens / float(limits["max_prompt_tokens"])
        if limits.get("max_seconds"):
            out["seconds"] = self.elapsed() / float(limits["max_seconds"])
        if limits.get("max_tool_calls"):
            out["tool_calls"] = self.tool_calls / float(limits["max_tool_calls"])
        return out

    def state(self) -> str:
        """ok / warn / hard。"""
        ratios = self._ratios()
        if not ratios:
            return "ok"
        top = max(ratios.values())
        if top >= 1.0:
            return "hard"
        if top >= float(self.limits.get("warn_ratio") or 0.8):
            return "warn"
        return "ok"

    def top_ratio(self) -> float:
        ratios = self._ratios()
        return max(ratios.values()) if ratios else 0.0

    def used(self) -> dict:
        return {
            "prompt_tokens": self.prompt_tokens,
            "tool_calls": self.tool_calls,
            "seconds": int(self.elapsed()),
            "ratio": round(self.top_ratio(), 3),
            "state": self.state(),
        }

    def _usage_line(self) -> str:
        lim = self.limits
        parts = []
        if lim.get("max_prompt_tokens"):
            parts.append(f"输入 {_fmt_tokens(self.prompt_tokens)}/{_fmt_tokens(lim['max_prompt_tokens'])}")
        if lim.get("max_tool_calls"):
            parts.append(f"工具 {self.tool_calls}/{int(lim['max_tool_calls'])}")
        if lim.get("max_seconds"):
            parts.append(f"时长 {_fmt_secs(self.elapsed())}/{_fmt_secs(lim['max_seconds'])}")
        return "，".join(parts) or "未配置预算"

    def warn_text(self) -> str:
        return (
            f"【预算提醒】已用 {int(self.top_ratio() * 100)}%（{self._usage_line()}）。\n"
            "进入收口阶段：停止扩展范围，优先完成并验证已经改动的部分；"
            "未完成项写进最终答复的「未完成」清单，不要声称全部完成。"
        )

    def hard_text(self) -> str:
        return (
            f"【预算用尽】本轮已用尽（{self._usage_line()}）。已保存断点，任务可以续跑。\n"
            "现在只做收尾：说明已完成什么、验证到什么程度、还差什么。"
            "需要继续时对大白说「继续」即可从断点接着干。"
        )

    def metrics(self) -> dict:
        used = self.used()
        return {
            "budget_state": used["state"],
            "budget_ratio": used["ratio"],
            "budget_prompt_tokens": used["prompt_tokens"],
            "budget_tool_calls": used["tool_calls"],
            "budget_seconds": used["seconds"],
        }


def new_budget(limits: dict = None, clock=time.monotonic) -> TurnBudget:
    return TurnBudget(limits if limits is not None else _load_limits(), clock=clock)
