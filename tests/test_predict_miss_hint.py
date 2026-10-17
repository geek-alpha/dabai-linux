#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「预测落空」运行时检查点的契约。

背景（2026-10-08）：tools/predict.py 已经能把「动手前写下的预测」记下来并对账，但落空
之后没人回头——账本有记录、没有出口，等于又一条靠自觉的规则（规则区「改完就验」实测只
把同轮验证率带到 48%，抽象要求改不动行为）。本文件锁住那个出口的四件事：

  1. 判据来自 predict.py 的**真实输出**，不是照文档抄的正则：这里真跑一遍
     predict.py 造一条 miss，把它的 stdout 喂给检查点，必须触发。两端口径一分叉，
     提示就永远不触发，而且静默。
  2. 读 predict.py 源码（源码里就含那个标记）不能触发——软信号会变成假警。
  3. 一轮只提醒一次，轮初清零后可再提醒。
  4. 出口必须挂在**两条**工具执行分支上（原生 function calling 才是常态路径，只挂文本
     协议分支等于机制没有出口，清单提示踩过这个坑），埋点必须落 turn_metrics。

除第 1 条外都造数据；源码级契约读真实 agent.py。
"""
import importlib.util
import re
import sys
import types
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

import agent as A  # noqa: E402


def _mk_agent():
    """绕过 __init__ 造实例：这里只测这一个检查点，不碰网络/记忆库/技能。"""
    ag = A.AIAgent.__new__(A.AIAgent)
    ag._predict_hint_shown = False
    return ag


def _load_predict(tmp_path, monkeypatch):
    """按文件路径加载 predict.py，并把账本与经验库都指到 tmp。"""
    spec = importlib.util.spec_from_file_location(
        "predict_under_test", BASE / "tools" / "predict.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "FILE", tmp_path / "predictions.jsonl")
    stub = tmp_path / "stub_lesson.py"
    stub.write_text("print('stub: 已记录')", encoding="utf-8")
    # 真经验库不能碰：这里验证的是判据，不是写入端
    monkeypatch.setattr(mod, "LESSON_ADD", stub)
    return mod


# ---------- 契约 1：判据同源（真实输出） ----------

def test_real_predict_miss_output_triggers_hint(tmp_path, monkeypatch, capsys):
    mod = _load_predict(tmp_path, monkeypatch)
    mod.cmd_add(types.SimpleNamespace(
        claim="不存在的命令会失败", check="cmd_that_never_exists_xyz --v",
        expect="", tag="selftest"))
    mod.cmd_verify(types.SimpleNamespace(all=False, id="", timeout=60))
    out = capsys.readouterr().out
    assert A._PREDICT_MISS_MARK in out, f"predict.py 没打出落空标记，格式变了：{out[:200]}"

    hint = _mk_agent()._predict_miss_hint(out)
    assert hint, f"真实 miss 输出没触发检查点：{out[:200]}"
    assert "tools/predict.py stats" in hint and "status.py challenge" in hint


def test_hit_output_does_not_trigger(tmp_path, monkeypatch, capsys):
    mod = _load_predict(tmp_path, monkeypatch)
    mod.cmd_add(types.SimpleNamespace(
        claim="这条会命中", check="cmd_that_never_exists_xyz --v",
        expect="cmd_that_never_exists_xyz", tag="selftest"))
    mod.cmd_verify(types.SimpleNamespace(all=False, id="", timeout=60))
    out = capsys.readouterr().out
    assert _mk_agent()._predict_miss_hint(out) == ""


def test_mark_wording_shared_with_predict():
    """判据文案两端必须逐字相同：措辞一改，提示就静默失效。"""
    src = (BASE / "tools" / "predict.py").read_text(encoding="utf-8")
    m = re.search(r'MISS_MARK = "([^"]+)"', src)
    assert m, "predict.py 里的 MISS_MARK 不见了"
    assert m.group(1) == A._PREDICT_MISS_MARK


# ---------- 契约 2：软信号不触发 ----------

def test_predict_source_text_does_not_trigger():
    """源码里含这个标记，读它或 grep 到它都不算落空。"""
    src = (BASE / "tools" / "predict.py").read_text(encoding="utf-8")
    assert A._PREDICT_MISS_MARK in src, "这个用例的前提是源码含标记"
    assert _mk_agent()._predict_miss_hint(src) == ""


def test_stats_style_line_does_not_trigger():
    """stats 的最近落空清单（「    ✗ claim」）不是 verify 的 miss 行，不该触发。"""
    text = "  最近落空（这些才是模型错在哪）：\n    ✗ 某条预测\n      exit=1"
    assert _mk_agent()._predict_miss_hint(text) == ""


# ---------- 契约 3：一轮一次 ----------

def test_once_per_round_then_rearm_at_round_entry():
    line = "[p1008153000] 落空 ✗ 某条预测"
    ag = _mk_agent()
    assert ag._predict_miss_hint(line), "首次落空必须提醒"
    assert ag._predict_miss_hint(line) == "", "同一轮里第二次等于刷屏"
    ag._reset_verify_watch()
    assert ag._predict_miss_hint(line), "轮初清零后新一轮可再提醒"


def test_id_suffix_variant_triggers():
    """id 撞秒时 predict.py 会加 -2 后缀，判据要认。"""
    assert _mk_agent()._predict_miss_hint("[p1008153000-2] 落空 ✗ x")


# ---------- 契约 4：出口与埋点（源码级） ----------

def test_both_tool_branches_have_the_outlet():
    src = (BASE / "agent.py").read_text(encoding="utf-8")
    assert src.count("self._predict_miss_hint(str(result))") == 2, \
        "两条工具执行分支必须都挂出口，只挂文本协议分支等于没有出口"
    assert src.count("eff_predict_hints += 1") == 2


def test_metrics_and_reset_wired():
    src = (BASE / "agent.py").read_text(encoding="utf-8")
    assert "eff_predict_hints = 0" in src, "计数器没在轮初初始化"
    assert '"predict_hints": eff_predict_hints,' in src, \
        "埋点没落 turn_metrics，「提醒有没有触发」无从判断"
    assert src.count("self._predict_hint_shown = False") == 2, \
        "应当是 __init__ 与轮初清零各一次：缺一个都会让跨轮状态残留"
