# -*- coding: utf-8 -*-
"""排查盲改是「真盲改」还是「重启导致的假警报」。

为什么单独查：_restore_read_edit 的注释说得很清楚——改 agent.py 会触发重启，
重启后 _read_files 为空，此后首次改文件就被算成盲改，指标当场变假警报。
所以看到一个百分比之前，必须先看它是不是由重启造成的。
"""
from __future__ import annotations

import json
import os
import sys

P = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                 "data", "turn_metrics.jsonl")


def main():
    rows = []
    with open(P, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    out = []
    out.append("total rows = %d" % len(rows))
    out.append("blind_edits sum = %d" % sum((r.get("blind_edits") or 0) for r in rows))
    out.append("blind_hints sum = %d" % sum((r.get("blind_hints") or 0) for r in rows))
    out.append("edit_calls  sum = %d" % sum((r.get("edit_calls") or 0) for r in rows))
    out.append("")
    out.append("last 25 turns: (blind, hints, edits, tool_rounds, tools)")
    for r in rows[-25:]:
        b = r.get("blind_edits") or 0
        e = r.get("edit_calls") or 0
        flag = " <== BLIND" if b else ""
        out.append("  blind=%-2d hints=%-2d edits=%-2d rounds=%-2d tools=%-3d%s" % (
            b, r.get("blind_hints") or 0, e, r.get("tool_rounds") or 0,
            r.get("tool_calls") or 0, flag))
    txt = "\n".join(out)
    with open(os.path.join(os.path.dirname(P), "..", "logs", "blind_probe.txt"),
              "w", encoding="utf-8") as f:
        f.write(txt)
    sys.stdout.buffer.write(txt.encode("utf-8", "replace"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
