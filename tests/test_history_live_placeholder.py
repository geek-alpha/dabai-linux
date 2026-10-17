#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""刷新网页后用户消息消失的回归契约（2026-10-04）。

用户反馈：刷新网页后，刚发出去的那句用户消息在对话栏里消失（再刷新又出现）。

根因：对话栏在刷新时用服务端下发的 history 重建（09_websocket.ts:385 清空重渲染），
而服务端那份内存镜像只在**轮末**才 append 一轮——_append_history_round 的 4 个调用点
全在收尾分支。于是「发完话、AI 还没回完就刷新」这一轮，镜像里根本没有用户消息。
另一条通道：轮末 full_text 为空（报错/被中断且没文本）时 _append_history_round 直接
return，这句用户消息此后每次刷新都缺，直到进程重启（重启才从 db 重新载入镜像）。

契约：
  1. 轮开始就写占位轮 {"user": ..., "ai": "", "_live": True}，且必须在 create_task 之前
  2. 轮末原地填充占位，不能留成「占位 + 正式」两条
  3. 空回复（ai 仍为空）时占位保留——用户说过的话不许因为 AI 没回就消失
  4. 普通轮（没有占位）行为不变：照常 append
  5. _live 是内部标记，不下发前端
  6. 空 ai 轮只发 user 消息，不发空 assistant（渠道会判非法参数）

被测函数用 AST 抽出单独 exec（不 import server，避免拉起 FastAPI app 与事件循环）。
"""
import ast
import re
from pathlib import Path

import pytest

BASE = Path(__file__).resolve().parents[1]
SERVER = BASE / "server.py"
AGENT = BASE / "agent.py"
UPLOADS = BASE / "data" / "uploads"

WANTED_FUNCS = {"_append_history_round", "_history_for_client", "_split_attach_block"}
WANTED_NAMES = {"_ATTACH_BLOCK_HEAD", "_IMG_LINE_RE", "_FILE_LINE_RE", "_CUT_TAIL_RE"}


def _load_server_funcs():
    src = SERVER.read_text(encoding="utf-8", errors="replace")
    tree = ast.parse(src)
    nodes = []
    for n in tree.body:
        if isinstance(n, ast.FunctionDef) and n.name in WANTED_FUNCS:
            nodes.append(n)
        elif isinstance(n, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id in WANTED_NAMES for t in n.targets):
            nodes.append(n)
    if len(nodes) != len(WANTED_FUNCS) + len(WANTED_NAMES):
        pytest.skip("server.py 里历史相关函数结构变了（契约需重审）")
    ns = {"Path": Path, "UPLOADS_DIR": UPLOADS, "re": re}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SERVER), "exec"), ns)
    return ns


@pytest.fixture(scope="module")
def api():
    return _load_server_funcs()


def _placeholder(text="你好，帮我看下这个报错"):
    return {"user": text, "ai": "", "_live": True}


# —— 契约 2/3/4：轮末填充与保留 ——

def test_placeholder_filled_in_place(api):
    """有回复：占位被原地填充，不能留成两条。"""
    hist = [_placeholder()]
    api["_append_history_round"](hist, "你好，帮我看下这个报错", "回复内容", False, True)
    assert hist == [{"user": "你好，帮我看下这个报错", "ai": "回复内容"}]


def test_placeholder_kept_when_reply_empty(api):
    """空回复：占位保留，用户消息不许消失。"""
    hist = [_placeholder()]
    api["_append_history_round"](hist, "你好，帮我看下这个报错", "", False, True)
    assert len(hist) == 1
    assert hist[0]["user"] == "你好，帮我看下这个报错"
    assert hist[0]["ai"] == ""


def test_plain_round_appends(api):
    """普通轮（没有占位）：照常 append。"""
    hist = [{"user": "上一轮", "ai": "上一轮回复"}]
    api["_append_history_round"](hist, "这一轮", "这一轮回复", False, True)
    assert len(hist) == 2
    assert hist[-1] == {"user": "这一轮", "ai": "这一轮回复"}


def test_placeholder_not_eaten_by_other_user_text(api):
    """占位属于另一句话时不能被吞掉：先补齐它，再追加新轮。"""
    hist = [_placeholder("第一句")]
    api["_append_history_round"](hist, "第二句", "第二句回复", False, True)
    assert len(hist) == 2
    assert hist[0] == {"user": "第一句", "ai": "", "_live": True}
    assert hist[1] == {"user": "第二句", "ai": "第二句回复"}


# —— 契约 5：内部标记不下发 ——

def test_live_marker_not_sent_to_client(api):
    hist = [_placeholder()]
    out = api["_history_for_client"](hist)
    assert out == [{"user": "你好，帮我看下这个报错", "ai": ""}]
    assert "_live" not in out[0]
    # 只读不改：镜像里那份不能被动过
    assert hist[0]["_live"] is True


# —— 契约 1：占位必须在轮开跑前写好 ——

def _kickoff_lines():
    tree = ast.parse(SERVER.read_text(encoding="utf-8", errors="replace"))
    for node in tree.body:
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_kickoff_response":
            append_line = task_line = None
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute):
                    if sub.func.attr == "append" and sub.args:
                        arg = sub.args[0]
                        if isinstance(arg, ast.Dict) and any(
                                isinstance(k, ast.Constant) and k.value == "_live"
                                for k in arg.keys):
                            append_line = sub.lineno
                    elif sub.func.attr == "create_task":
                        task_line = sub.lineno if task_line is None \
                            else min(task_line, sub.lineno)
            return append_line, task_line
    return None, None


def test_placeholder_written_before_turn_starts():
    append_line, task_line = _kickoff_lines()
    assert append_line is not None, "_kickoff_response 里找不到占位轮写入"
    assert task_line is not None, "_kickoff_response 里找不到 create_task"
    assert append_line < task_line, "占位轮必须在轮开跑前写入，否则刷新仍会丢"


# —— 契约 6：空 ai 轮不许发空 assistant ——

def _is_assistant_append(node):
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
        return False
    if node.func.attr != "append" or not node.args:
        return False
    arg = node.args[0]
    if not isinstance(arg, ast.Dict):
        return False
    return any(isinstance(k, ast.Constant) and k.value == "role"
               and isinstance(v, ast.Constant) and v.value == "assistant"
               for k, v in zip(arg.keys, arg.values))


def test_no_unconditional_empty_assistant_message():
    tree = ast.parse(AGENT.read_text(encoding="utf-8", errors="replace"))
    guarded = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.If):
            for sub in ast.walk(node):
                if _is_assistant_append(sub):
                    guarded.add(sub.lineno)
    bad = [n.lineno for n in ast.walk(tree)
           if _is_assistant_append(n) and n.lineno not in guarded]
    assert not bad, f"这些行无条件追加 assistant 消息（空内容会被渠道判非法参数）：{bad}"
