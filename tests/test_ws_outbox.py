#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WebSocket 广播解耦回归（方案 B）。

背景：旧版 `_BroadcastWS.send_json` 对每条连接串行 `await safe_send_json`，
一条半开连接写满发送缓冲会卡住整轮任务（每条最长 5s）。现在投递只入队，
由每条连接自己的发送协程消费；队列满说明客户端严重滞后，直接判死。

被测类用 AST 抽出单独 exec（沿用 test_ws_send_timeout 的做法，不 import server，
避免拉起 FastAPI app 与事件循环）。
"""
import ast
import asyncio
import json
import logging
import time
from pathlib import Path

import pytest

BASE = Path(__file__).resolve().parents[1]
SRC = BASE / "server.py"


class _FakeWS:
    def __init__(self, hang: bool = False):
        self.hang = hang
        self.accepted = False
        self.closed = False
        self.sent = []

    async def accept(self):
        self.accepted = True

    async def send_json(self, data):
        if self.hang:
            await asyncio.sleep(30)
        self.sent.append(data)

    async def close(self):
        self.closed = True


async def _send_now(ws, data):
    await ws.send_json(data)
    return True


def _load_classes():
    tree = ast.parse(SRC.read_text(encoding="utf-8", errors="replace"))
    nodes = [n for n in tree.body
             if isinstance(n, ast.ClassDef) and n.name in ("_WSOutbox", "ConnectionManager")]
    if len(nodes) < 2:
        pytest.skip("server.py 的广播结构变了（契约需重审）")
    ns = {
        "asyncio": asyncio,
        "logger": logging.getLogger("test.ws.outbox"),
        "WebSocket": object,
        "List": list,
        "safe_send_json": _send_now,
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SRC), "exec"), ns)
    return ns["ConnectionManager"], ns["_WSOutbox"]


def test_enqueue_never_waits_for_hung_client():
    """投递只入队：半开连接仍在挂起时，enqueue 也必须立即返回。"""
    Manager, _Outbox = _load_classes()

    async def main():
        mgr = Manager()
        ws = _FakeWS(hang=True)
        await mgr.connect(ws)
        t0 = time.perf_counter()
        assert mgr.enqueue(ws, {"type": "tool_call_start"}) is True
        assert time.perf_counter() - t0 < 0.05
        mgr.disconnect(ws)
        assert ws not in mgr.active

    asyncio.run(main())


def test_queue_overflow_drops_hopeless_connection():
    """队列积压到上限：判死并踢出，不再无限吃内存。"""
    Manager, Outbox = _load_classes()
    Outbox.MAX_PENDING = 2

    async def main():
        mgr = Manager()
        ws = _FakeWS(hang=True)
        await mgr.connect(ws)
        assert mgr.enqueue(ws, {"n": 1}) is True
        assert mgr.enqueue(ws, {"n": 2}) is True
        assert mgr.enqueue(ws, {"n": 3}) is False
        assert ws not in mgr.active
        mgr.disconnect(ws)

    asyncio.run(main())


def test_normal_delivery_keeps_order():
    Manager, _Outbox = _load_classes()

    async def main():
        mgr = Manager()
        ws = _FakeWS()
        await mgr.connect(ws)
        for i in range(3):
            assert mgr.enqueue(ws, {"n": i}) is True
        for _ in range(5):
            await asyncio.sleep(0)   # 让出发送协程
        mgr.disconnect(ws)
        assert ws.sent == [{"n": 0}, {"n": 1}, {"n": 2}]

    asyncio.run(main())


def test_result_preview_is_400_chars_and_keeps_protocol_summary():
    """普通结果只推前 400 字符；协议类 JSON 仍转成一句话摘要。"""
    tree = ast.parse(SRC.read_text(encoding="utf-8", errors="replace"))
    node = next((n for n in tree.body
                 if isinstance(n, ast.FunctionDef) and n.name == "_tool_result_preview"), None)
    if node is None:
        pytest.skip("_tool_result_preview 结构变了")
    ns = {"json": json, "_TOOL_RESULT_PREVIEW_CHARS": 400}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(SRC), "exec"), ns)
    preview = ns["_tool_result_preview"]

    assert len(preview("x" * 1000)) == 400
    assert preview("短结果") == "短结果"
    summary = preview(json.dumps({"__screen_command__": True, "tool": "click", "args": {"x": 1}}))
    assert summary.startswith("已执行屏幕命令")


def test_ws_disconnect_errors_are_normalized():
    tree = ast.parse(SRC.read_text(encoding="utf-8", errors="replace"))
    node = next((n for n in tree.body
                 if isinstance(n, ast.FunctionDef) and n.name == "_is_ws_disconnect_error"), None)
    assert node is not None
    ns = {}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(SRC), "exec"), ns)
    classify = ns["_is_ws_disconnect_error"]
    assert classify(RuntimeError('Cannot call "send" once a close message has been sent.'))
    assert classify(RuntimeError("Unexpected ASGI message 'websocket.send' after response"))
    assert classify(ConnectionResetError())
    assert not classify(RuntimeError("serialization exploded"))


def test_client_disconnect_does_not_log_warning(caplog):
    """刷新/切后台导致的 RuntimeError 只静默踢连接，不伪装成后台故障。"""
    tree = ast.parse(SRC.read_text(encoding="utf-8", errors="replace"))
    nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
             and n.name in ("_is_ws_disconnect_error", "safe_send_json")]
    assert len(nodes) == 2
    logger = logging.getLogger("test.ws.send.disconnect")
    caught = []

    class _State:
        CONNECTED = 1

    class _Manager:
        def disconnect(self, _ws):
            caught.append("disconnect")

    class _WS:
        client_state = 1

        async def send_json(self, _data):
            raise RuntimeError("Unexpected ASGI message 'websocket.send' after close")

    ns = {
        "asyncio": asyncio,
        "logger": logger,
        "manager": _Manager(),
        "WebSocketState": _State,
        "WebSocket": object,
        "_WS_SEND_TIMEOUT": 0.1,
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SRC), "exec"), ns)

    with caplog.at_level(logging.DEBUG, logger=logger.name):
        assert asyncio.run(ns["safe_send_json"](_WS(), {"type": "turn_text_done"})) is False
    assert caught == ["disconnect"]
    assert not [r for r in caplog.records
                if r.levelno >= logging.WARNING and r.name == logger.name]
