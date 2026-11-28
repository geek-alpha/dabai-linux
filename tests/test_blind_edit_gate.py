#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""行号盲改硬闸门的契约。

背景（2026-11-25 实测）：437 轮里 blind_hints 播报了 236 次，blind_edits 仍然
249 次——两者几乎 1:1。事后提示没压住盲改，因为告得晚了：提示到达时那次替换
已经落盘。所以改成事前闸门，并且不只拒绝，把目标区间的真实内容一起递回去。

契约：
  1. 只有「行号模式 + 没读过」才拦。文本模式（old/new 逐字符匹配）自带保护，
     old 对不上工具就报错，改不到不存在的代码——拦它是纯浪费。
  2. 拦下来必须给出该处真实内容，只回一句「你没读过」等于让模型花两轮找现场。
  3. 拦截后登记该区间为已读：不登记则重发被再拦一次，闸门变成死循环。
  4. 拦不住就放行（文件读不了/自身异常），闸门绝不当故障源。
  5. `_blind_blocks` 与 `_blind_edits` 分开记：拦截后区间变成已读，只看
     `_blind_edits` 会把「闸门有效」读成「行为变好」。
"""
import importlib.util
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))


def _load_agent():
    spec = importlib.util.spec_from_file_location("_agent_blindgate", BASE / "agent.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Stub:
    """只带闸门需要的那几个字段，用未绑定方法调用。"""


def _mk():
    s = _Stub()
    s._read_files = set()
    s._read_spans = {}
    s._blind_edits = 0
    s._blind_blocks = 0
    s._edit_calls = 0
    s._inject_lines = 0
    s._comment_lines = 0
    s._placeholder_comments = 0
    s._blind_edit_note = None
    return s


def _target(tmp_path, lines=40):
    p = tmp_path / "m.py"
    p.write_text("\n".join("line%d = %d" % (i, i) for i in range(1, lines + 1)),
                 encoding="utf-8")
    return str(p)


# ---------- 契约 1：只有行号模式 + 没读过才拦 ----------

def test_blocks_line_mode_when_never_read(tmp_path):
    mod = _load_agent()
    s = _mk()
    f = _target(tmp_path)
    out = mod.AIAgent._blind_edit_gate(
        s, "code_edit", {"file": f, "line_start": 10, "line_end": 12})
    assert out, "行号模式 + 从没读过 = 必须拦"
    assert "未执行" in out
    assert s._blind_blocks == 1, "拦截次数要单独记，不能只影子在 blind_edits 上"


def test_allows_text_mode_even_when_never_read(tmp_path):
    """old/new 逐字符匹配自带保护：改不到不存在的代码，拦它纯浪费一趟往返。"""
    mod = _load_agent()
    s = _mk()
    f = _target(tmp_path)
    out = mod.AIAgent._blind_edit_gate(
        s, "code_edit", {"file": f, "old": "line1 = 1", "new": "line1 = 2"})
    assert out is None, f"文本模式不许拦，实际被拦：{out}"


def test_allows_line_mode_after_reading_that_span(tmp_path):
    mod = _load_agent()
    s = _mk()
    f = _target(tmp_path)
    mod.AIAgent._watch_read_edit(s, "code_read", {"files": "%s:1-20" % f})
    out = mod.AIAgent._blind_edit_gate(
        s, "code_edit", {"file": f, "line_start": 10, "line_end": 12})
    assert out is None, "读过再改是正常流程，拦它等于给每步加一趟往返"


def test_blocks_when_line_range_outside_read_span(tmp_path):
    mod = _load_agent()
    s = _mk()
    f = _target(tmp_path)
    mod.AIAgent._watch_read_edit(s, "code_read", {"files": "%s:1-5" % f})
    out = mod.AIAgent._blind_edit_gate(
        s, "code_edit", {"file": f, "line_start": 30, "line_end": 32})
    assert out, "读到的是 1-5 行、要改 30-32 行，仍是盲改"


# ---------- 契约 2：必须把真实现场递回去 ----------

def test_block_body_contains_real_lines(tmp_path):
    mod = _load_agent()
    s = _mk()
    f = _target(tmp_path)
    out = mod.AIAgent._blind_edit_gate(
        s, "code_edit", {"file": f, "line_start": 10, "line_end": 12})
    assert "line10 = 10" in out, f"必须给出第 10 行真实内容，实际：{out[:400]}"
    assert "line12 = 12" in out, "区间末尾那行也要在"
    assert "line11 = 11" in out, "区间中间那行也要在"


def test_block_body_adds_context_around_target(tmp_path):
    """前后几行也要给：只给目标行，模型无法判断行号是否整体偏移了。"""
    mod = _load_agent()
    s = _mk()
    f = _target(tmp_path)
    out = mod.AIAgent._blind_edit_gate(
        s, "code_edit", {"file": f, "line_start": 20, "line_end": 20})
    assert "line17 = 17" in out or "line18 = 18" in out, \
        f"目标行之前要有上下文，实际：{out[:500]}"
    assert "line23 = 23" in out or "line22 = 22" in out, "目标行之后也要有上下文"


# ---------- 契约 3：拦截后登记为已读，重发不被再拦（防死循环） ----------

def test_retry_after_block_passes(tmp_path):
    mod = _load_agent()
    s = _mk()
    f = _target(tmp_path)
    args = {"file": f, "line_start": 10, "line_end": 12}
    first = mod.AIAgent._blind_edit_gate(s, "code_edit", args)
    assert first, "第一次必须拦"
    second = mod.AIAgent._blind_edit_gate(s, "code_edit", args)
    assert second is None, "重发还在拦 = 死循环，模型永远改不了这处"
    assert s._blind_blocks == 1, "只应记一次拦截"


# ---------- 契约 4：闸门绝不当故障源 ----------

def test_missing_file_passes_through(tmp_path):
    """文件不存在 = 递不了现场，空拒没有意义，交给工具自己报错。"""
    mod = _load_agent()
    s = _mk()
    out = mod.AIAgent._blind_edit_gate(
        s, "code_edit", {"file": str(tmp_path / "nope.py"), "line_start": 3})
    assert out is None


def test_gate_swallows_its_own_errors(monkeypatch):
    mod = _load_agent()
    s = _mk()

    def boom(*a, **k):
        raise RuntimeError("炸了")

    monkeypatch.setattr(mod, "_blind_block_of", boom)
    out = mod.AIAgent._blind_edit_gate(
        s, "code_edit", {"file": "x.py", "line_start": 1})
    assert out is None, "闸门自身报错必须放行——宁可漏拦，不能停工"


# ---------- 契约 5：拦截与「行为变好」必须分开看 ----------

def test_counter_declared_reset_and_reported():
    src = (BASE / "agent.py").read_text(encoding="utf-8")
    assert "self._blind_blocks = 0" in src, "计数器没初始化，闸门里 += 会 NameError"
    assert '"blind_blocks": eff_blind_blocks' in src, "没落 turn_metrics，审计看不见拦截"
    assert "eff_blind_blocks = 0" in src


def test_gate_hooked_before_tool_runs():
    """闸门必须挂在执行之前：挂到执行之后，改动已经落盘，拦它没有意义。"""
    src = (BASE / "agent.py").read_text(encoding="utf-8")
    i_gate = src.index("self._blind_edit_gate(tool_name, arguments)")
    i_run = src.index("execute_local_tool(tool_name, arguments)", i_gate)
    between = src[i_gate:i_run]
    assert "return blind" in between, "拿到拦截结果必须立刻返回，不能继续往下执行"
