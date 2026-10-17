"""后台任务强引用登记表 —— 防止 fire-and-forget 协程被 GC 静默回收。

Python 官方文档明确警告：`asyncio.create_task(coro)` 若调用方不保留返回值，
事件循环只对该 Task 持**弱引用**，任务可能在 await 期间被垃圾回收 —— 既无
结果也无异常，日志里查无痕迹。典型受害场景就是「发完不管」的后台协程：
汇报补投、断点恢复、TTS 收尾、记忆保存、画图任务登记。

本模块只做一件事：登记强引用，任务完成即移除。它不接管取消/等待语义 ——
需要显式控制生命周期的任务（如 state.active_task）仍应自行持有返回值。

用法：把 `asyncio.create_task(coro)` 换成 `task_registry.spawn(coro, name="xxx")`。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Coroutine, Optional, Set

logger = logging.getLogger("task_registry")

_TASKS: Set[asyncio.Task] = set()


def _on_done(task: asyncio.Task) -> None:
    _TASKS.discard(task)
    # 后台任务的异常没人 await，主动取一次并记日志，避免「任务没了，原因也没了」。
    if task.cancelled():
        return
    try:
        exc = task.exception()
    except Exception:
        return
    if exc is not None:
        logger.warning("后台任务异常(%s): %r", task.get_name(), exc)


def spawn(coro: Coroutine, name: str = "") -> Optional[asyncio.Task]:
    """登记并调度一个后台任务；返回 Task（调度失败返回 None，绝不抛给调用方）。

    必须在事件循环内调用（等价于 asyncio.create_task 的前置条件）。
    """
    try:
        task = asyncio.ensure_future(coro)
    except Exception as e:
        logger.warning("后台任务登记失败(%s): %s", name, e)
        return None
    if name:
        try:
            task.set_name(name)
        except Exception:
            pass
    _TASKS.add(task)
    task.add_done_callback(_on_done)
    return task


def pending() -> int:
    """当前在跑的后台任务数（诊断/自检用）。"""
    return len(_TASKS)
