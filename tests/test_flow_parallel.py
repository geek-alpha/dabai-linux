# -*- coding: utf-8 -*-
"""流程内并行的闸门：llm 步骤不该和 tool 步骤挤同一道门。

背景（2026-11-25 实测）：flow 的每个 step 是一个子任务，丢进队列由固定数量的
worker 消费。原来的配置下所有步骤共用 `flows` 队列（workers=4），于是：

  · 8 个互相无依赖的 llm 步骤同时就绪 → 峰值并发只有 4，耗时 1.03s（全并行只要 0.53s）
  · 4 个 llm（各 1.0s）+ 1 个 0.05s 的 tool 同时就绪 → tool 被堵到 1.01s 才开跑

根因是两种资源性质被同一道闸门管：llm 步骤全程在等网络（不占 CPU/磁盘），
tool 步骤才占本地资源。修法是把 llm 步骤路由到独立队列 `flows_llm`（workers=10），
`llm_queue` 置空即回退旧行为。

本测试锁三条：并行宽度不再被 4 截断、快支线不被慢总线堵、回退开关真的能回退。
"""
import asyncio
import pathlib
import time

from harness.tasks import TaskSystem


class _Harness:
    def __init__(self, base):
        self.base_dir = pathlib.Path(base)


async def _wait(ts, tid, limit=30.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < limit:
        st = ts.status(tid)
        if st.get("state") in ("succeeded", "failed", "cancelled"):
            return st
        await asyncio.sleep(0.01)
    return ts.status(tid)


def _peak_concurrency(base, n, sleep_s, disable_split=False):
    """跑 n 个无依赖 llm 步骤，返回 (峰值并发, 总耗时, 状态)。"""

    async def main():
        ts = TaskSystem(_Harness(base))
        if disable_split:
            ts._cfg["llm_queue"] = ""
        ts.ensure_started()
        peak = {"now": 0, "max": 0}

        async def llm(system, prompt, max_tokens=800):
            peak["now"] += 1
            peak["max"] = max(peak["max"], peak["now"])
            await asyncio.sleep(sleep_s)
            peak["now"] -= 1
            return "ok"

        ts.set_llm_executor(llm)
        steps = [{"id": f"s{i}", "action": "llm", "prompt": "x"} for i in range(n)]
        t0 = time.monotonic()
        st = await _wait(ts, ts.submit_flow("peak", steps))
        return peak["max"], time.monotonic() - t0, st.get("state"), ts

    return asyncio.run(main())


def test_llm步骤并行宽度不被flows队列截断(tmp_path):
    """8 个就绪 llm 步骤应能全部同时跑（旧行为被卡在 4）。"""
    peak, wall, state, ts = _peak_concurrency(tmp_path / "split", n=8, sleep_s=0.3)
    assert state == "succeeded"
    assert peak >= 6, f"峰值并发只有 {peak}：llm 步骤又被和 tool 挤到同一道闸门了"
    # 墙钟用同负载对照，不用固定 0.6s：24 路 xdist 满载时，光是调度开销就能把 8 个
    # 0.3s 步骤推到 0.7s+，固定阈值会随机器负载漂而假失败（2026-12-07 发布流水线实测）。
    # 回退模式（4 worker）在同一负载下必然跑两批，并行真生效就该明显比它快。
    _p2, wall_serial, state2, _ts2 = _peak_concurrency(
        tmp_path / "ctrl", n=8, sleep_s=0.3, disable_split=True)
    assert state2 == "succeeded"
    assert wall < wall_serial * 0.9, (
        f"耗时 {wall:.2f}s 对比同负载回退模式 {wall_serial:.2f}s：并行没生效")


def test_快tool步骤不被长llm步骤堵(tmp_path):
    """总线（长 llm）不得饿死支线（快 tool）。"""

    async def main():
        ts = TaskSystem(_Harness(tmp_path))
        ts.ensure_started()
        t0 = time.monotonic()
        started = {}

        def fast_tool():
            started["at"] = time.monotonic() - t0
            return "tool-ok"

        ts.register_handler("probe_fast", fast_tool)

        async def llm(system, prompt, max_tokens=800):
            await asyncio.sleep(0.8)
            return "ok"

        ts.set_llm_executor(llm)
        steps = [{"id": f"l{i}", "action": "llm", "prompt": "x"} for i in range(4)]
        steps.append({"id": "fast", "action": "handler", "handler": "probe_fast"})
        st = await _wait(ts, ts.submit_flow("mixed", steps))
        return started.get("at", -1.0), st.get("state"), time.monotonic() - t0

    delay, state, wall = asyncio.run(main())
    assert state == "succeeded"
    assert 0.0 <= delay < 0.3, (
        f"快速 tool 步骤等了 {delay:.2f}s 才开跑：说明它和长 llm 步骤抢同一批 worker")
    assert wall >= 0.75  # llm 确实各跑了 0.8s，没有被并发抵消成假象


def test_llm_queue置空回退旧行为(tmp_path):
    """回退开关必须真的回退——否则上面的测试对新旧行为都不敏感。"""
    peak, _wall, state, ts = _peak_concurrency(
        tmp_path, n=8, sleep_s=0.3, disable_split=True)
    limit = int(ts._cfg["queues"]["flows"]["workers"])
    assert state == "succeeded"
    assert peak <= limit, f"置空 llm_queue 后峰值并发仍为 {peak}（上限应为 {limit}）"
