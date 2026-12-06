#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""延迟自重启：先把当前进程扛下来，等它把话说完，再接手重启服务。

为什么不由 hot_reload 干这件事：热重载在「检测到核心改动」时会先看忙闲，
遇到子智能体/对话轮在跑就无限期推迟（实测推迟了 70 分钟还没重启），
改代码的人只能干等。这里换个思路——重启这件事本身不着急，但必须**确定发生**。

顺序是关键：端口只有一个，新进程先起会 bind 失败，所以必须
  1. 杀掉占着端口的旧进程（先放它把最后一句话说完整）
  2. 再拉 deploy/windows/launch.py（走 launch.py 才能带上 secrets.env，
     直接 Popen(server.py) 会丢掉密钥——这是 Windows 上没有 systemd 的代价）
  3. 盯端口直到 LISTENING，失败重试一次，全过程写 data/restart_status.txt

自检：--check 只报告会杀掉谁、会用什么命令起，不动进程。

--detach：先把自己的进程树关系甩掉再干活。调用方是服务进程的后代时（agent 的 shell
就跑在服务进程里）必须加——杀旧进程用的是 taskkill /T，会顺着父子链一路杀，
包括正在重启的那个脚本自己，结果是「旧进程杀了、新进程没起、服务彻底没了」。
"""
from __future__ import annotations

import argparse
import datetime
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATUS_FILE = ROOT / "data" / "restart_status.txt"
LAUNCH_LOG = ROOT / "data" / "restart_launch.log"

DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200


def _now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def port_owners(port: int) -> list[int]:
    """谁在 LISTEN 这个端口。用 netstat 而不是 psutil：后者不是必装依赖。"""
    try:
        out = subprocess.run(
            ["netstat", "-ano"], capture_output=True, text=True, timeout=20,
            encoding="utf-8", errors="replace",
        ).stdout
    except Exception as exc:
        print(f"[!] netstat 失败：{exc}", file=sys.stderr)
        return []
    pids: list[int] = []
    pat = re.compile(rf"^\s*TCP\s+\S+:{port}\s+\S+\s+LISTENING\s+(\d+)\s*$", re.M)
    for m in pat.finditer(out):
        pid = int(m.group(1))
        if pid and pid not in pids:
            pids.append(pid)
    return pids


def _listening(port: int) -> bool:
    return bool(port_owners(port))


def _write(msg: str) -> None:
    STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with STATUS_FILE.open("a", encoding="utf-8") as f:
        f.write(msg + "\n")
    print(msg, flush=True)


def _kill(pid: int) -> bool:
    try:
        r = subprocess.run(
            ["taskkill", "/PID", str(pid), "/F", "/T"],
            capture_output=True, text=True, timeout=30,
            encoding="utf-8", errors="replace",
        )
        return r.returncode == 0
    except Exception as exc:
        print(f"[!] taskkill {pid} 失败：{exc}", file=sys.stderr)
        return False


def _spawn() -> subprocess.Popen:
    LAUNCH_LOG.parent.mkdir(parents=True, exist_ok=True)
    log = LAUNCH_LOG.open("a", encoding="utf-8", errors="replace")
    log.write(f"\n===== {_now()} 由 restart_graceful 启动 =====\n")
    log.flush()
    return subprocess.Popen(
        [sys.executable, str(ROOT / "deploy" / "windows" / "launch.py")],
        cwd=str(ROOT),
        stdout=log, stderr=subprocess.STDOUT,
        creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
        close_fds=True,
    )


def _detach(argv: list[str]) -> int:
    """用 WMI 起一个自己：新进程挂在 WmiPrvSE 下，与原进程树没有父子关系，
    taskkill /T 杀旧进程时碰不到它。"""
    cmd = subprocess.list2cmdline([sys.executable, str(Path(__file__).resolve()), *argv])
    ps = (
        "Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
        "-Arguments @{CommandLine='" + cmd.replace("'", "''") + "'}"
    )
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True, timeout=60,
                           encoding="utf-8", errors="replace")
    except Exception as exc:
        print(f"[!] 脱钩失败：{exc}", file=sys.stderr)
        return 1
    out = (r.stdout or "").strip()
    if r.returncode != 0 or not out.endswith("0"):
        print(f"[!] 脱钩失败（rc={r.returncode}）：{out or r.stderr}", file=sys.stderr)
        return 1
    print(f"[i] 已脱离进程树，重启由独立进程接手：{cmd}", flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="延迟重启大白服务")
    ap.add_argument("--delay", type=float, default=40.0, help="等多少秒再动手（让当前回复先发出去）")
    ap.add_argument("--port", type=int, default=8008)
    ap.add_argument("--check", action="store_true", help="只报告计划，不动进程")
    ap.add_argument("--detach", action="store_true",
                    help="先脱离当前进程树再干（在服务进程里发起的重启必须加，否则会把重启器自己杀掉）")
    ap.add_argument("--detached", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()

    if args.detach and not args.detached:
        rest = ["--delay", str(args.delay), "--port", str(args.port), "--detached"]
        if args.check:
            rest.append("--check")
        return _detach(rest)

    owners = port_owners(args.port)
    if args.check:
        print(f"端口 {args.port} LISTENING 的进程：{owners or '无'}")
        print(f"延迟：{args.delay}s 后杀掉它们，再用 {sys.executable} deploy/windows/launch.py 起新进程")
        print(f"状态写：{STATUS_FILE}")
        return 0
    if not owners:
        print(f"[!] 端口 {args.port} 没人监听，没必要重启", file=sys.stderr)
        return 2

    time.sleep(max(0.0, args.delay))

    _write(f"[{_now()}] 重启开始：旧 PID {owners}（端口 {args.port}）")
    for pid in owners:
        ok = _kill(pid)
        _write(f"[{_now()}] 杀 {pid}：{'成功' if ok else '失败'}")

    for _ in range(40):
        if not _listening(args.port):
            break
        time.sleep(0.5)
    else:
        _write(f"[{_now()}] 端口仍被占用，放弃启动（避免 bind 冲突）")
        return 1

    for attempt in (1, 2):
        p = _spawn()
        _write(f"[{_now()}] 第 {attempt} 次启动 launch.py，pid={p.pid}")
        for _ in range(180):  # 最多等 90 秒
            if _listening(args.port):
                _write(f"[{_now()}] 端口 {args.port} 已 LISTENING，新进程 {port_owners(args.port)} → 成功")
                return 0
            time.sleep(0.5)
        _write(f"[{_now()}] 第 {attempt} 次启动 90 秒内没起来")
    _write(f"[{_now()}] 重启失败：服务当前未监听，需手动跑 deploy/windows/launch.py")
    return 1


if __name__ == "__main__":
    sys.exit(main())
