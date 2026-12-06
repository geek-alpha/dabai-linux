"""生效自检：有哪些核心改动还没进运行中的进程？

为什么必须有这个工具：harness.core_autorestart=false 时，改核心代码只记日志、
不重启——于是「改完了」和「改生效了」是两回事，而角色很容易把两者当成一件事
（实测踩过：连续 3 轮改 agent.py / memory.py 并声称「重启后生效」，实际进程
一直是同一个，改动全没进内存，验证数据自然毫无变化）。

用法：
  python tools/reload_check.py          # 列出未生效的核心改动
  python tools/reload_check.py --json   # 机器可读
  python tools/reload_check.py -q       # 只出结论行（PID/开关/判据那三行常量头不打印）
  python tools/reload_check.py --diag   # 未生效时追加跑一次重启体检（默认不跑，见下）

体检为什么默认关掉：它内部要起 restart_server.sh --check（timeout 60），在服务重启
窗口里能把一次普通自检拖成几十秒。判据本身只要 0.08s，不该被体检绑架。

注：输出一律用 ASCII 标记（[OK]/[!]）—— Windows 控制台默认 GBK，
    打印 ✅/⚠ 这类符号会直接 UnicodeEncodeError 把脚本搞崩。
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent


def _scan_core() -> list:
    """与 hot_reload._scan_core 保持一致：根目录 *.py + harness/*.py。"""
    files = [p for p in BASE.glob("*.py") if p.name != "__init__.py"]
    h = BASE / "harness"
    if h.is_dir():
        files += list(h.glob("*.py"))
    return files


def _proc_start() -> tuple:
    """当前 server 进程的 PID 与启动时间（秒）。

    Linux 优先（systemctl / /proc），Windows 兜底（powershell）。
    探测失败返回 (None, None) —— 调用方必须报 UNKNOWN，绝不能当成 [OK]。
    """
    if sys.platform.startswith("linux"):
        pid, started = _proc_start_linux()
        if pid:
            return pid, started
    return _proc_start_windows()


def _proc_start_linux() -> tuple:
    pid = None
    try:
        out = subprocess.run(
            ["systemctl", "show", "myservice.service", "-p", "MainPID", "--value"],
            capture_output=True, text=True, timeout=10)
        v = (out.stdout or "").strip()
        if v.isdigit() and int(v) > 0:
            pid = int(v)
    except Exception:
        pid = None
    if not pid:  # 兜底：扫 /proc 找 server.py
        try:
            for d in os.listdir("/proc"):
                if not d.isdigit():
                    continue
                try:
                    with open("/proc/%s/cmdline" % d, "rb") as f:
                        cmd = f.read().decode("utf-8", "ignore")
                except Exception:
                    continue
                if "server.py" in cmd:
                    pid = int(d)
                    break
        except Exception:
            pid = None
    if not pid:
        return None, None
    try:
        with open("/proc/%d/stat" % pid, "r") as f:
            stat = f.read()
        fields = stat[stat.rfind(")") + 2:].split()
        starttime = int(fields[19])  # 第 22 字段（starttime，clock ticks）
        hz = os.sysconf("SC_CLK_TCK") or 100
        btime = 0
        with open("/proc/stat", "r") as f:
            for line in f:
                if line.startswith("btime"):
                    btime = int(line.split()[1])
                    break
        if btime:
            return pid, btime + starttime / float(hz)
        with open("/proc/uptime", "r") as f:
            uptime = float(f.read().split()[0])
        return pid, time.time() - uptime + starttime / float(hz)
    except Exception:
        return None, None


def _python_procs_windows() -> list:
    """Windows 上运行中的 python 进程 [(pid, ppid, 启动时间戳, 命令行)]。

    为什么要带命令行：光按进程名分不出哪个是 server（本机同时跑着测试、子智能体、
    工具脚本的 python）。旧实现取「第一个 python.exe」当服务进程，一旦别的 python
    排在前面，判定就认错进程。

    为什么要带 ppid：自动重启是「先起子进程、旧进程再退场」，父子两个 server.py 会有
    一段时间同时活着（实测 2026-11-25：20612 → 10348）。只数进程个数必然把这段过渡
    态报成「两个服务并存」。
    """
    from datetime import datetime

    ps = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe' or Name='pythonw.exe'\" | "
          "ForEach-Object { \"$($_.ProcessId)|$($_.ParentProcessId)|$($_.CreationDate.ToString('o'))|$($_.CommandLine)\" }")
    try:
        # errors=replace：PowerShell 经管道输出的编码跟 locale 不一定一致，宁可出乱码
        # 也不能让 reader 线程抛 UnicodeDecodeError（实测会把整个体检吞成空串）。
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                             capture_output=True, text=True, errors="replace", timeout=30)
    except Exception:
        return []
    procs = []
    for line in (out.stdout or "").splitlines():
        parts = line.strip().split("|", 3)
        if len(parts) < 3:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
            started = datetime.fromisoformat(parts[2].strip()).timestamp()
        except Exception:
            continue
        procs.append((pid, ppid, started, parts[3].strip() if len(parts) > 3 else ""))
    return procs


def _proc_start_windows() -> tuple:
    """Windows 兜底：认命令行里带 server.py / launch.py 的进程。

    为什么必须认 launch.py：本机服务走 deploy/windows/launch.py 启动，runpy 执行
    server.py 后命令行里并没有 "server.py"（实测 2026-11-25：两个进程 24284/25256
    的命令行都只有 launch.py）。旧实现只认 server.py，认不出就退回「第一个
    python.exe」——实测把 index-tts 的 webui.py（pid 11492，anaconda 环境）当成大白
    服务，于是 reload_check 报「7 个核心文件未生效」，而实际 hot_reload_state.json
    的 pid 就是运行中的 25256，新代码早就加载好了。

    认不出服务进程时返回 (None, None)：上层报 UNKNOWN 比认错进程强（认错会让判据
    一直错，且看起来像真结论）。
    """
    cands = [p for p in _python_procs_windows()
             if "server.py" in p[3] or "launch.py" in p[3]]
    if not cands:
        return None, None
    snap = _loaded_state().get("pid")
    if snap:
        for pid, _ppid, started, _cmd in cands:
            if int(pid) == int(snap):
                return pid, started
    for pid, _ppid, started, cmd in cands:
        if "server.py" in cmd:
            return pid, started
    newest = max(cands, key=lambda p: p[2])
    return newest[0], newest[2]


def _autorestart_enabled() -> bool:
    try:
        with open(BASE / "settings.json", "r", encoding="utf-8") as f:
            cfg = json.load(f)
        return bool(((cfg or {}).get("harness") or {}).get("core_autorestart", False))
    except Exception:
        return False


LOADED_STATE = BASE / "data" / "hot_reload_state.json"


def _loaded_state() -> dict:
    """读 hot_reload 落盘的「已加载快照」（hot_reload._dump_loaded_state 写）。

    为什么不能只看进程启动时间：core_autorestart=true 时重启走 os.execv 自替换，
    PID 与 /proc/<pid>/stat 的 starttime 都冻结在进程创建时刻（实测 execv 前后
    19284→19284、ticks 1214348→1214348），于是「文件比进程新」在每次自动重启后
    依然成立，永远误报未生效。
    """
    try:
        with open(LOADED_STATE, "r", encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _restart_check_report() -> str:
    """跑一次重启体检：Linux 交给 tools/restart_server.sh --check，Windows 走原生体检。

    为什么必须分派：Windows 上根本没有 systemd，`bash` 还可能是 WSL 启动器。
    """
    if sys.platform.startswith("linux"):
        return _restart_check_linux()
    return _restart_check_windows()


def _restart_check_linux() -> str:
    """Linux：跑一次重启体检（tools/restart_server.sh --check），返回输出末尾。

    为什么由本工具来跑：reload_check 只知道「有改动没生效」，不知道「为什么
    没生效」——单元状态、端口、守护日志都在重启脚本的体检里。发现问题的工具
    顺手把证据留下，比让人再手敲一条命令可靠。

    防递归：重启脚本内部会回调本工具，所以给它 DABAI_NO_RECHECK=1，并把报告
    写到另一个文件，不覆盖上次真重启的报告。
    """
    script = BASE / "tools" / "restart_server.sh"
    if not script.is_file():
        # 返回说明而不是空串：空串会被上层当成「没跑过」，把失败伪装成提示
        return "体检脚本不存在：%s（Linux 下的重启体检靠它）" % script
    env = dict(os.environ)
    env["DABAI_NO_RECHECK"] = "1"
    env["DABAI_REPORT"] = str(BASE / "data" / "restart_check_report.txt")
    try:
        out = subprocess.run(["bash", str(script), "--check"],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=60, env=env)
    except Exception as e:
        return "体检脚本执行失败: %s" % e
    text = ((out.stdout or "") + (out.stderr or "")).strip()
    return text[-2000:] if len(text) > 2000 else text


def _windows_port_lines(server_pids: list) -> list:
    """server 进程正在监听的 TCP 端口（netstat -ano 按 PID 匹配，不猜端口号）。"""
    try:
        out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                             errors="replace", timeout=30)
    except Exception:
        return ["  监听端口: 查不到（netstat 不可用）"]
    pids = {str(p) for p in server_pids}
    found = set()
    for line in (out.stdout or "").splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        if "LISTEN" not in parts[3].upper() or parts[4] not in pids:
            continue
        found.add(parts[1])
    if not found:
        return ["  监听端口: 没有属于这些 PID 的 TCP 监听（服务没接住请求）"]
    return ["  监听端口: %s" % ", ".join(sorted(found))]


def _proc_roots(procs: list, all_procs: list) -> list:
    """这批 server 进程里，哪些是独立的服务实例。

    两种入参形状不同，别传错：procs=[(pid, 启动时间, 命令行)]（体检用的三元组），
    all_procs=[(pid, ppid, 启动时间, 命令行)]（_python_procs_windows 的原始四元组）。

    判据是 ppid 也在本批里：那它是自替换重启留下的链内子进程，跟父进程是同一个服务。
    父进程不在本批（launch.py 起的第一个进程 / 计划任务直接拉起）才算链首。
    """
    pids = {p for p, _t, _c in procs}
    ppid_of = {pid: ppid for pid, ppid, _t, _c in all_procs}
    return [p for p, _t, _c in procs if ppid_of.get(p) not in pids]


def _restart_check_windows() -> str:
    """Windows 版重启体检：没有 systemd，改看「哪些进程在跑、谁在听端口、怎么重启」。

    为什么不复用 tools/restart_server.sh：本机的 bash 是 WSL 启动器
    （C:\\Windows\\System32\\bash.exe），而 WSL 里没有 /bin/bash，脚本一行都跑不到；
    即便能跑，它整篇依赖 systemctl/ss/journalctl，读不出 Windows 的托管信息。

    实测 2026-10-08：这条 Linux 路径在本机返回空串、解码异常被吞在 reader 线程里，
    于是 --diag 反倒提示「加 --diag 再跑一次」——体检工具必须先能产出内容。
    """
    lines = ["Windows 体检（无 systemd，逐项读真实进程与端口）"]
    all_procs = _python_procs_windows()
    procs = [(p, t, c) for p, _pp, t, c in all_procs if "server.py" in c]
    if procs:
        for pid, started, _cmd in procs:
            lines.append("  server 进程 PID %d，起于 %s"
                         % (pid, time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(started))))
    else:
        lines.append("  未发现运行中的 server.py 进程 —— 服务没起来，改动自然不会生效")
    lines += _windows_port_lines([p for p, _t, _c in procs])
    roots = _proc_roots(procs, all_procs)
    if len(roots) > 1:
        lines.append("  [!] %d 个互不相干的 server.py 并存，端口只可能被其中一个占住：%s"
                     % (len(roots), ", ".join(str(p) for p in roots)))
    elif len(procs) > len(roots):
        lines.append("  进程父子链（自替换重启的过渡态，不是并存）：%s"
                     % " → ".join(str(p) for p, _t, _c in procs))
    lines.append("  托管方式: 无 systemd（Windows 原生）；热重载自动重启 core_autorestart=%s"
                 % ("true" if _autorestart_enabled() else "false"))
    lines.append("  重启办法: venv\\Scripts\\python.exe deploy\\windows\\launch.py"
                 "（或在 settings.json 置 harness.core_autorestart=true 让热重载自替换）")
    text = "\n".join(lines)
    try:
        rep = BASE / "data" / "restart_check_report.txt"
        rep.parent.mkdir(parents=True, exist_ok=True)
        with open(rep, "w", encoding="utf-8") as f:
            f.write("操作时间: %s\n%s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), text))
    except Exception:
        pass
    return text


def main(as_json=False, quiet=False, diag=False):
    pid, started = _proc_start()
    auto = _autorestart_enabled()
    files = _scan_core()
    state = _loaded_state()
    newest = max(files, key=lambda p: p.stat().st_mtime) if files else None
    res = {
        "pid": pid,
        "autorestart": auto,
        "started_at": (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(started))
                       if started else None),
        "newest_file": (newest.name if newest else None),
        "newest_mtime": (time.strftime("%Y-%m-%d %H:%M:%S",
                                       time.localtime(newest.stat().st_mtime))
                         if newest else None),
        "stale": [],
        "state_at": (time.strftime("%Y-%m-%d %H:%M:%S",
                                   time.localtime(state.get("at")))
                     if state and state.get("at") else None),
    }
    core_state = (state.get("core") or {}) if state else {}
    if core_state and pid and state.get("pid") and int(state["pid"]) != int(pid):
        # 快照不是本进程写的：被测试夹具或别的进程覆盖过。此时指纹比对会产出一整片假
        # 警报（实测 2026-09-14 06:40：全套测试把 {"core": {"/fake/core_x.py": [1,10]}}
        # 写进生产快照，本工具立刻报「44 个核心文件未生效」）。宁可降级判据并告警，
        # 也不拿别人的快照当权威。
        print("[!] 已加载快照的 pid=%s ≠ 运行中进程 pid=%s —— 快照不是本进程写的，"
              "降级用进程启动时间判定（自动重启后可能误报；下次重启会重建快照）。"
              % (state.get("pid"), pid))
        core_state = {}
    res["judge"] = "loaded_state" if core_state else "proc_start"
    if core_state:
        # 首选判据：守护落盘的已加载快照——直接比 mtime_ns+size，与重启方式无关
        for p in files:
            try:
                st = p.stat()
            except OSError:
                continue
            if core_state.get(str(p)) != [st.st_mtime_ns, st.st_size]:
                res["stale"].append({
                    "file": p.name,
                    "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
                    "ahead_sec": int(st.st_mtime - (state.get("at") or 0)),
                    "ago_sec": int(time.time() - st.st_mtime),
                })
    elif started:
        for p in files:
            m = p.stat().st_mtime
            if m > started + 1:  # 1 秒容差
                res["stale"].append({
                    "file": p.name,
                    "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(m)),
                    "ahead_sec": int(m - started),
                    "ago_sec": int(time.time() - m),
                })
    res["stale"].sort(key=lambda x: -x["ahead_sec"])
    res["stale_count"] = len(res["stale"])
    # 体检只在显式 --diag 时跑：默认路径必须保持秒级（判据 0.08s）
    res["restart_check"] = _restart_check_report() if (res["stale"] and diag) else ""
    if as_json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    # quiet 只砍这三行常量头（PID/开关/判据）：它们不随结论变，脚本里读是纯噪音。
    # 结论行、探测失败告警、未生效清单一律照打——省的是噪音，不是证据。
    if not quiet:
        print("运行中进程 PID %s，启动于 %s" % (res["pid"], res["started_at"]))
        print("自动重启（harness.core_autorestart）：%s"
              % ("开启" if auto else "关闭 ← 核心改动不会自动生效"))
        if res["judge"] == "loaded_state":
            print("判据：已加载快照（%s，落盘于 %s）"
                  % (LOADED_STATE.name, res.get("state_at") or "未知"))
        else:
            print("判据：进程启动时间 —— 已加载快照缺失（守护未重启或未开启热重载）；"
                  "该判据在自动重启后会误报")
    if not started and res["judge"] != "loaded_state":
        # 关键：探测失败 ≠ 已生效。旧版在这里静默放过，永远打印 [OK]，
        # 把“探测不到”伪装成“没问题”（实测踩过：agent.py 改完未生效却报 OK）。
        print("[?] 探测不到运行中进程 —— 无法判定改动是否生效（这不是 [OK]）。")
        print("    按修改时间列出的核心文件，请人工核对：")
        for p in sorted(files, key=lambda x: -x.stat().st_mtime)[:10]:
            print("   %-24s %s" % (p.name,
                                    time.strftime("%Y-%m-%d %H:%M:%S",
                                                  time.localtime(p.stat().st_mtime))))
        return 2
    if not res["stale"]:
        print("[OK] 运行中进程加载的就是当前磁盘版本")
        return 0
    print("[!] 有 %d 个核心文件的改动还没进运行中的进程：" % res["stale_count"])
    _ref = "已加载快照" if res["judge"] == "loaded_state" else "进程启动"
    # 两个数必须分开说：ahead_sec 是「改动时刻 vs 快照时刻」的时间差，跟「已经等了多久」
    # 无关。旧版只印 ahead_sec 且写成「比已加载快照晚 5086s」，实测被读成「卡死 84 分钟」
    # （真实情况是改动后只过了 20 秒，守护正在等本轮对话收尾）。
    for it in res["stale"][:15]:
        print("   %-24s 改于 %s（改动时刻晚于%s %ds；距今 %ds）"
              % (it["file"], it["mtime"], _ref, it["ahead_sec"], it.get("ago_sec") or 0))
    if not auto:
        print("\n原因：core_autorestart=false —— 需要手动重启 server.py 才会生效。")
    diag_text = res.get("restart_check")
    if diag_text:
        rep = BASE / "data" / "restart_check_report.txt"
        if quiet:
            # -q 的语义是「只出结论」：体检报告本来就已经落盘，脚本里再抄一遍
            # journal 尾巴只是把噪声搬个地方。指路就够，要点自己去看文件。
            print("重启体检 %d 行已落盘：%s" % (len(diag_text.splitlines()), rep))
        else:
            print("\n--- 重启体检（%s）---" % rep)
            print(diag_text)
    else:
        print("    要看为什么没生效，加 --diag 跑一次重启体检。")
    return 1


if __name__ == "__main__":
    _args = sys.argv[1:]
    sys.exit(main(as_json="--json" in _args, quiet=("--quiet" in _args or "-q" in _args),
                  diag=("--diag" in _args)))
