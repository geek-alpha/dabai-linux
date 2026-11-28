#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""行号盲改闸门的端到端验证：走真实 _execute_tool_inner 链路。

单测证明闸门函数本身对，但那证明不了闸门「挂在正确的位置」。这里跑真链路：
  _execute_tool_inner → _gate_request → _blind_edit_gate → 拦截（不执行工具）
只有这条链通，磁盘上的文件才会在一次盲改后保持原样。

判据是可证伪的：如果钩子挂错位置或被短路，第一次调用就会把文件改掉。
"""
import asyncio
import importlib.util
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))


def _load_agent():
    spec = importlib.util.spec_from_file_location("_agent_e2e_gate", BASE / "agent.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _ensure_harness():
    """真链路要真工具：不加载技能，code_edit 会以「未知工具」返回，
    那条路径验的是路由失败，不是闸门契约。耗时约 2.5s，可接受。"""
    from harness import get_harness

    h = get_harness()
    h.ensure_loaded()
    assert h.tool_owner("code_edit"), "code_ops 没加载，后面验不到落盘"


def _mk(mod):
    _ensure_harness()
    a = mod.AIAgent.__new__(mod.AIAgent)
    a.user_id = "test_blind_gate"
    a._read_files = set()
    a._read_spans = {}
    a._blind_edits = 0
    a._blind_blocks = 0
    a._skill_last_used = {}
    # _execute_tool_inner 只把 _local_tool_names 里的名字路由出去，空集合一律「未知工具」
    a._local_tool_names = {"code_edit"}
    a._gate_request = _no_gate
    return a


async def _no_gate(tool_name, arguments):
    return None


def _target(tmp_path):
    p = tmp_path / "m.py"
    p.write_text("\n".join("line%d = %d" % (i, i) for i in range(1, 41)),
                 encoding="utf-8")
    return p


def test_e2e_blind_edit_does_not_touch_disk(tmp_path):
    mod = _load_agent()
    a = _mk(mod)
    p = _target(tmp_path)
    before = p.read_text(encoding="utf-8")
    args = {"file": str(p), "line_start": 10, "line_end": 12,
            "new": "REPLACED = 1"}
    out = asyncio.run(mod.AIAgent._execute_tool_inner(a, "code_edit", args))
    assert out.startswith("⛔ 未执行"), f"闸门没在真链路上拦住，实际返回：{out[:200]}"
    assert "line10 = 10" in out, "拦截必须递回真实现场，否则模型还得再读一次"
    assert p.read_text(encoding="utf-8") == before, "拦下来就绝不许落盘"
    assert a._blind_blocks == 1


def test_e2e_resend_after_block_actually_edits(tmp_path):
    """拦截→重发必须真的改成功，否则闸门只是把编辑能力堵死了。"""
    mod = _load_agent()
    a = _mk(mod)
    p = _target(tmp_path)
    args = {"file": str(p), "line_start": 10, "line_end": 12,
            "new": "REPLACED = 1"}
    first = asyncio.run(mod.AIAgent._execute_tool_inner(a, "code_edit", args))
    assert first.startswith("⛔ 未执行")
    second = asyncio.run(mod.AIAgent._execute_tool_inner(a, "code_edit", args))
    assert not second.startswith("⛔"), f"重发被再拦一次 = 死循环，实际：{second[:200]}"
    after = p.read_text(encoding="utf-8")
    assert "REPLACED = 1" in after, f"重发没生效，工具返回：{second[:400]}；文件：{after[:120]}"
    assert "line10 = 10" not in after
