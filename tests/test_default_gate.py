# -*- coding: utf-8 -*-
"""默认证据门：成功必须有产出证据，声明式成功不算。

背景（2026-11-25 实测）：流程引擎里「步骤成功」的判据是「函数返回了」，于是
`'tail' 不是内部或外部命令`、`dir 不存在路径`、LLM 返回空串，全都带着一个正常字符串
回来并被标成 succeeded。流程一路全绿，产出是垃圾，下游还把它当事实继续推理。

这类失败比崩溃危险：崩溃会被发现，假绿灯会被相信。所以判据要确定性、零成本、默认开启：
退出码是硬证据（N≠0 即失败），空输出不是失败证据（mkdir 成功时本来就无输出）。
"""
import asyncio
import pathlib
import time

import pytest

from harness.tasks import TaskSystem, _gate_result


class _Harness:
    def __init__(self, base):
        self.base_dir = pathlib.Path(base)


# ---------- 门本身：确定性判据 ----------

@pytest.mark.parametrize("result,why", [
    (None, "None 没有产出"),
    ("", "空串没有产出"),
    ("   \n\t ", "纯空白没有产出"),
    ("$ tail x\n[exit=255]\n'tail' 不是内部或外部命令", "退出码非零"),
    ("[exit=1]", "退出码非零，即使没有正文"),
    ("[exit=-9]", "负退出码同样是失败"),
    ("'tail' 不是内部或外部命令，也不是可运行的程序", "命令不存在"),
    ("bash: foo: command not found", "命令不存在（unix）"),
    ("系统找不到指定的路径。", "路径不存在"),
    ("cat: a.txt: No such file or directory", "路径不存在（unix）"),
    ("Traceback (most recent call last):\n  File x", "未捕获异常渗进了返回值"),
])
def test_gate_blocks_false_green(result, why):
    assert _gate_result(result), f"假绿灯没被拦下：{why}"


@pytest.mark.parametrize("result,why", [
    ("[exit=0]\n", "退出码 0 是硬证据，mkdir 这类本来就没输出"),
    ("[exit=0]\n(无输出)", "同上"),
    ("未找到匹配（root=X）", "搜不到是合法信息，不是失败"),
    ("✅ 匹配 3 处", "正常产出"),
    ("NO_DATA", "语义层的事交给 expect，门不越权判内容"),
    ({"a": 1}, "结构化结果非空"),
    ([1, 2], "结构化结果非空"),
])
def test_gate_lets_legitimate_results_through(result, why):
    assert _gate_result(result) is None, f"误杀了合法结果：{why}"


# ---------- 端到端：门真的接在任务系统上 ----------

async def _wait(ts, tid, limit=30.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < limit:
        st = ts.status(tid)
        if st.get("state") in ("succeeded", "failed", "cancelled"):
            return st
        await asyncio.sleep(0.01)
    return ts.status(tid)


def _run_one_step(base, payload, *, gate=True):
    async def main():
        ts = TaskSystem(_Harness(base))
        ts._cfg["default_gate"] = gate
        ts.ensure_started()
        ts.register_handler("emit", lambda **kw: payload)
        tid = ts.submit_flow("gate", [
            {"id": "s1", "action": "handler", "handler": "emit"},
        ])
        return await _wait(ts, tid)

    return asyncio.run(main())


def test_step_with_nonzero_exit_fails(tmp_path):
    st = _run_one_step(tmp_path, "$ dir x\n[exit=1]\n系统找不到指定的路径。")
    assert st.get("state") == "failed", f"退出码非零却报成功：{st}"


def test_step_with_empty_result_fails(tmp_path):
    st = _run_one_step(tmp_path, "")
    assert st.get("state") == "failed", f"空产出却报成功：{st}"


def test_step_with_clean_output_succeeds(tmp_path):
    st = _run_one_step(tmp_path, "[exit=0]\nMAGIC_7391")
    assert st.get("state") == "succeeded", st


def test_gate_is_the_discriminator(tmp_path):
    """关掉门，同一条脏结果必须变绿——证明上面的红灯是门拦的，不是别的巧合。"""
    st = _run_one_step(tmp_path, "[exit=1]\n系统找不到指定的路径。", gate=False)
    assert st.get("state") == "succeeded", (
        "门关掉后本应回到旧的假绿灯行为，现在却没有——说明失败另有来源，"
        f"test_step_with_nonzero_exit_fails 测到的不是门：{st}")
