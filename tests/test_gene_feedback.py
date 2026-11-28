#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用户反馈作为因变量：把「下一轮用户怎么评价上一轮」接进曝光流水。

背景（2026-11-25）：曝光流水早有 keys（谁在场）、过程量、子任务终态，缺「用户满不满
意」。过程量不是结局——一轮调 40 次工具全失败和全成功在 metrics 里长得一样；子任务
终态只覆盖后台任务。主对话轮唯一的结局信号是用户下一句话。

本文件锁死五条契约：

  1. 只认开头表态：长消息正文里的「不行」不算评价——新任务消息不许污染这一列
  2. 三档不合并：correction / negative / positive 是不同强度的信号
  3. 归因到上一轮：反馈评的是上一轮注入的基因，不是本轮
  4. 归因不确定就不记：首轮、重启后、同秒两轮，宁缺勿猜
  5. 报表口径与注入口径同源：feedback_index 折回的轮数与基线必须对得上
"""
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import agent  # noqa: E402


def _load_gf(tmp_path):
    """加载 tools/gene_fitness.py，把埋点/流水/审计全部指到 tmp，不碰真实台账。"""
    spec = importlib.util.spec_from_file_location("gf_feedback_under_test", BASE / "tools" / "gene_fitness.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.STATS = tmp_path / "stats.json"
    mod.EXPOSURE = tmp_path / "gene_exposure.jsonl"
    mod.SUBAGENT_HIST = tmp_path / "sub_agents.jsonl"
    mod.TURN_METRICS = tmp_path / "turn_metrics.jsonl"
    return mod


def _rows(path):
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


@pytest.fixture(autouse=True)
def _clean_round(monkeypatch):
    """agent 是进程内单例：跨轮状态必须每个用例前后复位，否则互相污染。"""
    agent._gene_round_reset()
    agent._GENE_LAST_TS = 0.0
    agent._GENE_PREV_TURN = ""
    yield
    agent._gene_round_reset()
    agent._GENE_LAST_TS = 0.0
    agent._GENE_PREV_TURN = ""


def _round(gf, monkeypatch, keys, turn, feedback=""):
    """跑一轮：注入 keys（turn 指定，避免同秒两轮撞名），flush 一行。"""
    monkeypatch.setattr(agent, "_gene_mod", lambda: gf)
    agent._gene_touch([("lesson", k) for k in keys])
    agent._GENE_ROUND_TS = turn
    return agent._gene_flush_exposure({"duration_ms": 1000}, feedback=feedback)


# ---- 判定器：三档 + 否定陷阱 + 只认开头 ----


def test_signal_three_levels():
    assert agent._user_feedback_signal("不对，我说的是这个文件") == "correction"
    assert agent._user_feedback_signal("还是不行") == "negative"
    assert agent._user_feedback_signal("好了，可以了") == "positive"


def test_signal_negation_traps():
    """「不错」≠「不对」：只看「不」字会把认可读成纠正，整列方向就反了。"""
    assert agent._user_feedback_signal("不错") == "positive"
    assert agent._user_feedback_signal("没错") == "positive"
    assert agent._user_feedback_signal("不对") == "correction"
    assert agent._user_feedback_signal("不是这样") == "correction"


def test_signal_ignores_body_of_long_message():
    """长消息是新任务：正文里的「不行」不是对上一轮的评价。"""
    msg = "帮我写个脚本，把这个目录里的图都转成 webp，" + "尽量别改原文件，" * 5 + "不行的话就跳过"
    assert len(msg) > 60
    assert agent._user_feedback_signal(msg) == ""


def test_signal_reads_head_of_long_message():
    """长消息开头的表态照样要抓到：用户常常先骂一句再提新需求。"""
    msg = "不对，我要的不是这个。" + "另外帮我改一下配置，" * 6
    assert len(msg) > 60
    assert agent._user_feedback_signal(msg) == "correction"


def test_signal_empty_is_not_a_judgement():
    assert agent._user_feedback_signal("") == ""
    assert agent._user_feedback_signal(None) == ""


# ---- 归因：记在上一轮，不确定就不记 ----


def test_feedback_attributes_to_previous_round(tmp_path, monkeypatch):
    gf = _load_gf(tmp_path)
    assert _round(gf, monkeypatch, ["A"], "T1") == 1
    assert _round(gf, monkeypatch, ["B"], "T2", feedback="correction") == 1
    rows = _rows(gf.EXPOSURE)
    assert "user_feedback" not in rows[0]["metrics"], "首轮没有上一轮可评价"
    m = rows[1]["metrics"]
    assert m["user_feedback"] == "correction"
    assert m["user_feedback_on"] == "T1", "必须指回上一轮，不是本轮 T2"


def test_feedback_not_recorded_without_previous_round(tmp_path, monkeypatch):
    gf = _load_gf(tmp_path)
    _round(gf, monkeypatch, ["A"], "T1", feedback="negative")
    assert "user_feedback" not in _rows(gf.EXPOSURE)[0]["metrics"], "猜一个轮次比缺一条更难收拾"


def test_feedback_not_recorded_when_turn_collides(tmp_path, monkeypatch):
    """同一秒内跑完两轮，turn 同名，归因分不清——宁缺勿猜。"""
    gf = _load_gf(tmp_path)
    _round(gf, monkeypatch, ["A"], "SAME")
    _round(gf, monkeypatch, ["B"], "SAME", feedback="correction")
    assert "user_feedback" not in _rows(gf.EXPOSURE)[1]["metrics"]


def test_plain_new_task_leaves_row_untouched(tmp_path, monkeypatch):
    """不判的消息不许往 metrics 里塞空字段——空字符串会混进统计当一档。"""
    gf = _load_gf(tmp_path)
    _round(gf, monkeypatch, ["A"], "T1")
    _round(gf, monkeypatch, ["B"], "T2", feedback="")
    assert set(_rows(gf.EXPOSURE)[1]["metrics"]) == {"duration_ms"}


# ---- 台账侧：把自己的反馈折回被评价的那一轮 ----


def test_feedback_index_attributes_to_rated_round(tmp_path):
    gf = _load_gf(tmp_path)
    idx, base = gf.feedback_index([
        {"turn": "T1", "keys": ["lesson:a"], "metrics": {"tool_rounds": 3}},
        {"turn": "T2", "keys": ["lesson:b"], "metrics": {
            "tool_rounds": 9, "user_feedback": "correction", "user_feedback_on": "T1"}},
        {"turn": "T3", "keys": ["lesson:a"], "metrics": {
            "tool_rounds": 2, "user_feedback": "positive", "user_feedback_on": "T2"}},
    ])
    assert base == {"ruled": 2, "correction": 1, "negative": 0, "positive": 1}
    assert idx["lesson:a"]["correction"] == 1, "T1 在场的是 a"
    assert idx["lesson:b"]["positive"] == 1, "T2 在场的是 b"


def test_feedback_index_ignores_dangling_target(tmp_path):
    """指不到在场轮次（重启丢了上一行）就不算——硬归会把反馈接错基因。"""
    gf = _load_gf(tmp_path)
    idx, base = gf.feedback_index([
        {"turn": "T9", "keys": ["lesson:z"], "metrics": {
            "user_feedback": "correction", "user_feedback_on": "T404"}},
    ])
    assert base["ruled"] == 0 and idx == {}


def test_feedback_index_dedupes_same_target(tmp_path):
    gf = _load_gf(tmp_path)
    idx, base = gf.feedback_index([
        {"turn": "T1", "keys": ["lesson:a"], "metrics": {}},
        {"turn": "T2", "keys": ["lesson:b"], "metrics": {
            "user_feedback": "correction", "user_feedback_on": "T1"}},
        {"turn": "T3", "keys": ["lesson:c"], "metrics": {
            "user_feedback": "positive", "user_feedback_on": "T1"}},
    ])
    assert base["ruled"] == 1, "同一轮被评价两次只算一次"
    assert idx["lesson:a"]["ruled"] == 1


def test_feedback_index_empty_is_zero_not_crash(tmp_path):
    gf = _load_gf(tmp_path)
    assert gf.feedback_index([]) == ({}, {"ruled": 0, "correction": 0, "negative": 0, "positive": 0})


def test_report_says_not_collection_failure_when_no_feedback(tmp_path, capsys):
    """空反馈列有两种原因，报表必须说清是哪一种——假绿比报错更难发现。"""
    gf = _load_gf(tmp_path)
    gf.EXPOSURE.write_text(json.dumps(
        {"turn": "T1", "keys": ["lesson:a"], "metrics": {"tool_rounds": 1}}, ensure_ascii=False) + "\n",
        encoding="utf-8")
    gf.report()
    out = capsys.readouterr().out
    assert "不是采集失败" in out


def test_record_turn_metrics_passes_feedback():
    """接线守卫：_record_turn_metrics 必须真把用户反馈传进 flush。

    行为测不到这条——忘传参时流水照写、曝光照涨，只是 user_feedback 永远缺席，
    报表那列恒空，看起来「还没样本」实则代码没接线。直接查调用形态。
    """
    src = (BASE / "agent.py").read_text(encoding="utf-8")
    i = src.index("def _record_turn_metrics():")
    m = re.search(r"_gene_flush_exposure\(\s*\{.*?\}\s*,(.*?)\)\s*\n", src[i:i + 3000], re.S)
    assert m, "_record_turn_metrics 的 flush 调用里没看到关键字实参"
    assert "feedback=" in m.group(1), "用户反馈没接进曝光流水，那列永远不会有数据"
