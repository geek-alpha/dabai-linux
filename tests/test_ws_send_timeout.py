#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WebSocket 广播不被半开死连接拖死的回归契约（2026-10-04）。

用户反馈：手机切屏久了聊天框卡住、后台工作流状态不更新，要手动刷新网页。

根因两层：
  1. 前端：切后台后 ws 半开（readyState 仍 OPEN、onclose 不触发、pong 不回），
     只靠 send 抛异常判不出死连接 → 已在 09_websocket.ts 加看门狗 + 回前台自愈。
  2. 服务端：_BroadcastWS.send_json 是串行 await 逐个连接投递，半开连接写满
     TCP 发送缓冲后 send_json 会一直挂住 —— 一条死连接足以让**后面所有连接**
     都收不到广播。表现就是任务大屏/聊天框全不更新。

契约（safe_send_json）：
  1. 正常连接：立即投递，返回 True，不动 active 列表
  2. 挂住的连接：超时即判死 → 返回 False + 踢出 manager + 主动 close
  3. 已断开连接 / ws=None：静默跳过，不发送也不抛
  4. 超时判定不能吃掉正常异常分支（TimeoutError 是 Exception 子类，分支顺序有意义）

被测函数用 AST 抽出单独 exec（不 import server，避免拉起 FastAPI app 与事件循环）。
"""
import ast
import asyncio
from pathlib import Path

import pytest

BASE = Path(__file__).resolve().parents[1]


class _FakeState:
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"


class _FakeLogger:
    def __init__(self):
        self.warnings = []
        self.debugs = []

    def warning(self, *a, **kw):
        self.warnings.append(a)

    def debug(self, *a, **kw):
        self.debugs.append(a)


class _FakeManager:
    def __init__(self):
        self.dropped = []

    def disconnect(self, ws):
        self.dropped.append(ws)


class _FakeWS:
    def __init__(self, state="connected", hang=False, fail=None):
        self.client_state = state
        self._hang = hang
        self._fail = fail
        self.sent = []
        self.closed = False

    async def send_json(self, data):
        if self._fail:
            raise self._fail
        if self._hang:
            await asyncio.sleep(30)  # 模拟半开连接：永远写不出去
        self.sent.append(data)

    async def close(self):
        self.closed = True


def _load(timeout=0.05):
    src = (BASE / "server.py").read_text(encoding="utf-8", errors="replace")
    tree = ast.parse(src)
    nodes = []
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in (
                "_is_ws_disconnect_error", "safe_send_json"):
            nodes.append(n)
    if len(nodes) != 2:
        pytest.skip("server.py 里 safe_send_json 结构变了（契约需重审）")
    manager = _FakeManager()
    logger = _FakeLogger()
    ns = {
        "asyncio": asyncio,
        "WebSocketState": _FakeState,
        "WebSocket": object,  # 仅为求值函数注解，运行时用不到
        "logger": logger,
        "manager": manager,
        "_WS_SEND_TIMEOUT": timeout,
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(BASE / "server.py"), "exec"), ns)
    return ns["safe_send_json"], manager, logger


def test_normal_send_ok():
    send, manager, logger = _load()
    ws = _FakeWS()
    assert asyncio.run(send(ws, {"type": "stream_text", "text": "hi"})) is True
    assert ws.sent == [{"type": "stream_text", "text": "hi"}]
    assert manager.dropped == []
    assert logger.warnings == []


def test_hung_connection_is_dropped_not_blocking():
    """半开连接：超时判死并踢出，返回值是 False 而不是抛异常。"""
    send, manager, logger = _load(timeout=0.05)
    ws = _FakeWS(hang=True)
    ok = asyncio.run(send(ws, {"type": "task_event"}))
    assert ok is False
    assert manager.dropped == [ws]
    assert ws.closed is True
    assert logger.warnings, "判死连接必须留日志，否则线上无从排查"


def test_disconnected_state_skipped_silently():
    send, manager, logger = _load()
    ws = _FakeWS(state="disconnected")
    assert asyncio.run(send(ws, {"type": "pong"})) is False
    assert ws.sent == []
    assert manager.dropped == []
    assert logger.warnings == []


def test_none_ws_skipped_silently():
    send, manager, logger = _load()
    assert asyncio.run(send(None, {"type": "pong"})) is False
    assert manager.dropped == []
    assert logger.warnings == []


def test_send_after_close_is_dropped_without_warning_spam():
    """连接刚断时 send 会抛 RuntimeError：踢掉连接，但按正常生命周期静默处理。"""
    send, manager, logger = _load()
    ws = _FakeWS(fail=RuntimeError("cannot call send once close"))
    assert asyncio.run(send(ws, {"type": "pong"})) is False
    assert manager.dropped == [ws]
    assert logger.warnings == []
    assert logger.debugs
