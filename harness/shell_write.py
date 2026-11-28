# -*- coding: utf-8 -*-
"""从 shell 命令里识别「会写哪个文件」。

为什么需要：交付契约 / 独立复核只覆盖 code_edit 这类结构化工具，而
`echo x > a.py`、`sed -i`、`tee`、PowerShell `Set-Content` 都会落盘，
却完全绕过验证提示与文件锁。

保守原则：只认能明确解析出目标路径的写法。
  · 解析不出目标（python 脚本内部写文件等）→ 返回空，不猜；
  · `/dev/null`、`NUL`、`$null`、fd 重定向（`2>&1`）→ 不算写文件；
  · 引号内的 `>` 不当作重定向。
"""
from __future__ import annotations

import os
import re
import shlex
from typing import List

_SHELL_TOOLS = frozenset({"shell_run", "run_shell", "shell", "bash", "sh", "wt_run"})
_NULL_TARGETS = frozenset({"/dev/null", "nul", "nul:", "$null", "-", "con"})
_TEE_RE = re.compile(r"\btee\b", re.I)
_PS_WRITE = frozenset({"set-content", "add-content", "out-file"})


def is_shell_tool(name: str) -> bool:
    return str(name or "") in _SHELL_TOOLS


def command_of(args) -> str:
    if not isinstance(args, dict):
        return ""
    return str(args.get("command") or args.get("cmd") or "")


def _clean(tok: str) -> str:
    tok = str(tok or "").strip()
    if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in "'\"":
        tok = tok[1:-1]
    return tok.strip()


def _usable(path: str) -> bool:
    p = _clean(path)
    if not p:
        return False
    low = p.lower()
    if low in _NULL_TARGETS or low.startswith("&") or low.startswith("$"):
        return False
    return True


def _read_token(cmd: str, i: int) -> tuple:
    """从 i 起读一个 token（支持引号），返回 (token, 新下标)。"""
    n = len(cmd)
    while i < n and cmd[i] in " \t":
        i += 1
    if i >= n:
        return "", i
    q = ""
    if cmd[i] in "'\"":
        q = cmd[i]
        i += 1
        buf = []
        while i < n:
            c = cmd[i]
            if c == q:
                i += 1
                break
            if q == '"' and c == "\\" and i + 1 < n:
                buf.append(cmd[i + 1])
                i += 2
                continue
            buf.append(c)
            i += 1
        return "".join(buf), i
    buf = []
    while i < n and cmd[i] not in " \t;|&<>\r\n":
        buf.append(cmd[i])
        i += 1
    return "".join(buf), i


def _redirection_targets(cmd: str) -> List[str]:
    out = []
    i, n = 0, len(cmd)
    while i < n:
        c = cmd[i]
        if c in "'\"":
            _, i = _read_token(cmd, i)
            continue
        if c == ">":
            j = i + 1
            if j < n and cmd[j] == ">":
                j += 1
            if j < n and cmd[j] == "&":
                i = j + 1
                continue
            tok, k = _read_token(cmd, j)
            if _usable(tok):
                out.append(_clean(tok))
            i = max(k, j)
            continue
        i += 1
    return out


def _segments(cmd: str) -> List[str]:
    """按未加引号的 | ; & 换行切段（用于识别 tee/sed/Set-Content 这类命令）。"""
    segs, buf = [], []
    i, n = 0, len(cmd)
    while i < n:
        c = cmd[i]
        if c in "'\"":
            q = c
            buf.append(c)
            i += 1
            while i < n:
                buf.append(cmd[i])
                if cmd[i] == q and cmd[i - 1] != "\\":
                    i += 1
                    break
                i += 1
            continue
        if c in "|;&\r\n":
            segs.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(c)
        i += 1
    if buf:
        segs.append("".join(buf))
    return segs


def _tokens(seg: str) -> List[str]:
    try:
        toks = shlex.split(seg, posix=False)
    except Exception:
        toks = seg.split()
    return [_clean(t) for t in toks if _clean(t)]


def _prog(tok: str) -> str:
    p = os.path.basename(_clean(tok)).lower()
    return p[:-4] if p.endswith(".exe") else p


def _segment_targets(seg: str) -> List[str]:
    toks = _tokens(seg)
    if not toks:
        return []
    head = _prog(toks[0])
    rest = toks[1:]
    out = []

    if head == "tee":
        out = [t for t in rest if not t.startswith("-")]
    elif head == "sed":
        flags = [t for t in rest if t.startswith("-")]
        if any(re.match(r"^-[a-zA-Z]*i", f) for f in flags):
            args = [t for t in rest if not t.startswith("-")]
            out = args[1:] if len(args) > 1 else []
    elif head in _PS_WRITE:
        i = 0
        while i < len(rest):
            if rest[i].lower() in ("-path", "-filepath", "-literalpath") and i + 1 < len(rest):
                out.append(rest[i + 1])
                i += 2
                continue
            i += 1
        if not out:
            pos = [t for t in rest if not t.startswith("-")]
            if len(pos) >= 1:
                out = [pos[0]]
    return [t for t in out if _usable(t)]


def targets(command: str) -> List[str]:
    """返回命令里能明确识别的写入目标路径（去重、最多 20 个）。"""
    cmd = str(command or "")
    if not cmd.strip():
        return []
    found = _redirection_targets(cmd)
    for seg in _segments(cmd):
        if _TEE_RE.search(seg) or "sed" in seg.lower() or "content" in seg.lower() \
                or "out-file" in seg.lower():
            found.extend(_segment_targets(seg))
    seen, out = set(), []
    for p in found:
        p = _clean(p)
        if os.sep == "\\":
            p = p.replace("\\", "/")
        while p.startswith("./"):
            p = p[2:]
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return out[:20]
