# -*- coding: utf-8 -*-
"""符号级引用：谁还在用这个名字。

影响面提示原来只到「谁 import 了这个模块」，命中范围太粗：改一个模块内部的
私有函数也会被提醒，而改一个被 20 个文件调用的公共函数却只要「读过其中一个
调用方」就不再提醒。这里补上第二层——按符号名找引用方，只在**签名/定义真的
变了**的时候才问「这些调用点你看过吗」。

零依赖、纯静态：按标识符做词边界搜索，不解析 AST。误报的代价是模型多读一个
文件；漏报的代价是改崩调用方，所以宁可粗一点。
"""

from __future__ import annotations

import os
import re
import time
from typing import List

_MAX_FILES = 4000
_MAX_BYTES = 512 * 1024
_CACHE_TTL = 600.0
_cache = {}

_SKIP_DIRS = {
    ".git", ".hg", ".svn", "venv", ".venv", "env", "node_modules",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    "data", "logs", "dist", "build", ".idea", ".vscode", ".cache",
    "site-packages", "turn_snapshots",
}

# 只认顶层/方法级的 def/class 定义行（含缩进），用于判断「定义变没变」。
_DEF_LINE_RE = re.compile(
    r"(?m)^[ \t]*(?:async[ \t]+)?(?:def|class)[ \t]+([A-Za-z_]\w*)[^\n]*")


def changed_symbols(old_text: str, new_text: str) -> List[str]:
    """两次编辑片段之间「定义发生变化」的符号名。

    覆盖两种真实场景：
      · 改签名：同名 def/class 的定义行不同；
      · 改名：旧名消失、新名出现。
    只看片段、不做全量解析：模型改的正是这两个字符串，够用且零成本。
    """
    def _defs(text):
        out = {}
        for m in _DEF_LINE_RE.finditer(str(text or "")):
            out[m.group(1)] = m.group(0).strip()
        return out

    old, new = _defs(old_text), _defs(new_text)
    if not old and not new:
        return []
    names = []
    for name, line in new.items():
        if name not in old or old[name] != line:
            names.append(name)
    for name in old:
        if name not in new:
            names.append(name)
    return sorted(set(names))[:8]


def referencing_files(root: str, symbol: str, limit: int = 20) -> List[str]:
    """仓库里出现 symbol 的其它 .py（绝对路径、normcase）。

    只做词边界匹配；调用方自己定义同名函数的文件也会命中——这正是想要的
    「所有可能受影响的地方」。
    """
    sym = str(symbol or "").strip()
    if len(sym) < 2 or not sym.isidentifier():
        return []
    base = os.path.abspath(str(root or "."))
    key = (os.path.normcase(base), sym)
    now = time.time()
    hit = _cache.get(key)
    if hit and hit[0] > now:
        return list(hit[1])
    try:
        pat = re.compile(r"\b" + re.escape(sym) + r"\b")
    except re.error:
        return []
    found: List[str] = []
    seen = 0
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")]
        for fn in filenames:
            if not fn.endswith(".py"):
                continue
            seen += 1
            if seen > _MAX_FILES or len(found) >= limit:
                _cache[key] = (now + _CACHE_TTL, found)
                return list(found)
            fp = os.path.join(dirpath, fn)
            try:
                if os.path.getsize(fp) > _MAX_BYTES:
                    continue
                with open(fp, "r", encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError:
                continue
            if pat.search(text):
                found.append(os.path.normcase(os.path.abspath(fp)))
    _cache[key] = (now + _CACHE_TTL, found)
    return list(found)
