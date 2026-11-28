# -*- coding: utf-8 -*-
"""模板引用即依赖：{{x.result}} 必须自动补 deps。

背景（2026-11-25 实测 t000001-a958bd）：三步流程里 llm 步骤的 prompt 写了
{{scan.result}}/{{read.result}}，但没显式声明 deps。引擎只认 deps，于是三步被
判定为互相无依赖、并行派发；而模板解析发生在「派发那一刻」（流程主循环注释：
依赖结果已就绪），llm 步骤开跑时 scan/read 还没产出，states[sid]["result"] 是
None → json.dumps(None) 得到字符串 "null" 静默注入。

结果是流程 state=succeeded、三步全绿，产出却是「材料为空（两处均为 null）」。
这是最坏的一类失败：不报错、不重试、结果是垃圾。

判据：读谁的结果，谁就必须先完成——引用本身即依赖证据，不依赖人记得写 deps。
"""
import pathlib

from harness.tasks import TaskSystem


class _Harness:
    def __init__(self, base):
        self.base_dir = pathlib.Path(base)


def _norm(base, steps):
    ts = TaskSystem(_Harness(base))
    return {s["id"]: s for s in ts._norm_steps(steps)}


def test_reference_in_prompt_builds_dependency(tmp_path):
    got = _norm(tmp_path, [
        {"id": "scan", "action": "tool", "tool": "code_search", "args": {"query": "x"}},
        {"id": "sum", "action": "llm", "prompt": "总结 {{scan.result}}"},
    ])
    assert "scan" in got["sum"]["deps"]


def test_reference_in_nested_args_builds_dependency(tmp_path):
    got = _norm(tmp_path, [
        {"id": "read", "action": "tool", "tool": "code_read", "args": {"files": "a.py"}},
        {"id": "write", "action": "tool", "tool": "shell_run",
         "args": {"command": "echo {{read.result}}", "timeout": 10}},
    ])
    assert "read" in got["write"]["deps"]


def test_reference_in_batch_items_builds_dependency(tmp_path):
    got = _norm(tmp_path, [
        {"id": "q", "action": "llm", "prompt": "x"},
        {"id": "b", "action": "batch", "tool": "code_read",
         "items": [{"files": "{{q.result}}"}], "concurrency": 2},
    ])
    assert "q" in got["b"]["deps"]


def test_no_reference_stays_parallel(tmp_path):
    got = _norm(tmp_path, [
        {"id": "a", "action": "llm", "prompt": "无关内容"},
        {"id": "b", "action": "llm", "prompt": "也无关"},
    ])
    assert got["a"]["deps"] == []
    assert got["b"]["deps"] == []


def test_explicit_deps_not_duplicated(tmp_path):
    got = _norm(tmp_path, [
        {"id": "a", "action": "llm", "prompt": "x"},
        {"id": "b", "action": "llm", "prompt": "{{a.result}}", "deps": ["a"]},
    ])
    assert got["b"]["deps"].count("a") == 1


def test_self_reference_is_not_dependency(tmp_path):
    # 执行期读自身旧值没有意义，也不该因此把自己锁死
    got = _norm(tmp_path, [{"id": "s", "action": "llm", "prompt": "{{s.result}}"}])
    assert got["s"]["deps"] == []


def test_unknown_reference_ignored(tmp_path):
    # 引用了不存在的步骤：模板层原样保留（旧行为），但绝不能凭空造依赖
    got = _norm(tmp_path, [{"id": "s", "action": "llm", "prompt": "{{nope.result}}"}])
    assert got["s"]["deps"] == []


def test_mutual_reference_fails_loud(tmp_path):
    """互相引用必须报环，而不是静默并行后各自注入 null。"""
    import pytest

    from harness.tasks import TaskSystemError
    with pytest.raises(TaskSystemError):
        _norm(tmp_path, [
            {"id": "a", "action": "llm", "prompt": "{{b.result}}"},
            {"id": "b", "action": "llm", "prompt": "{{a.result}}"},
        ])


def test_llm_step_sees_upstream_result_endtoend(tmp_path):
    """端到端：不写 deps，llm 步骤的 prompt 里必须是上游真实产出。

    这条是新旧行为的判别器：旧实现下两步并行，s2 拿到 states["s1"]["result"]=None，
    模板注入字符串 "null"，流程照样 succeeded —— 只有断言上游内容在 prompt 里才抓得到。
    """
    import asyncio
    import time

    async def _wait(ts, tid, limit=30.0):
        t0 = time.monotonic()
        while time.monotonic() - t0 < limit:
            st = ts.status(tid)
            if st.get("state") in ("succeeded", "failed", "cancelled"):
                return st
            await asyncio.sleep(0.01)
        return ts.status(tid)

    async def main():
        ts = TaskSystem(_Harness(tmp_path))
        ts.ensure_started()
        prompts = []

        async def llm(system, prompt, max_tokens=800):
            prompts.append(prompt)
            if "先产出" in prompt:
                return "上游真实产出-AAA"
            return "done"

        ts.set_llm_executor(llm)
        tid = ts.submit_flow("e2e", [
            {"id": "s1", "action": "llm", "prompt": "先产出"},
            {"id": "s2", "action": "llm", "prompt": "基于 {{s1.result}} 继续"},
        ])
        return await _wait(ts, tid), prompts

    st, prompts = asyncio.run(main())
    assert st.get("state") == "succeeded"
    downstream = [p for p in prompts if "基于" in p]
    assert downstream, f"第二步没跑：{prompts}"
    assert "上游真实产出-AAA" in downstream[0], (
        "上游结果没有注入下游 prompt——引用没被当成依赖，两步仍在并行：\n"
        + downstream[0][:400])
