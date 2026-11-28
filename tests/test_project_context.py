# -*- coding: utf-8 -*-
"""项目上下文总线（P0）：

- 进入项目后，「项目根」要能作为一个可读的事实交给工具/任务/子智能体；
- 路径类工具自动补 root，显式 root 不被覆盖；
- 任务账本按项目隔离，切项目不会把上一个项目的「当前任务」当成自己的；
- 老任务（升级前无 project_id）在任何项目下都可见，迁移期不丢数据。
"""
import json

import pytest

import agent as ag
import harness.project_session as ps
import sub_agents as S
from harness import delivery
from harness import task_context as tc


@pytest.fixture
def proj(tmp_path, monkeypatch):
    repo = tmp_path / "repoA"
    repo.mkdir()
    (tmp_path / "project_profiles.json").write_text(json.dumps({
        "projects": {
            "A": {"id": "A", "root": str(repo),
                  "run": "python app.py", "verify": "pytest -q"},
        }
    }, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "project_session.json").write_text(
        json.dumps({"id": "A"}), encoding="utf-8")
    monkeypatch.setattr(ps, "_base_dir", lambda: tmp_path)
    return tmp_path


def test_context_bus(proj):
    ctx = ps.context()
    assert ctx["id"] == "A" and ctx["active"] is True
    assert ctx["root"] == str(proj / "repoA")
    assert ctx["verify"] == "pytest -q" and ctx["run"] == "python app.py"
    assert ps.project_id() == "A" and ps.project_root() == str(proj / "repoA")


def test_with_root_only_fills_rooted_tools(proj):
    a = ps.with_root("code_edit", {"path": "src/a.py"})
    assert a["root"] == str(proj / "repoA") and a["path"] == "src/a.py"
    # 显式 root 优先（子智能体/临时目录）
    keep = ps.with_root("code_edit", {"path": "a.py", "root": "D:/tmp/x"})
    assert keep["root"] == "D:/tmp/x"
    # 非路径类工具不塞无关参数
    assert ps.with_root("web_search", {"query": "x"}) == {"query": "x"}


def test_agent_and_subagent_share_root(proj, monkeypatch):
    assert ag._with_project_root(
        "shell_run", {"command": "pytest"})["root"] == str(proj / "repoA")
    # 子智能体的项目契约里要写明代码根
    monkeypatch.setattr(tc, "current_task",
                        lambda: {"goal": "改报价导出", "acceptance": []})
    with_proj = S._project_contract_text()
    assert "代码根" in with_proj and str(proj / "repoA") in with_proj


def test_delivery_root_follows_project(proj):
    assert delivery._project_root() == str(proj / "repoA")


def test_task_ledger_isolated_by_project(tmp_path, monkeypatch):
    tc.reset_root(str(tmp_path / "tasks"))
    try:
        monkeypatch.setattr(tc, "_PID", "A")
        tc._do_open({"goal": "项目A的任务", "acceptance": ["完成"]})
        assert tc.current_task()["goal"] == "项目A的任务"

        # 切到 B：A 的任务不可见，也不会被当成 B 的当前任务
        monkeypatch.setattr(tc, "_PID", "B")
        assert tc.current_task() is None
        assert tc.list_tasks() == []

        monkeypatch.setattr(tc, "_PID", "A")
        assert tc.current_task()["goal"] == "项目A的任务"

        # 升级前的老任务没有 project_id：任何项目下都可见（不丢数据）
        monkeypatch.setattr(tc, "_PID", "")
        tc._do_open({"goal": "通用任务", "acceptance": ["完成"]})
        monkeypatch.setattr(tc, "_PID", "B")
        assert any(t["goal"] == "通用任务" for t in tc.list_tasks())
    finally:
        tc.reset_root("")


def test_no_project_means_no_root(tmp_path, monkeypatch):
    """没进入项目时保持原行为：不补根、走进程 cwd。"""
    (tmp_path / "project_profiles.json").write_text(
        json.dumps({"projects": {}}), encoding="utf-8")
    (tmp_path / "project_session.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(ps, "_base_dir", lambda: tmp_path)
    assert ps.context()["root"] == ""
    assert ps.with_root("code_edit", {"path": "a.py"}) == {"path": "a.py"}
