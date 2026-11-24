# -*- coding: utf-8 -*-
"""流程台账（_ledger_*）与上下文上界（_flow_context）的验收测试。

改动的来由：llm 步骤的上下文原本把「每条已完成结果裁 300 字」塞进去（最多 8 条），
步骤越多越臃肿；而完成度判断全靠模型自评。对齐 LongHorizon-Harness（arXiv 2608.01964）
的 task-state 管理：状态显式外置、只用从环境返回里提炼的事实更新、上下文有硬上界。

判据：
  ① 台账落进父流程 action，按 ledger_cap 截断，并额外落一份人可读 JSON；
  ② 审计事实（校验器吐的 facts）优先于机械摘要，且消费后不残留在叶子 action 里；
  ③ llm 步骤上下文体积不随已完成步骤数增长；
  ④ 台账随 journal 序列化 —— 重启续跑不失忆；
  ⑤ flow_ledger=false 时行为退回旧路径（可一键关）。
"""
import asyncio
import json
import pathlib

import pytest

from harness.tasks import SUCCEEDED, Task, TaskSystem, TaskSystemError, _journal_action


class _FakeHarness:
    def __init__(self, base):
        self.base_dir = pathlib.Path(base)


@pytest.fixture()
def ts(tmp_path):
    return TaskSystem(_FakeHarness(tmp_path))


def _flow(t: TaskSystem, steps=("s1",), goal="导出报价 CSV") -> Task:
    act = {
        "kind": "flow",
        "goal": goal,
        "steps": [{"id": s, "action": "tool", "tool": "shell_run", "deps": []} for s in steps],
        "step_states": {s: {"state": SUCCEEDED, "attempts": 1,
                            "result": f"{s} 的原始产出 " + "x" * 400, "error": ""}
                        for s in steps},
    }
    job = Task("f1", "报价流程", "flow", act, queue="flows", priority=5, timeout=None,
               max_attempts=1, durable=True)
    t._tasks[job.id] = job
    return job


def _leaf(t: TaskSystem, job: Task, sid: str, act=None) -> Task:
    leaf = Task(f"{job.id}-{sid}", f"{job.name}·{sid}", "step",
                act or {"kind": "tool", "tool": "shell_run"},
                queue="flows", priority=5, timeout=None, max_attempts=1,
                durable=False, parent=job.id, step_key=sid)
    t._tasks[leaf.id] = leaf
    return leaf


# ---------- ① 台账写入 / 截断 / 落盘 ----------

def test_observe_appends_fact_and_persists(ts, tmp_path):
    job = _flow(ts)
    leaf = _leaf(ts, job, "s1")
    ts._ledger_observe(leaf, "数据已写入 data/quotes.csv")

    ledger = job.action["ledger"]
    assert len(ledger) == 1
    assert ledger[0]["s"] == "s1"
    assert "data/quotes.csv" in ledger[0]["f"]

    f = tmp_path / "flow_ledger" / "f1.json"
    assert f.exists(), "台账必须额外落一份人可读 JSON"
    saved = json.loads(f.read_text(encoding="utf-8"))
    assert saved["goal"] == "导出报价 CSV"
    assert saved["ledger"] == ledger


def test_ledger_cap_trims_oldest(ts):
    ts._cfg["ledger_cap"] = 5
    job = _flow(ts, steps=tuple(f"s{i}" for i in range(9)))
    for i in range(9):
        ts._ledger_observe(_leaf(ts, job, f"s{i}"), f"产出{i}")
    ledger = job.action["ledger"]
    assert len(ledger) == 5
    assert [e["s"] for e in ledger] == ["s4", "s5", "s6", "s7", "s8"]


def test_fact_never_exceeds_cap(ts):
    ts._cfg["ledger_fact_max"] = 40
    job = _flow(ts)
    ts._ledger_observe(_leaf(ts, job, "s1"), "长" * 2000)
    assert len(job.action["ledger"][0]["f"]) <= 40


def test_disabled_ledger_falls_back(ts):
    ts._cfg["flow_ledger"] = False
    job = _flow(ts)
    ts._ledger_observe(_leaf(ts, job, "s1"), "产出")
    assert not job.action.get("ledger")


# ---------- ② 审计事实优先，且不残留 ----------

def test_audit_facts_win_and_are_consumed(ts):
    job = _flow(ts)
    leaf = _leaf(ts, job, "s1")
    leaf.action["_audit_facts"] = ["data/quotes.csv 共 43 行", "exit_code=0"]
    ts._ledger_observe(leaf, "又长又啰嗦的原始输出" * 100)

    assert [e["f"] for e in job.action["ledger"]] == ["data/quotes.csv 共 43 行", "exit_code=0"]
    assert "_audit_facts" not in leaf.action, "事实必须被消费掉，不能残留导致重复记账"


def test_fact_from_dict_prefers_verifiable_keys(ts):
    fact = ts._fact_from_result({"tool": "read_file"},
                                {"path": "data/a.csv", "ok": True, "note": "y" * 500})
    assert "path=data/a.csv" in fact and "ok=true" in fact
    assert "note=" not in fact, "描述性字段不进事实，只要可复核的"
    assert len(fact) <= ts._cfg["ledger_fact_max"]


def test_verify_expect_surfaces_facts(ts):
    async def fake_llm(system, prompt, **kw):
        return '{"ok":true,"facts":["CSV 43 行","含 42 个 SKU"],"reason":"满足"}'

    ts._llm_executor = fake_llm
    job = _flow(ts)
    leaf = _leaf(ts, job, "s1")
    facts = asyncio.run(ts._verify_expect(leaf, "含全部 SKU 报价", "done"))
    assert facts == ["CSV 43 行", "含 42 个 SKU"]
    assert leaf.action["_audit_facts"] == facts


def test_verify_expect_failure_still_reports(ts):
    async def fake_llm(system, prompt, **kw):
        return '{"ok":false,"facts":["只有 3 行"],"reason":"行数不足"}'

    ts._llm_executor = fake_llm
    job = _flow(ts)
    leaf = _leaf(ts, job, "s1")
    with pytest.raises(TaskSystemError, match="行数不足"):
        asyncio.run(ts._verify_expect(leaf, "43 行", "3 行"))


# ---------- ③ 上下文体积不随步骤数增长 ----------

def test_flow_context_is_bounded(ts):
    def build(prefix, n):
        # _flow 固定建在 f1 上，这里换 id 避免两次构建互相覆盖；
        # 步骤 id 与事实内容均定长，否则差异来自内容位数而不是上下文膨胀，判据就不可靠
        job = _flow(ts, steps=tuple(f"{prefix}{i:04d}" for i in range(n)), goal="目标")
        ts._tasks.pop("f1", None)
        job.id = f"flow-{prefix}"
        ts._tasks[job.id] = job
        for i in range(n):
            ts._ledger_observe(_leaf(ts, job, f"{prefix}{i:04d}"), "同长度的可见事实" * 8)
        return job

    c40 = ts._flow_context(build("a", 40))
    c200 = ts._flow_context(build("b", 200))
    # 两者都已越过 ledger_ctx_max：长度必须持平，而不是随步骤数线性涨
    assert abs(len(c200) - len(c40)) < 20, (
        f"封顶后不得随步数增长：40 步 {len(c40)} 字 vs 200 步 {len(c200)} 字")
    assert "已归档" in c200, "被截掉的旧事实要显式告知，不能装作不存在"
    assert c200.count("- [b") == ts._cfg["ledger_ctx_max"]


def test_flow_context_keeps_goal_and_recent(ts):
    job = _flow(ts, steps=tuple(f"s{i}" for i in range(6)))
    for i in range(6):
        ts._ledger_observe(_leaf(ts, job, f"s{i}"), f"事实{i}")
    ctx = ts._flow_context(job)
    assert "导出报价 CSV" in ctx
    assert "【最近步骤原始产出】" in ctx
    assert ctx.count("的原始产出") <= ts._cfg["recent_result_max"]


# ---------- ④ 续跑：台账随 journal 序列化 ----------

def test_ledger_survives_journal(ts):
    job = _flow(ts)
    ts._ledger_observe(_leaf(ts, job, "s1"), "data/q.csv 43 行")
    rec = _journal_action(job.action)
    assert rec["ledger"] == job.action["ledger"]
    json.dumps(rec, ensure_ascii=False)  # 必须可 JSON 化，否则续跑静默丢台账
