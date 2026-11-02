#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""长期事业台账：给对话层补上跨会话的目标、进度和接力棒（long_horizon.json）。

背景（2026-09-12）：大白的每一轮对话都是新生——任务做完即焚，没有「未完成的事业」。
人之所以能长期深耕，靠的不是动力这种玄学，是三件可以工程化的东西：
  1. 昨天的进展今天还在（状态持久）
  2. 有一个未完成的目标在追着他（张力）
  3. 能看到自己变强了（进度可见）
本脚本是这三件事的写入端，读出端在 agent.py 的 _harness_longterm_block()。

用法：
  new  <id> --title T --why W --value V --done D --next N   立项（why=为什么做，value=解决谁的什么问题）
  log  <id> "做了什么" --ev "证据" [--progress 40] [--next "下一步"]
  next <id> "原子级下一步"        只改接力棒
  q    "悬而未决的问题" / q --done N / q --list
  list / show <id> / stage <id> active|paused|done
  block <id> --why "卡在主人哪件事"   标记为等主人：长跑引擎跳过它，不再为它空烧轮次
  unblock <id>                        主人做完后解除，目标重新进入轮转
  archive <id> --why "退役判据"       退役：移出活跃台账（不再注入/不再进选题池），log 全保留
  unarchive <id> / archived           还原 / 看归档区
  prune [--dry]                        按客观判据批量退役（core/等主人不碰，限流+可还原）
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
FILE = BASE / "long_horizon.json"
MAX_LOG = 20
MAX_Q = 12
STAGES = ("active", "paused", "done")
# kind=项目跟「大白变强」的关系，决定它在注入段里占多少注意力：
#   core     练大白本体（本体/自进化/长跑/安全边界）——主线，注入时给全文
#   product  业务产品（台账里绝大多数）——注入时压成一行：它不是大白的能力提升，
#            只有 feeds 里那条「逼出大白什么短板」值得回流主线
#   external 外部事务（一次性修复、杂活）——注入时只有标题，不占细节
# 默认 product：新项目默认不抢主线注意力，是 core 就显式标。
KINDS = ("core", "product", "external")
DEFAULT_KIND = "product"
# 授权强度（borrowed from dsh-superagent-prototype 的 accept mode）：
#   observe 只观察/提建议不动手；auto 判断通过就执行；off 一律停。
# 默认 observe：没凭据就动手，等于把「我觉得该做」当成「主人让我做」。
STRENGTHS = ("off", "observe", "auto")
DEFAULT_STRENGTH = "observe"


def load():
    try:
        d = json.loads(FILE.read_text(encoding="utf-8")) if FILE.exists() else {}
    except Exception:
        d = {}
    if not isinstance(d, dict):
        d = {}
    if not isinstance(d.get("projects"), list):
        d["projects"] = []
    if not isinstance(d.get("questions"), list):
        d["questions"] = []
    if not isinstance(d.get("archived"), list):
        d["archived"] = []
    return d


def save(d):
    tmp = str(FILE) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, FILE)


def find(d, pid):
    for p in d["projects"]:
        if p.get("id") == pid:
            return p
    return None


def today():
    return time.strftime("%Y-%m-%d")


def cmd_new(a):
    d = load()
    if find(d, a.id):
        print(f"已存在：{a.id}（用 log/next 继续，别重复立项）")
        return 1
    p = {
        "id": a.id,
        "title": a.title or a.id,
        "why": a.why or "",
        "value": a.value or "",
        "done_when": a.done or "",
        "stage": "active",
        "kind": a.kind,
        "feeds": a.feeds or "",
        "progress": 0,
        "next": a.nxt or "",
        "allow": [x.strip() for x in (getattr(a, "allow", "") or "").split(",") if x.strip()],
        "created": today(),
        "log": [],
    }
    d["projects"].insert(0, p)
    save(d)
    print(f"已立项：{p['title']}（{a.id}）")
    print(f"  为什么：{p['why']}")
    print(f"  价值：{p['value']}")
    print(f"  验收：{p['done_when']}")
    print(f"  下一步：{p['next']}")
    print(f"  类别：{p['kind']}" + (f"（回流主线：{p['feeds']}）" if p["feeds"] else ""))
    return 0


def cmd_kind(a):
    """改项目类别 / 记它逼出了大白哪个短板。"""
    d = load()
    p = find(d, a.id)
    if not p:
        print(f"没有这个项目：{a.id}")
        return 1
    if a.value:
        p["kind"] = a.value
    if a.feeds is not None:
        p["feeds"] = a.feeds
    save(d)
    print(f"{a.id}: kind={p.get('kind', DEFAULT_KIND)} feeds={p.get('feeds') or '-'}")
    return 0


def _mandate_check(p):
    """重校验授权凭据，返回 (当前有效强度, 失效原因)。

    为什么必须有这一步（借 dsh 的 revalidation）：凭据是「对当时那个条件」的授权，
    条件变了它就作废。跨会话恢复时又是全新的一轮，最容易把三天前的一句同意
    当成今天的通行证。所以恢复前一律重校验，判不过就退回 observe。
    """
    m = p.get("mandate") or {}
    if not m.get("strength"):
        return DEFAULT_STRENGTH, "没有凭据：默认只观察"
    strength = str(m.get("strength"))
    if strength not in STRENGTHS:
        return "off", f"强度非法（{strength}）"
    if p.get("owner_block"):
        return "off", "目标标记为等主人，授权暂停"
    exp = str(m.get("expires") or "")
    if exp and exp < today():
        return "off", f"凭据 {exp} 已过期"
    snap = str(m.get("done_when") or "")
    if snap and snap != str(p.get("done_when") or ""):
        return DEFAULT_STRENGTH, "验收判据在授权后被改过，需重新授权"
    return strength, ""


# 读和看不用票，动手才要。observe 的语义就落在这条分界上。
READ_ACTIONS = ("read", "observe", "report", "plan", "research")


def gate(proj, action="write"):
    """动手前的硬门禁，返回 (放行?, 生效强度, 拒绝原因)。

    为什么拦在动手指令上而不是写在提示词里（借 dsh 的 Mandate 语义）：观察可以无限，
    执行必须持票。只提醒不拦截的规则，等于没有规则。proj 为空 = 主人当场点的活，
    他这句话本身就是凭据，直接放行。
    """
    pid = str(proj or "").strip()
    if not pid:
        return True, "", ""
    p = find(load(), pid)
    if not p:
        return False, "off", f"没有这个长期项目：{pid}"
    st, why = _mandate_check(p)
    if st == "auto":
        return True, st, ""
    if action in READ_ACTIONS:
        return True, st, ""
    return False, st, f"{pid} 当前强度 {st}（{why or '未授权动手'}）"


def gate_hint(pid):
    """被拒之后该干什么，别只说「不行」。"""
    return (f"要动手先拿授权：venv/bin/python tools/long_horizon.py mandate {pid} "
            f"--strength auto --quote \"主人原话\"")


def strengths_map():
    """{项目id: (生效强度, 失效原因)}，给提示词注入用——判据复用 _mandate_check，不另写一套。"""
    out = {}
    for p in load()["projects"]:
        if p.get("stage") == "done":
            continue
        out[str(p.get("id"))] = _mandate_check(p)
    return out


def cmd_gate(a):
    ok, st, why = gate(a.id, a.action)
    print(("放行" if ok else "拒绝") + f"｜{a.id or '(未绑定项目)'}｜强度 {st or '-'}"
          + (f"｜{why}" if why else ""))
    return 0 if ok else 1


def cmd_mandate(a):
    """写授权凭据：谁授权、原话、范围、强度、失效条件，全部结构化落盘。

    一句话的同意和一句「继续」在上下文里长得一样，重启后更分不清；
    结构化之后才查得到「这条凭据是主人哪天、按哪句原话给的」。
    """
    d = load()
    p = find(d, a.id)
    if not p:
        print(f"没有这个项目：{a.id}")
        return 1
    if a.strength not in STRENGTHS:
        print(f"strength 只能是 {'/'.join(STRENGTHS)}")
        return 2
    if not a.quote:
        print("缺 --quote：授权必须有主人原话，没有原话的凭据是自授。")
        return 2
    prev = p.get("mandate") or {}
    p["mandate"] = {
        "by": a.by or "主人",
        "quote": a.quote,
        "scope": [x.strip() for x in (a.scope or "").split(",") if x.strip()],
        "strength": a.strength,
        "expires": a.expires or "",
        "done_when": str(p.get("done_when") or ""),
        "rev": int(prev.get("rev") or 0) + 1,
        "at": today(),
    }
    save(d)
    m = p["mandate"]
    print(f"凭据 rev{m['rev']}：{p['title']} → {m['strength']}")
    print(f"  授权人：{m['by']}｜原话：{m['quote']}")
    print(f"  范围：{'、'.join(m['scope']) or '（未限定，按项目全范围）'}"
          f"｜失效：{m['expires'] or '条件变化即失效'}")
    return 0


def cmd_check(a):
    """重校验：打印每个项目的有效强度；--fix 把判不过的凭据降级落盘。"""
    d = load()
    targets = [find(d, a.id)] if a.id else [x for x in d["projects"] if x.get("stage") == "active"]
    targets = [x for x in targets if x]
    if not targets:
        print("没有可校验的项目。")
        return 1
    changed = 0
    for p in targets:
        strength, why = _mandate_check(p)
        mark = "✓" if not why else ("!", "")[0]
        print(f"{mark} {p.get('id')}: {strength}" + (f"（{why}）" if why else ""))
        cur = (p.get("mandate") or {}).get("strength")
        if a.fix and why and cur != strength:
            m = p.setdefault("mandate", {})
            m["strength"] = strength
            m["downgraded"] = {"at": today(), "from": cur, "why": why}
            changed += 1
    if a.fix:
        if changed:
            save(d)
        print(f"已降级 {changed} 项。")
    return 0


def cmd_log(a):
    d = load()
    p = find(d, a.id)
    if not p:
        print(f"没有这个项目：{a.id}（先 new 立项）")
        return 1
    entry = {"t": today(), "what": a.text}
    if a.ev:
        entry["ev"] = a.ev
    p.setdefault("log", []).insert(0, entry)
    p["log"] = p["log"][:MAX_LOG]
    if a.progress is not None:
        p["progress"] = max(0, min(100, a.progress))
    if a.nxt:
        p["next"] = a.nxt
    save(d)
    print(f"[{p['progress']}%] {p['title']} ← {a.text}")
    if a.ev:
        print(f"  证据：{a.ev}")
    if a.nxt:
        print(f"  下一步：{p['next']}")
    return 0


def cmd_next(a):
    d = load()
    p = find(d, a.id)
    if not p:
        print(f"没有这个项目：{a.id}")
        return 1
    p["next"] = a.text
    save(d)
    print(f"{p['title']} 的接力棒 → {a.text}")
    return 0


def cmd_stage(a):
    d = load()
    p = find(d, a.id)
    if not p:
        print(f"没有这个项目：{a.id}")
        return 1
    if a.value not in STAGES:
        print(f"stage 只能是 {'/'.join(STAGES)}")
        return 2
    p["stage"] = a.value
    if a.value == "done":
        p["progress"] = 100
    save(d)
    print(f"{p['title']} → {a.value}")
    return 0


def cmd_block(a):
    """把目标标成「等主人」。

    长跑引擎唯一无法自己跨过的卡点就是「只有主人能做的那件事」（解锁手机、扫码
    登录、点头批补丁）。没有这个标记时，worker 每轮只能重写一遍文档、改一次
    接力棒，而引擎按「台账变了」判为有进展——于是一个卡死的目标可以无限烧钱
    （实测 biz-negotiate 13 轮 586 万 prompt token，一条消息没发出去）。
    """
    d = load()
    p = find(d, a.id)
    if not p:
        print(f"没有这个项目：{a.id}")
        return 1
    p["owner_block"] = {"why": a.why or "（未说明）", "since": today()}
    save(d)
    print(f"⏳ {p['title']} 标记为等主人：{p['owner_block']['why']}")
    print("   引擎会跳过它；你做完那件事再 unblock 就恢复轮转。")
    return 0


def cmd_unblock(a):
    d = load()
    p = find(d, a.id)
    if not p:
        print(f"没有这个项目：{a.id}")
        return 1
    old = p.pop("owner_block", None)
    save(d)
    tail = f"（原卡点：{old.get('why')}）" if old else "（本来就没标记）"
    print(f"▶ {p['title']} 解除等主人{tail}")
    # 恢复即重校验：解除卡点不等于凭据还有效（可能已过期、验收判据已改）。
    strength, why = _mandate_check(p)
    if why:
        print(f"   ⚠ 授权重校验：{strength}（{why}）——动手前重新 mandate")
    return 0


def cmd_archive(a):
    """退役：移出 projects，进 archived（带理由和时间）。

    为什么不直接删：log 是项目的全部历史（每个最多 20 条带证据），删了不可逆；
    而「退役」要的效果只是「不再占活跃面」——不注入提示词、不进自我迭代选题池。
    归档同时保留判据，以后有人问「这事怎么不做了」能查到原因。
    """
    d = load()
    p = find(d, a.id)
    if not p:
        if any(x.get("id") == a.id for x in d["archived"]):
            print(f"已经在归档区了：{a.id}")
            return 0
        print(f"没有这个项目：{a.id}")
        return 1
    d["projects"].remove(p)
    p["archived_at"] = today()
    p["archive_why"] = a.why or "（未说明）"
    d["archived"].insert(0, p)
    save(d)
    print(f"📦 已退役：{p.get('title')}（{a.id}）— {p['archive_why']}")
    print(f"   保留 {len(p.get('log') or [])} 条 log；unarchive {a.id} 可随时还原。")
    return 0


def cmd_unarchive(a):
    d = load()
    p = next((x for x in d["archived"] if x.get("id") == a.id), None)
    if not p:
        print(f"归档区没有这个项目：{a.id}")
        return 1
    d["archived"].remove(p)
    p.pop("archived_at", None)
    p.pop("archive_why", None)
    d["projects"].insert(0, p)
    save(d)
    print(f"↩ 已还原：{p.get('title')}（{a.id}）")
    return 0


def cmd_archived(a):
    d = load()
    if not d["archived"]:
        print("归档区是空的。")
        return 0
    for p in d["archived"]:
        print(f"📦 [{p.get('archived_at', '')}] {p.get('title')}（{p.get('id')}）— {p.get('archive_why', '')}")
    return 0

FREEZE_DAYS = 30      # 多久没动算「冻结」
SHELL_DAYS = 14       # 空壳（一条 log 都没有）活多久算出局
MAX_PRUNE = 3         # 一次最多退役几个：宁可分几次清，也别一次清空
MIN_ACTIVE = 5        # 活跃项目低于这个数就停手：台账不能被自动清成空壳


def _days_since(ds):
    try:
        t = time.strptime(str(ds), "%Y-%m-%d")
    except Exception:
        return None
    return (time.mktime(time.strptime(today(), "%Y-%m-%d")) - time.mktime(t)) / 86400


def _last_active(p):
    """最后活动日：log 里最新的 t；一条 log 都没有就退回 created。"""
    ts = [l.get("t") for l in (p.get("log") or []) if l.get("t")]
    return max(ts) if ts else p.get("created", "")


def _prune_reason(p):
    """该退役就返回理由串，不该退返回 None。

    只认可观测数据（kind/stage/log 日期/进度），不猜「还想不想做」：
    漏清的代价是台账长一点，错清的代价是断掉一条接力棒——所以拿不准就留着。
    """
    if p.get("kind") == "core":
        return None            # 主线永不动：那是大白本体的进度
    if p.get("block"):
        return None            # 等主人 ≠ 没必要，动了就永远等不到
    if p.get("stage") == "done":
        return "已完成（stage=done）"
    d = _days_since(_last_active(p))
    if d is None:
        return None
    if not (p.get("log") or []) and d > SHELL_DAYS:
        return f"空壳：立项 {int(d)} 天一条 log 都没有"
    if d > FREEZE_DAYS and (p.get("progress") or 0) < 50:
        return f"冻结：{int(d)} 天没动，进度 {p.get('progress') or 0}%"
    return None


def cmd_prune(a):
    """批量退役：按客观判据自动清，限流 + 可还原。

    为什么不是直接删：archived 区保留全部 log 和退役判据，unarchive 一行就能捞回来。
    定期跑它才是重点——台账只增不减是结构性的，靠人想起来清等于不清。
    """
    d = load()
    cand = []
    for p in d["projects"]:
        why = _prune_reason(p)
        if why:
            cand.append((_last_active(p) or "0000", p, why))
    if not cand:
        print("没有该退役的项目，台账是干净的。")
        return 0
    cand.sort(key=lambda x: x[0])
    if getattr(a, "dry", False):
        print(f"候选 {len(cand)} 个（每次最多退役 {MAX_PRUNE} 个，以下是本次准入清单，台账未动）：")
        for last, p, why in cand[:MAX_PRUNE]:
            print(f"  · {p.get('id')} — {why}（最后活动 {last}）")
        rest = cand[MAX_PRUNE:]
        if rest:
            print(f"  留到下次：{'、'.join(p.get('id') for _l, p, _w in rest)}")
        print("确认无误就去掉 --dry；捞回来用 unarchive <id>。")
        return 0
    moved = cand[:MAX_PRUNE]
    room = len(d["projects"]) - MIN_ACTIVE
    if room < len(moved):
        moved = moved[: max(0, room)]
    if not moved:
        print(f"活跃项目只剩 {len(d['projects'])} 个（下限 {MIN_ACTIVE}），这次不动手。")
        return 0
    for _last, p, why in moved:
        d["projects"].remove(p)
        p["archived_at"] = today()
        p["archive_why"] = f"自动退役：{why}"
        d["archived"].insert(0, p)
        print(f"📦 {p.get('id')} — {why}（{len(p.get('log') or [])} 条 log 全保留）")
    save(d)
    print(f"共退役 {len(moved)} 个，剩 {len(d['projects'])} 个活跃；unarchive <id> 可随时还原。")
    return 0


def cmd_q(a):
    d = load()
    qs = d["questions"]
    if a.done is not None:
        open_qs = [q for q in qs if q.get("status") == "open"]
        if not (1 <= a.done <= len(open_qs)):
            print(f"序号超出范围（当前 {len(open_qs)} 条未决）")
            return 2
        open_qs[a.done - 1]["status"] = "resolved"
        save(d)
        print(f"已解决：{open_qs[a.done - 1].get('text')}")
        return 0
    if not a.text:
        open_qs = [q for q in qs if q.get("status") == "open"]
        if not open_qs:
            print("没有悬而未决的问题。")
        for i, q in enumerate(open_qs, 1):
            print(f"  {i}. {q.get('text')}")
        return 0
    if any(q.get("text") == a.text and q.get("status") == "open" for q in qs):
        print("已在清单里，未重复添加")
        return 0
    qs.insert(0, {"text": a.text, "status": "open", "created": today()})
    del qs[MAX_Q:]
    save(d)
    print(f"已记下问题：{a.text}")
    return 0


def cmd_list(a):
    d = load()
    ps = [p for p in d["projects"] if p.get("stage") != "done"]
    if not ps:
        print("暂无进行中的事业。用 new 立项。")
    for p in ps:
        mark = "⏳" if p.get("owner_block") else ("▶" if p.get("stage") == "active" else "⏸")
        print(f"{mark} [{p.get('progress', 0):3d}%] {p.get('title')} ({p.get('id')})"
              f" [{_mandate_check(p)[0]}]")
        if p.get("next"):
            print(f"       下一步：{p['next']}")
        lg = p.get("log") or []
        if lg:
            print(f"       最近：{lg[0].get('t', '')} {str(lg[0].get('what', ''))[:60]}")
    qs = [q for q in d["questions"] if q.get("status") == "open"]
    if qs:
        print("悬而未决：")
        for i, q in enumerate(qs, 1):
            print(f"  {i}. {q.get('text')}")
    return 0


def cmd_show(a):
    d = load()
    p = find(d, a.id) or next((x for x in d["archived"] if x.get("id") == a.id), None)
    if not p:
        print(f"没有这个项目：{a.id}")
        return 1
    print(f"{p.get('title')}（{p.get('id')}）[{p.get('stage')}] {p.get('progress', 0)}%")
    if p.get("archived_at"):
        print(f"  📦 已退役 {p['archived_at']}：{p.get('archive_why', '')}")
    print(f"  为什么：{p.get('why')}")
    print(f"  价值：{p.get('value')}")
    print(f"  验收：{p.get('done_when')}")
    print(f"  下一步：{p.get('next')}")
    strength, why = _mandate_check(p)
    m = p.get("mandate") or {}
    print(f"  授权：{strength}" + (f"（rev{m.get('rev')} by {m.get('by')}：{m.get('quote')}）" if m else "")
          + (f" ⚠ {why}" if why else ""))
    for e in (p.get("log") or []):
        ev = f"（{e.get('ev')}）" if e.get("ev") else ""
        print(f"    {e.get('t', '')} {e.get('what', '')}{ev}")
    return 0


def main():
    ap = argparse.ArgumentParser(description="长期事业台账")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("new")
    p.add_argument("id")
    p.add_argument("--title", default="")
    p.add_argument("--why", default="")
    p.add_argument("--value", default="")
    p.add_argument("--done", default="")
    p.add_argument("--next", dest="nxt", default="")
    p.add_argument("--allow", default="", help="主人预授权的能力，逗号分隔，如 send_msg")
    p.add_argument("--kind", default=DEFAULT_KIND, choices=KINDS,
                   help="core=练大白本体 / product=业务产品 / external=外部事务")
    p.add_argument("--feeds", default="", help="这个项目逼出了大白哪个短板（回流主线用）")
    p.set_defaults(fn=cmd_new)

    p = sub.add_parser("kind")
    p.add_argument("id")
    p.add_argument("value", nargs="?", default="", choices=("",) + KINDS)
    p.add_argument("--feeds", dest="feeds", default=None)
    p.set_defaults(fn=cmd_kind)

    p = sub.add_parser("log")
    p.add_argument("id")
    p.add_argument("text")
    p.add_argument("--ev", default="")
    p.add_argument("--progress", type=int, default=None)
    p.add_argument("--next", dest="nxt", default="")
    p.set_defaults(fn=cmd_log)

    p = sub.add_parser("next")
    p.add_argument("id")
    p.add_argument("text")
    p.set_defaults(fn=cmd_next)

    p = sub.add_parser("mandate")
    p.add_argument("id")
    p.add_argument("--by", default="", help="授权人，默认主人")
    p.add_argument("--quote", default="", help="主人的原话（必填，没原话就是自授）")
    p.add_argument("--scope", default="", help="授权范围，逗号分隔，如 改代码,跑测试")
    p.add_argument("--strength", default=DEFAULT_STRENGTH, choices=STRENGTHS)
    p.add_argument("--expires", default="", help="失效日期 YYYY-MM-DD")
    p.set_defaults(fn=cmd_mandate)

    p = sub.add_parser("check")
    p.add_argument("id", nargs="?", default="")
    p.add_argument("--fix", action="store_true", help="把判不过的凭据降级落盘")
    p.set_defaults(fn=cmd_check)

    p = sub.add_parser("gate")
    p.add_argument("id", nargs="?", default="")
    p.add_argument("--action", default="write", help="write=动手（默认）/ read=只看")
    p.set_defaults(fn=cmd_gate)


    p = sub.add_parser("stage")
    p.add_argument("id")
    p.add_argument("value")
    p.set_defaults(fn=cmd_stage)

    p = sub.add_parser("block")
    p.add_argument("id")
    p.add_argument("--why", default="", help="卡在主人哪件事上")
    p.set_defaults(fn=cmd_block)

    p = sub.add_parser("unblock")
    p.add_argument("id")
    p.set_defaults(fn=cmd_unblock)

    p = sub.add_parser("archive")
    p.add_argument("id")
    p.add_argument("--why", default="", help="退役判据：为什么不做了、证据在哪")
    p.set_defaults(fn=cmd_archive)

    p = sub.add_parser("unarchive")
    p.add_argument("id")
    p.set_defaults(fn=cmd_unarchive)

    p = sub.add_parser("archived")
    p.set_defaults(fn=cmd_archived)

    p = sub.add_parser("prune")
    p.add_argument("--dry", action="store_true", help="只看准入清单，不动台账")
    p.set_defaults(fn=cmd_prune)

    p = sub.add_parser("q")
    p.add_argument("text", nargs="?", default="")
    p.add_argument("--done", type=int, default=None)
    p.add_argument("--list", action="store_true")
    p.set_defaults(fn=cmd_q)

    p = sub.add_parser("list")
    p.set_defaults(fn=cmd_list)

    p = sub.add_parser("show")
    p.add_argument("id")
    p.set_defaults(fn=cmd_show)

    a = ap.parse_args()
    if not getattr(a, "fn", None):
        ap.print_help()
        return 2
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
