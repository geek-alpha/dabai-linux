# -*- coding: utf-8 -*-
"""大任务规划闸门：第一笔写操作先拦一次，要求把计划与验收落盘。

钉住四件事：大任务判定的边界、只拦写操作、只拦一次、已有计划就放行。
"""
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from harness.plan_gate import is_big_task, is_build_task  # noqa: E402
import agent as ag  # noqa: E402
from harness import task_context  # noqa: E402


class _Stub:
    _is_big_turn = ag.AIAgent._is_big_turn
    _plan_gate_reason = ag.AIAgent._plan_gate_reason

    def __init__(self, msg):
        self._turn_user_message = msg
        self._plan_gate_blocked = False
        self._plan_gate_hits = 0


def _big():
    return "把这个模块重构成分层结构，接口保持不变，并补齐端到端验证"


def test_big_task_classifier():
    assert is_big_task(_big()) is True
    assert is_big_task("把按钮颜色改成蓝色") is False
    assert is_big_task("简单修一下这个 typo，只改一行") is False
    assert is_big_task("重构") is False          # 太短，更像标题而不是任务
    assert is_big_task("帮我看看这个函数为什么报错，日志在下面，麻烦分析一下可能的原因") is False


def test_gate_blocks_first_edit_only(monkeypatch):
    monkeypatch.setattr(ag, "_plan_gate_on", lambda: True)
    monkeypatch.setattr(task_context, "current_task", lambda: None)
    s = _Stub(_big())
    msg = s._plan_gate_reason("code_edit", {"path": "a.py"})
    assert "task_open" in msg and "未执行" in msg
    assert s._plan_gate_hits == 1
    # 只拦一次：重试即放行，避免任务工具没加载时死锁
    assert s._plan_gate_reason("code_edit", {"path": "a.py"}) == ""


def test_gate_ignores_read_tool(monkeypatch):
    monkeypatch.setattr(ag, "_plan_gate_on", lambda: True)
    s = _Stub(_big())
    assert s._plan_gate_reason("code_read", {"path": "a.py"}) == ""
    assert s._plan_gate_blocked is False


def test_gate_passes_when_plan_exists(monkeypatch):
    monkeypatch.setattr(ag, "_plan_gate_on", lambda: True)
    monkeypatch.setattr(task_context, "current_task",
                        lambda: {"steps": ["a"], "acceptance": ["b"]})
    s = _Stub(_big())
    assert s._plan_gate_reason("code_edit", {"path": "a.py"}) == ""
    assert s._plan_gate_blocked is False


def test_gate_skips_small_task(monkeypatch):
    monkeypatch.setattr(ag, "_plan_gate_on", lambda: True)
    s = _Stub("把按钮颜色改成蓝色")
    assert s._plan_gate_reason("code_edit", {"path": "style.css"}) == ""


def test_open_ended_feedback_gets_intent_gate_even_when_short(monkeypatch):
    """“感觉不太好/提升一下”不算长文本，但仍需要先对齐真实结果。"""
    monkeypatch.setattr(ag, "_plan_gate_on", lambda: True)
    monkeypatch.setattr(task_context, "current_task", lambda: None)
    s = _Stub("这效果不太行，帮我提升一下")
    msg = s._plan_gate_reason("code_edit", {"path": "display.py"})
    assert "未执行" in msg and "intent" in msg and "constraints" in msg


def test_build_task_classifier():
    """「从零做项目」要引到规格化构建；模块内功能不该被当成项目级。"""
    assert is_build_task("从零做一个带登录和报表的后台管理系统") is True
    assert is_build_task("帮我实现一个多模块项目，要能导入导出") is True
    assert is_build_task("做一个能记录账目的小程序") is True
    assert is_build_task("加一个导出功能") is False
    assert is_build_task("把按钮颜色改成蓝色，只改一行") is False
    assert is_build_task("帮我看看这个函数为什么报错，日志在下面") is False


def test_gate_routes_build_to_project_build(monkeypatch):
    monkeypatch.setattr(ag, "_plan_gate_on", lambda: True)
    monkeypatch.setattr(task_context, "current_task", lambda: None)
    s = _Stub("从零做一个带登录、报表和权限的项目管理系统")
    msg = s._plan_gate_reason("code_create_file", {"path": "main.py"})
    assert "project_spec_init" in msg and "project_dispatch" in msg


def test_gate_keeps_task_open_for_non_build_big_task(monkeypatch):
    monkeypatch.setattr(ag, "_plan_gate_on", lambda: True)
    monkeypatch.setattr(task_context, "current_task", lambda: None)
    s = _Stub(_big())
    msg = s._plan_gate_reason("code_edit", {"path": "a.py"})
    assert "task_open" in msg and "verify" in msg and "layout" in msg
    assert "project_spec_init" not in msg
