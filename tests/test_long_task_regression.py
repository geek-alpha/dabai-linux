# -*- coding: utf-8 -*-
"""长任务回归集：交付契约 / 轮级预算 / 独立复核 / 子智能体契约 / 版本指纹 / SLO。

这些用例钉住的是同一条链路上的「质量闸门」——它们坏掉时不会报错，
只会让长任务悄悄退回「做了一半也声称完成」。所以每一项都要有独立断言。
"""
import asyncio
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "tools"))

from harness import buildinfo, delivery, reviewer, task_context  # noqa: E402
from harness.turn_budget import TurnBudget  # noqa: E402


# ---------------- 交付契约 + 独立复核 ----------------

def test_reviewer_skips_when_no_edits(tmp_path):
    task_context.reset_root(str(tmp_path))
    delivery.begin("r-skip", "只回答问题", mode="programming", auto_task=False)
    res = asyncio.run(reviewer.review("r-skip", reply="答案"))
    assert res["verdict"] == "skipped"
    assert reviewer.note(res) == ""


def test_reviewer_warns_on_unverified_edit(tmp_path):
    task_context.reset_root(str(tmp_path))
    f = tmp_path / "auth.py"
    f.write_text("x = 1\n", encoding="utf-8")
    delivery.begin("r-warn", "把登录接口改成 JWT", mode="programming", auto_task=False)
    delivery.note_tool("r-warn", "code_edit", {"path": str(f)}, True, "ok",
                       is_edit=True, is_verify=False)
    res = asyncio.run(reviewer.review("r-warn", reply="已完成"))
    assert res["verdict"] == "warn"
    assert res["metrics"]["review_verdict"] == "warn"
    assert "复核存疑" in reviewer.note(res)


def test_reviewer_fails_when_edited_file_missing(tmp_path):
    task_context.reset_root(str(tmp_path))
    ghost = str(tmp_path / "ghost.py")
    delivery.begin("r-fail", "改一个不存在的文件", mode="programming", auto_task=False)
    delivery.note_tool("r-fail", "code_edit", {"path": ghost}, True, "ok",
                       is_edit=True, is_verify=False)
    res = asyncio.run(reviewer.review("r-fail", reply="已完成"))
    assert res["verdict"] == "fail"
    assert "不存在" in " ".join(res["notes"])
    assert "复核未通过" in reviewer.note(res)


def test_reviewer_resolves_relative_path_with_root(tmp_path):
    """相对路径 + root（worktree 常见）不能被误判成「文件不存在」。"""
    task_context.reset_root(str(tmp_path))
    f = tmp_path / "a.py"
    f.write_text("x = 1\n", encoding="utf-8")
    delivery.begin("r-root", "改 worktree 里的文件", mode="programming", auto_task=False)
    delivery.note_tool("r-root", "code_edit", {"file": "a.py", "root": str(tmp_path)},
                       True, "ok", is_edit=True, is_verify=False)
    res = asyncio.run(reviewer.review("r-root", reply="已完成"))
    assert res["verdict"] == "warn"      # 没验证 → 存疑，但不是「文件不存在」
    assert "不存在" not in " ".join(res["notes"])


def test_reviewer_passes_with_edit_and_receipt(tmp_path):
    task_context.reset_root(str(tmp_path))
    f = tmp_path / "auth.py"
    f.write_text("x = 2\n", encoding="utf-8")
    delivery.begin("r-pass", "把登录接口改成 JWT", mode="programming", auto_task=False)
    delivery.note_tool("r-pass", "code_edit", {"path": str(f)}, True, "ok",
                       is_edit=True, is_verify=False)
    delivery.note_tool("r-pass", "code_verify", {"command": "pytest -q"}, True,
                       "2 passed", is_edit=False, is_verify=True)
    res = asyncio.run(reviewer.review("r-pass", reply="已完成"))
    assert res["verdict"] == "pass"
    assert reviewer.note(res) == ""


# ---------------- 子智能体契约 ----------------

def test_subagent_contract_normalization():
    from sub_agents import _contract_prompt, _norm_contract, _contract_stop, parse_report
    c = _norm_contract({"contract": {
        "acceptance": ["pytest 全绿", {"text": "导出的 CSV 含 42 个 SKU"}],
        "budget": {"max_tool_calls": 5, "max_minutes": 2},
    }})
    assert c["acceptance"] == ["pytest 全绿", "导出的 CSV 含 42 个 SKU"]
    assert c["max_tool_calls"] == 5
    assert c["max_seconds"] == 120
    assert "验收判据" in _contract_prompt(c)


def test_subagent_stop_is_reported_as_failed():
    from sub_agents import _contract_stop, parse_report
    rp = parse_report(_contract_stop("tool_budget", "已达契约工具预算 5 次"))
    # 提前终止绝不能被主控当成「已完成」
    assert rp["stage"] == "failed"
    assert "tool_budget" in rp["detail"]


# ---------------- 预算 / 版本指纹 / SLO ----------------

def test_failed_marker_ignores_zero_failures():
    assert delivery._looks_failed("3 passed, 0 failed") is False
    assert delivery._looks_failed("0 errors, 2 passed") is False
    assert delivery._looks_failed("2 failed, 1 passed") is True
    assert delivery._looks_failed("exit code 2") is True
    assert delivery._looks_failed("ERROR: missing module") is True


def test_files_csv_paths_are_tracked(tmp_path):
    task_context.reset_root(str(tmp_path))
    delivery.begin("t-files", "批量改两个文件", mode="programming", auto_task=False)
    delivery.note_tool("t-files", "code_edit", {"files": "a.py,b.py"}, True, "ok",
                       is_edit=True, is_verify=False)
    assert delivery.snapshot("t-files")["edited_files"] == ["a.py", "b.py"]


def test_preview_is_not_an_edit():
    from agent import _is_edit_call
    assert _is_edit_call("code_edit", {"file": "a.py", "preview": True}) is False
    assert _is_edit_call("code_edit", {"file": "a.py"}) is True
    assert _is_edit_call("skill_dev_write_file", {"path": "x.py"}) is True
    assert _is_edit_call("code_read", {"file": "a.py"}) is False


def test_edit_after_verify_is_unverified(tmp_path):
    """改 → 验 → 再改：最后一处改动没验证，不能算已验证。"""
    task_context.reset_root(str(tmp_path))
    f = tmp_path / "a.py"
    f.write_text("x = 1\n", encoding="utf-8")
    delivery.begin("t-order", "先改后验再改", mode="programming", auto_task=False)
    delivery.note_tool("t-order", "code_edit", {"path": str(f)}, True, "ok",
                       is_edit=True, is_verify=False)
    delivery.note_tool("t-order", "code_verify", {"command": "pytest -q"}, True,
                       "2 passed", is_edit=False, is_verify=True)
    delivery.note_tool("t-order", "code_edit", {"path": str(f)}, True, "ok",
                       is_edit=True, is_verify=False)
    assert delivery.metrics("t-order")["verified_edit"] is False
    assert "未验证" in delivery.footnote("t-order")


def test_budget_stop_keeps_auto_task_open(tmp_path):
    task_context.reset_root(str(tmp_path))
    delivery.begin("t-budget", "跑一个长任务", mode="programming", auto_task=True)
    delivery.note_tool("t-budget", "code_edit", {"path": "a.py"}, True, "ok",
                       is_edit=True, is_verify=False)
    m = delivery.finalize("t-budget", stop_reason="budget")
    assert m["delivery_open"] is True
    task = task_context.current_task()
    assert task and task["status"] == "open"


def test_budget_restore_continues_accounting():
    now = [100.0]
    b = TurnBudget({"max_prompt_tokens": 1000, "max_seconds": 600,
                    "max_tool_calls": 10, "warn_ratio": 0.8},
                   clock=lambda: now[0])
    b.restore({"prompt_tokens": 900, "tool_calls": 9, "seconds": 500})
    now[0] = 110.0
    assert b.prompt_tokens == 900 and b.tool_calls == 9
    assert b.elapsed() == 510
    assert b.state() == "warn"


def test_suggest_prefers_targeted_test(monkeypatch):
    # 测试不跟真实 project_session.json 走：当前激活的可能是别的项目。
    monkeypatch.setattr(delivery, "_project_root", lambda: str(BASE))
    cmds = delivery.suggest_commands(["harness/delivery.py"])
    assert cmds and "tests/test_delivery.py" in cmds[0]


def test_budget_warn_and_hard_are_separate():
    now = [0.0]
    b = TurnBudget({"max_prompt_tokens": 1000, "max_seconds": 0,
                    "max_tool_calls": 10, "warn_ratio": 0.8},
                   clock=lambda: now[0])
    b.note_tool_call(8)
    assert b.state() == "warn"
    b.note_tool_call(2)
    assert b.state() == "hard"


def test_buildinfo_fingerprint_shape():
    m = buildinfo.metrics()
    assert len(m["code_fp"]) == 12
    assert isinstance(m["code_dirty"], bool)
    assert "code_fp=" in buildinfo.describe()


def test_slo_violations_flag_unverified_edits():
    import exec_quality
    bad = exec_quality.slo_violations({
        "n": 20, "edited": 10, "verified": 1, "edits": 10, "blind": 1,
        "errs": 0, "calls": 100,
    })
    assert any("验证回执率" in x for x in bad)
    ok = exec_quality.slo_violations({
        "n": 20, "edited": 10, "verified": 9, "edits": 10, "blind": 0,
        "errs": 1, "calls": 100,
    })
    assert ok == []
