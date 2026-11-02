#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""长期记忆卫生：把「一次性任务状态」降权。

存量里混着大量「正在调试…」「在刷固件」这类进行时记忆——它们写进去的那一刻就已经
开始过期，几天后在任何话题上冒出来只剩突兀。降权不删除：还查得到，但挤不进常驻块
（按 importance 排序），也不会在召回里压过真正长期的事实。

用法：
    python tools/memory_hygiene.py            # 只看（dry-run，默认）
    python tools/memory_hygiene.py --apply    # 真的降权
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import memory as M  # noqa: E402


def scan():
    conn = M._get_db()
    rows = conn.execute(
        "SELECT id, user_id, namespace, importance, memory_text FROM user_memories"
    ).fetchall()
    hits = [
        dict(r) for r in rows
        if M._is_transient_memory(r["memory_text"])
        and float(r["importance"] or 0) > M.TRANSIENT_IMPORTANCE
    ]
    return rows, hits


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真的写库（默认只看）")
    ap.add_argument("--limit", type=int, default=15, help="最多显示几条样本")
    args = ap.parse_args()

    rows, hits = scan()
    print(f"长期记忆共 {len(rows)} 条，其中一次性任务状态 {len(hits)} 条"
          f"（将降权到 {M.TRANSIENT_IMPORTANCE}）")
    for h in hits[:args.limit]:
        print(f"  [{h['id']}] {h['importance']:.2f} → {M.TRANSIENT_IMPORTANCE:.2f}"
              f"  {h['user_id']}/{h['namespace']}  {h['memory_text'][:50]}")
    if len(hits) > args.limit:
        print(f"  ……另有 {len(hits) - args.limit} 条")

    if not args.apply:
        print("\n(dry-run) 加 --apply 才会写库")
        return 0
    if not hits:
        return 0

    conn = M._get_db()
    ids = [h["id"] for h in hits]
    conn.executemany(
        "UPDATE user_memories SET importance=? WHERE id=?",
        [(M.TRANSIENT_IMPORTANCE, i) for i in ids],
    )
    conn.commit()
    print(f"已降权 {len(ids)} 条（改回原值只能靠备份/日志，但降权本身不影响可检索性）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
