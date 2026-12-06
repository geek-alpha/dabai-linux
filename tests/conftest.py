# -*- coding: utf-8 -*-
"""pytest 会话级设置：临时根目录跟着可用空间走，不写死在 /tmp。

为什么：本机 /tmp 是 874M 的 tmpfs，而发布/打包类用例单次会话就要写 80M+
中间产物（实测跑十几次后 ENOSPC）。ENOSPC 会伪装成「测试莫名失败」——
失败原因跟被测代码毫无关系，这是最贵的一类假信号。主盘还有 28G。

为什么不用 --basetemp 写进 pyproject：那是绝对路径，Windows 上没有 /home，
而 pytest 建 basetemp 用的是不带 parents 的 mkdir，会直接 FileNotFoundError。
这里改成「先看 /tmp 剩余空间，不够才换」——Windows 上 /tmp 本来就够，逻辑自动跳过。

为什么设 PYTEST_DEBUG_TEMPROOT 而不是 config.option.basetemp：
tmpdir 插件在自己的 pytest_configure 里就调用 TempPathFactory.from_config 把
option.basetemp 读进 _given_basetemp，conftest 的 pytest_configure 更晚，改 option
已经无效；而 PYTEST_DEBUG_TEMPROOT 是在 getbasetemp() 时才读的，改得动。
"""

import os
import shutil
import tempfile
from pathlib import Path

import pytest

_MIN_FREE_BYTES = 2 * 1024 ** 3
_SUBDIR = "dabai-pytest"


def _roomier_root():
    """当前临时目录够大就返回 None（不动），否则返回一个够大的备用根。"""
    try:
        if shutil.disk_usage(tempfile.gettempdir()).free >= _MIN_FREE_BYTES:
            return None
    except OSError:
        return None

    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(Path.home(), ".cache")
    cand = Path(base) / _SUBDIR
    try:
        # pytest 建目录不带 parents，这里先把父级补齐
        cand.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(cand).free < _MIN_FREE_BYTES:
            return None
    except OSError:
        return None
    return cand


def pytest_configure(config):
    # 回环请求必须绕过代理：publish.py 用 netproxy 给测试子进程注入 HTTP(S)_PROXY，
    # 而 peer_social / vision 这些用例要打 127.0.0.1 上的临时服务。走代理就永远等不到
    # 响应，症状是「子进程没起来」（2026-12-07 发布流水线实测：单跑全绿、走流水线必红）。
    for k in ("NO_PROXY", "no_proxy"):
        parts = [p for p in os.environ.get(k, "").split(",") if p]
        for host in ("127.0.0.1", "localhost", "::1"):
            if host not in parts:
                parts.append(host)
        os.environ[k] = ",".join(parts)

    root = _roomier_root()
    if root is None:
        return
    os.environ["PYTEST_DEBUG_TEMPROOT"] = str(root)
    # 让测试代码里直接调 tempfile 的路径也落在同一块盘上
    os.environ.setdefault("TMPDIR", str(root))


@pytest.fixture(autouse=True)
def _tool_gate_without_project_scope(monkeypatch):
    """测试不跟本机的 project_session.json 走。

    永久白名单键现在带项目前缀；若测试机正好「进入」了某个项目，
    所有断言精确键（tool:todo_delete）的用例都会因前缀漂移而失败。
    """
    try:
        import tool_gate
    except Exception:
        return
    monkeypatch.setattr(tool_gate, "_PID_OVERRIDE", "", raising=False)
