# -*- coding: utf-8 -*-
"""shell_run 给子进程的输出编码容错：**只加 error handler，绝不换编码**。

为什么要有这组（2026-11-25 两轮实测）：

诱因是 Windows 的 python 子进程 stdout 跟 locale 走（cp936），脚本里 print 一个
✔/⚠ 就 UnicodeEncodeError 崩掉，命令带着非零退出码回来，看着像「脚本写错了」。
全仓 59 个 __main__ 入口都埋着这个雷。

试过的错解（留着防复发的墓碑）：一开始注入 PYTHONIOENCODING=utf-8:replace。单看
一条命令确实好了，但环境变量会传染整棵进程树 —— 全量立刻 15 failed / 8 errors，
全是 text=True 的 subprocess 调用在按 locale 解 UTF-8 字节，p.stdout 直接变 None。
输出编码是进程间的隐式契约，单方面换编码等于毁约。

现行解：PYTHONIOENCODING=<locale>:replace。字节流仍是 locale，只是碰到编不出来的
字符退化成 ?。两端都不用改，跨平台也不用判断中文/西文环境。
"""
from __future__ import annotations

import asyncio
import locale
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "skills" / "code_ops"))

import shell_impl  # noqa: E402

WINDOWS = os.name == "nt"
# 反证用例的前提是「子进程 stdout 跟 ANSI 代码页走」。机器开了 UTF-8 模式后
# （Windows UTF-8 beta / PYTHONUTF8=1）不注入也不崩，反证无从体现——那种环境下
# 跳过，别让它变成一条恒假的断言。
LOCALE_IS_GBK = locale.getpreferredencoding(False).lower() in (
    "cp936", "gbk", "gb2312", "cp936.0")
# ✔ 在 cp936 里没有码位：只要子进程还跟 locale 走，print 它必炸
NON_GBK = "\u2714"


def _probe(tmp_path: Path, code: str) -> Path:
    """落一个探针脚本 —— 避免把字符塞进命令行再和引号转义搏斗。"""
    p = tmp_path / "probe_out.py"
    p.write_text(code, encoding="utf-8")
    return p


def _run(cmd: str) -> str:
    return asyncio.run(shell_impl.shell_run({"command": cmd, "timeout": 120}))


@pytest.mark.skipif(not WINDOWS, reason="只有 Windows 的 cp936 控制台会复现这个崩溃")
def test_打印非GBK字符不再崩(tmp_path):
    """这是修 bug 的正例：以前 UnicodeEncodeError，现在必须正常退出。"""
    script = _probe(tmp_path, f"print({NON_GBK!r})\n")
    out = _run(f'"{sys.executable}" "{script}"')
    assert "[exit=0]" in out, out


@pytest.mark.skipif(not WINDOWS or not LOCALE_IS_GBK,
                    reason="反证只在子进程跟 cp936 走时有意义（当前 locale 非 GBK）")
def test_判别器_不注入就崩(tmp_path):
    """反证：同样脚本不注入就崩 —— 否则上一条是恒绿假测试，抓不住回归。"""
    script = _probe(tmp_path, f"print({NON_GBK!r})\n")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONIOENCODING"}
    r = subprocess.run([sys.executable, str(script)], capture_output=True, env=env)
    assert r.returncode != 0, "不注入居然成功了：说明 locale 不是 cp936，判别器无效"
    assert b"UnicodeEncodeError" in r.stderr, r.stderr[-400:]


def test_子进程自报的编码必须还是locale(tmp_path):
    """最强防回归：让子进程自己说 stdout.encoding 是什么。

    走的是 shell_run 的真实路径，判据是被测进程的自述而不是我的推断。一旦有人把注入
    改回 utf-8（历史上真发生过，全量 15 红），这条立刻红 —— 比断言字节更早、更直接。
    """
    enc = locale.getpreferredencoding(False)
    if enc.lower().replace("-", "").replace("_", "") not in ("cp936", "gbk", "gb2312", "gb18030"):
        pytest.skip(f"locale 编码 {enc}，本条只对中文 Windows 有意义")

    script = _probe(tmp_path, "import sys;print(sys.stdout.encoding)\n")
    out = _run(f'"{sys.executable}" "{script}"')
    assert "[exit=0]" in out, out
    got = out.lower().replace("-", "").replace("_", "")
    assert "utf8" not in got, f"子进程被换成了 UTF-8，契约破了：{out}"
    assert "gbk" in got or "cp936" in got or "gb2312" in got, out


def test_非python程序的GBK输出仍能解码():
    """注入的变量只对 python 生效；cmd 内建命令照样吐 GBK，_decode 的 gbk 回退要兜住。"""
    out = _run("echo 中文测试")
    assert "中文测试" in out, out
