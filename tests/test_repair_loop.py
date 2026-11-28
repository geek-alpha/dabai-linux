# -*- coding: utf-8 -*-
"""修复闭环：验证失败后强制「改 → 重验」，有界收敛。

这些用例钉住的是长任务最常见的失败姿势——测试已经红了，模型却照常收工，
把「未验证」写成交付。修复闭环要保证：
  · 只对「本轮改动之后的失败回执」返工，旧失败不误伤；
  · 返工有次数上限，且原地重复（指纹不变、也没有新改动）立即停；
  · 停下来时给出结构化诊断，任务保持打开而不是被记成已交付。
"""
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from harness import delivery, task_context  # noqa: E402

FAILED = ("================ FAILURES ================\n"
          "def test_login():\n    assert token == 'jwt'\n"
          "E   AssertionError: assert 'session' == 'jwt'\n"
          "1 failed, 3 passed")


def _edit(tid, path="a.py"):
    delivery.note_tool(tid, "code_edit", {"path": path}, True, "ok",
                       is_edit=True, is_verify=False)


def _verify(tid, ok=False, result=None, cmd="python -m pytest -q"):
    out = result if result is not None else (FAILED if not ok else "3 passed")
    delivery.note_tool(tid, "shell_run", {"command": cmd}, True, out,
                       is_edit=False, is_verify=True)


def test_no_edit_needs_no_repair(tmp_path):
    task_context.reset_root(str(tmp_path))
    delivery.begin("rp-none", "只查一下", auto_task=False)
    _verify("rp-none", ok=False)
    assert delivery.repair_needed("rp-none") == {}


def test_failed_verify_after_edit_needs_repair(tmp_path):
    task_context.reset_root(str(tmp_path))
    delivery.begin("rp-need", "把登录改成 JWT", auto_task=False)
    _edit("rp-need", "auth.py")
    _verify("rp-need", ok=False)
    info = delivery.repair_needed("rp-need")
    assert info["attempts"] == 0
    assert info["stalled"] is False
    assert "pytest" in info["label"]
    assert "AssertionError" in info["excerpt"]
    assert info["paths"] == ["auth.py"]


def test_success_after_edit_needs_no_repair(tmp_path):
    task_context.reset_root(str(tmp_path))
    delivery.begin("rp-ok", "把登录改成 JWT", auto_task=False)
    _edit("rp-ok")
    _verify("rp-ok", ok=True)
    assert delivery.repair_needed("rp-ok") == {}


def test_failure_before_last_edit_is_stale(tmp_path):
    """旧失败不触发返工：模型已经改过，等它重新验证即可。"""
    task_context.reset_root(str(tmp_path))
    delivery.begin("rp-stale", "修一个 bug", auto_task=False)
    _edit("rp-stale")
    _verify("rp-stale", ok=False)
    _edit("rp-stale")
    assert delivery.repair_needed("rp-stale") == {}


def test_prompt_contains_evidence_and_counts_attempts(tmp_path):
    task_context.reset_root(str(tmp_path))
    delivery.begin("rp-prompt", "把登录改成 JWT", auto_task=False)
    _edit("rp-prompt", "auth.py")
    _verify("rp-prompt", ok=False)
    p = delivery.repair_prompt("rp-prompt", limit=2)
    assert "自动返工 1/2" in p
    assert "auth.py" in p
    assert "AssertionError" in p
    assert "重跑同一条验证" in p
    assert delivery.metrics("rp-prompt")["repair_attempts"] == 1


def test_same_failure_without_edit_is_stalled(tmp_path):
    """同一失败再次出现、期间没有任何新改动 → 立刻判原地重复，别白烧一轮。"""
    task_context.reset_root(str(tmp_path))
    delivery.begin("rp-stall", "把登录改成 JWT", auto_task=False)
    _edit("rp-stall")
    _verify("rp-stall", ok=False)
    delivery.repair_prompt("rp-stall", limit=2)
    _verify("rp-stall", ok=False)
    info = delivery.repair_needed("rp-stall")
    assert info["attempts"] == 1
    assert info["stalled"] is True


def test_edit_then_new_failure_is_not_stalled(tmp_path):
    """返工后确实改了代码、又出现新失败 → 不算原地重复，允许再给一次机会。"""
    task_context.reset_root(str(tmp_path))
    delivery.begin("rp-move", "把登录改成 JWT", auto_task=False)
    _edit("rp-move")
    _verify("rp-move", ok=False)
    delivery.repair_prompt("rp-move", limit=3)
    _edit("rp-move")
    _verify("rp-move", ok=False,
            result="E   TypeError: unsupported operand\n1 failed")
    info = delivery.repair_needed("rp-move")
    assert info["attempts"] == 1
    assert info["stalled"] is False
    assert "TypeError" in info["excerpt"]


def test_give_up_is_structured_and_marks_exhausted(tmp_path):
    task_context.reset_root(str(tmp_path))
    delivery.begin("rp-give", "把登录改成 JWT", auto_task=False)
    _edit("rp-give", "auth.py")
    _verify("rp-give", ok=False)
    delivery.repair_prompt("rp-give", limit=1)
    note = delivery.repair_give_up("rp-give")
    assert "已停止自动返工" in note
    assert "pytest" in note
    assert "auth.py" in note
    assert delivery.metrics("rp-give")["repair_exhausted"] is True


def test_give_up_keeps_auto_task_open(tmp_path):
    task_context.reset_root(str(tmp_path))
    delivery.begin("rp-open", "把登录改成 JWT", auto_task=True)
    _edit("rp-open")
    _verify("rp-open", ok=False)
    m = delivery.finalize("rp-open", stop_reason="verify_failed")
    assert m["delivery_open"] is True
    task = task_context.current_task()
    assert task and task["status"] == "open"


def test_restore_keeps_repair_attempts(tmp_path):
    """断点续跑不能把返工次数清零，否则「继续」会无限返工。"""
    task_context.reset_root(str(tmp_path))
    delivery.begin("rp-resume", "把登录改成 JWT", auto_task=False)
    delivery.restore("rp-resume", {"repair_attempts": 2, "edited_files": ["a.py"]})
    assert delivery.metrics("rp-resume")["repair_attempts"] == 2


def test_fail_excerpt_keeps_head_and_tail():
    long = "HEAD_MARK\n" + ("x" * 3000) + "\nTAIL_MARK"
    ex = delivery._fail_excerpt(long)
    assert "HEAD_MARK" in ex and "TAIL_MARK" in ex
    assert len(ex) < len(long)


def test_syntax_failure_is_flagged_for_rollback(tmp_path):
    """语法级失败才允许自动回滚；普通测试失败可能本来就有红，不能回滚。"""
    task_context.reset_root(str(tmp_path))
    delivery.begin("rp-syn", "改一个模块", auto_task=False)
    _edit("rp-syn")
    _verify("rp-syn", ok=False, result="SyntaxError: invalid syntax (a.py, line 3)")
    assert delivery.repair_needed("rp-syn")["kind"] == "syntax"


def test_test_failure_is_not_flagged_for_rollback(tmp_path):
    task_context.reset_root(str(tmp_path))
    delivery.begin("rp-test", "修一个 bug", auto_task=False)
    _edit("rp-test")
    _verify("rp-test", ok=False)
    assert delivery.repair_needed("rp-test")["kind"] == ""


def test_auto_rollback_config_switch(monkeypatch):
    import agent as ag

    monkeypatch.setattr(ag, "load_config", lambda: {"agent": {}})
    assert ag._auto_rollback_on_syntax() is True
    monkeypatch.setattr(ag, "load_config",
                        lambda: {"agent": {"auto_rollback_on_syntax": False}})
    assert ag._auto_rollback_on_syntax() is False
