# -*- coding: utf-8 -*-
"""多端并行：设备维度的 token + 执行槽。

为什么需要这组用例：
单端时代「一个账号 = 一条对话线」，活跃对话轮按 uid 单槽注册。多端并行时这个
单槽就是硬阻塞 —— 电脑上发一句话，会把手机上正在跑的任务掐掉（_cancel_active_turn
按 uid 命中同一个槽）。改法是槽位带上设备标识（uid@设备），本文件钉住三条不变量：

1. 设备标识进签名的 token，改不动、伪造不了，且**不影响老凭证**（升级即掉线是事故）；
2. 不同设备是两个槽，取消一个不波及另一个（这就是"并行"的定义）；
3. 没有设备标识时槽位等于 uid —— 局域网直连/CLI/脚本的老行为一个字节都不变。
"""
import time

import pytest

import auth_core


# ---------- token 形态 ----------

@pytest.fixture()
def uid():
    """真实存在的账号（make_token 要读用户表拿口令版本号）。"""
    users = auth_core._load_users()["users"]
    if not users:
        pytest.skip("本机没有账号，跳过 token 用例")
    return next(iter(users))


def test_带设备签发的token能解析出设备(uid):
    tok = auth_core.make_token(uid, device="phone-01")
    assert tok.count(".") == 4
    assert auth_core.verify_token_ex(tok) == (uid, "phone-01")


def test_老四段token仍然有效且设备为空(uid):
    tok = auth_core.make_token(uid)
    assert tok.count(".") == 3
    assert auth_core.verify_token_ex(tok) == (uid, "")
    assert auth_core.verify_token(tok) == uid


def test_设备标识含点号被丢弃(uid):
    """点号是 token 的分段符：放进去就能把签名解析骗成别的形态，必须挡在门外。"""
    tok = auth_core.make_token(uid, device="a.b")
    assert tok.count(".") == 3
    assert auth_core.verify_token_ex(tok) == (uid, "")


def test_改掉设备段签名即失效(uid):
    tok = auth_core.make_token(uid, device="phone-01")
    parts = tok.split(".")
    parts[3] = "pc-02"
    assert auth_core.verify_token_ex(".".join(parts)) is None


def test_过期token无效(uid):
    assert auth_core.verify_token_ex(auth_core.make_token(uid, ttl=-5)) is None


# ---------- 执行槽 ----------

class _FakeTask:
    def __init__(self):
        self.cancel_calls = 0
        self._cb = None

    def done(self):
        return False

    def cancel(self):
        self.cancel_calls += 1

    def add_done_callback(self, cb):
        self._cb = cb


class _FakeState:
    def __init__(self, uid, device=""):
        self.user_id = uid
        self.device = device
        self.slot = ""


def test_无设备时槽位等于uid():
    import server
    assert server._slot_key("u_x", "") == "u_x"
    assert server._slot_key("u_x", "a.b") == "u_x"  # 非法设备标识 = 没有设备
    assert server._slot_key("u_x", "phone") == "u_x@phone"
    st = server.WSState()
    st.user_id = "u_x"
    assert server._slot_of_state(st) == "u_x"


def test_两个端各跑各的轮取消一个不波及另一个():
    """这条就是"多端并行"的核心：手机按停止，电脑上正在跑的任务必须还在。"""
    import server
    try:
        a_task, b_task = _FakeTask(), _FakeTask()
        sa = _FakeState("u_x", "phone")
        sb = _FakeState("u_x", "pc")
        sa.slot = server._slot_key(sa.user_id, sa.device)
        sb.slot = server._slot_key(sb.user_id, sb.device)

        server._register_active_turn(a_task, "sid-a", sa, "任务A", False)
        server._register_active_turn(b_task, "sid-b", sb, "任务B", False)

        assert set(server._ACTIVE_TURNS) == {"u_x@phone", "u_x@pc"}
        assert server._turn_is_alive("u_x@pc") is True

        assert server._cancel_active_turn("u_x@phone") is True
        assert a_task.cancel_calls == 1
        assert b_task.cancel_calls == 0
        assert server._turn_is_alive("u_x@pc") is True
    finally:
        server._ACTIVE_TURNS.clear()


def test_同一端的新轮取代旧轮():
    """同一个端里再发一句话，仍然按老规矩取代自己那一轮（不打穿单端语义）。"""
    import server
    try:
        old, new = _FakeTask(), _FakeTask()
        st = _FakeState("u_x", "phone")
        st.slot = server._slot_key(st.user_id, st.device)
        server._register_active_turn(old, "sid-1", st, "第一句", False)
        server._register_active_turn(new, "sid-2", st, "第二句", False)
        assert server._ACTIVE_TURNS["u_x@phone"].session_id == "sid-2"
    finally:
        server._ACTIVE_TURNS.clear()


def test_设备标识进槽位不污染用户身份():
    """槽位是执行维度，身份仍是 uid：记忆/权限/配额必须继续认 uid。"""
    import server
    st = _FakeState("u_8537deeb", "phone")
    st.slot = server._slot_key(st.user_id, st.device)
    assert st.user_id == "u_8537deeb"
    assert st.slot != st.user_id


# ---------- Agent 实例池（按端隔离 + 回收） ----------

class _FakeAgent:
    """真 AIAgent.initialize() 要加载记忆和全套工具，测一次几十秒——这里只验池子逻辑。"""

    def __init__(self, user_id="default"):
        self.user_id = user_id
        self.shutdown_calls = 0

    async def initialize(self):
        return None

    async def shutdown(self):
        self.shutdown_calls += 1


@pytest.fixture()
def pool(monkeypatch):
    import asyncio

    import server
    from collections import OrderedDict

    monkeypatch.setattr(server, "AIAgent", _FakeAgent)
    monkeypatch.setattr(server, "_shared_agents", OrderedDict())
    monkeypatch.setattr(server, "_agent_lock", asyncio.Lock())
    return server


def test_不同端各拿一个Agent实例(pool):
    """多端并行跑任务时 agent.memory.session_id 是实例级状态，共用一份会串线。"""
    import asyncio

    a = asyncio.run(pool.get_shared_agent("u_x", slot="u_x@phone"))
    b = asyncio.run(pool.get_shared_agent("u_x", slot="u_x@pc"))
    assert a is not b
    assert a.user_id == b.user_id == "u_x", "实例按端分，记忆/权限仍按真账号"


def test_同一端反复取拿到同一个实例(pool):
    import asyncio

    a1 = asyncio.run(pool.get_shared_agent("u_x", slot="u_x@phone"))
    a2 = asyncio.run(pool.get_shared_agent("u_x", slot="u_x@phone"))
    assert a1 is a2


def test_不传slot退回账号级共用(pool):
    """会话管理、CLI/脚本调用不传 slot —— 老行为一个字节都不变。"""
    import asyncio

    a1 = asyncio.run(pool.get_shared_agent("u_x"))
    a2 = asyncio.run(pool.get_shared_agent("u_x"))
    assert a1 is a2
    assert list(pool._shared_agents) == ["u_x"]


def test_超过池上限回收最久未用的空闲实例(pool, monkeypatch):
    import asyncio

    monkeypatch.setattr(pool, "_agent_pool_max", lambda: 2)
    a = asyncio.run(pool.get_shared_agent("u_x", slot="u_x@a"))
    asyncio.run(pool.get_shared_agent("u_x", slot="u_x@b"))
    asyncio.run(pool.get_shared_agent("u_x", slot="u_x@c"))

    assert len(pool._shared_agents) == 2
    assert "u_x@a" not in pool._shared_agents, "最久未用的那个该被回收"
    assert a.shutdown_calls == 1, "回收要调 shutdown 放掉记忆/工具资源"
    assert "u_x@c" in pool._shared_agents, "刚建的那个不能被自己挤掉"


def test_正在跑任务的端不回收(pool, monkeypatch):
    """全在忙时宁可暂时超限，也不能掐掉正在跑的任务。"""
    import asyncio

    monkeypatch.setattr(pool, "_agent_pool_max", lambda: 1)
    asyncio.run(pool.get_shared_agent("u_x", slot="u_x@busy"))
    monkeypatch.setattr(pool, "_turn_is_alive", lambda slot="": slot == "u_x@busy")
    asyncio.run(pool.get_shared_agent("u_x", slot="u_x@idle"))

    assert len(pool._shared_agents) == 2
