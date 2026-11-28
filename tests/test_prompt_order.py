#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""prompt 组装顺序：易变块必须排在 history 之后。

背景（2026-11-25）：提供方按「请求前缀」逐字节匹配缓存，任何位置的内容变化都会让
其后的全部内容失效。所以「谁排在 history 之前」直接决定跨轮断点落在哪：

    断在 history 之前 → 整段历史（几千~几万字符）连同后续每次 LLM 调用全部重付全价
    断在 history 之后 → 只报废尾巴自己

实测断点分布（120 轮，turn_metrics prefix.break_label）：memory_block（常驻记忆）
断 18 次、累计白烧 8,209,766 字符，超过所有 history 断点之和——它当时排在 history
之前，而它每 6.7 轮就会变一次（用户记忆增删）。它自己只有几百字符，为它的更新报废
几万字符的历史，单点最大浪费。

本文件只锁一件事：memory_block / summary_block 的组装点必须在 history 之后。
"""

import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))


def _main_assembly_block() -> str:
    """截取主组装路径（分层打包可用时）的源码，避开结构不同的旧回退路径。

    直接对全文 index 会撞上回退路径里的同名标记——那里 memory 确实在 history
    之前（旧行为），拿它做判据会得到一个与线上无关的结论。
    """
    src = (BASE / "agent.py").read_text(encoding="utf-8")
    start = src.index("        if ctx is not None:")
    end = src.index("# ---- 旧组装", start)
    return src[start:end]


def test_memory_block_assembled_after_history():
    """memory_block 一变就报废整段历史——它必须排在 history 之后。"""
    block = _main_assembly_block()
    hist = block.index('_seg_marks["history"] = len(messages)')
    mem = block.index('_seg_marks["memory"] = len(messages)')
    assert mem > hist, "memory_block 又被排回 history 之前：它每 6.7 轮变一次，会把整段历史连同后续调用全部作废"


def test_memory_mark_adjacent_to_its_append():
    """seg 标记与 append 必须紧邻，否则「标记挪了、内容没挪」也能骗过顺序断言。"""
    block = _main_assembly_block()
    mem = block.index('_seg_marks["memory"] = len(messages)')
    tail = block[mem:mem + 600]
    assert 'ctx["memory_block"]' in tail, "memory 的 seg 标记与它的 append 脱节了，标注会失真"


def test_summary_block_assembled_after_history():
    """长期摘要实测每轮长度在 41~818 字符间跳变，同样必须留在 history 之后。"""
    block = _main_assembly_block()
    hist = block.index('_seg_marks["history"] = len(messages)')
    summary = block.index('_seg_marks["summary"] = len(messages)')
    assert summary > hist


def test_history_extends_right_after_its_mark():
    """history 标记之后紧跟的必须是 history 消息本身——中间插东西就等于把断点提前。"""
    block = _main_assembly_block()
    hist = block.index('_seg_marks["history"] = len(messages)')
    tail = block[hist:hist + 400]
    assert "_stable_history_messages" in tail
