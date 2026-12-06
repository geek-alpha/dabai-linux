# -*- coding: utf-8 -*-
"""交付契约契约：未验证要有脚注，验证过要清掉；自动任务要能自动收单。

这些用例全部用临时任务目录，不碰真实 data/task_context。
"""
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from harness import delivery, task_context  # noqa: E402


def _begin(tid, auto_task=True):
    delivery.begin(tid, "把登录接口改成 JWT", mode="programming", auto_task=auto_task)


def test_unverified_edit_gets_footnote_and_metric(tmp_path):
    task_context.reset_root(str(tmp_path))
    _begin("t-unverified")
    delivery.note_tool(
        "t-unverified", "code_edit", {"path": "server/auth.py"}, True, "ok",
        is_edit=True, is_verify=False)

    note = delivery.footnote("t-unverified")
    assert "未验证" in note and "auth.py" in note

    m = delivery.metrics("t-unverified")
    assert m["delivery_edited_files"] == 1
    assert m["unverified_edit"] is True
    assert m["verified_edit"] is False
    assert m["delivery_task"]          # 工程模式首次改动应自动开工


def test_verified_receipt_clears_footnote(tmp_path):
    task_context.reset_root(str(tmp_path))
    _begin("t-verified")
    delivery.note_tool(
        "t-verified", "code_edit", {"path": "server/auth.py"}, True, "ok",
        is_edit=True, is_verify=False)
    delivery.note_tool(
        "t-verified", "code_verify", {"command": "python -m pytest -q"}, True,
        "2 passed", is_edit=False, is_verify=True)

    assert delivery.footnote("t-verified") == ""
    m = delivery.metrics("t-verified")
    assert m["verified_edit"] is True
    assert m["unverified_edit"] is False

    delivery.finalize("t-verified")
    task = task_context.current_task()
    assert task is None  # 已收单
    auto = [t for t in task_context.list_tasks() if t.get("source") == "auto"]
    assert auto and auto[0]["status"] == "done" and not auto[0].get("forced")


def test_auto_task_stays_open_when_unverified(tmp_path):
    task_context.reset_root(str(tmp_path))
    _begin("t-held", auto_task=True)
    delivery.note_tool(
        "t-held", "code_edit", {"path": "a.py"}, True, "ok",
        is_edit=True, is_verify=False)
    delivery.finalize("t-held")
    auto = [t for t in task_context.list_tasks() if t.get("source") == "auto"]
    assert auto and auto[0]["status"] == "open"
    assert auto[0].get("forced") is not True
    assert auto[0].get("hold_reason")


def test_unverified_gate_has_bounded_retry_and_exit(tmp_path):
    task_context.reset_root(str(tmp_path))
    _begin("t-gate", auto_task=False)
    delivery.note_tool(
        "t-gate", "code_edit", {"path": "worker.py"}, True, "ok",
        is_edit=True, is_verify=False)
    assert delivery.unverified_needed("t-gate")["attempts"] == 0
    prompt = delivery.unverified_prompt("t-gate", limit=1)
    assert "交付前验证未完成 1/1" in prompt
    assert "worker.py" in prompt
    assert "pytest" in prompt or "py_compile" in prompt
    assert delivery.unverified_needed("t-gate")["attempts"] == 1
    note = delivery.unverified_give_up("t-gate")
    assert "未验证" in note
    assert delivery.metrics("t-gate")["unverified_exhausted"] is True


def test_manual_task_is_never_auto_closed(tmp_path):
    task_context.reset_root(str(tmp_path))
    task_context._do_open({
        "goal": "手工任务", "acceptance": ["验收通过"],
    })
    _begin("t-manual", auto_task=True)
    delivery.note_tool(
        "t-manual", "code_edit", {"path": "a.py"}, True, "ok",
        is_edit=True, is_verify=False)
    delivery.finalize("t-manual")
    task = task_context.current_task()
    assert task and task["status"] == "open"
