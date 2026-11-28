# -*- coding: utf-8 -*-
"""shell 命令级只读判定 + 并行分批的回归。

为什么值得单独测：shell_run 是使用率最高的工具，它一律独占时整个并行机制等于没生效
（实测同轮 4 个只读诊断命令串行 12.7s，并行 3s）。这一层判定放宽了并行面，
所以每条「什么算只读」的边界都必须钉死，错的代价是数据被覆盖。
"""
import pytest

from harness.tool_sched import plan, shell_readonly, is_readonly, has_write_conflict


@pytest.mark.parametrize("cmd", [
    "dir", "ls", "ls -la", "tree", "pwd", "echo hi",
    "type a.txt", "cat a.txt", "head -n 5 log.txt",
    "rg TODO src", "grep -rn x .", "findstr abc log.txt",
    "git status", "git diff --stat", "git log --oneline -5", "git show HEAD",
    "tasklist", "netstat -ano", "ipconfig", "ping -n 4 127.0.0.1",
    "dir | findstr abc", "git log | head -5",
    "echo hi && dir", "dir 2>&1",
    # python 内联探查：写意向不明确 → 可与其它只读同批（命中率的全部意义就在这里）
    "venv\\Scripts\\python.exe -c \"print(1)\"",
    "python -c \"import os;print(os.getcwd())\"",
    "cd /d D:\\AI\\dabai && venv\\Scripts\\python.exe -c \"print(1)\"",
    "git status && python -c \"print(1)\"",
])
def test_readonly_commands(cmd):
    assert shell_readonly(cmd) is True, cmd


@pytest.mark.parametrize("cmd", [
    "dir > out.txt", "echo x >> f", "type a > b",
    "git commit -m x", "git push", "git checkout main", "git clean -fd",
    "del a.txt", "rm -rf x", "copy a b", "move a b", "mkdir d",
    "pip install requests", "npm install",
    "python -m pytest -q", "python -m py_compile x.py",
    # 跑脚本 / 内联代码里看得出写操作 → 写（宁可漏并行，不可错并行）
    "python tools/lesson_add.py hi",
    "venv\\Scripts\\python.exe -c \"open('x','w').write('a')\"",
    "python -c \"import shutil;shutil.rmtree('x')\"",
    "python -c \"import subprocess;subprocess.run(['ls'])\"",
    "python -c \"import os;os.remove('x')\"",
    "python -c \"open('a.txt','a').write('y')\"",
    "python", "curl -o f http://x", "taskkill /f /im a.exe",
    "tee f", "sed -i s/a/b/ f", "sort -o f a.txt", "find . -delete",
    "echo hi && del a.txt", "dir | tee f",
    "", "   ",
])
def test_write_commands(cmd):
    assert shell_readonly(cmd) is False, cmd


def test_unknown_program_is_write():
    """认不出的程序一律判写——宁可慢一轮，也不能让两条未知命令并行。"""
    assert shell_readonly("my_custom_tool --flag") is False


def test_one_write_segment_poisons_whole_command():
    """任何一段是写，整条就是写（&& / ; / | 都算）。"""
    for cmd in ("dir && git commit -m x", "dir; pip install x", "dir && echo a > f"):
        assert shell_readonly(cmd) is False


def test_is_readonly_two_levels():
    # 只传名字（缓存/统计调用方）：shell 永不算只读，行为与改动前一致
    assert is_readonly("shell_run") is False
    assert is_readonly("code_read") is True
    # 带 args：下沉到命令级判定
    assert is_readonly("shell_run", {"command": "dir"}) is True
    assert is_readonly("shell_run", {"command": "del a"}) is False
    assert is_readonly("run_shell", {"cmd": "git status"}) is True


def test_parallel_readonly_shell_batches():
    """4 条只读 shell 命令 → 一批并行（改动前是 4 批、并行度 1.0）。"""
    pending = [
        (0, "shell_run", {"command": "dir"}),
        (1, "shell_run", {"command": "git status"}),
        (2, "shell_run", {"command": "rg TODO src"}),
        (3, "shell_run", {"command": "tasklist"}),
    ]
    batches = plan(pending)
    assert len(batches) == 1
    assert len(batches[0]) == 4


def test_write_shell_stays_exclusive():
    """写命令仍独占：两种写命令绝不落在同一批。"""
    pending = [
        (0, "shell_run", {"command": "pip install a"}),
        (1, "shell_run", {"command": "npm install b"}),
    ]
    batches = plan(pending)
    assert len(batches) == 2


def test_readonly_shell_joins_readonly_batch():
    """只读 shell 与只读工具同批：读写混合轮里只读部分不被 shell 拖慢。"""
    pending = [
        (0, "shell_run", {"command": "dir"}),
        (1, "code_read", {"files": "a.py"}),
        (2, "read_json", {"path": "x.json"}),
        (3, "shell_run", {"command": "pip install c"}),
    ]
    batches = plan(pending)
    assert len(batches) == 2
    assert len(batches[0]) == 3
    assert [it[0] for it in batches[1]] == [3]


def test_write_conflict_ignores_readonly_shell():
    """只有只读 shell 的轮不算有写冲突。"""
    pending = [
        (0, "shell_run", {"command": "dir"}),
        (1, "shell_run", {"command": "git status"}),
    ]
    assert has_write_conflict(pending) is False
    assert has_write_conflict([
        (0, "shell_run", {"command": "pip install a"}),
        (1, "shell_run", {"command": "npm install b"}),
    ]) is True
