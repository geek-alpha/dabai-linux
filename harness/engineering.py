# -*- coding: utf-8 -*-
"""工程任务的交付框架：把“按字面动手”收紧为“先对齐结果，再执行”。

这里只做零额外 LLM 调用的本地判定与提示生成。它解决两类高频失败：
- 开放式请求（提升、优化、完善）没有明确交付物，模型容易挑一个局部动作做完；
- 纠偏型请求（不对、又不显示了、不是我要的）没有重新确认真正目标，容易只修
  用户最后指出的表面症状。

框架不是问卷。能从上下文和工具查清的分歧继续查；只有会改变实现方向、且会带来
不可逆代价的选择，才值得问用户。
"""
from __future__ import annotations

import re


# 开放式结果词：出现时先问“最终要让什么变得怎样”，避免把手段当目标。
_OPEN_ENDED = (
    "提升", "优化", "完善", "增强", "改进", "升级", "重构", "改造",
    "加强", "打磨", "重做", "想个办法", "想办法", "处理一下", "搞一下",
    "弄一下", "搞定", "做得好一点", "更好用", "更智能", "不够给力",
    "能力不足", "有点欠缺", "不太行", "一般", "不好用",
)

# 纠偏/故障反馈：用户说“不是这个”时，先恢复真正的目标，不能只追最后一条报错。
_CORRECTIVE = (
    "怎么搞的", "不是我要的", "我要的是", "又变成", "又给我", "还是不行",
    "一直", "不对", "不显示", "没显示", "不生效", "没反应", "不清楚",
    "不好看", "不舒服", "很难用", "有问题", "差很多", "效果不好",
)

# 明确的小范围动作不套框架，避免把一行文案/配置的修改拖成一轮流程。
_EXPLICIT_SMALL = (
    "错别字", "拼写", "typo", "只改", "改成", "改名为", "删掉这一行",
    "这一个文件", "这一处", "第 ", "line ",
)

# 有具体锚点仍可能是大任务；这里只用来阻止“单个明确对象的小动作”被误套框架。
_ANCHOR_RE = re.compile(
    r"(?:[A-Za-z]:[\\/]|(?:^|[\s`'\"])(?:[\w.-]+[\\/])*[\w.-]+\."
    r"(?:py|ts|tsx|js|jsx|json|yaml|yml|toml|md|css|html|java|kt|go|rs|cpp|c|h)\b)",
    re.I,
)


def _text(message) -> str:
    return " ".join(str(message or "").split())


def needs_frame(message) -> bool:
    """这轮是否值得注入一次交付框架提示。

    长度门槛挡掉寒暄和单点操作；大任务由 plan_gate 纳入，不在这里重复维护一套
    关键词。误判代价只是一段约四百字的动态提示，不会多一次模型调用。
    """
    text = _text(message)
    if len(text) < 6:
        return False
    small_hit = any(w in text.lower() for w in _EXPLICIT_SMALL)
    open_hit = any(w in text for w in _OPEN_ENDED)
    corrective = any(w in text for w in _CORRECTIVE)
    if small_hit and _ANCHOR_RE.search(text) and not corrective:
        return False
    try:
        from .plan_gate import is_big_task
        big = is_big_task(text)
    except Exception:
        big = False
    return bool(big or open_hit or corrective)


def frame_block(message) -> str:
    """生成放在请求尾部的高优先级交付框架；不需要时返回空串。"""
    if not needs_frame(message):
        return ""
    return (
        "【交付框架（先对齐结果，再动手）】\n"
        "先把这次请求写成四件事，再决定动作：①真实结果：用户最终要看到/用到什么，"
        "不是他嘴上点名的某个手段；②必须保留：现有功能、数据、接口和行为里不能破坏的部分；"
        "③影响面：改动会流经哪些调用方、相邻流程和边界条件；④完成证据：哪条命令、"
        "哪次真实运行或哪个可核对产物能证明结果成立。\n"
        "能从上下文、历史、代码或工具查清的分歧先查再判断；只有不同答案会改变实现方向、"
        "且代价不可逆或无法自行核查时，才问一个具体问题。不要把开放式目标缩成最容易完成的"
        "局部动作，也不要把‘测试变绿’当成用户问题已经解决。\n"
        "执行时先保住整体约束再修局部；收尾逐条对照完成证据，未满足就继续做，"
        "或明确报告卡在哪一条。"
    )
