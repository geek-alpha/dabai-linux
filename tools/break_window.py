# -*- coding: utf-8 -*-
"""按时间窗口切分「前缀断点归因」，回答一个问题：这个浪费还在发生吗？

为什么需要它：turn_metrics summarize 给的是全量累计分布。累计值会把
「三个月前修掉的 bug」一直算在今天头上——看到 memory_block ×71 就以为
常驻记忆还在每轮改写前缀，其实修复早已落地并有测试锁住。累计分布能
指出方向，无法判断「现在」。判断现状必须切窗口看趋势。

用法：
    python tools/break_window.py            # 默认 all / 近100 / 近40 / 近15
    python tools/break_window.py 50 20 10   # 自定义窗口
"""
from __future__ import annotations

import collections
import json
import os
import sys

METRICS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "data", "turn_metrics.jsonl")


def load(path=METRICS):
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def label_of(row):
    """取一条轮次记录的断点归因标签。

    兼容三种历史写法：prefix.break_label（新）、prefix.break（中）、
    以及顶层 break_label（更老）。字段名换过但语义没变，别让格式演进取走数据。
    """
    p = row.get("prefix") or {}
    for key in ("break_label", "break", "label"):
        v = p.get(key)
        if v:
            return v
    return row.get("break_label") or "none"


def wasted_of(row):
    p = row.get("prefix") or {}
    try:
        return int(p.get("wasted_chars") or 0)
    except (TypeError, ValueError):
        return 0


def summarize_window(rows, name):
    counts = collections.Counter(label_of(r) for r in rows)
    # 断点归因里，"none" = 前缀完全连续，没有报废段——这是好轮。
    total = len(rows) or 1
    top = counts.most_common(5)
    # 次数不等于成本：断在 history 末尾只作废轮内易变尾巴（结构性、无法避免），
    # 断在前段则整段历史作废。所以按「归因 + 累计作废字符」双口径出，
    # 只按次数排序会把「每轮必发生的廉价断点」当成主要矛盾。
    by_waste = collections.Counter()
    for r in rows:
        by_waste[label_of(r)] += wasted_of(r)
    waste_total = sum(by_waste.values())
    print("%-8s n=%-4d none=%-4d(%5.1f%%) waste=%dk  %s" % (
        name, len(rows), counts.get("none", 0),
        100.0 * counts.get("none", 0) / total, waste_total // 1000,
        "  ".join("%s×%d" % (k[:24], v) for k, v in top if k != "none") or "-"))
    if waste_total:
        for k, v in by_waste.most_common(4):
            if k == "none":
                continue
            print("            作废 %-30s %6dk 字符 (%4.1f%%)"
                  % (k[:30], v // 1000, 100.0 * v / waste_total))


def main(argv):
    windows = [int(a) for a in argv[1:] if a.isdigit()] or [100, 40, 15]
    rows = load()
    if not rows:
        print("没有轮次数据：%s" % METRICS)
        return 1
    if "--low" in argv:
        diagnose_low(rows, same_only=("--same" in argv))
        return 0
    if "--split" in argv:
        split_retention(rows)
        return 0
    keys = sorted((rows[-1].get("prefix") or {}).keys())
    print("records=%d  prefix keys=%s" % (len(rows), keys))
    print()
    summarize_window(rows, "all")
    for n in windows:
        if n < len(rows):
            summarize_window(rows[-n:], "last%d" % n)
    print()
    retention(rows, "all")
    for n in windows:
        if n < len(rows):
            retention(rows[-n:], "last%d" % n)
    return 0


def retention(rows, name):
    """前缀保留率 = keep_chars / cur_chars。

    「每轮都有断点」这个说法本身没有信息量：对话协议决定了上轮的
    assistant 消息与工具结果在下一轮必然位移，探针二值判断永远为真。
    真正决定成本的是**保留了多少前缀**——保留 97% 时断点在轮尾，
    保留 60% 时断点已推进到历史中段，整段要按全价重算。
    所以看保留率，不看断点有无。
    """
    keeps = []
    for r in rows:
        p = r.get("prefix") or {}
        cur = p.get("cur_chars") or 0
        keep = p.get("keep_chars") or 0
        if cur:
            keeps.append(keep / cur)
    if not keeps:
        print("%-8s 无 keep_chars/cur_chars 数据" % name)
        return None
    keeps.sort()
    avg = sum(keeps) / len(keeps)
    print("%-8s 保留率 avg=%.1f%%  p10=%.1f%%  p50=%.1f%%  p90=%.1f%%  <80%%的轮=%d/%d"
          % (name, avg * 100, keeps[len(keeps) // 10] * 100,
             keeps[len(keeps) // 2] * 100, keeps[-len(keeps) // 10 - 1] * 100,
             sum(1 for k in keeps if k < 0.8), len(keeps)))
    return avg


def retention_of(row):
    """单轮前缀保留率 = keep_chars / cur_chars，无数据返回 None。

    0 是有意义的保留率（断在第一个字符），缺数据不是 0，两者必须分开：
    把 None 当 0 混进排序，低保留率榜会被「没有埋点的老轮」霸榜。
    """
    p = row.get("prefix") or {}
    try:
        cur = int(p.get("cur_chars") or 0)
        keep = int(p.get("keep_chars") or 0)
    except (TypeError, ValueError):
        return None
    if cur <= 0:
        return None
    return keep / cur


def diagnose_low(rows, thr=0.3, top=15, same_only=False):
    """列出保留率最低的轮次明细，回答「低保留率长什么样」。

    聚合值只告诉你平均 51%，看趋势才知道在变好，但都不告诉你病因——
    必须落到单轮现场：断点落在哪、报什么 cause、是否跨会话/冷启动、
    消息数是否骤变（压缩）、字符数缩水多少（替换 vs 追加）。
    """
    scored = [(retention_of(r), r) for r in rows]
    if same_only:
        # 跨会话首轮在候选之外：它们没有可复用的前缀，列出来只会淹没有救的那批。
        scored = [(v, r) for v, r in scored
                  if not (r.get("prefix") or {}).get("cross_session")]
    scored = [(v, r) for v, r in scored if v is not None and v < thr]
    if not scored:
        print("没有保留率 < %.0f%% 的轮次" % (thr * 100))
        return None
    scored.sort(key=lambda x: x[0])
    print("保留率 < %.0f%% 的轮次：%d/%d" % (thr * 100, len(scored), len(rows)))
    print("%-6s %-24s %-9s %-6s %-5s %-4s %s" %
          ("保留", "断点标签", "cause", "冷启", "跨会话", "msgs", "chars 前→现 / keep"))
    for v, r in scored[-top:] if len(scored) > top else scored:
        p = r.get("prefix") or {}
        print("%-6.1f%% %-24s %-9s %-6s %-5s %-4s %s→%s / %s" % (
            v * 100,
            str(label_of(r))[:24],
            str(p.get("cause") or "-")[:9],
            "Y" if p.get("cold") else "-",
            "Y" if p.get("cross_session") else "-",
            "%s→%s" % (p.get("prev_msgs") or p.get("break_prev_chars") or "?",
                        p.get("keep_msgs") or p.get("cur_msgs") or "?"),
            p.get("break_prev_chars") or "?", p.get("cur_chars") or "?",
            p.get("keep_chars") or "?"))
    return scored


def split_retention(rows):
    """按「同会话/跨会话 × 冷启」分组算前缀保留率。

    跨会话首轮的保留率恒等于「sys_prompt 长度 / 本轮总字符」：新对话与
    上一个对话只共享 system prompt，本来就没有更多前缀可复用。把它混进
    总平均，等于把「新对话必须付的钱」记成「前缀没守住的浪费」——
    指标口径错了，优化方向就会带着人往错的地方跑。先分组，再谈优化。
    """
    groups = collections.defaultdict(list)
    for r in rows:
        v = retention_of(r)
        if v is None:
            continue
        p = r.get("prefix") or {}
        key = ("跨会话" if p.get("cross_session") else "同会话") + \
              ("/冷启" if p.get("cold") else "")
        groups[key].append(v)
    if not groups:
        print("无保留率数据")
        return None
    for key, vals in sorted(groups.items()):
        vals.sort()
        n = len(vals)
        print("%-14s n=%-4d avg=%5.1f%%  p10=%5.1f%%  p50=%5.1f%%  p90=%5.1f%%  <80%%=%d/%d"
              % (key, n, 100.0 * sum(vals) / n, 100.0 * vals[n // 10],
                 100.0 * vals[n // 2], 100.0 * vals[-n // 10 - 1],
                 sum(1 for v in vals if v < 0.8), n))
    return groups


if __name__ == "__main__":
    sys.exit(main(sys.argv))
