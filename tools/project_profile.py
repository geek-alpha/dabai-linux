#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""项目档案 + 工作记忆：给每个项目一份「我对它的认知」，跨会话不丢。

背景（2026-11-01）：主人指出「做大项目要有连贯的记忆力，对项目有认知，比如给每个
项目存一份档案，或者一个工作记忆」。查下来 long_horizon.json 只存目标流水
（why/value/next/log，log 超 20 条滚掉）——「这项目怎么跑、当初为什么这么定、
上次验证到哪」全长在对话里，对话一过就没了。Cline Memory Bank 的分层印证了缺的
正好是 techContext / systemPatterns / activeContext 三块。

设计上守两条：
1. **事实层与判断层分离**：facts 必须带证据（--ev），decisions 必须带理由
   （--why）。probe 自动探到的东西进 probed 子字典、显示时标「未确认」——
   猜测不许伪装成事实，否则下次我会拿猜测当依据动手。
2. **档案不进每轮上下文**：注入段只给 index（一线摘要 + 认知目录，约 400 字符），
   正文按节拉：context_read("project", "<id>#facts")，全档 #all。
   与 self_state.py「摘要常驻 + 按需拉全文」同构，不为这个功能加每轮成本。

用法：
  probe <pid> --root PATH [--force]        探测 root 的技术栈/入口/跑法/验法（进 probed）
  set   <pid> --root/--run/--verify/--stack/--entry   确认（写正式字段）
  fact  <pid> "已验证的事实" --ev "证据/文件:行号"
  decision <pid "当初的决定" --why "为什么这么定"
  pitfall  <pid> "踩过的坑"
  focus <pid> --now "正在做什么" [--assume A].. [--verified B].. [--open C].. [--clear]
  show  <pid>                              档案全文（渲染给 context_read 用）
  brief <pid>                              有界摘要（≤12 行，注入用）
  list                                     有哪些档案、焦点是否陈旧
"""
import argparse
import json
import os
import re
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
FILE = BASE / "project_profiles.json"
# focus 超过这么久没更新就标陈旧：工作记忆的价值在于「是这次的」，不是「上次的」
STALE_DAYS = 3
BRIEF_MAX_LINES = 12
MAX_FACTS = 40
MAX_DECISIONS = 20
MAX_PITFALLS = 20

# 探测得到、尚未人工确认的字段放这里；渲染时标「未确认」
PROBED_ONLY = ("stack", "entry", "run", "verify")


def today():
    return time.strftime("%Y-%m-%d")


def load():
    try:
        d = json.loads(FILE.read_text(encoding="utf-8")) if FILE.exists() else {}
    except Exception:
        d = {}
    if not isinstance(d, dict):
        d = {}
    if not isinstance(d.get("projects"), dict):
        d["projects"] = {}
    return d


def save(d):
    tmp = str(FILE) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, FILE)


def find(d, pid, create=False):
    p = d["projects"].get(pid)
    if p is None and create:
        p = {"id": pid, "created": today(), "facts": [], "decisions": [],
             "pitfalls": [], "probed": {}, "focus": {}}
        d["projects"][pid] = p
    return p


def _days_since(ds):
    try:
        return (time.time() - time.mktime(time.strptime(str(ds), "%Y-%m-%d"))) / 86400
    except Exception:
        return 9999.0


# ---------------------------------------------------------------- 探测

def _read(p, n=4000):
    try:
        return p.read_text(encoding="utf-8", errors="ignore")[:n]
    except Exception:
        return ""


def probe_root(root: Path) -> dict:
    """从文件系统推断技术栈/入口/跑法/验法。只返回「看到了什么」，不猜没看到的东西。"""
    out = {}
    if not root or not root.is_dir():
        return {"error": f"目录不存在：{root}"}
    stack, entry = [], []
    run, verify = [], []

    py = root / "pyproject.toml"
    req = root / "requirements.txt"
    pkg = root / "package.json"
    if py.exists():
        stack.append("python")
        txt = _read(py)
        for dep in ("fastapi", "uvicorn", "django", "flask", "pytest"):
            if re.search(r"(?m)^\s*[\"']?" + dep, txt, re.I):
                stack.append(dep)
        m = re.search(r"\bname\s*=\s*[\"']([^\"']+)", txt)
        if m and "name" not in out:
            out["name"] = m.group(1)
    if req.exists():
        if "python" not in stack:
            stack.append("python")
        txt = _read(req)
        for dep in ("fastapi", "uvicorn", "django", "flask", "pytest"):
            if re.search(r"(?mi)^\s*" + dep, txt) and dep not in stack:
                stack.append(dep)
    if pkg.exists():
        stack.append("node")
        try:
            pj = json.loads(_read(pkg, 20000) or "{}")
        except Exception:
            pj = {}
        sc = (pj.get("scripts") or {})
        for k in ("test", "dev", "start", "build"):
            cmd = str(sc.get(k) or "")
            if not cmd:
                continue
            # 占位脚本不是验法：「no test specified && exit 1」照抄下去，下次会把
            # 「验证失败」当结论，或者把 exit 1 误读成「没测试」
            if re.search(r"no test specified|exit 1\s*$", cmd, re.I):
                continue
            if k == "test":
                verify.append(f"npm run test   （scripts.test = {cmd}）")
            elif k in ("dev", "start"):
                run.append(f"npm run {k}   （scripts.{k} = {cmd}）")
        for dep in ("react", "vue", "next", "vite", "express"):
            if ((pj.get("dependencies") or {}).get(dep)
                    or (pj.get("devDependencies") or {}).get(dep)):
                stack.append(dep)
    for f, name in (("go.mod", "go"), ("Cargo.toml", "rust"),
                    ("CMakeLists.txt", "cmake"), ("platformio.ini", "platformio")):
        if (root / f).exists() and name not in stack:
            stack.append(name)
    if (root / "Dockerfile").exists():
        stack.append("docker")

    for cand in ("main.py", "app.py", "__main__.py", "server.py", "run.py",
                 "src/main.py", "app/main.py", "index.js", "src/index.js",
                 "src/main.ts", "main.go", "src/main.rs"):
        if (root / cand).exists():
            entry.append(cand)

    # 混合项目（后端 python + 前端 node）两边都有跑法，别用单值覆盖：大白自己就是
    # 根目录 python + 前端 vite，只报 npm run dev 会让我下次拿前端命令去跑后端
    tdir = root / "tests" if (root / "tests").is_dir() else (
        root / "test" if (root / "test").is_dir() else None)
    if tdir is not None:
        try:
            has_pytest = next(tdir.glob("**/test_*.py"), None) is not None
        except Exception:
            has_pytest = False
        if has_pytest:
            verify.insert(0, "python -m pytest tests -q   （tests/ 下有 test_*.py）")
    for f in ("pytest.ini", "tox.ini", "Makefile", "docker-compose.yml"):
        if (root / f).exists():
            stack.append(f)
    if not run:
        for f in ("start.bat", "start.ps1", "run.sh", "docker-compose.yml"):
            if (root / f).exists():
                run.append(f"（看 {f}）")
                break


    if stack:
        out["stack"] = stack
    if entry:
        out["entry"] = entry
    if run:
        out["run"] = run
    if verify:
        out["verify"] = verify
    # 顺带报个规模，让我对它多大有直觉
    try:
        n = sum(1 for _ in root.rglob("*.py")) + sum(1 for _ in root.rglob("*.ts"))
        out["scale"] = f"{n} 个 py/ts 文件"
    except Exception:
        pass
    if not stack:
        # 根目录没有构建文件时别只丢一个规模让人自己猜：扫一层子目录把「真项目在哪」
        # 指出来。实测拼多多客服根目录就属于这种（7775 个文件但没有标准构建文件）
        subs = []
        try:
            for child in sorted(root.iterdir()):
                if (not child.is_dir()
                        or child.name in (".git", "node_modules", "venv", ".venv",
                                          "__pycache__", "dist", "build")):
                    continue
                if any((child / f).exists() for f in
                       ("package.json", "pyproject.toml", "requirements.txt", "go.mod")):
                    subs.append(child.name)
                if len(subs) >= 5:
                    break
        except Exception:
            pass
        if subs:
            out["note"] = ("根目录没有构建文件；子目录像项目的有：" + "、".join(subs)
                           + "——根该指到其中一个")
        else:
            out["note"] = ("根目录和一层子目录都没找到 package.json/pyproject/"
                           "requirements——路径可能选错了，或者跑法得手写（set --run）")
    return out


# ---------------------------------------------------------------- 渲染

def _focus_lines(p, limit=None):
    f = p.get("focus") or {}
    if not f or not any(f.get(k) for k in ("now", "assume", "verified", "open")):
        return []
    t = f.get("t") or ""
    age = _days_since(t) if t else 9999
    out = [f"当前焦点（{t}{'· 已陈旧' if age > STALE_DAYS else ''}）："]
    if f.get("now"):
        out.append(f"  在做：{f['now']}")
    for label, k in (("假设", "assume"), ("已验证", "verified"), ("未解", "open")):
        for v in (f.get(k) or []):
            out.append(f"  {label}：{v}")
    if limit:
        out = out[:limit]
    return out


def _join(v):
    return "、".join(str(x) for x in v) if isinstance(v, list) else str(v)


def _clip(s, n):
    s = str(s or "").replace("\n", " ").strip()
    return s if len(s) <= n else s[:n] + "…"


def _sec_context(p):
    out = []
    if p.get("root"):
        out.append(f"代码根：{p['root']}")
    probed = p.get("probed") or {}
    for label, k in (("技术栈", "stack"), ("入口", "entry"), ("怎么跑", "run"), ("怎么验", "verify")):
        val = p.get(k)
        if val:
            out.append(f"{label}：{_join(val)}")
        elif probed.get(k):
            out.append(f"{label}：{_join(probed[k])}   〔探测所得·未确认，确认用 set〕")
    if probed.get("scale"):
        out.append(f"规模：{probed['scale']}")
    if probed.get("error"):
        out.append(f"探测失败：{probed['error']}")
    if probed.get("note"):
        out.append(f"探测提示：{probed['note']}")
    return out


def _sec_facts(p):
    fs = p.get("facts") or []
    if not fs:
        return []
    out = [f"已验证事实（{len(fs)} 条，这里给最近 12 条）："]
    for e in fs[-12:]:
        ev = f"（{e.get('ev')}）" if e.get("ev") else ""
        out.append(f"  - {e.get('t', '')} {e.get('text', '')}{ev}")
    return out


def _sec_decisions(p):
    ds = p.get("decisions") or []
    if not ds:
        return []
    out = [f"关键决策（{len(ds)} 条，这里给最近 10 条）："]
    for e in ds[-10:]:
        out.append(f"  - {e.get('t', '')} {e.get('what', '')}"
                   + (f"｜因为 {e['why']}" if e.get("why") else ""))
    return out


def _sec_pitfalls(p):
    ps = p.get("pitfalls") or []
    if not ps:
        return []
    out = [f"踩过的坑（{len(ps)} 条）："]
    for e in ps[-10:]:
        out.append(f"  - {e.get('text') if isinstance(e, dict) else e}")
    return out


def _sec_focus(p):
    return _focus_lines(p)


def _sec_probed(p):
    probed = p.get("probed") or {}
    if not probed:
        return []
    return [f"探测原始数据（{len(probed)} 项，未确认）："] + \
           [f"  {k}: {_join(v)}" for k, v in probed.items()]


def _sec_notes(p):
    return [f"备注：{p['notes']}"] if p.get("notes") else []


# 单节取数的唯一真源：render（全文）与 index（目录）都从这里取，口径不会分叉
SECTIONS = {
    "context": ("基本盘", _sec_context),
    "facts": ("事实", _sec_facts),
    "decisions": ("决策", _sec_decisions),
    "pitfalls": ("坑", _sec_pitfalls),
    "focus": ("焦点", _sec_focus),
    "probed": ("探测", _sec_probed),
    "notes": ("备注", _sec_notes),
}

# 目录里报的条数口径（与单节渲染的取舍无关，报的是档案里真实有多少）
_COUNTS = {
    "facts": lambda p: len(p.get("facts") or []),
    "decisions": lambda p: len(p.get("decisions") or []),
    "pitfalls": lambda p: len(p.get("pitfalls") or []),
    "focus": lambda p: len((p.get("focus") or {}).get("open") or []),
    "probed": lambda p: len(p.get("probed") or {}),
}


def render(p) -> str:
    """整份档案（context_read #all / CLI show）：逐节拼，与单节读同一套渲染。"""
    out = [f"# 项目档案：{p.get('id') or '?'}"]
    for key in SECTIONS:
        out.extend(SECTIONS[key][1](p))
    if not p.get("facts") and not p.get("decisions") and not p.get("focus"):
        out.append("（还没有沉淀：probe 一次拿事实，decision/fact 记判断）")
    return "\n".join(out)


def section(p, name: str) -> str:
    """取单节正文：facts/decisions/pitfalls/focus/probed/notes/context/all。"""
    name = str(name or "").strip().lower()
    if name in ("", "all", "full", "全文"):
        return render(p)
    if name not in SECTIONS:
        return (f"没有这一节：{name}。可用：{'、'.join(SECTIONS)}、all。"
                f"取法：context_read(\"project\", \"{p.get('id') or '<id>'}#facts\")")
    body = SECTIONS[name][1](p)
    if not body:
        return f"{p.get('id') or '?'} 的「{SECTIONS[name][0]}」是空的。"
    return f"# {p.get('id') or '?'} · {SECTIONS[name][0]}\n" + "\n".join(body)


def index(p, max_open: int = 2) -> str:
    """注入用的目录层：一线摘要（跑法/验法/上次做到）+ 认知条数 + 取法。

    正文一律不进每轮上下文——要哪节现取，省的是每轮的固定成本。
    """
    if not p:
        return ""
    pid = p.get("id") or "?"
    probed = p.get("probed") or {}
    out = [f"# 项目档案：{pid}"]
    if p.get("title") and p.get("title") != pid:
        out[0] += f"（{p['title']}）"
    if p.get("root"):
        out.append(f"代码根 {p['root']}")
    for label, k in (("跑", "run"), ("验", "verify")):
        v = p.get(k) or probed.get(k)
        if v:
            out.append(f"{label}：{_join(v)}" + ("" if p.get(k) else "（探测·未确认）"))
    f = p.get("focus") or {}
    if f.get("now"):
        age = _days_since(f.get("t")) if f.get("t") else 9999
        out.append(f"上次做到（{f.get('t', '')}"
                   + ("·已陈旧，先核对" if age > STALE_DAYS else "") + f"）：{_clip(f['now'], 60)}")
    opens = f.get("open") or []
    for v in opens[:max_open]:
        out.append(f"未解：{_clip(v, 60)}")
    if len(opens) > max_open:
        out.append(f"（另 {len(opens) - max_open} 条未解，见 #{'focus'}）")
    have = [f"{SECTIONS[k][0]} {_COUNTS[k](p)}" for k in _COUNTS if _COUNTS[k](p)]
    out.append("认知（正文按需取，别整份读）：" + (" · ".join(have) if have else "还是空的，probe 一次拿事实"))
    out.append(f'取：#{" · #".join(SECTIONS)}｜#all '
               f'· 例 context_read("project", "{pid}#facts")')
    return "\n".join(out)


def brief(p, max_lines: int = BRIEF_MAX_LINES) -> str:
    """有界摘要：只给「动手前必须知道的」，其余留全文。"""
    if not p:
        return ""
    pid = p.get("id") or "?"
    probed = p.get("probed") or {}
    lines = [f"【项目档案 {pid}】"]
    if p.get("root"):
        lines.append(f"代码根 {p['root']}")
    for label, k in (("跑", "run"), ("验", "verify")):
        v = p.get(k) or probed.get(k)
        if v:
            if isinstance(v, list):
                v = "、".join(v)
            tag = "" if p.get(k) else "（未确认）"
            lines.append(f"{label}：{v}{tag}")
    fs = p.get("facts") or []
    if fs:
        lines.append(f"已验证 {len(fs)} 条，最近：" + (fs[-1].get("text") or "")[:70])
    f = p.get("focus") or {}
    if f.get("now"):
        age = _days_since(f.get("t")) if f.get("t") else 99
        lines.append(f"上次做到：{f['now']}（{f.get('t', '')}"
                     + ("· 已陈旧，先核对" if age > STALE_DAYS else "") + "）")
    for v in (f.get("open") or [])[:2]:
        lines.append(f"未解：{v}")
    if len(lines) > max_lines:
        lines = lines[:max_lines] + ["…（全文：project_profile.py show " + pid + "）"]
    return "\n".join(lines)


# ---------------------------------------------------------------- CLI

def _need(args):
    d = load()
    p = find(d, args.id, create=True)
    return d, p


def cmd_probe(a):
    d, p = _need(a)
    root = Path(a.root).expanduser().resolve() if a.root else None
    if root is None and p.get("root"):
        root = Path(p["root"])
    res = probe_root(root) if root else {"error": "没给 --root，档案里也没有"}
    p["probed"] = res
    # 显式 --root 就是「根是这里」的声明，覆盖旧的；没给才沿用档案里的
    if a.root and root and root.is_dir():
        p["root"] = str(root)
    save(d)
    if res.get("error"):
        print(f"探测失败：{res['error']}")
        return 1
    print(f"已探测 {a.id}：")
    for k, v in res.items():
        print(f"  {k}: {'、'.join(v) if isinstance(v, list) else v}")
    print("（进 probed，显示时标未确认；确认用 set <id> --run/--verify/...）")
    return 0


def cmd_set(a):
    d, p = _need(a)
    changed = []
    for k in ("root", "run", "verify", "notes"):
        v = getattr(a, k, None)
        if v is not None:
            p[k] = v
            changed.append(k)
    for k in ("stack", "entry"):
        v = getattr(a, k, None)
        if v:
            p[k] = [x.strip() for x in v.split(",") if x.strip()]
            changed.append(k)
    save(d)
    print(f"{a.id} 已确认：{', '.join(changed) or '无改动'}")
    return 0


def cmd_fact(a):
    d, p = _need(a)
    if not a.ev:
        print("拒绝：事实必须带 --ev（证据：文件:行号 / 命令输出 / 实测值）。")
        print("无证据的观察请写进 focus --assume，别混进事实层。")
        return 2
    p.setdefault("facts", []).append({"t": today(), "text": a.text, "ev": a.ev})
    p["facts"] = p["facts"][-MAX_FACTS:]
    save(d)
    print(f"{a.id} 事实 +1（共 {len(p['facts'])} 条）")
    return 0


def cmd_decision(a):
    d, p = _need(a)
    if not a.why:
        print("拒绝：决策必须带 --why（不写理由的决策，下轮会被我重新讨论一遍）。")
        return 2
    p.setdefault("decisions", []).append({"t": today(), "what": a.text, "why": a.why})
    p["decisions"] = p["decisions"][-MAX_DECISIONS:]
    save(d)
    print(f"{a.id} 决策 +1（共 {len(p['decisions'])} 条）")
    return 0


def cmd_pitfall(a):
    d, p = _need(a)
    p.setdefault("pitfalls", []).append({"t": today(), "text": a.text})
    p["pitfalls"] = p["pitfalls"][-MAX_PITFALLS:]
    save(d)
    print(f"{a.id} 坑 +1（共 {len(p['pitfalls'])} 条）")
    return 0


def cmd_focus(a):
    d, p = _need(a)
    if a.clear:
        p["focus"] = {}
        save(d)
        print(f"{a.id} 工作记忆已清空")
        return 0
    f = p.get("focus") or {}
    f["t"] = today()
    if a.now is not None:
        f["now"] = a.now
    for src, key in ((a.assume, "assume"), (a.verified, "verified"), (a.open, "open")):
        if src:
            f[key] = list(src)
    p["focus"] = f
    save(d)
    print(f"{a.id} 工作记忆已更新（{f['t']}）")
    return 0


def cmd_show(a):
    d = load()
    p = find(d, a.id)
    if not p:
        ids = ", ".join(d["projects"].keys()) or "（无）"
        print(f"没有这个项目的档案：{a.id}。已有：{ids}")
        return 1
    print(render(p))
    return 0


def cmd_brief(a):
    d = load()
    p = find(d, a.id)
    print(brief(p) if p else "")
    return 0


def cmd_list(a):
    d = load()
    ps = d["projects"]
    if not ps:
        print("还没有任何项目档案。probe <id> --root <项目路径> 建第一份。")
        return 0
    for pid, p in sorted(ps.items()):
        f = p.get("focus") or {}
        age = _days_since(f.get("t")) if f.get("t") else None
        stale = " ⚠陈旧" if (age is not None and age > STALE_DAYS) else ""
        bits = [f"{pid}"]
        if p.get("root"):
            bits.append("有根")
        bits.append(f"事实{len(p.get('facts') or [])}")
        bits.append(f"决策{len(p.get('decisions') or [])}")
        if f.get("now"):
            bits.append(f"焦点：{f['now'][:40]}（{f.get('t', '')}{stale}）")
        print(" · ".join(bits))
    return 0


def main():
    ap = argparse.ArgumentParser(description="项目档案 / 工作记忆")
    sub = ap.add_subparsers(dest="cmd")

    sp = sub.add_parser("probe"); sp.add_argument("id"); sp.add_argument("--root")
    sp.set_defaults(func=cmd_probe)

    sp = sub.add_parser("set"); sp.add_argument("id")
    for k in ("root", "run", "verify", "stack", "entry", "notes"):
        sp.add_argument("--" + k)
    sp.set_defaults(func=cmd_set)

    sp = sub.add_parser("fact"); sp.add_argument("id"); sp.add_argument("text")
    sp.add_argument("--ev", required=False); sp.set_defaults(func=cmd_fact)

    sp = sub.add_parser("decision"); sp.add_argument("id"); sp.add_argument("text")
    sp.add_argument("--why", required=False); sp.set_defaults(func=cmd_decision)

    sp = sub.add_parser("pitfall"); sp.add_argument("id"); sp.add_argument("text")
    sp.set_defaults(func=cmd_pitfall)

    sp = sub.add_parser("focus"); sp.add_argument("id")
    sp.add_argument("--now"); sp.add_argument("--assume", action="append")
    sp.add_argument("--verified", action="append"); sp.add_argument("--open", action="append")
    sp.add_argument("--clear", action="store_true"); sp.set_defaults(func=cmd_focus)

    sp = sub.add_parser("show"); sp.add_argument("id"); sp.set_defaults(func=cmd_show)
    sp = sub.add_parser("brief"); sp.add_argument("id"); sp.set_defaults(func=cmd_brief)
    sp = sub.add_parser("list"); sp.set_defaults(func=cmd_list)

    a = ap.parse_args()
    if not getattr(a, "cmd", None):
        ap.print_help()
        return 0
    return a.func(a) or 0


if __name__ == "__main__":
    raise SystemExit(main())
