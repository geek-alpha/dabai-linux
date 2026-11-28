"""项目会话：进不进项目，由大白自己决定，不由工作区自动带。

背景（2026-11-01）：主人要的是「可以脱离固定项目」——没进项目时是清简的通用助手，
进去之后才变成那个项目的专职工程师（严谨、按档案的跑法/验法来、看长远结构）。
前一版按工作区前缀自动匹配档案，等于「路过就算进入」，跟这个诉求正相反：
进入是一个显式承诺，状态落在 project_session.json，进/出都由我调用工具发起。

注入只有两种形态：
  进入了 → 目录层（跑法/验法/上次做到 + 认知条数）+ 项目纪律；正文按需
           context_read("project", "<id>#facts") 取，全档 #all
  没进入 → 一行「有几份可进、怎么进」（不加载任何项目正文，保持轻量）
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

FILE = "project_session.json"
PROFILES = "project_profiles.json"
LONGTERM = "long_horizon.json"

# 项目里的行为纪律。写具体动作，不写「认真负责」这类形容词——形容词不改变任何一行代码。
DISCIPLINE = """【本项目纪律】（已进入项目，按这个来；不是通用助手了）
1. 动手前先按档案的「怎么跑／怎么验」来，档案没写的先探再写，不凭记忆。
2. 改之前先读目标区间拿到 文件:行号；改完用档案里的验法跑，看退出码，别拿「应该没问题」交差。
3. 新踩的坑、边界、隐藏约束 → 当场落进档案 facts（带 --ev 证据），别只留在对话里。
4. 每个动作先问：这是不是这个项目半年后还想要的结构。要还债的话说清代价。
5. 收尾更新 focus（做到哪／未解决什么），否则下次进来接不上。
6. 判断只认证据：不确定就查代码/查档案，不猜。"""


def _base_dir() -> Path:
    try:
        from harness import get_harness

        return Path(get_harness().base_dir)
    except Exception:
        return Path(__file__).resolve().parent.parent


def _load(name: str) -> dict:
    try:
        p = _base_dir() / name
        if not p.exists():
            return {}
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save(d: dict) -> None:
    _write(FILE, d, 2)


def _write(name: str, d: dict, indent: int = 1) -> None:
    p = _base_dir() / name
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=indent), encoding="utf-8")
    os.replace(tmp, p)


def profiles() -> dict:
    return _load(PROFILES).get("projects") or {}


def _longterm() -> dict:
    """长期事业台账：项目「是什么、做到哪」的真实来源。

    档案的 title 常年是空的（probe 不填它），光靠 id 选项目等于靠名字猜；
    台账里每个项目都带中文名、进度和接力棒，那才是判断依据。
    """
    out = {}
    for p in (_load(LONGTERM).get("projects") or []):
        if isinstance(p, dict) and p.get("id"):
            out[str(p["id"])] = p
    return out


def _brief(pid: str, lt: dict, has_profile: bool) -> str:
    """清单里一行：id + 中文名 + 进度 + 有没有深档。"""
    p = lt.get(pid) or {}
    line = f"- {pid}"
    title = str(p.get("title") or "").strip()
    if title and title != pid:      # 台账里有项目的中文名就是 id（多用户安全边界）
        line += f"（{title}）"
    if isinstance(p.get("progress"), int):
        line += f"[{p['progress']}%]"
    if not has_profile:
        line += " ⚠无深档"
    return line


def _lt_last_active(lt: dict) -> str:
    """台账里的最后活动日：log 里最新的 t，没 log 退回 created。"""
    ts = [l.get("t") for l in (lt.get("log") or []) if isinstance(l, dict) and l.get("t")]
    return str(max(ts)) if ts else str(lt.get("created") or "")


def _adopt(pid: str, lt: dict) -> dict:
    """台账里有、档案里没有 → 用台账已有的认知建最小档，别让「看得见进不去」卡死。

    只搬台账确有的东西（中文名、接力棒）。根和跑法留空由进来后补——
    宁可空着，也不拿台账里的猜测冒充确认过的跑法。
    """
    d = _load(PROFILES)
    if not isinstance(d.get("projects"), dict):
        d["projects"] = {}
    p = d["projects"].setdefault(pid, {
        "id": pid, "created": time.strftime("%Y-%m-%d"),
        "facts": [], "decisions": [], "pitfalls": [], "probed": {}, "focus": {}})
    if not p.get("title") and lt.get("title"):
        p["title"] = str(lt["title"])
    p["from_long_horizon"] = True
    nxt = str(lt.get("next") or "").strip()
    f = p.setdefault("focus", {})
    if isinstance(f, dict) and nxt and not f.get("now"):
        f["now"] = nxt[:120]
        # 带上台账的最后活动日，否则渲染时没有日期会被当成「已陈旧」——
        # 那是台账里真实的日期，不是我瞎填的今天。
        f["t"] = _lt_last_active(lt)
    try:
        _write(PROFILES, d)
    except Exception:
        return {}
    return profiles()


def _profile_mod():
    from harness import self_state

    return self_state._profile_mod()


def current_work_dir() -> str:
    """口径同 server.py:_workspace_current（codex work_dir 优先，桥接 cwd 兜底）。"""
    wd = str(((_load("codex_config.json").get("agent") or {}).get("work_dir")) or "").strip()
    return wd or str(_load("harness_bridge.json").get("cwd") or "").strip()


def guess(cwd: str = ""):
    """按路径猜该进哪个档案：cwd 在 root 下、或 root 在 cwd 下都算，嵌套取最深。"""
    cwd = str(cwd or "").strip() or current_work_dir()
    if not cwd:
        return None
    try:
        c = Path(os.path.normcase(os.path.abspath(cwd)))
    except Exception:
        return None
    best = None
    for pid, p in profiles().items():
        r = p.get("root")
        if not r:
            continue
        try:
            rp = Path(os.path.normcase(os.path.abspath(str(r))))
        except Exception:
            continue
        if not (c == rp or rp in c.parents or c in rp.parents):
            continue
        if best is None or len(rp.parts) > best[0]:
            best = (len(rp.parts), pid)
    return best[1] if best else None


def active() -> dict:
    """当前会话所在项目；档案已被删掉就当没进（状态不能指向不存在的东西）。"""
    d = _load(FILE)
    pid = str(d.get("id") or "").strip()
    if not pid:
        return {}
    if pid not in profiles():
        return {"id": pid, "missing": True, "since": d.get("since", "")}
    return d


# 接受 root 参数的代码/命令类工具：进入项目后由上下文总线统一补根，
# 模型不必每次自己记得传绝对路径（忘了就写到大白自己的目录里）。
ROOTED_TOOLS = frozenset({
    "code_read", "code_edit", "code_patch", "code_append", "code_create_file",
    "code_search", "code_list_files", "code_locate", "code_analyze", "code_deps",
    "code_graph", "code_map", "code_verify", "code_smoke", "code_test", "code_review",
    "code_git_status", "code_git_diff", "code_git_log", "code_git_blame",
    "shell_run", "run_shell", "shell", "exec", "sh",
    "find_file", "search_text", "list_files", "read_lines",
    "git_status", "git_diff", "system_check",
})


def project_id() -> str:
    """当前项目 id；没进入项目返回空串。"""
    return str(active().get("id") or "")


def project_root(pid: str = "") -> str:
    """当前项目的代码根；没进入项目/档案缺 root 返回空串。

    这是「进入项目」真正生效的接线点：工具相对路径默认落到这里，而不是
    进程 cwd——否则进入项目只是一段提示词，写文件还是写到大白自己的目录。
    """
    pid = pid or project_id()
    if not pid:
        return ""
    p = profiles().get(pid) or {}
    raw = str(p.get("root") or "").strip()
    if not raw:
        return ""
    try:
        d = os.path.expanduser(raw)
        return os.path.abspath(d) if os.path.isdir(d) else ""
    except Exception:
        return ""


def context() -> dict:
    """项目上下文总线：工具 / 任务账本 / 子智能体共用的一份事实。"""
    pid = project_id()
    p = (profiles().get(pid) or {}) if pid else {}
    return {
        "id": pid,
        "root": project_root(pid),
        "run": str(p.get("run") or ""),
        "verify": str(p.get("verify") or ""),
        "skills_allow": list(p.get("skills_allow") or []),
        "active": bool(pid),
    }


def with_root(tool_name: str, arguments, root: str = ""):
    """给接受 root 的工具补项目根；显式传了 root 就不覆盖（子智能体/临时目录）。"""
    if not isinstance(arguments, dict):
        return arguments
    if str(arguments.get("root") or "").strip():
        return arguments
    if tool_name not in ROOTED_TOOLS:
        return arguments
    root = str(root or project_root()).strip()
    if not root:
        return arguments
    out = dict(arguments)
    out["root"] = root
    return out


def _age_text(since: str) -> str:
    try:
        t = time.mktime(time.strptime(str(since)[:19], "%Y-%m-%dT%H:%M:%S"))
        mins = int((time.time() - t) / 60)
    except Exception:
        return ""
    if mins < 60:
        return f"{max(mins, 0)} 分钟"
    if mins < 60 * 24:
        return f"{mins // 60} 小时"
    return f"{mins // (60 * 24)} 天"


def enter(project: str = "", cwd: str = "") -> str:
    pid = str(project or "").strip()
    if not pid:
        pid = guess(cwd) or ""
        if not pid:
            have = ", ".join(sorted(profiles())) or "（一份都没有）"
            return (f"没给项目 id，当前工作区也猜不出来。已有档案：{have}。"
                    f"给我 id，或者先 probe 建档案。")
    ps = profiles()
    if pid not in ps:
        lt = _longterm().get(pid)
        if not lt:
            have = ", ".join(sorted(set(ps) | set(_longterm()))) or "（一份都没有）"
            return (f"没有 {pid}——档案和台账里都没这个项目。已有：{have}。"
                    f"新建：python tools/project_profile.py probe {pid} --root <代码路径>")
        ps = _adopt(pid, lt) or ps
        if pid not in ps:
            return f"{pid} 在台账里，但最小档没写进去（project_profiles.json 不可写）。"
    p = ps[pid]
    _save({"id": pid, "since": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "cwd": str(cwd or "").strip() or current_work_dir()})
    out = [f"已进入项目 {pid}（{p.get('title') or pid}）。往后按这个项目的工程师来。"]
    if p.get("root"):
        out.append(f"代码根：{p['root']}")
    f = p.get("focus") or {}
    if f.get("now"):
        out.append(f"上次做到：{f['now']}")
    for v in (f.get("open") or []):
        out.append(f"未解：{v}")
    if not (p.get("run") or p.get("verify")):
        out.append("⚠ 档案里没有确认过的跑法/验法——第一件事就是把它补齐（set --run/--verify）。")
    out.append('档案正文按节取：context_read("project", "' + pid + '#facts|decisions|pitfalls|focus|probed|all")')
    out.append("要退出：project_session(action=\"exit\")。")
    return "\n".join(out)


def leave() -> str:
    d = _load(FILE)
    pid = str(d.get("id") or "").strip()
    if not pid:
        return "当前没在任何项目里，本来就是通用助手。"
    _save({})
    return f"已退出项目 {pid}，回到通用助手模式：不加载项目上下文，保持轻简。"


def block() -> str:
    """注入段。没进项目只报可进清单；进了给目录层 + 纪律，正文按需 context_read。

    这里刻意不注入整份档案（2026-11-01 主人要求渐进披露）：每轮常驻的只有
    「怎么跑/怎么验/上次做到」+ 认知条数，具体证据链/决策理由要引用时再取，
    省的是每轮固定成本，不是省我的判断依据——目录里写着取哪一节的入口。
    """
    d = active()
    pid = str(d.get("id") or "")
    if not pid:
        ps = profiles()
        lt = _longterm()
        if not ps and not lt:
            return ""
        rows = [_brief(k, lt, True) for k in sorted(ps)]
        rows += [_brief(k, lt, False) for k in sorted(set(lt) - set(ps))]
        return "\n".join(
            [f"【项目档案】{len(rows)} 个可进的项目（进哪个由我判断）："] + rows
            + ['进：project_session(action="enter", project="<id>")——进去才加载该项目的目录与纪律；'
               '不进就是轻量助手，不带任何项目上下文。'])
    if d.get("missing"):
        _save({})
        return f"【项目档案】{pid} 的档案已经不在了，会话已自动退出。"
    try:
        body = _profile_mod().index(profiles()[pid])
    except Exception as e:
        return f"【项目档案】{pid} 渲染失败：{e.__class__.__name__}: {e}"
    age = _age_text(d.get("since", ""))
    head = f"【已进入项目：{pid}】" + (f"（进来 {age}）" if age else "")
    return "\n\n".join([head, body, DISCIPLINE])


def status() -> str:
    d = active()
    pid = str(d.get("id") or "")
    have = ", ".join(sorted(profiles())) or "（一份都没有）"
    if not pid:
        return f"当前在通用助手模式，没进任何项目。已有档案：{have}。"
    age = _age_text(d.get("since", ""))
    return (f"当前在项目 {pid} 里" + (f"，已进来 {age}" if age else "")
            + f"。全部档案：{have}。")


def handle(action: str = "", project: str = "", cwd: str = "") -> str:
    a = str(action or "").strip().lower()
    if a in ("enter", "in", "进入", "open"):
        return enter(project, cwd)
    if a in ("exit", "out", "leave", "退出", "quit"):
        return leave()
    if a in ("list", "list_projects", "档案", "列表"):
        ps = profiles()
        if not ps:
            return ("还没有项目档案。建第一份：python tools/project_profile.py probe "
                    "<项目id> --root <代码路径>")
        out = [f"项目档案 {len(ps)} 份："]
        for pid, p in sorted(ps.items()):
            line = f"- {pid}"
            if p.get("title"):
                line += f"（{p['title']}）"
            if p.get("root"):
                line += f" 根={p['root']}"
            out.append(line)
        return "\n".join(out)
    return status()
