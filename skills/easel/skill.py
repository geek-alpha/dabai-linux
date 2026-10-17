"""Easel 短视频引擎直连（easel）—— 大白直接驱动 Easel 的脚本层，绕开 openclaw 中间 agent。

为什么要有这个技能：
Easel（github.com/ZJU-REAL/Easel）自带一个 openclaw agent 运行时——`easel chat` / `easel skill`
本质都是 `openclaw_base_cmd() + tui`（见 easel/cli.py:51-74），即「再起一个 agent 来干这活」。
两层 agent 套娃的代价是真实的：人设偏好（音色/字体）要在中间那层的会话历史里活下来，
而 openclaw/workspace/AGENTS.md 自己承认画像「超长会话被压缩后可能丢」（easel/cli.py:70 注释）。
实测症状：同一个人两条片子，一条克隆音色、一条退到 edge。

Easel 的执行层其实全是纯 CLI 脚本（skills/shared/scripts/*.py + 各 SKILL 自带 scripts/），
没有一条依赖 openclaw。本技能把「根路径 + 脚本白名单 + .env 真相源」固化成代码，
大白一条调用直达脚本，中间不再有第二个 agent 的自主选型。

工具：
- easel_check  环境体检：根路径/版本/解释器/人设音色/.env/脚本清单/ffmpeg/最近产物
- easel_run    白名单脚本执行：cwd=Easel 根，自动注入 .env 与 UTF-8，回读产物路径
"""
from __future__ import annotations

import json
import os
import re
import shlex
import socket
import subprocess
import time
from pathlib import Path

ROOT_CANDIDATES = (r"D:\AI\repos\Easel",)

VOICE_KEYS = ("VOICE_PROVIDER", "VOICE_LOCAL", "VOICE_REF", "VOICE_SPEED",
              "INDEX_TTS_REF", "INDEX_TTS_SPEED", "INDEX_TTS_SERVER")

ARTIFACT_RE = re.compile(
    r"^[\w./\\-]+\.(?:mp4|mov|mkv|mp3|wav|m4a|flac|srt|ass|vtt|png|jpg|jpeg|webp|json|txt|md)$",
    re.I)

MAX_TAIL = 3500


def _err(msg: str) -> str:
    return "✘ " + msg


# ---------------- 根目录与解释器 ----------------

def _find_root():
    """定位 Easel 根：环境变量 EASEL_ROOT > 候选路径 > 当前工作区。返回 (Path, err)。"""
    cands = []
    env = (os.environ.get("EASEL_ROOT") or "").strip()
    if env:
        cands.append(env)
    cands.extend(ROOT_CANDIDATES)
    cands.append(os.getcwd())
    for c in cands:
        p = Path(c)
        try:
            if (p / ".env").is_file() and (p / "skills" / "shared" / "scripts").is_dir():
                return p, None
        except OSError:
            continue
    return None, ("找不到 Easel 根目录（判据：同时存在 .env 与 skills/shared/scripts/）。试过："
                  + "、".join(str(c) for c in cands) + "；可用环境变量 EASEL_ROOT 指定。")


def _python(root: Path):
    """选解释器：EASEL_PY > 项目内 venv > py 启动器。返回 (命令, 说明)。"""
    env_py = (os.environ.get("EASEL_PY") or "").strip()
    if env_py and Path(env_py).exists():
        return env_py, "EASEL_PY 指定"
    for rel in (".venv/Scripts/python.exe", "venv/Scripts/python.exe",
                ".venv/bin/python", "venv/bin/python"):
        cand = root / rel
        if cand.exists():
            return str(cand), "项目内 " + rel
    return "py", "系统 py 启动器"


def _scripts_index(root: Path):
    """脚本名 -> 路径。扫 shared/scripts 与各 SKILL 自带 scripts；同名以 shared 优先。"""
    idx = {}
    for pat in ("skills/shared/scripts/*.py", "skills/openclaw/*/scripts/*.py"):
        for p in sorted(root.glob(pat)):
            if p.name.startswith("_"):
                continue
            idx.setdefault(p.stem, p)
    return idx


def _read_env(root: Path):
    """只解析 .env 的键值（不 export、不打印密钥）。返回 dict。"""
    out = {}
    try:
        for line in (root / ".env").read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


def _port_open(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _which(exe: str):
    for d in (os.environ.get("PATH") or "").split(os.pathsep):
        if not d:
            continue
        cand = Path(d) / (exe + (".exe" if os.name == "nt" else ""))
        if cand.exists():
            return str(cand)
    return None


# ---------------- 工具 ----------------

def easel_check(args: dict) -> str:
    root, err = _find_root()
    if err:
        return _err(err)
    py, py_src = _python(root)
    idx = _scripts_index(root)
    env = _read_env(root)

    lines = ["Easel 体检", "  根目录：%s" % root, "  解释器：%s（%s）" % (py, py_src)]

    try:
        g = subprocess.run(["git", "-C", str(root), "log", "-1", "--oneline"],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=30)
        if g.returncode == 0 and g.stdout.strip():
            lines.append("  版本：%s" % g.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass

    lines.append("  脚本：%d 个（easel_run 可直接调）" % len(idx))

    lines.append("  人设音色（真相源 %s/.env）：" % root)
    for k in VOICE_KEYS:
        if k in env:
            lines.append("    %s=%s" % (k, env[k] or "（空）"))
    prov = env.get("VOICE_PROVIDER", "").strip()
    local = env.get("VOICE_LOCAL", "").strip()
    if prov:
        lines.append("    → 实际引擎：闭源云 %s" % prov)
    elif local:
        lines.append("    → 实际引擎：本地克隆（%s），tts.py speak 不带 --engine 即命中" % local)
    else:
        lines.append("    → 实际引擎：edge（机械音，人设音色未配置）")
    ref = env.get("INDEX_TTS_REF", "").strip()
    if ref:
        rp = Path(ref)
        lines.append("    参考音频：%s" % ("存在 ✔ %s" % rp if rp.exists() else "缺失 ✘ " + ref))
    srv = env.get("INDEX_TTS_SERVER", "").strip()
    if srv:
        m = re.search(r"//([^:/]+):(\d+)", srv)
        if m:
            up = _port_open(m.group(1), int(m.group(2)))
            lines.append("    推理服务：%s %s" % (
                srv,
                "端口在听 ✔（tts_index speak 缺 gradio_client 会自动切 conda env 重跑；"
                "check 子命令不切，报错属预期）" if up else
                "未监听 ✘（用 easel_run tts_index check 看启动方式）"))

    for exe in ("ffmpeg", "ffprobe"):
        p = _which(exe)
        lines.append("  %s：%s" % (exe, p or "未找到 ✘"))

    outs = root / "outputs"
    if outs.is_dir():
        recent = sorted((d for d in outs.iterdir() if d.is_dir() and not d.name.startswith("_")),
                        key=lambda d: d.stat().st_mtime, reverse=True)[:5]
        if recent:
            lines.append("  最近产物：")
            for d in recent:
                f = d / "final.mp4"
                lines.append("    %s%s" % (d.name, "  final.mp4 %.1fMB" % (f.stat().st_size / 1048576)
                                           if f.is_file() else "  （无 final.mp4）"))
    lines.append("\n脚本清单：")
    names = sorted(idx)
    for i in range(0, len(names), 6):
        lines.append("  " + "  ".join(names[i:i + 6]))
    return "\n".join(lines)


def easel_run(args: dict) -> str:
    root, err = _find_root()
    if err:
        return _err(err)

    name = str(args.get("script") or "").strip()
    if not name:
        return _err("缺少 script 参数（脚本名，如 tts / assemble / tts_index / render_card）")

    idx = _scripts_index(root)
    if name not in idx:
        near = [k for k in sorted(idx) if name.lower() in k.lower()][:8]
        return _err("脚本 %r 不在白名单。近似：%s。清单用 easel_check 看。" %
                    (name, "、".join(near) or "无"))

    raw = args.get("args") or []
    if isinstance(raw, str):
        raw = shlex.split(raw)
    elif isinstance(raw, (list, tuple)):
        raw = [str(x) for x in raw]
    else:
        return _err("args 需为字符串数组，如 [\"speak\", \"--text\", \"你好\"]")

    try:
        timeout = int(args.get("timeout") or 600)
    except (TypeError, ValueError):
        timeout = 600

    py, _ = _python(root)
    script_path = idx[name]
    cmd = [py, str(script_path)] + raw

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env.setdefault("EASEL_ROOT", str(root))

    t0 = time.time()
    try:
        proc = subprocess.run(cmd, cwd=str(root), env=env, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return _err("超时 %ds：%s %s\n（长任务请提高 timeout，或拆成小步重跑）"
                    % (timeout, script_path.name, " ".join(raw)))
    except OSError as e:
        return _err("启动失败：%s" % e)
    cost = time.time() - t0

    head = "exit=%d  耗时 %.1fs\n$ %s %s" % (proc.returncode, cost, script_path.name, " ".join(raw))
    out = (proc.stdout or "").strip()
    errout = (proc.stderr or "").strip()

    parts = [("✔ " if proc.returncode == 0 else "✘ ") + head]
    if out:
        parts.append("--- stdout 尾部 ---\n" + (out[-MAX_TAIL:] if len(out) > MAX_TAIL
                                                else out))
    if errout:
        parts.append("--- stderr 尾部 ---\n" + (errout[-MAX_TAIL:] if len(errout) > MAX_TAIL
                                                else errout))

    artifacts = []
    for tok in raw:
        if tok.startswith("-") or not ARTIFACT_RE.match(tok):
            continue
        p = Path(tok) if Path(tok).is_absolute() else root / tok
        if p.is_file():
            sz = p.stat().st_size
            human = ("%.0fB" % sz if sz < 1024 else
                     "%.1fKB" % (sz / 1024) if sz < 1048576 else "%.1fMB" % (sz / 1048576))
            artifacts.append("  %s  %s ✔" % (tok, human))
        else:
            artifacts.append("  %s  未生成 ✘" % tok)
    if artifacts:
        parts.append("--- 产物 ---\n" + "\n".join(artifacts))

    return "\n\n".join(parts)


HANDLERS = {
    "easel_check": easel_check,
    "easel_run": easel_run,
}
