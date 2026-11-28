"""任务执行上下文（harness/task_context.py）验收测试。

判据来自方案 P1：单测覆盖「开-推-读-关」全链路 + 注入摘要硬上限 + 降级不炸。
每个用例都用临时目录钉根（reset_root），绝不碰真实账本。
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness import task_context as tc  # noqa: E402


@pytest.fixture()
def root(tmp_path):
    tc.reset_root(str(tmp_path))
    yield tmp_path
    tc.reset_root("")


def _open(**kw):
    args = {"goal": "把报价导出成 CSV", "acceptance": ["CSV 含 42 个 SKU 真实报价"],
            "steps": ["接真实渠道", "落 CSV"]}
    args.update(kw)
    return tc._do_open(args)


def test_open_requires_acceptance(root):
    """没验收判据就开工 → 拒绝，且说清为什么（判据是收单的唯一闸门）。"""
    out = tc._do_open({"goal": "随便做点啥"})
    assert "acceptance" in out
    assert tc.current_task() is None


def test_open_creates_open_task_and_digest(root):
    out = _open()
    assert "已开工" in out
    task = tc.current_task()
    assert task and task["status"] == "open"
    assert task["id"].startswith("t")
    assert len(task["acceptance"]) == 1 and len(task["steps"]) == 2
    d = tc.header_digest()
    assert task["id"] in d and "0%" in d


def test_digest_hard_cap(root):
    """摘要硬上限 300 字符：长目标+多步骤也不许膨胀（每轮都重发）。"""
    _open(title="很长的标题" * 20, goal="目标" * 200,
          acceptance=["判据%d" % i for i in range(12)],
          steps=["步骤%d" % i for i in range(30)],
          questions=["未决问题" * 20])
    d = tc.header_digest()
    assert 0 < len(d) <= tc.DIGEST_CAP, len(d)


def test_single_in_progress_enforced(root):
    _open()
    assert "进行中" in tc._do_step({"index": 1, "status": "in_progress"})
    out = tc._do_step({"index": 2, "status": "in_progress"})
    assert "先把它标 completed" in out
    assert tc.current_task()["steps"][1]["status"] == "pending"


def test_accept_evidence_required(root):
    _open()
    out = tc._do_step({"accept": 1})
    assert "evidence" in out
    out = tc._do_step({"accept": 1, "evidence": "shell_run: 42 行 ✓"})
    assert "记证据 1 条" in out
    assert tc.current_task()["acceptance"][0]["evidence"] == ["shell_run: 42 行 ✓"]


def test_close_blocked_without_evidence(root):
    """收单闸门：判据没证据 + 步骤没走完 → 拒关，并逐条列出缺口。"""
    _open()
    out = tc._do_close({})
    assert "还不能关" in out
    assert "验收判据缺证据 1 条" in out
    assert "步骤没走完 2 步" in out
    assert tc.current_task()["status"] == "open"


def test_close_passes_after_evidence(root):
    _open(acceptance=["CSV 落盘且行数对"], steps=["接渠道"])
    tc._do_step({"index": 1, "status": "in_progress"})
    tc._do_step({"index": 1, "status": "completed", "evidence": "shell_run: wc -l = 43"})
    tc._do_step({"accept": 1, "evidence": "data/quotes.csv:1-43"})
    out = tc._do_close({})
    assert "验收通过" in out
    assert tc.current_task() is None          # 关单后不再是活动任务
    assert tc.list_tasks("done")


def test_force_close_leaves_trace(root):
    _open()
    out = tc._do_close({"force": True})
    assert "强行关闭" in out
    done = tc.list_tasks("done")[0]
    assert done["forced"] is True


def test_corrupt_file_degrades(root):
    """坏文件不许炸主路径：读到损坏 JSON 就当没有任务。"""
    _open()
    tid = tc.current_task()["id"]
    with open(os.path.join(str(root), tid + ".json"), "w", encoding="utf-8") as f:
        f.write("{ 坏掉的 json")
    assert tc.current_task() is None
    assert tc.header_digest() == ""


def test_read_sections_and_artifact(root):
    _open()
    tid = tc.current_task()["id"]
    for sec in ("head", "goal", "steps", "acceptance", "log", "all"):
        assert tc._do_read({"section": sec}).strip()
    assert "未知 section" in tc._do_read({"section": "nope"})
    assert tc.record_artifact(tid, "data/quotes.csv", "42 SKU")
    assert "产物" in tc._do_read({"section": "head"})
    st = tc.stats()
    assert st["open"] == 1 and st["current"] == tid and st["digest_len"] <= tc.DIGEST_CAP


def test_handlers_registered():
    """四个工具必须都在 HANDLERS 里（skills/tasks/skill.py 照这个名字注册）。"""
    assert set(tc.HANDLERS) == {"task_open", "task_step", "task_read", "task_close"}
    assert json.dumps(tc.stats(), default=str)   # stats 可序列化（自检/审计用）


def test_spill_goes_into_task_dir(root, tmp_path, monkeypatch):
    """P2：有活动任务时，工具结果原文归到 <任务>/spill/，并登记指针+预览+字符数。"""
    import memory
    global_dir = tmp_path / "global_spill"
    monkeypatch.setattr(memory, "_TOOL_SPILL_DIR", global_dir)
    _open()
    tid = tc.current_task()["id"]
    body = "x" * 500
    path = memory._spill_tool_text(body, "shell_run")
    assert path, "落盘失败"
    assert os.path.dirname(path) == os.path.join(str(root), tid, "spill")
    assert os.path.exists(path)
    task = tc.current_task()
    assert len(task["spills"]) == 1 and task["spills"][0]["tool"] == "shell_run"
    assert task["budget"]["spill_chars"] == 500
    out = tc._do_read({"section": "spill"})
    assert "shell_run" in out and os.path.basename(path) in out


def test_spill_falls_back_to_global_without_task(root, tmp_path, monkeypatch):
    """没有活动任务时行为不变：仍落全局目录（不许因为新版而改变旧路径）。"""
    import memory
    global_dir = tmp_path / "global_spill"
    monkeypatch.setattr(memory, "_TOOL_SPILL_DIR", global_dir)
    path = memory._spill_tool_text("y" * 300, "code_read")
    assert path and os.path.dirname(path) == str(global_dir)
    assert os.path.exists(path)


# ---------------------------------------------------------------- P1/P2：交接与依赖

def test_step_deps_gate_order(root):
    """依赖没完成的步骤不许开工/收尾——DAG 顺序要由账本兜住。"""
    tc._do_open({"goal": "g", "acceptance": ["a"],
                 "steps": ["底层", {"step": "上层", "depends_on": [1]}]})
    out = tc._do_step({"index": 2, "status": "in_progress"})
    assert "依赖第 1 步" in out
    tc._do_step({"index": 1, "status": "in_progress"})
    tc._do_step({"index": 1, "status": "completed"})
    assert "进行中" in tc._do_step({"index": 2, "status": "in_progress"})


def test_ready_steps_and_parallel_digest(root):
    """无依赖的步骤要能被标成「可并行」，否则任务级并行永远打不开。"""
    tc._do_open({"goal": "g", "acceptance": ["a"],
                 "steps": [{"step": "A"}, {"step": "B"},
                           {"step": "C", "depends_on": [1]}]})
    task = tc.current_task()
    assert [i for i, _ in tc.ready_steps(task)] == [1, 2]
    assert "可并行" in tc.header_digest()


def test_step_dep_cycle_rejected(root):
    out = tc._do_open({"goal": "g", "acceptance": ["a"],
                       "steps": [{"step": "A", "depends_on": [2]},
                                 {"step": "B", "depends_on": [1]}]})
    assert "成环" in out
    assert tc.current_task() is None


def test_digest_next_step_when_idle(root):
    tc._do_open({"goal": "g", "acceptance": ["a"],
                 "steps": [{"step": "A"}, {"step": "B", "depends_on": [1]}]})
    assert "下一步" in tc.header_digest()


def test_hold_reason_survives_and_clears(root):
    """「为什么停下」要跨会话可见；一旦真推进就该清掉，不能一直挂着。"""
    tid = tc.auto_open("把报价导出成 CSV")
    assert tc.auto_hold(tid, "验证未通过且自动返工未收敛")
    assert "待续" in tc.header_digest()
    assert "待续原因" in tc._do_read({"section": "head"})
    tc._do_step({"id": tid, "accept": 1, "evidence": "shell_run: ok"})
    assert "待续" not in tc.header_digest()


# ---------------------------------------------------------------- 项目契约：验收命令 + 目录/接口约定

def test_open_records_verify_and_layout(root):
    out = _open(verify="pytest -q tests/",
                layout="src/store.py：数据层\nsrc/api.py：接口，返回 dict")
    task = tc.current_task()
    assert task["verify"] == "pytest -q tests/"
    assert "src/api.py" in task["layout"]
    assert "验收命令" in out and "目录/接口约定已记录" in out
    # 有验收命令就不再每轮催
    assert "缺验收命令" not in tc.header_digest()
    head = tc._do_read({"section": "head"})
    assert "pytest -q" in head and "src/store.py" in head


def test_digest_nags_missing_verify_on_multistep(root):
    """多步任务却没有可执行验收命令 → 每轮摘要提醒，直到补上。"""
    _open(steps=["一", "二", "三"])
    assert "缺验收命令" in tc.header_digest()


def test_step_can_backfill_verify_and_layout(root):
    """闸门/摘要提示后可直接补写，不必重开任务。"""
    _open(steps=["一", "二", "三"])
    out = tc._do_step({"verify": "npm test", "layout": "src/ 放源码"})
    assert "验收命令已更新" in out and "目录/接口约定已更新" in out
    task = tc.current_task()
    assert task["verify"] == "npm test" and task["layout"] == "src/ 放源码"
    assert "缺验收命令" not in tc.header_digest()

