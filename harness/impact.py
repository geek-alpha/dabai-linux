# -*- coding: utf-8 -*-
"""改动影响面：这个 .py 被谁 import。

【为什么单独一个模块】
「改前必读」解决的是「这段代码你看过没有」；它管不到另一个更贵的问题——
你改的是一个**被别处依赖**的模块，签名/返回值一变，调用方可能全垮。
真实的坏味道不是没读文件，而是读了自己、改了导出接口、没看调用方。

这里只做一件很窄的事：给一个文件路径，回答「仓库里还有哪些 .py 通过 import
引用了它的模块名」。判定完全静态、保守：
  · 只认 `import X` / `from X import ...` 这种显式导入；
  · 模块名按文件名 stem 匹配（取点分模块的最后一段）；
  · 文件本身不导出任何公开 def/class → 直接判定「无影响面」，不扫全仓；
  · 结果按 (根目录, 模块名) 缓存，避免同一轮反复扫盘。

它只用于「提醒」，不用于拦截：导入关系不等于真的调用了被改的函数，
误报的代价是模型多读一个文件，远小于漏报的代价。
"""

from __future__ import annotations

import os
import re
import time
from typing import List

# 扫盘上限：一次提醒不值得把整个仓库翻一遍，够用即可。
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

# 只匹配行首的显式导入；注释里出现的 import 不参与（够用且便宜）。
_IMPORT_RE = re.compile(
    r"(?m)^\s*(?:from\s+([A-Za-z_][\w.]*)\s+import\b|import\s+([A-Za-z_][\w.]*))")
_DEF_RE = re.compile(r"(?m)^(?:async\s+def|def|class)\s+([A-Za-z_]\w*)")


def public_symbols(path: str) -> List[str]:
    """文件顶层的公开 def/class 名（最多 12 个）。读不到就返回空。"""
    try:
        if os.path.getsize(path) > _MAX_BYTES:
            return []
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return []
    return [n for n in _DEF_RE.findall(text) if not n.startswith("_")][:12]


def project_root(path: str) -> str:
    """最近的工程根：从文件所在目录向上找 .git；找不到就退回该文件目录。

    影响面必须在「这个文件所属的工程」里算：给 d:\\AI\\dabai 里的文件用外部
    项目的根去扫，会得出「没有调用方」的假结论。
    """
    try:
        cur = os.path.dirname(os.path.abspath(str(path or "")))
        probe = cur
        for _ in range(8):
            if os.path.isdir(os.path.join(probe, ".git")):
                return probe
            parent = os.path.dirname(probe)
            if parent == probe:
                break
            probe = parent
        return cur
    except Exception:
        return os.path.dirname(os.path.abspath(str(path or ""))) or "."


def importers(root: str, path: str) -> List[str]:
    """返回 import 了 path 这个模块的其它 .py（绝对路径，normcase）。

    path 不存在、不是 .py、或没有任何公开符号时返回 []。
    """
    try:
        src = os.path.abspath(str(path or ""))
        if not src.lower().endswith(".py") or not os.path.isfile(src):
            return []
        stem = os.path.splitext(os.path.basename(src))[0]
        if not stem.isidentifier():
            return []
        if not public_symbols(src):
            return []
        base = os.path.abspath(str(root or os.path.dirname(src) or "."))
        key = (os.path.normcase(base), stem)
        now = time.time()
        hit = _cache.get(key)
        if hit and hit[0] > now:
            return list(hit[1])
        found = _scan(base, stem, os.path.normcase(src))
        _cache[key] = (now + _CACHE_TTL, found)
        return list(found)
    except Exception:
        return []


def _scan(base: str, stem: str, self_abs: str) -> List[str]:
    out: List[str] = []
    seen = 0
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")]
        for fn in filenames:
            if not fn.endswith(".py"):
                continue
            fp = os.path.join(dirpath, fn)
            if os.path.normcase(os.path.abspath(fp)) == self_abs:
                continue
            seen += 1
            if seen > _MAX_FILES:
                return out
            try:
                if os.path.getsize(fp) > _MAX_BYTES:
                    continue
                with open(fp, "r", encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError:
                continue
            if stem not in text:      # 便宜预筛：连模块名都没出现就不必正则
                continue
            for m in _IMPORT_RE.finditer(text):
                mod = m.group(1) or m.group(2) or ""
                if mod and mod.split(".")[-1] == stem:
                    out.append(os.path.normcase(os.path.abspath(fp)))
                    break
    return out
