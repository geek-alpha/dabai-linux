#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""reload_check 体检的进程判据契约：父子链不是「并存」。

背景（2026-11-25）：自替换重启是「先起子进程、旧进程再退场」，中间有一段时间父子两个
server.py 同时活着（实测 20612 → 10348，CreationDate 都在 12:34:04）。旧实现只数进程
个数，于是每次重启的过渡态都被报成「2 个 server.py 进程并存，端口只可能被其中一个占住」
——照它去「排掉重复进程」是白折腾。

契约：
  1. ppid 也在本批里的进程 = 链内子进程，不算独立服务；只有链首算 root
  2. roots > 1 才报「并存」，且必须点名是哪几个
  3. 只有一条链时报「父子链」，且明确写「不是并存」
  4. 进程行解析必须带出 ppid（`pid|ppid|iso时间|命令行` 四段）
"""
import importlib.util
import types
from pathlib import Path

import pytest

BASE = Path(__file__).resolve().parents[1]

START_ISO = "2026-11-25T12:34:04.0000000+08:00"


def _load_reload_check():
    """tools/ 不是包，按文件路径加载。每次调用都拿一份干净模块，避免用例互相污染。"""
    path = BASE / "tools" / "reload_check.py"
    spec = importlib.util.spec_from_file_location("reload_check_proctree_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _fake_procs_output(rows):
    """rows: [(pid, ppid, cmd)]，冒充 PowerShell 的 `pid|ppid|iso|cmd` 输出。"""
    lines = ["%d|%d|%s|%s" % (pid, ppid, START_ISO, cmd) for pid, ppid, cmd in rows]
    return types.SimpleNamespace(stdout="\r\n".join(lines) + "\r\n", stderr="", returncode=0)


# ---------- 1/4：ppid 必须被解析出来 ----------

def test_procs_parse_carries_ppid(monkeypatch):
    mod = _load_reload_check()
    rows = [(20612, 15248, "python.exe server.py"), (10348, 20612, "python.exe server.py")]
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: _fake_procs_output(rows))

    procs = mod._python_procs_windows()

    assert [p[0] for p in procs] == [20612, 10348]
    assert [p[1] for p in procs] == [15248, 20612], "ppid 没解析出来，父子链判定就无从谈起"
    assert all("server.py" in p[3] for p in procs)


def test_procs_skip_malformed_ppid(monkeypatch):
    """ppid 段坏掉的行整行丢弃：宁可少一个进程，也不拿错的父子关系下结论。"""
    mod = _load_reload_check()
    out = types.SimpleNamespace(
        stdout="111|notanppid|%s|python.exe server.py\r\n222|333|%s|python.exe server.py\r\n"
               % (START_ISO, START_ISO), stderr="", returncode=0)
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: out)

    procs = mod._python_procs_windows()

    assert [p[0] for p in procs] == [222]


# ---------- 2：roots 判定 ----------

def _roots_of(rows):
    """rows=[(pid, ppid)] → (procs 三元组, all_procs 四元组)，两种形状一次造对。"""
    all_procs = [(pid, ppid, 0.0, "python.exe server.py") for pid, ppid in rows]
    procs = [(p, t, c) for p, _pp, t, c in all_procs]
    return procs, all_procs


def test_roots_fold_single_chain():
    mod = _load_reload_check()
    procs, all_procs = _roots_of([(20612, 15248), (10348, 20612)])

    assert mod._proc_roots(procs, all_procs) == [20612], "链首之外的都是过渡态子进程"


def test_roots_fold_three_generations():
    mod = _load_reload_check()
    procs, all_procs = _roots_of([(10, 1), (11, 10), (12, 11)])
    assert mod._proc_roots(procs, all_procs) == [10]


def test_roots_keep_independent_processes():
    """两个进程的爹都在批外 = 两个独立服务，这才是真的并存。"""
    mod = _load_reload_check()
    procs, all_procs = _roots_of([(10, 1), (20, 2)])
    assert mod._proc_roots(procs, all_procs) == [10, 20]


# ---------- 3：体检输出口径 ----------

@pytest.fixture
def diag_env(monkeypatch):
    mod = _load_reload_check()
    monkeypatch.setattr(mod, "_windows_port_lines", lambda pids: ["  监听端口: 0.0.0.0:8008"])
    monkeypatch.setattr(mod, "_autorestart_enabled", lambda: True)
    return mod


def _run_report(mod, monkeypatch, rows):
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: _fake_procs_output(rows))
    return mod._restart_check_windows()


def test_report_chain_is_not_reported_as_duplicate(diag_env, monkeypatch):
    text = _run_report(diag_env, monkeypatch,
                       [(20612, 15248, "python.exe server.py"),
                        (10348, 20612, "python.exe server.py")])

    assert "互不相干的 server.py 并存" not in text, "父子链被当成两个服务并存——旧误报又回来了"
    assert "20612 → 10348" in text
    assert "不是并存" in text


def test_report_independent_still_warns(diag_env, monkeypatch):
    text = _run_report(diag_env, monkeypatch,
                       [(10, 1, "python.exe server.py"), (20, 2, "python.exe server.py")])

    assert "互不相干的 server.py 并存" in text
    assert "10, 20" in text


def test_report_single_process_no_chain_line(diag_env, monkeypatch):
    text = _run_report(diag_env, monkeypatch, [(10348, 20612, "python.exe server.py")])

    assert "互不相干的" not in text
    assert "父子链" not in text
