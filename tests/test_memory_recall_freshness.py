# -*- coding: utf-8 -*-
"""召回的时间分层与近重复折叠。

两个真实的坏味道（都是从 chats_memory 里跑出来的，不是设想的）：

1. 长期事实按对话半衰期（14 天）衰减：「用户经营多个闲鱼账号」60 天前的写入得分
   只剩 0.04，被召回下限切掉 —— 该记的不记。事实是长期的，衰减只能作用于
   「当时的对话」和瞬时任务状态。
2. 同一事实被抽取成六条不同句子，全塞进上下文 —— 不该记的突然提起。
"""
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import memory as M  # noqa: E402


NOW = 1_800_000_000.0
DAY = 86400.0


def _tok(seq):
    out = set()
    for s in seq:
        out |= M.ChatMemory._tokenize(s)
    return out


# ---------------- 时间衰减分层 ----------------

def test_长期事实不随对话新鲜度衰减():
    """365 天半衰期下，30 天前写的事实基本不掉分。"""
    tokens = _tok(["用户经营多个闲鱼账号"]) - M._RECALL_STOP_TOKENS
    q = _tok(["闲鱼"]) - M._RECALL_STOP_TOKENS
    fresh = M._recall_score(tokens, q, 3, NOW - DAY, NOW, M.MEMORY_FACT_HALF_LIFE_DAYS)
    month = M._recall_score(tokens, q, 3, NOW - 30 * DAY, NOW, M.MEMORY_FACT_HALF_LIFE_DAYS)
    assert month > fresh * 0.9


def test_同样的分值用对话半衰期就撑不住一个月():
    """反向对照：如果沿用 14 天半衰期，一个月后的分数会掉到召回下限以下。

    这条是防止有人把 MEMORY_FACT_HALF_LIFE_DAYS 改回旧值还以为没事。
    """
    tokens = _tok(["用户经营多个闲鱼账号"]) - M._RECALL_STOP_TOKENS
    q = _tok(["闲鱼"]) - M._RECALL_STOP_TOKENS
    month = M._recall_score(tokens, q, 3, NOW - 30 * DAY, NOW, M.RECALL_RECENCY_HALF_LIFE_DAYS)
    assert month < M.RECALL_MIN_SCORE


def test_瞬时状态衰减比事实快():
    assert M.MEMORY_TRANSIENT_HALF_LIFE_DAYS < M.MEMORY_FACT_HALF_LIFE_DAYS


def test_半衰期为0时不做衰减():
    tokens = _tok(["用户在调试语音唤醒"])
    q = _tok(["语音唤醒"])
    old = M._recall_score(tokens, q, 3, NOW - 999 * DAY, NOW, 0)
    fresh = M._recall_score(tokens, q, 3, NOW - DAY, NOW, 0)
    assert old == pytest.approx(fresh)


# ---------------- 近重复折叠 ----------------

def test_同一事实的不同说法判为重复():
    a = "用户有油管汉化项目"
    b = "用户在做油管（YouTube）汉化项目"
    assert M._recall_near_dup(a, b)


def test_不同事实不折叠():
    """共享「搜索/封面/标题」这种领域词，但说的是不同事，不能吞掉。"""
    pairs = [
        ("用户认为该工具的搜索功能效果很差，只能搜索少量结果、无法持续下拉刷新",
         "用户希望封面标题与投稿标题互相补充，而不是直接复制视频标题并截取文字"),
        ("用户希望封面标题与投稿标题互相补充，而不是直接复制视频标题并截取文字",
         "用户的视频封面容易重复标题"),
        ("用户经营多个闲鱼账号，希望进行矩阵式经营",
         "用户希望测试该项目能否登录成功、避免闲鱼风控"),
    ]
    for a, b in pairs:
        assert not M._recall_near_dup(a, b), f"被误判为重复：{a} <> {b}"


def test_太短的句子不参与判重():
    assert not M._recall_near_dup("用户有闲鱼账号", "用户有闲鱼项目")


def test_格式化时折叠同一事实():
    items = [
        {"kind": "memory", "text": "用户有“油管汉化项目”，正在处理其视频搜索功能", "score": 0.9},
        {"kind": "memory", "text": "用户有油管汉化项目", "score": 0.8},
        {"kind": "memory", "text": "用户在做油管（YouTube）汉化项目", "score": 0.7},
        {"kind": "memory", "text": "用户在做一个油管视频汉化项目", "score": 0.6},
        {"kind": "memory", "text": "用户在参与油管视频汉化项目", "score": 0.5},
    ]
    lines, _ = M._format_recall_lines(items, 800, 200)
    assert 1 <= len(lines) < len(items)
    assert lines[0].startswith("- [长期记忆] 用户有“油管汉化项目”")


def test_折叠后保留的是分最高的那条():
    items = [
        {"kind": "memory", "text": "用户在参与油管视频汉化项目", "score": 0.9},
        {"kind": "memory", "text": "用户有油管汉化项目", "score": 0.5},
    ]
    lines, _ = M._format_recall_lines(items, 800, 200)
    assert len(lines) == 1
    assert "参与" in lines[0]


def test_不相关的内容一条不少():
    items = [
        {"kind": "memory", "text": "用户经营多个闲鱼账号，希望进行矩阵式经营", "score": 0.9},
        {"kind": "memory", "text": "用户在使用商汤科技的 API key", "score": 0.8},
        {"kind": "memory", "text": "用户认为翻译风格太无聊、没有活人感", "score": 0.7},
    ]
    lines, _ = M._format_recall_lines(items, 800, 200)
    assert len(lines) == 3
