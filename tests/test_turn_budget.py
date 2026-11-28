# -*- coding: utf-8 -*-
"""轮级预算契约：警告线 / 硬停线 / 不配置即不限制。"""
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from harness.turn_budget import TurnBudget  # noqa: E402


def test_budget_warn_then_hard():
    now = [0.0]
    b = TurnBudget(
        {"max_prompt_tokens": 1000, "max_seconds": 100, "max_tool_calls": 10,
         "warn_ratio": 0.8},
        clock=lambda: now[0],
    )
    assert b.state() == "ok"
    b.note_tool_call(7)
    assert b.state() == "ok"
    b.note_tool_call(1)          # 8/10 = 80%
    assert b.state() == "warn"
    b.note_tool_call(2)          # 10/10 = 100%
    assert b.state() == "hard"
    assert "预算已" in b.warn_text() or "预算" in b.warn_text()
    assert "断点" in b.hard_text()


def test_budget_by_time_and_tokens():
    now = [0.0]
    b = TurnBudget(
        {"max_prompt_tokens": 1000, "max_seconds": 10, "max_tool_calls": 0,
         "warn_ratio": 0.5},
        clock=lambda: now[0],
    )
    now[0] = 6
    assert b.state() == "warn"          # 6/10 = 60%，越过 50% 警告线
    b2 = TurnBudget(
        {"max_prompt_tokens": 1000, "max_seconds": 10, "max_tool_calls": 0,
         "warn_ratio": 0.5},
        clock=lambda: now[0],
    )
    b2.note_prompt_tokens(1000)
    assert b2.state() == "hard"


def test_unlimited_budget_never_blocks():
    b = TurnBudget(
        {"max_prompt_tokens": None, "max_seconds": None, "max_tool_calls": None,
         "warn_ratio": 0.8},
        clock=lambda: 10 ** 9,
    )
    b.note_prompt_tokens(10 ** 9)
    b.note_tool_call(10 ** 6)
    assert b.state() == "ok"
    assert b.metrics()["budget_state"] == "ok"
