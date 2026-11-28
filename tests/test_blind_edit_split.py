#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""盲改按「有没有行号」拆分的契约。

背景（2026-11-25 实测）：闸门上线后第一轮就报 blind_edits=1 / blind_blocks=0，
看着像闸门漏拦。查下来是口径缺陷——blind_edits 的分母包含无行号编辑
（文本模式 replace、code_patch：`_span_covered` 对 start=None 退化为文件级判定），
而 `_blind_block_of` 只拦带行号那类。两类混在一个数里，闸门拦得再多这个数也不动，
指标永远证明不了闸门有没有用。

契约：
  1. 带行号盲改 → _blind_lineno +1（闸门该管的那类）
  2. 无行号盲改 → _blind_noline +1（工具自身靠 old 匹配 / patch 上下文兜底）
  3. 两者都计入 _blind_edits 总数：拆分不改变原有分母语义
  4. 两个新计数必须初始化并落 turn_metrics，否则「闸门有效率」无从计算
  5. exec_quality 的覆盖率分母 = blocks + lineno，只算闸门该管的那类
"""
import importlib.util
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))


def _load_agent():
    spec = importlib.util.spec_from_file_location("_agent_blind_split", BASE / "agent.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _agent_lines():
    return (BASE / "agent.py").read_text(encoding="utf-8").splitlines()


class _Stub:
    """只带 _watch_read_edit / _reset_read_edit_watch 需要的字段。"""


def _mk():
    s = _Stub()
    s._read_files = set()
    s._read_spans = {}
    s._blind_edits = 0
    s._blind_blocks = 0
    s._blind_lineno = 0
    s._blind_noline = 0
    s._edit_calls = 0
    s._blind_edit_note = None
    s._inject_lines = 0
    s._comment_lines = 0
    s._placeholder_comments = 0
    return s


# ---------- 契约 1：带行号归 _blind_lineno ----------

def test_lineno_blind_edit_counted_in_lineno():
    mod = _load_agent()
    s = _mk()
    mod.AIAgent._watch_read_edit(
        s, "code_edit", {"file": "a/b/c.py", "line_start": 5, "line_end": 8})
    assert s._blind_lineno == 1, "带行号盲改必须进闸门该管的那一类"
    assert s._blind_noline == 0, "不许串到无行号计数里"
    assert s._blind_edits == 1, "拆分不能改动原有总数"


def test_edits_array_with_lineno_also_lineno():
    mod = _load_agent()
    s = _mk()
    mod.AIAgent._watch_read_edit(
        s, "code_edit", {"file": "a.py", "edits": [{"line_start": 3, "line_end": 4}]})
    assert s._blind_lineno == 1, "edits 数组带行号也是行号语义"


# ---------- 契约 2：无行号归 _blind_noline ----------

def test_text_mode_blind_edit_counted_in_noline():
    mod = _load_agent()
    s = _mk()
    # 文本模式：给 old/new，不给行号
    mod.AIAgent._watch_read_edit(
        s, "code_edit", {"file": "a.py", "old": "x = 1", "new": "x = 2"})
    assert s._blind_noline == 1, "无行号编辑不是闸门该管的，必须单独计"
    assert s._blind_lineno == 0, "不许串到行号计数里"
    assert s._blind_edits == 1, "拆分不能改动原有总数"


def test_code_patch_counted_in_noline():
    mod = _load_agent()
    s = _mk()
    patch = "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n"
    mod.AIAgent._watch_read_edit(s, "code_patch", {"patch": patch})
    assert s._blind_noline == 1, "code_patch 靠上下文匹配兜底，属无行号那类"


# ---------- 契约 3：读过就不计 ----------

def test_read_file_then_lineno_edit_is_not_blind():
    mod = _load_agent()
    s = _mk()
    mod.AIAgent._watch_read_edit(s, "code_read", {"files": "a.py:1-40"})
    mod.AIAgent._watch_read_edit(
        s, "code_edit", {"file": "a.py", "line_start": 5, "line_end": 8})
    assert (s._blind_lineno, s._blind_noline, s._blind_edits) == (0, 0, 0)


# ---------- 契约 4：初始化 + 落盘 ----------

def test_split_counters_declared_and_reported():
    src = "\n".join(_agent_lines())
    assert "self._blind_lineno = 0" in src, "_reset 里没清零，计数会跨轮累积"
    assert "self._blind_noline = 0" in src, "_reset 里没清零，计数会跨轮累积"
    assert "eff_blind_lineno = 0" in src or "eff_blind_lineno = int" in src, \
        "轮末没取轮级计数"
    assert '"blind_lineno": eff_blind_lineno' in src, "没落 turn_metrics，覆盖率算不出来"
    assert '"blind_noline": eff_blind_noline' in src, "没落 turn_metrics，覆盖率算不出来"


# ---------- 契约 5：覆盖率分母只算闸门该管的 ----------

def test_gate_coverage_denominator_excludes_noline():
    spec = importlib.util.spec_from_file_location(
        "_exec_quality", BASE / "tools" / "exec_quality.py")
    q = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(q)
    rows = [
        {"edit_calls": 3, "blind_edits": 1, "blind_lineno": 0, "blind_noline": 1,
         "blind_blocks": 2},
    ]
    got = q.report(rows, "t")
    assert got["blocks"] == 2 and got["lineno"] == 0 and got["noline"] == 1
    # 分母 = blocks + lineno = 2 → 覆盖率 100%，无行号那条不该把闸门拉低
    assert got["blocks"] + got["lineno"] == 2
