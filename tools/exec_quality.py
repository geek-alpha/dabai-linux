# -*- coding: utf-8 -*-
"""执行质量仪表盘：我到底「做得对不对」，不是「花得省不省」。

为什么需要它：
    turn_metrics 已经有 blind_edits（没读就改）、tool_errors、verify_hints、
    scope_creep 这些字段，但 summarize 只把它们当成提示词调优的线索。
    成本视角会问「怎么少花」，能力视角要问「一次做对的比率是多少」。

第一性原理拆解：把「意图」变成「真实可验证的改变」需要四步，每一步都可能失手，
所以每步都要有独立的失败率：
    读懂   —— blind_edits / edit_calls  没读过目标区间就动手的比例
             其中分两类：带行号（靠闸门拦）、无行号（工具自身靠 old 匹配/patch 上下文兜底）
             闸门覆盖率 = blind_blocks / (blind_blocks + blind_lineno)：分母只算它该管的那类
    做对   —— tool_errors / tool_calls  动作被环境弹回的比例
    自证   —— 0 验证就收尾的轮次比例（verify_hints 有提示却未验证）
    不跑偏 —— scope_creep 出现率

用法：
    python tools/exec_quality.py             # 全量
    python tools/exec_quality.py 40          # 只看最近 40 轮
    python tools/exec_quality.py --slo       # 按 SLO 阈值判定，违反时退出码 2
"""
from __future__ import annotations

import json
import os
import sys

METRICS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "data", "turn_metrics.jsonl")

# 默认 SLO：数值是「低于/高于即不达标」的百分比阈值。
# 只在样本足够时判定（少于 MIN_SAMPLE 轮不下结论，避免 3 轮就报红）。
DEFAULT_SLO = {
    "min_sample": 10,
    "verify_rate": 50.0,       # 有改动的轮里，取得验证回执的比例 ≥ 该值
    "tool_error_rate": 10.0,   # 工具报错率 ≤ 该值
    "blind_rate": 20.0,        # 盲改率 ≤ 该值
}


def load(path=METRICS):
    rows = []
    if not os.path.exists(path):
        return rows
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


def _sum(rows, key):
    return sum((r.get(key) or 0) for r in rows)


def _nz(rows, key):
    return sum(1 for r in rows if (r.get(key) or 0))


def report(rows, name):
    n = len(rows)
    if not n:
        print("%-10s 无数据" % name)
        return None

    edits = _sum(rows, "edit_calls")
    blind = _sum(rows, "blind_edits")
    lineno = _sum(rows, "blind_lineno")
    noline = _sum(rows, "blind_noline")
    blocks = _sum(rows, "blind_blocks")
    # 拆分字段只在新轮次里存在：老数据两个都是 0，这时不能说「闸门零覆盖」。
    split_rows = sum(1 for r in rows if "blind_lineno" in r)
    calls = _sum(rows, "tool_calls")
    errs = _sum(rows, "tool_errors")
    reads = _sum(rows, "re_reads")
    creep = _nz(rows, "scope_creep")
    # 验证回执：只认「真的跑了验证并通过」这一结果信号。
    # 注意：verify_hints 是「提示出现过」，绝不能当验证动作——旧版就是这么
    # 把「提醒了但没做」算成「自证 0%」，给出假绿灯。
    edited = [r for r in rows if (r.get("edit_calls") or 0) > 0]

    def _verified(r):
        if "verified_edit" in r:
            return bool(r.get("verified_edit")) or (r.get("verify_receipts") or 0) > 0
        # 老数据没有交付回执字段，只能退回 shell 验证命中
        return bool(r.get("verify_shell_hits"))

    verified = [r for r in edited if _verified(r)]
    unverified = [r for r in edited if not _verified(r)]
    hinted = [r for r in edited if (r.get("verify_hints") or 0) > 0]

    def pct(a, b):
        return 100.0 * a / b if b else 0.0

    print("%-10s n=%-4d 往返/轮=%.1f  工具/轮=%.1f" % (
        name, n, _sum(rows, "tool_rounds") / n, calls / n))
    print("  读懂  盲改 %d/%d = %.1f%%        （改之前没读过目标区间）"
          % (blind, edits, pct(blind, edits)))
    if split_rows:
        den = blocks + lineno
        gate = ("%.0f%%（拦下 %d / 应拦 %d）" % (pct(blocks, den), blocks, den)
                if den else "未触发")
        print("        拆分  带行号 %d · 无行号 %d（共 %d 轮有此字段）"
              % (lineno, noline, split_rows))
        print("        行号闸门覆盖率 %s%s"
              % (gate, "" if not lineno else "  ← 漏过 %d 次" % lineno))
    print("  做对  工具报错 %d/%d = %.1f%%    （动作被环境弹回）"
          % (errs, calls, pct(errs, calls)))
    print("  自证  验证回执 %d/%d = %.1f%%  （改了并真的跑过验证）"
          % (len(verified), len(edited), pct(len(verified), len(edited))))
    print("        零验证 %d/%d = %.1f%%    （有改动但无验证回执；提示不算）"
          % (len(unverified), len(edited), pct(len(unverified), len(edited))))
    if hinted:
        print("        提示触达 %d/%d（只说明提醒出现过，不代表验证过）"
              % (len(hinted), len(edited)))
    print("  不跑偏 范围蔓延 %d/%d = %.1f%%" % (creep, n, pct(creep, n)))
    print("  附带  重读 %d  截断 %d" % (reads, _sum(rows, "truncations")))
    # 成本：只算有交付动作的轮（编辑轮）。纯问答轮拉进来会把成本摊薄，
    # 测不出「一次交付花多少」，也就没法判断质量提升是不是靠堆 token 换的。
    cost = (sum((r.get("prompt_tokens") or 0) for r in edited) / len(edited)
            if edited else 0)
    dirty = _nz(rows, "code_dirty")
    print("  成本  每次交付输入 %.0fK tokens；代码指纹不一致 %d 轮"
          % (cost / 1000.0, dirty))
    print()
    return {"n": n, "blind": blind, "edits": edits, "errs": errs, "calls": calls,
            "verified": len(verified), "unverified": len(unverified),
            "edited": len(edited), "creep": creep,
            "lineno": lineno, "noline": noline, "blocks": blocks,
            "cost_per_delivery": cost, "code_dirty": dirty}


def slo_violations(stats: dict, slo: dict = None) -> list:
    """按 SLO 阈值判定，返回违反项（空列表 = 达标）。

    只在样本足够时判定：小样本的比例没有统计意义，报红只会让看板变成噪音。
    """
    slo = dict(DEFAULT_SLO, **(slo or {}))
    out = []
    if not stats or (stats.get("n") or 0) < int(slo["min_sample"]):
        return out

    def pct(a, b):
        return 100.0 * a / b if b else 0.0

    edited = stats.get("edited") or 0
    if edited:
        rate = pct(stats.get("verified") or 0, edited)
        if rate < float(slo["verify_rate"]):
            out.append("验证回执率 %.1f%% < SLO %.1f%%（改了没验就交付）"
                       % (rate, slo["verify_rate"]))
        blind_rate = pct(stats.get("blind") or 0, stats.get("edits") or 0)
        if blind_rate > float(slo["blind_rate"]):
            out.append("盲改率 %.1f%% > SLO %.1f%%（改之前没读目标区间）"
                       % (blind_rate, slo["blind_rate"]))
    err_rate = pct(stats.get("errs") or 0, stats.get("calls") or 0)
    if stats.get("calls") and err_rate > float(slo["tool_error_rate"]):
        out.append("工具报错率 %.1f%% > SLO %.1f%%"
                   % (err_rate, slo["tool_error_rate"]))
    return out


def main(argv):
    rows = load()
    if not rows:
        print("没有轮次数据：%s" % METRICS)
        return 1
    win = 0
    want_slo = False
    for a in argv[1:]:
        if a.isdigit():
            win = int(a)
        elif a in ("--slo", "-s"):
            want_slo = True
    target_stats = report(rows, "all")
    if win and win < len(rows):
        target_stats = report(rows[-win:], "last%d" % win)
    for w in (100, 40):
        if w < len(rows) and w != win:
            report(rows[-w:], "last%d" % w)
    if want_slo:
        bad = slo_violations(target_stats or {})
        if bad:
            print("SLO 未达标：")
            for b in bad:
                print("  ✗ " + b)
            return 2
        print("SLO 达标。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
