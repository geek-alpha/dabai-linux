# -*- coding: utf-8 -*-
"""跨智能体文件写锁：主智能体与子智能体改同一个文件时必须排队。

为什么需要：`tool_sched.plan` 只解决「同一个 worker 的一轮里」写操作冲突；
多个子智能体（默认并发 4）+ 主智能体同时改同一个文件时，后写的会把先写的
成果直接吃掉，而且双方都以为写成功了。

实现要点：
  · 键来自 tool_sched.resource_key（已有的路径归一化/独占判定），shell 写命令
    额外解析目标路径，让 `echo x > a.py` 与 code_edit a.py 互斥；
  · 锁按事件循环隔离（asyncio.Lock 绑定循环），测试里多次 asyncio.run 互不污染；
  · 获取锁有等待上限，超时返回「忙」而不是无限挂住——宁可这一轮少做一步，
    也不让一个 worker 把并发槽位占死。
"""
from __future__ import annotations

import asyncio
import weakref
from contextlib import asynccontextmanager
from typing import List

from .tool_sched import EXCLUSIVE, is_readonly, resource_key


class LockBusy(RuntimeError):
    """等待文件锁超时。"""


# 只给「真的会改代码/文本文件」的工具上锁。不能把 is_readonly 判不出来的所有工具
# 都当成写工具全局串行：anim_download / pmx_to_vrm 这类媒体工具会被 4 个 worker
# 并行跑，一旦串行，并发能力直接归零，而它们几乎不会改同一份源码。
# 与 agent._DELIVERY_EDIT_TOOLS 保持同口径。
_FILE_WRITE_TOOLS = frozenset({
    "code_edit", "code_create_file", "code_append", "code_patch", "apply_patch",
    "patch_file", "multi_edit", "str_replace", "file_write", "file_edit",
    "write_file", "skill_dev_write_file", "skill_dev_edit", "skill_dev_create",
})


_LOOP_LOCKS = weakref.WeakKeyDictionary()


def _registry() -> dict:
    loop = asyncio.get_running_loop()
    reg = _LOOP_LOCKS.get(loop)
    if reg is None:
        reg = {}
        _LOOP_LOCKS[loop] = reg
    return reg


def _norm(path: str, base: str = "") -> str:
    import os
    try:
        p = str(path)
        if base and not os.path.isabs(p):
            p = os.path.join(str(base), p)
        return os.path.normcase(os.path.abspath(p))
    except Exception:
        return str(path)


def _explicit_paths(args, base: str = "") -> List[str]:
    """收集参数里明确写出的文件路径（支持 files="a,b" / edits=[{path}]）。

    必须按「每个文件一把锁」展开：resource_key 对多文件返回的是一个路径集合键，
    它和另一个 worker 的单文件键不相等，锁就失效了。
    """
    if not isinstance(args, dict):
        return []
    out = []

    def add(v):
        if not isinstance(v, str):
            return
        for part in v.replace("\n", ",").split(","):
            part = part.strip()
            if part:
                out.append(_norm(part, base))

    for k in ("path", "file", "target", "file_path", "filepath"):
        add(args.get(k))
    for k in ("files", "paths"):
        v = args.get(k)
        if isinstance(v, list):
            for item in v:
                if isinstance(item, dict):
                    for kk in ("path", "file", "target"):
                        add(item.get(kk))
                else:
                    add(item)
        else:
            add(v)
    for k in ("edits", "changes"):
        v = args.get(k)
        if isinstance(v, list):
            for item in v:
                if isinstance(item, dict):
                    for kk in ("path", "file", "target"):
                        add(item.get(kk))
    return sorted(set(out))


def keys_for(tool_name: str, args) -> List[str]:
    """这次调用要占用哪些锁键；只读调用返回空（不加锁）。"""
    name = str(tool_name or "")
    try:
        if is_readonly(name, args):
            return []
    except Exception:
        pass
    base = ""
    if isinstance(args, dict):
        base = str(args.get("root") or args.get("cwd") or "")
    # shell 写命令：只有能解析出明确目标文件时才加锁；解析不出（脚本内部写文件）
    # 就放行——否则所有长命令都会被一把全局锁串行掉。
    try:
        from . import shell_write
        if shell_write.is_shell_tool(name):
            paths = shell_write.targets(shell_write.command_of(args))
            if paths:
                return sorted({"::".join(("path", _norm(p, base))) for p in paths})
            return []
    except Exception:
        return []
    if name not in _FILE_WRITE_TOOLS:
        return []
    explicit = _explicit_paths(args, base)
    if explicit:
        return ["::".join(("path", p)) for p in explicit]
    key_args = args
    if base and isinstance(args, dict):
        # 相对路径先按 root/cwd 绝对化，否则「root 里的 a.py」和「cwd 里的 a.py」
        # 会被当成两个不同资源，锁形同虚设。
        key_args = dict(args)
        for k in ("path", "file", "files", "paths", "target", "file_path", "filepath"):
            v = key_args.get(k)
            if isinstance(v, str) and v.strip():
                key_args[k] = _norm(v, base)
    try:
        key = resource_key(name, key_args)
    except Exception:
        key = EXCLUSIVE
    if key == EXCLUSIVE:
        return ["exclusive"]
    return ["::".join(str(x) for x in key)]


def needs_lock(tool_name: str, args) -> bool:
    return bool(keys_for(tool_name, args))


@asynccontextmanager
async def write_lock(tool_name: str, args, owner: str = "", wait_timeout: float = 60.0):
    """占用该调用涉及的写锁；超时抛 LockBusy（调用方转成失败结果）。

    键按排序顺序获取，避免两个调用各持一半、互相等待。
    """
    keys = keys_for(tool_name, args)
    if not keys:
        yield
        return
    reg = _registry()
    locks = [reg.setdefault(k, asyncio.Lock()) for k in sorted(keys)]
    held = []
    try:
        for lk in locks:
            try:
                await asyncio.wait_for(lk.acquire(), timeout=max(0.1, float(wait_timeout)))
            except asyncio.TimeoutError:
                raise LockBusy(
                    f"文件正被其他智能体写入（{owner or 'unknown'} 等待超过 {wait_timeout:.0f}s）")
            held.append(lk)
        yield
    finally:
        for lk in reversed(held):
            try:
                lk.release()
            except Exception:
                pass
