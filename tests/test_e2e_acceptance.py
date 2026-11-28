# -*- coding: utf-8 -*-
"""端到端验收：单测/类型检查绿 ≠ 产物能跑。

这里只钉分类与判据；「催一次」的主循环行为由 agent 的注入逻辑负责，
它的输入就是 needs_e2e 的返回值。
"""
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from harness import delivery, task_context  # noqa: E402


def _edit(tid):
    delivery.note_tool(tid, "code_edit", {"path": "a.py"}, True, "ok",
                       is_edit=True, is_verify=False)


def _verify(tid, cmd, out="ok"):
    delivery.note_tool(tid, "shell_run", {"command": cmd}, True, out,
                       is_edit=False, is_verify=True)


def test_receipt_kind():
    assert delivery.receipt_kind("python -m pytest -q") == "unit"
    assert delivery.receipt_kind("tsc --noEmit") == "unit"
    assert delivery.receipt_kind("curl http://localhost:8000/health") == "e2e"
    assert delivery.receipt_kind("python tools/gen_report.py") == "e2e"
    assert delivery.receipt_kind("npm run dev") == "e2e"
    assert delivery.receipt_kind("echo hi") == "other"


def test_task_verify_cmd_is_readable(monkeypatch):
    """催跑端到端时要能点名任务里登记的验收命令，而不是泛泛说「跑一次」。"""
    import agent as ag
    monkeypatch.setattr(task_context, "current_task", lambda: {"verify": "pytest -q tests/"})
    assert ag._task_verify_cmd() == "pytest -q tests/"
    monkeypatch.setattr(task_context, "current_task", lambda: None)
    assert ag._task_verify_cmd() == ""


def test_unit_only_needs_e2e(tmp_path):
    task_context.reset_root(str(tmp_path))
    delivery.begin("e2e-unit", "实现导出功能", auto_task=False)
    _edit("e2e-unit")
    _verify("e2e-unit", "python -m pytest -q", "3 passed")
    assert delivery.needs_e2e("e2e-unit") is True
    note = delivery.e2e_note("e2e-unit")
    assert "端到端未验证" in note and "pytest" in note


def test_e2e_receipt_satisfies(tmp_path):
    task_context.reset_root(str(tmp_path))
    delivery.begin("e2e-done", "实现导出功能", auto_task=False)
    _edit("e2e-done")
    _verify("e2e-done", "python -m pytest -q", "3 passed")
    _verify("e2e-done", "python tools/gen_report.py", "wrote out.csv")
    assert delivery.needs_e2e("e2e-done") is False


def test_no_edit_no_e2e_requirement(tmp_path):
    task_context.reset_root(str(tmp_path))
    delivery.begin("e2e-read", "看看日志", auto_task=False)
    _verify("e2e-read", "python -m pytest -q", "3 passed")
    assert delivery.needs_e2e("e2e-read") is False


def test_e2e_after_last_edit_only(tmp_path):
    """先跑过端到端、后来又改文件 → 旧回执不算数，仍要求重跑。"""
    task_context.reset_root(str(tmp_path))
    delivery.begin("e2e-stale", "实现导出功能", auto_task=False)
    _edit("e2e-stale")
    _verify("e2e-stale", "python tools/gen_report.py", "wrote out.csv")
    _edit("e2e-stale")
    _verify("e2e-stale", "python -m pytest -q", "3 passed")
    assert delivery.needs_e2e("e2e-stale") is True
