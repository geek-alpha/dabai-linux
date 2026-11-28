# -*- coding: utf-8 -*-
"""运行版本指纹：回答「现在跑的代码，和磁盘上的是不是同一份」。

为什么需要：长任务跑在内存里的代码是进程启动那一刻加载的；磁盘上的文件随时
可能被改（包括自我迭代、人工热修）。没有指纹时，「我刚改的逻辑怎么没生效」
只能靠猜，最后误判成模型不听话。

做法：进程启动时对关键文件算一次内容摘要，之后每轮只做 stat（mtime/size 变了
才重算）。metrics() 输出：
    code_fp       进程启动时的代码指纹（本轮实际在跑的版本）
    code_disk_fp  磁盘当前指纹
    code_dirty    两者不一致 = 有改动尚未生效（热重载还没轮到本进程）
"""
from __future__ import annotations

import hashlib
import os
import threading

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 只盯「行为直接相关」的入口与护栏文件：改它们会让当前进程的行为与磁盘不一致。
WATCH = (
    "agent.py",
    "server.py",
    "harness/delivery.py",
    "harness/turn_budget.py",
    "harness/reviewer.py",
    "harness/task_context.py",
    "sub_agents.py",
)

_LOCK = threading.Lock()
_CACHE: dict = {}          # path -> (mtime_ns, size, digest)


def _file_digest(path: str) -> str:
    try:
        st = os.stat(path)
    except OSError:
        return ""
    key = (st.st_mtime_ns, st.st_size)
    with _LOCK:
        hit = _CACHE.get(path)
        if hit and hit[0] == key[0] and hit[1] == key[1]:
            return hit[2]
    try:
        with open(path, "rb") as f:
            h = hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return ""
    with _LOCK:
        _CACHE[path] = (key[0], key[1], h)
    return h


def parts() -> dict:
    """每个被盯文件的内容摘要（缺失文件为空串）。"""
    return {rel: _file_digest(os.path.join(BASE, rel)) for rel in WATCH}


def fingerprint(p: dict = None) -> str:
    p = p if p is not None else parts()
    h = hashlib.sha256()
    for rel in WATCH:
        h.update(rel.encode("utf-8"))
        h.update((p.get(rel) or "").encode("utf-8"))
    return h.hexdigest()[:12]


_AT_START = parts()
_START_FP = fingerprint(_AT_START)


def dirty_files() -> list:
    """启动后又被改过（当前进程还没生效）的文件。"""
    now = parts()
    return [rel for rel in WATCH if (now.get(rel) or "") != (_AT_START.get(rel) or "")]


def metrics() -> dict:
    """轮次指标字段；任何异常都降级为空字典，绝不影响主流程。"""
    try:
        now = parts()
        fp = fingerprint(now)
        return {
            "code_fp": _START_FP,
            "code_disk_fp": fp,
            "code_dirty": bool(fp != _START_FP),
        }
    except Exception:
        return {}


def describe() -> str:
    """人读的一行版本说明（启动日志/自检用）。"""
    d = dirty_files()
    return f"code_fp={_START_FP}" + (f"，磁盘已变更未生效：{', '.join(d[:5])}" if d else "，磁盘一致")
