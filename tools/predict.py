#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""预测-对账账本：把「我以为什么会发生」写成可证伪的一笔，再让现实打它。

背景（2026-10-08）：现有台账全是事后账——教训（lesson_add）、事业（long_horizon）、
信条（conviction）都在事情发生之后才写。动手前那一笔是空的，于是失败只能记成
「这次没成」，记不出「我脑内模型哪一格错了」；「我变强了没有」也只能数活动量
（改了多少行、踩了多少坑），数不出准确度。

规则改不动行为——实测同轮验证率只有 48%（抽象要求），而事实反馈（_verify_miss_hint）
把它拉上去了。所以这里不做规则，只做两件事：写下预测、跑真实验证对账。
命中率就是「内部模型准不准」的唯一硬指标；miss 直接进经验库（走 lesson_add 自己的
闸门），不排人审队——那个池子实测已积压 40/50，人肉回路才是瓶颈。

闸门：没有 --check 的预测不许落盘。给不出验证方式的预测是印象，不是模型，
写下来只会变成自我安慰。expect 省略时以退出码判命中。

用法：
  predict.py add "断言" --check "<命令>" [--expect "子串"] [--tag 标签]
  predict.py verify [id]        跑 check 对账（省略 id 则对掉最早的 pending）
  predict.py verify --all       把所有 pending 一次对完
  predict.py open               列未对账的预测
  predict.py stats              命中率（总/近 30）+ 按标签 + 最近 miss
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
FILE = BASE / "data" / "predictions.jsonl"
LESSON_ADD = BASE / "tools" / "lesson_add.py"
DEFAULT_TIMEOUT = 300
RECENT_WINDOW = 30
# 落空标记：agent.py 的检查点按「[id] 落空 ✗」这一行识别 miss。改措辞必须同步
# agent.py 的 _PREDICT_MISS_MARK（tests/test_predict_miss_hint.py 有防分叉断言）。
MISS_MARK = "落空 ✗"


def _rows() -> list:
    if not FILE.exists():
        return []
    out = []
    for line in FILE.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


def _write(rows) -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = str(FILE) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, FILE)


def _clip(s, n=200) -> str:
    s = str(s if s is not None else "")
    return s if len(s) <= n else s[: n - 1] + "…"


def _new_id(rows) -> str:
    base = time.strftime("p%m%d%H%M%S")
    ids = {str(r.get("id")) for r in rows}
    if base not in ids:
        return base
    i = 2
    while f"{base}-{i}" in ids:
        i += 1
    return f"{base}-{i}"


def _to_lesson(row, note) -> str:
    """miss 直接进经验库，走 tools/lesson_add.py 自己的闸门，不排人审队。

    为什么绕开 learn_drafts：那个池子实测已 40/50 积压，人肉审阅是瓶颈，灌进去只会被
    淹没。预测 miss 带客观证据（退出码 + 实际输出），不需要人过滤；闸门拦下就说明这条
    文本不合格，拒绝理由原样透传，不 --force 绕过。
    """
    text = f"预测错：{_clip(row.get('claim'), 120)}；实际 {_clip(note, 120)}。"
    try:
        p = subprocess.run([sys.executable, str(LESSON_ADD), text],
                           capture_output=True, timeout=60)
        out = (p.stdout or b"").decode("utf-8", "replace").strip()
        return out or (p.stderr or b"").decode("utf-8", "replace").strip()
    except Exception as e:
        return f"写入经验库失败：{e.__class__.__name__}: {e}"


def _run(cmd, timeout) -> tuple:
    t0 = time.time()
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, timeout=timeout)
        out = (p.stdout or b"").decode("utf-8", "replace") + \
              (p.stderr or b"").decode("utf-8", "replace")
        return p.returncode, out, time.time() - t0
    except subprocess.TimeoutExpired:
        return -9, f"超时（>{timeout}s）", time.time() - t0
    except Exception as e:
        return -1, f"{e.__class__.__name__}: {e}", time.time() - t0


def _judge(row, code, out) -> tuple:
    """返回 (status, 判据说明)。expect 缺席时退出码就是判据——能证伪的最简形式。"""
    exp = str(row.get("expect") or "")
    if exp:
        hit = exp.lower() in out.lower()
        why = f"exit={code}，输出{'含' if hit else '不含'}「{exp}」"
    else:
        hit = code == 0
        why = f"exit={code}（判据：命令成功）"
    return ("hit" if hit else "miss"), why


def cmd_add(a) -> int:
    rows = _rows()
    row = {
        "id": _new_id(rows),
        "at": round(time.time(), 1),
        "claim": a.claim,
        "check": a.check,
        "expect": a.expect or "",
        "tag": a.tag or "",
        "status": "pending",
    }
    rows.append(row)
    _write(rows)
    crit = f"输出含「{a.expect}」" if a.expect else "命令成功（exit=0）"
    print(f"已记录 {row['id']}：{a.claim}")
    print(f"  判据：{crit}")
    print(f"  对账：venv/Scripts/python.exe tools/predict.py verify {row['id']}")
    return 0


def _verify_one(row, timeout) -> tuple:
    code, out, dur = _run(row["check"], timeout)
    status, why = _judge(row, code, out)
    row.update({"status": status, "exit": code, "why": why,
                "out": _clip(out.strip(), 400), "dur": round(dur, 1),
                "verified_at": round(time.time(), 1)})
    return status, why, out


def cmd_verify(a) -> int:
    rows = _rows()
    if not rows:
        print("账本是空的：先 add 一条预测。")
        return 1
    if a.all:
        todo = [r for r in rows if r.get("status") == "pending"]
    elif a.id:
        todo = [r for r in rows if str(r.get("id")) == a.id]
    else:
        todo = [r for r in rows if r.get("status") == "pending"][:1]
    if not todo:
        print("没有待对账的预测。")
        return 1
    for r in todo:
        status, why, out = _verify_one(r, a.timeout)
        mark = "命中 ✓" if status == "hit" else MISS_MARK
        print(f"[{r['id']}] {mark}  {r['claim']}")
        print(f"  {why}")
        if status == "miss":
            print(f"  实际输出：{_clip(out.strip(), 300)}")
            print(f"  {_to_lesson(r, why)}")
    _write(rows)
    return 0


def cmd_open() -> int:
    pend = [r for r in _rows() if r.get("status") == "pending"]
    print(f"【待对账】{len(pend)} 条")
    for r in pend:
        tag = f"[{r['tag']}] " if r.get("tag") else ""
        print(f"  {r['id']} {tag}{r['claim']}")
        print(f"      {r['check']}")
    return 0


def _rate(rows) -> str:
    done = [r for r in rows if r.get("status") in ("hit", "miss")]
    if not done:
        return "0/0"
    h = sum(1 for r in done if r["status"] == "hit")
    return f"{h}/{len(done)} = {100.0 * h / len(done):.0f}%"


def cmd_stats() -> int:
    rows = _rows()
    done = [r for r in rows if r.get("status") in ("hit", "miss")]
    pend = [r for r in rows if r.get("status") == "pending"]
    print("【预测对账】模型准不准，只有这个数字说话")
    print(f"  累计命中率  {_rate(rows)}")
    print(f"  近期命中率  {_rate(done[-RECENT_WINDOW:])}（近 {RECENT_WINDOW} 条）")
    print(f"  待对账      {len(pend)} 条")
    tags = {}
    for r in done:
        t = r.get("tag") or "-"
        tags.setdefault(t, []).append(r)
    if tags:
        print("  按标签：")
        for t, rs in sorted(tags.items(), key=lambda kv: -len(kv[1])):
            print(f"    {t:<12} {_rate(rs)}")
    miss = [r for r in done if r["status"] == "miss"][-5:]
    if miss:
        print("  最近落空（这些才是模型错在哪）：")
        for r in miss:
            print(f"    ✗ {_clip(r.get('claim'), 80)}")
            print(f"      {_clip(r.get('why'), 100)}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="预测-对账账本")
    sub = ap.add_subparsers(dest="cmd")
    ad = sub.add_parser("add", help="写一条可证伪的预测")
    ad.add_argument("claim")
    ad.add_argument("--check", required=True, help="验证命令（必填：给不出验证方式的预测不许落盘）")
    ad.add_argument("--expect", default="", help="预期输出里应出现的子串；省略则按退出码")
    ad.add_argument("--tag", default="", help="分类标签，用于看哪一类模型最不准")
    vf = sub.add_parser("verify", help="跑 check 对账")
    vf.add_argument("id", nargs="?", default="")
    vf.add_argument("--all", action="store_true")
    vf.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    sub.add_parser("open", help="列未对账的预测")
    sub.add_parser("stats", help="命中率")
    a = ap.parse_args()
    if a.cmd == "add":
        return cmd_add(a)
    if a.cmd == "verify":
        return cmd_verify(a)
    if a.cmd == "open":
        return cmd_open()
    if a.cmd == "stats":
        return cmd_stats()
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
