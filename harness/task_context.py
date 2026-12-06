"""任务执行上下文（task_*）—— 一次交付的完整生命周期载体。

三层上下文里的 L2：
- L1 主对话：判断、结论、指针（该短）；
- L2 本模块：目标 / 验收判据 / 步骤 / 证据 / 产物 / 上下文预算（该全）；
- L3 执行层：工具结果 spill、子智能体。

与 plan_* 的分工（最容易被混用的一条）：
- plan_* 是**轮级**工作步骤清单，整份提交、跨进程状态 1 小时就过期；
- task_* 是**交付级**账本，跨会话跨天，带验收判据与证据。
没有这一层，工程活只能全堆在主对话里硬扛——那就是「没有专门执行任务的上下文」。

与 long_horizon 的分工：那边是项目级事业台账（我要去哪，以周/月计），
这边是任务级（这次交付怎么算完成），粒度不同、两层都要有。

三条硬约束：
1. 每轮注入只有 header_digest()，硬上限 300 字符；保留真实意图、首条待验收
   判据与关键不变量，细节一律 task_read 按需拉；
2. 写盘原子（.tmp + os.replace），任何异常降级为 None，绝不弄挂主路径；
3. 验收判据没证据就不许关单——task_close 是第一道质量闸门。
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid

VALID_STATUS = ('pending', 'in_progress', 'completed')
_STATUS_CN = {'pending': '待办', 'in_progress': '进行中', 'completed': '已完成'}
_MARK = {'pending': '○', 'in_progress': '◐', 'completed': '●'}

# 每轮注入的头部摘要硬上限（字符）。超了就按优先级砍尾，绝不静默膨胀——
# 常驻上下文是每次 LLM 往返都重发的，多 100 字就是每轮多 100 字的钱。
DIGEST_CAP = 300
MAX_STEPS = 30
MAX_ACCEPTANCE = 12
MAX_CONSTRAINTS = 12
LOG_KEEP = 200
HEADLINE_CAP = 60

_ROOT: str = ""
# None = 跟随当前项目；'' 或其他 = 被测试钉死（reset_root 时不会去读真实项目状态）
_PID = None
_locks: dict = {}
_locks_guard = threading.Lock()


def _current_pid() -> str:
    """当前项目 id；没进入项目返回空串。

    任务按项目隔离：切到 B 项目时不能再把 A 的「当前任务」当成自己的，
    否则 step/验收会记到另一个项目的账上。
    """
    if _PID is not None:
        return _PID
    try:
        from harness.project_session import project_id
        return project_id()
    except Exception:
        return ""


def _root() -> str:
    """任务账本根目录：按用户隔离，无 uid（主人/系统）时落 data/task_context。"""
    global _ROOT
    if _ROOT:
        return _ROOT
    try:
        import user_store
        uid = user_store.current_uid()
        if uid:
            d = str(user_store.scoped_dir('task_context', uid))
            os.makedirs(d, exist_ok=True)
            _ROOT = d
            return d
    except Exception:
        pass
    d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     'data', 'task_context')
    os.makedirs(d, exist_ok=True)
    _ROOT = d
    return d


def reset_root(path: str = "") -> None:
    """测试用：把根目录钉到指定路径（传空串恢复自动解析）。

    钉死时同时把项目 id 固定为空：测试不该受本机 project_session.json 影响。
    """
    global _ROOT, _PID
    _ROOT = path or ""
    _PID = "" if path else None
    if _ROOT:
        try:
            os.makedirs(_ROOT, exist_ok=True)
        except Exception:
            pass


def _lock_for(key: str) -> threading.RLock:
    with _locks_guard:
        lk = _locks.get(key)
        if lk is None:
            lk = _locks[key] = threading.RLock()
        return lk


def _task_path(tid: str) -> str:
    safe = ''.join(c for c in str(tid or '') if c.isalnum() or c in '-_')[:40]
    return os.path.join(_root(), f'{safe}.json')


def _load(tid: str):
    """读一个任务；不存在/损坏一律返回 None（降级，不抛）。"""
    if not tid:
        return None
    try:
        with open(_task_path(tid), 'r', encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get('id'):
            return data
    except Exception:
        pass
    return None


def _save(task: dict) -> None:
    path = _task_path(task['id'])
    task['updated_at'] = time.time()
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(task, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _list_ids() -> list:
    """全部任务 id，按 updated_at 倒序（新→旧）。目录扫一遍就够，量级几十个。"""
    d = _root()
    out = []
    try:
        for name in os.listdir(d):
            if name.endswith('.json'):
                out.append(name[:-5])
    except Exception:
        return []
    return out


def list_tasks(status: str = "") -> list:
    pid = _current_pid()
    tasks = []
    for tid in _list_ids():
        t = _load(tid)
        if not t:
            continue
        # 没有 project_id 的是升级前的老任务：到处都是可见的（迁移期不做隐藏）；
        # 带 project_id 的只在所属项目里可见。
        tp = str(t.get('project_id') or '')
        if pid and tp and tp != pid:
            continue
        if status and t.get('status') != status:
            continue
        tasks.append(t)
    tasks.sort(key=lambda x: -(x.get('updated_at') or 0))
    return tasks


def current_task():
    """当前活动任务＝最近更新且未关闭的那个；没有则 None。"""
    for t in list_tasks():
        if t.get('status') == 'open':
            return t
    return None


# ---------------------------------------------------------------- 归一化

def _clip(text, cap: int = HEADLINE_CAP) -> str:
    s = ' '.join(str(text or '').split())
    return s if len(s) <= cap else s[:cap - 1] + '…'


def _norm_list(raw, cap: int = MAX_CONSTRAINTS) -> list:
    """字符串/数组归一化为去重短列表；存的是需要每轮记住的约束，不是执行日志。"""
    if raw is None:
        return []
    vals = raw if isinstance(raw, (list, tuple)) else [raw]
    out = []
    for item in vals:
        text = ' '.join(str(item or '').split())
        if text and text not in out:
            out.append(text[:300])
        if len(out) >= cap:
            break
    return out


def _norm_acceptance(raw) -> tuple:
    """验收判据归一化：字符串或 {text, evidence} 都收，返回 (items, err)。"""
    if raw is None:
        return [], None
    if not isinstance(raw, list):
        return None, 'acceptance 必须是数组：["判据1", "判据2"]'
    if len(raw) > MAX_ACCEPTANCE:
        return None, f'验收判据最多 {MAX_ACCEPTANCE} 条（当前 {len(raw)}）——判据要能逐条取证'
    items = []
    for i, item in enumerate(raw, 1):
        if isinstance(item, dict):
            text = str(item.get('text') or item.get('name') or '').strip()
            ev = item.get('evidence') or []
        else:
            text, ev = str(item or '').strip(), []
        if not text:
            return None, f'第 {i} 条验收判据是空的'
        if isinstance(ev, str):
            ev = [ev]
        items.append({'text': text, 'evidence': [str(e) for e in ev if str(e).strip()]})
    return items, None


def _has_cycle(steps) -> bool:
    """步骤依赖是否成环（成环 = 没有可执行起点，直接拒绝而不是让调度器空转）。"""
    state = {}

    def dfs(n):
        st = state.get(n)
        if st == 1:
            return True
        if st == 2:
            return False
        state[n] = 1
        for m in (steps[n - 1].get('depends_on') or []):
            if 1 <= m <= len(steps) and dfs(m):
                return True
        state[n] = 2
        return False

    return any(dfs(i) for i in range(1, len(steps) + 1))


def _norm_steps(raw) -> tuple:
    """步骤归一化：字符串或 {step, status, evidence, depends_on} 都收。

    depends_on 用 1-based 序号表达依赖——DAG 顺序必须由账本兜住：
    依赖没完成的步骤不许开工/收尾，这样「可并行」提示才不是一句空话。
    """
    if raw is None:
        return [], None
    if not isinstance(raw, list):
        return None, 'steps 必须是数组：["步骤1", "步骤2"]'
    if len(raw) > MAX_STEPS:
        return None, f'步骤最多 {MAX_STEPS} 条（当前 {len(raw)}）'
    steps, dep_lists = [], []
    for i, item in enumerate(raw, 1):
        if isinstance(item, dict):
            text = str(item.get('step') or item.get('text') or '').strip()
            status = str(item.get('status') or 'pending').strip()
            ev = item.get('evidence') or []
            deps = item.get('depends_on') or item.get('deps') or []
        else:
            text, status, ev, deps = str(item or '').strip(), 'pending', [], []
        if not text:
            return None, f'第 {i} 步是空的'
        if status not in VALID_STATUS:
            return None, f'第 {i} 步 status={status!r} 非法，只能是 {" / ".join(VALID_STATUS)}'
        if isinstance(ev, str):
            ev = [ev]
        if isinstance(deps, (int, str)):
            deps = [deps]
        norm = []
        for d in (deps or []):
            try:
                di = int(d)
            except Exception:
                continue
            if di not in norm:
                norm.append(di)
        steps.append({'step': text, 'status': status,
                      'evidence': [str(e) for e in ev if str(e).strip()],
                      'depends_on': norm})
        dep_lists.append(norm)

    total = len(steps)
    for i, deps in enumerate(dep_lists, 1):
        for d in deps:
            if d == i or not (1 <= d <= total):
                return None, (f'第 {i} 步 depends_on={d} 非法：'
                              f'只能依赖 1~{total} 中的其它步骤')
    if _has_cycle(steps):
        return None, '步骤依赖成环（例如 1→2 且 2→1），没有可执行的起点'
    running = [s for s in steps if s['status'] == 'in_progress']
    if len(running) > 1:
        names = '、'.join(_clip(s['step'], 16) for s in running)
        return None, (f'同时只能有 1 步 in_progress，当前 {len(running)} 步（{names}）。'
                      '先把前一步标 completed 再开下一步。')
    return steps, None


def _find_step(task: dict, index=None, name="") -> tuple:
    """按 1-based 序号或文本匹配定位步骤，返回 (下标0基, err)。"""
    steps = task.get('steps') or []
    if not steps:
        return -1, '这个任务还没有步骤——先 task_step 里带 steps 参数补一版，或 task_open 时给齐'
    try:
        idx = int(index or 0)
    except Exception:
        idx = 0
    if idx:
        if 1 <= idx <= len(steps):
            return idx - 1, None
        return -1, f'步骤序号 {idx} 越界（共 {len(steps)} 步）'
    key = str(name or '').strip()
    if not key:
        return -1, '要给 index（1-based 序号）或 step（步骤文本片段）'
    hits = [i for i, s in enumerate(steps) if key in str(s.get('step') or '')]
    if len(hits) == 1:
        return hits[0], None
    if not hits:
        return -1, f'没有匹配「{_clip(key, 20)}」的步骤'
    return -1, f'「{_clip(key, 20)}」匹配到 {len(hits)} 步，用 index 指定'


def _pct(task: dict) -> tuple:
    steps = task.get('steps') or []
    acc = task.get('acceptance') or []
    s_done = sum(1 for s in steps if s.get('status') == 'completed')
    a_ok = sum(1 for a in acc if a.get('evidence'))
    total = len(steps) + len(acc)
    done = s_done + a_ok
    return (round(100.0 * done / total) if total else 0), s_done, len(steps), a_ok, len(acc)


def ready_steps(task: dict) -> list:
    """依赖已满足、现在就能并行推进的 pending 步骤：[(1-based 序号, step)]。

    大任务的瓶颈常常是「所有步骤都在等一个前序」；账本能把无依赖的分支标出来，
    模型才有可能在同一轮里并行派发（多工具调用 / 多个子智能体）。
    """
    steps = task.get('steps') or []
    done = {i for i, s in enumerate(steps, 1) if s.get('status') == 'completed'}
    out = []
    for i, s in enumerate(steps, 1):
        if s.get('status') != 'pending':
            continue
        if all(d in done for d in (s.get('depends_on') or [])):
            out.append((i, s))
    return out


# ---------------------------------------------------------------- 头部摘要

def header_digest(cap: int = DIGEST_CAP) -> str:
    """每轮注入的任务头部摘要，硬上限 cap 字符；无活动任务返回空串。

    只放「决策需要的那几件事」：身份、目标、步骤进度、验收取证进度、当前一步、未决问题。
    细节一律留给 task_read——这一层每轮都重发，多一个字都是每次往返的钱。
    """
    task = current_task()
    if not task:
        return ""
    try:
        pct, s_done, s_total, a_ok, a_total = _pct(task)
        head = f"\n【任务 {task['id']} {pct}%】{_clip(task.get('title') or task.get('goal'), 40)}"
        bits = []
        if s_total:
            running = next((s for s in task['steps'] if s.get('status') == 'in_progress'), None)
            seg = f"步骤 {s_done}/{s_total}"
            if running:
                seg += f"（进行中：{_clip(running.get('step'), 24)}）"
            bits.append(seg)
        # 跨会话续跑最需要回答的两个问题：「从哪继续」「哪些可以一起做」。
        steps = task.get('steps') or []
        ready = ready_steps(task)
        pend = [(i, s) for i, s in enumerate(steps, 1) if s.get('status') == 'pending']
        if len(ready) >= 2:
            bits.append('可并行：' + '、'.join(_clip(s.get('step'), 10) for _, s in ready[:3]))
        elif pend and not any(s.get('status') == 'in_progress' for s in steps):
            bits.append('下一步：' + _clip(pend[0][1].get('step'), 18))
        if task.get('hold_reason'):
            bits.append('待续：' + _clip(task.get('hold_reason'), 20))
        if a_total:
            bits.append(f"验收取证 {a_ok}/{a_total}")
            unmet = next((a for a in (task.get('acceptance') or [])
                          if not a.get('evidence')), None)
            if unmet:
                bits.append('待验收：' + _clip(unmet.get('text'), 30))
        constraints = task.get('constraints') or []
        if constraints:
            bits.append('须保留：' + _clip(constraints[0], 24))
        # 多步任务却没有可直接执行的验收命令 = 收尾时只能靠「我觉得做完了」。
        # 每轮用 4 个字提醒一次，比在系统提示词里再写一条长规则便宜得多。
        if len(steps) >= 3 and not task.get('verify'):
            bits.append('缺验收命令')
        qs = [q for q in (task.get('open_questions') or []) if q]
        if qs:
            bits.append(f"未决：{_clip(qs[0], 24)}")
        out = [head]
        if bits:
            out.append('｜'.join(bits))
        out.append('细节 task_read；收尾 task_close\n')
        text = '\n'.join(out)
        if len(text) > cap:
            text = text[:max(0, cap - 1)] + '…'
        return text
    except Exception:
        return ""


# ---------------------------------------------------------------- 自动交付契约

AUTO_ACCEPTANCE = "改动/交付内容通过可执行的验证或核查（命令退出码 0、测试通过或关键证据有回执）"


def auto_open(goal: str, kind: str = "code") -> str:
    """复杂轮第一次落盘改动时自动开工，返回任务 id。

    不是替代 task_open：模型显式开的任务优先，这里只在「没有活动任务」时补一条
    source=auto 的交付记录，让每个编辑轮都有可审计的验收与证据轨迹。
    """
    cur = current_task()
    if cur:
        # 自动任务昨天没验完就搁着了：不要让它吞掉今天一个不相干的新任务。
        # 手工任务永远不被自动归档。
        if cur.get("source") == "auto":
            ts = float(cur.get("auto_at") or cur.get("created_at") or 0)
            if ts and time.time() - ts > 24 * 3600:
                try:
                    _do_close({"id": cur.get("id"), "force": True})
                except Exception:
                    pass
                cur = None
        if cur:
            return cur.get("id") or ""
    goal = str(goal or "").strip()
    if not goal:
        return ""
    try:
        _do_open({
            "goal": goal,
            "title": _clip(goal, 40),
            "acceptance": [AUTO_ACCEPTANCE],
        })
    except Exception:
        return ""
    task = current_task()
    if not task:
        return ""
    if not task.get("source"):
        task["source"] = "auto"
        task["auto_kind"] = kind
        task["auto_at"] = time.time()
        try:
            _save(task)
        except Exception:
            pass
    return task.get("id") or ""


def auto_finish(tid: str, evidence: str = "", reason: str = "") -> str:
    """轮末自动收单：有证据→验收通过；没有→force 关闭并留痕。

    只处理 source=auto 的任务，绝不替用户关闭手工任务。
    """
    task = _load(tid) if tid else None
    if not task or task.get("source") != "auto":
        return ""
    try:
        if evidence:
            _do_step({"id": tid, "accept": 1, "evidence": str(evidence)[:800]})
            return _do_close({"id": tid})
        _do_step({"id": tid, "note": reason or "轮末未取得验证回执"})
        return _do_close({"id": tid, "force": True})
    except Exception as exc:
        return f"自动收单失败：{exc}"


def auto_hold(tid: str, reason: str = "") -> str:
    """轮末保留任务：只对 source=auto 的任务记一条「为什么没关」，不关闭。

    用于预算/死循环提前终止、复核证据不足这三种情况——它们都没做完，
    强行关闭会让任务账本把「半成品」记成「已交付」，也让下一轮重新开一条新任务。
    """
    task = _load(tid) if tid else None
    if not task or task.get("source") != "auto":
        return ""
    try:
        _do_step({"id": tid, "note": str(reason or "轮末保留任务，等待续跑")[:300]})
        # 「为什么停下」必须跨会话可见：下一轮注入的摘要会显示「待续：…」，
        # 否则续跑只知道任务还在，却不知道停在哪、该从哪接。
        task = _load(tid)
        if task:
            task['hold_reason'] = _clip(reason or '等待续跑', 40)
            task['held_at'] = time.time()
            _save(task)
        return "kept_open"
    except Exception as exc:
        return f"auto_hold 失败：{exc}"


# ---------------------------------------------------------------- 工具实现

def _do_open(args) -> str:
    """开工：写下目标 + 验收判据（+ 可选首版步骤），返回任务头。"""
    goal = str(args.get('goal') or '').strip()
    if not goal:
        return 'task_open 缺少 goal——一句话说清这次交付要达成什么，验收判据才有意义。'
    title = str(args.get('title') or '').strip() or _clip(goal, 40)
    acc, err = _norm_acceptance(args.get('acceptance'))
    if err:
        return err
    if not acc:
        return ('task_open 必须给 acceptance（逐条可验证的完成判据），'
                '例如 ["导出 CSV 含 42 个 SKU 真实报价", "pytest 全绿"]。'
                '没有判据的任务没法验收，只会变成「我觉得做完了」。')
    steps, err = _norm_steps(args.get('steps'))
    if err:
        return err
    # 项目级契约：验收命令（客观判据）与目录/接口约定（并行子智能体的共同语言）。
    # 都是自由文本，不做结构校验——它们是给人/子智能体读的约定，不是可执行配置。
    verify = str(args.get('verify') or '').strip()[:600]
    layout = str(args.get('layout') or '').strip()[:1200]
    intent = str(args.get('intent') or '').strip()[:1000]
    constraints = _norm_list(args.get('constraints'))
    risks = _norm_list(args.get('risks'))
    tid = 't' + uuid.uuid4().hex[:6]
    now = time.time()
    task = {
        'id': tid, 'title': title, 'goal': goal,
        'acceptance': acc, 'steps': steps,
        'verify': verify, 'layout': layout,
        'intent': intent, 'constraints': constraints, 'risks': risks,
        'project_id': _current_pid(),
        'status': 'open',
        'created_at': now, 'updated_at': now,
        'open_questions': [str(q) for q in (args.get('questions') or []) if str(q).strip()],
        'artifacts': [],
        'log': [{'t': now, 'what': f'开工：{_clip(goal, 60)}', 'ev': ''}],
        'budget': {'tool_calls': 0, 'spill_chars': 0},
    }
    with _lock_for(tid):
        _save(task)
    lines = [f'任务 {tid} 已开工：{title}',
             f'验收判据 {len(acc)} 条（没证据不许关单）：']
    lines += [f'  {i}. {a["text"]}' for i, a in enumerate(acc, 1)]
    if steps:
        lines.append(f'步骤 {len(steps)} 步——推进一步就 task_step 更新，别到最后一次性补完。')
    else:
        lines.append('还没步骤：把实现路径拆成 3~8 步，一次 task_step 带 steps 提交。')
    if verify:
        lines.append(f'验收命令：{_clip(verify, 120)}')
    else:
        lines.append('还没写验收命令（verify）：大任务要有一条能直接跑出结果的命令'
                     '（pytest / npm test / 脚本入口），用户没给就自己定一条再动手。')
    if layout:
        lines.append('目录/接口约定已记录（派发的子智能体会共用这套约定）。')
    elif len(steps) >= 3:
        lines.append('还没写目录/接口约定（layout）：项目一拆模块，各写各的必然对不上——'
                     '开工前先把目录结构与关键接口签名写清楚。')
    if intent:
        lines.append('真实意图：' + _clip(intent, 120))
    if constraints:
        lines.append('必须保留：' + '；'.join(_clip(x, 60) for x in constraints[:4]))
    if risks:
        lines.append('关键影响面：' + '；'.join(_clip(x, 60) for x in risks[:4]))
    return '\n'.join(lines) + '\n\n' + header_digest().strip()


def _do_step(args) -> str:
    """推进：改步骤状态 / 给验收判据挂证据 / 记未决问题 / 写日志。

    一个工具承担四件事是刻意的：拆成四个工具模型记不住该调哪个，
    而它们的共同本质是「给这次交付增加一条可核查的事实」。
    """
    tid = str(args.get('id') or '').strip()
    task = _load(tid) if tid else current_task()
    if not task:
        return '没有活动任务。先 task_open 立目标与验收判据，再推进。'
    tid = task['id']
    notes = []
    with _lock_for(tid):
        task = _load(tid) or task

        # ① 追加/整份替换步骤
        if args.get('steps'):
            steps, err = _norm_steps(args.get('steps'))
            if err:
                return err
            task['steps'] = steps
            notes.append(f'步骤整份更新为 {len(steps)} 步')

        # 项目级契约的补写：闸门/摘要提示「缺验收命令」时，模型可以直接补，不必重开任务。
        if 'verify' in args:
            task['verify'] = str(args.get('verify') or '').strip()[:600]
            notes.append('验收命令已更新' if task['verify'] else '验收命令已清空')
        if 'layout' in args:
            task['layout'] = str(args.get('layout') or '').strip()[:1200]
            notes.append('目录/接口约定已更新' if task['layout'] else '目录/接口约定已清空')
        if 'intent' in args:
            task['intent'] = str(args.get('intent') or '').strip()[:1000]
            notes.append('真实意图已更新' if task['intent'] else '真实意图已清空')
        if 'constraints' in args:
            task['constraints'] = _norm_list(args.get('constraints'))
            notes.append(f'约束 {len(task["constraints"])} 条已更新')
        if 'risks' in args:
            task['risks'] = _norm_list(args.get('risks'))
            notes.append(f'关键影响面 {len(task["risks"])} 条已更新')

        # ② 改某一步的状态与证据
        status = str(args.get('status') or '').strip()
        if status or args.get('index') or args.get('step'):
            if status and status not in VALID_STATUS:
                return f'status={status!r} 非法，只能是 {" / ".join(VALID_STATUS)}'
            idx, err = _find_step(task, args.get('index'), args.get('step'))
            if err:
                if status or args.get('index'):
                    return err
            else:
                if status:
                    if status == 'in_progress':
                        for j, s in enumerate(task['steps']):
                            if j != idx and s.get('status') == 'in_progress':
                                return (f'第 {j + 1} 步还在 in_progress'
                                        f'（{_clip(s["step"], 20)}）——先把它标 completed。')
                    # 依赖没完成不许开工/收尾：DAG 顺序由账本兜住，而不是靠模型自觉。
                    if status in ('in_progress', 'completed'):
                        blocked = [d for d in (task['steps'][idx].get('depends_on') or [])
                                   if 0 <= d - 1 < len(task['steps'])
                                   and task['steps'][d - 1].get('status') != 'completed']
                        if blocked:
                            return (f'第 {idx + 1} 步依赖第 '
                                    f'{"、".join(str(d) for d in blocked)} 步，'
                                    '先把依赖步标 completed 再推进它。')
                    task['steps'][idx]['status'] = status
                    notes.append(f'第 {idx + 1} 步 → {_STATUS_CN[status]}')
                ev = args.get('evidence')
                if ev:
                    evs = ev if isinstance(ev, list) else [ev]
                    task['steps'][idx].setdefault('evidence', [])
                    task['steps'][idx]['evidence'] += [str(e) for e in evs if str(e).strip()]
                    notes.append(f'第 {idx + 1} 步记证据 {len(evs)} 条')

        # ③ 给验收判据挂证据
        acc_i = args.get('accept')
        if acc_i:
            try:
                ai = int(acc_i) - 1
            except Exception:
                ai = -1
            acc = task.get('acceptance') or []
            if not (0 <= ai < len(acc)):
                return f'验收判据序号 {acc_i} 越界（共 {len(acc)} 条）'
            ev = args.get('evidence')
            evs = [str(e) for e in (ev if isinstance(ev, list) else [ev]) if str(e).strip()] if ev else []
            if not evs:
                return 'accept 要跟 evidence 一起用——判据的通过必须有可核查的证据（文件:行号/命令输出/测试结果）'
            acc[ai].setdefault('evidence', [])
            acc[ai]['evidence'] += evs
            notes.append(f'验收判据 {acc_i} 记证据 {len(evs)} 条')

        # ④ 未决问题与日志
        q = str(args.get('question') or '').strip()
        if q:
            task.setdefault('open_questions', []).append(q)
            notes.append('记未决问题')
        note = str(args.get('note') or '').strip()
        if note or notes:
            task.setdefault('log', []).append({
                't': time.time(), 'what': note or '；'.join(notes),
                'ev': str(args.get('evidence') if isinstance(args.get('evidence'), str) else ''),
            })
            task['log'] = task['log'][-LOG_KEEP:]

        if not notes and not note:
            return ('task_step 什么都没改。给 index+status 推进步骤、'
                    'accept+evidence 给判据取证、question 记未决、note 写日志——至少给一样。')
        # 真推进了就把「为什么停下」清掉：它属于上一段停滞，不该一直挂在摘要里。
        if (args.get('steps') or status or acc_i or 'intent' in args
                or 'constraints' in args or 'risks' in args):
            task.pop('hold_reason', None)
            task.pop('held_at', None)
        _save(task)

    pct, s_done, s_total, a_ok, a_total = _pct(task)
    lines = [f'任务 {tid} · {pct}%（步骤 {s_done}/{s_total}，验收取证 {a_ok}/{a_total}）']
    lines += [f'  · {n}' for n in notes]
    if a_ok == a_total and s_done == s_total and a_total:
        lines.append('判据与步骤都齐了——task_close 收单。')
    return '\n'.join(lines)


def _do_read(args) -> str:
    """按需拉细节：head（默认）/ goal / steps / acceptance / log / all。"""
    tid = str(args.get('id') or '').strip()
    task = _load(tid) if tid else current_task()
    if not task:
        return '没有活动任务。' + (
            f'最近做过的任务：{t["id"]} {_clip(t.get("title"), 30)}'
            if (t := (list_tasks() or [None])[0]) else '')
    sec = str(args.get('section') or 'head').strip().lower()
    if sec in ('head', '', 'summary'):
        pct, s_done, s_total, a_ok, a_total = _pct(task)
        lines = [f'任务 {task["id"]} · {task["title"]} · {pct}% · {task.get("status")}',
                 f'目标：{task.get("goal")}']
        if task.get('intent'):
            lines.append('真实意图：' + task['intent'])
        if task.get('constraints'):
            lines.append('必须保留：' + '；'.join(task['constraints'][:6]))
        if task.get('risks'):
            lines.append('关键影响面：' + '；'.join(task['risks'][:6]))
        if task.get('steps'):
            lines.append('步骤：')
            lines += [f'  {i}. {_MARK[s["status"]]} {s["step"]}'
                      + (f'  证据 {len(s.get("evidence") or [])} 条' if s.get('evidence') else '')
                      for i, s in enumerate(task['steps'], 1)]
            ready = ready_steps(task)
            pend = [s for s in task['steps'] if s.get('status') == 'pending']
            if len(ready) >= 2:
                lines.append('可并行：' + '、'.join(s['step'] for _, s in ready[:5]))
            elif pend and not any(s.get('status') == 'in_progress' for s in task['steps']):
                lines.append('下一步：' + pend[0]['step'])
        if task.get('hold_reason'):
            lines.append('待续原因：' + task['hold_reason'])
        if task.get('acceptance'):
            lines.append('验收判据：')
            lines += [f'  {i}. {"✅" if a.get("evidence") else "⬜"} {a["text"]}'
                      for i, a in enumerate(task['acceptance'], 1)]
        if task.get('verify'):
            lines.append('验收命令（可直接跑）：' + task['verify'])
        if task.get('layout'):
            lines.append('目录/接口约定：\n' + task['layout'])
        if task.get('open_questions'):
            lines.append('未决：' + '；'.join(task['open_questions'][:5]))
        if task.get('artifacts'):
            lines.append('产物：' + '、'.join(str(x.get('path')) for x in task['artifacts'][:8]))
        return '\n'.join(lines)
    if sec == 'goal':
        return f'目标：{task.get("goal")}\n标题：{task.get("title")}'
    if sec == 'steps':
        steps = task.get('steps') or []
        if not steps:
            return '还没有步骤。'
        return '\n'.join(f'{i}. {_MARK[s["status"]]} {s["step"]}（{_STATUS_CN[s["status"]]}）'
                         + ('\n    ' + '\n    '.join(s.get('evidence') or [])
                            if s.get('evidence') else '')
                         for i, s in enumerate(steps, 1))
    if sec in ('acceptance', 'accept', 'acc'):
        acc = task.get('acceptance') or []
        out = []
        for i, a in enumerate(acc, 1):
            out.append(f'{i}. {"✅" if a.get("evidence") else "⬜"} {a["text"]}')
            for e in a.get('evidence') or []:
                out.append(f'    证据：{e}')
        return '\n'.join(out) or '没有验收判据。'
    if sec == 'log':
        lg = task.get('log') or []
        if not lg:
            return '还没有日志。'
        import datetime
        return '\n'.join(
            f'{datetime.datetime.fromtimestamp(x.get("t") or 0):%m-%d %H:%M} {x.get("what", "")}'
            + (f'   [{x["ev"]}]' if x.get('ev') else '') for x in lg[-int(args.get('n') or 20):])
    if sec == 'spill':
        sp = task.get('spills') or []
        if not sp:
            return '这个任务还没有落盘的工具结果。'
        import datetime
        return '\n'.join(
            f'{datetime.datetime.fromtimestamp(x.get("ts") or 0):%m-%d %H:%M} '
            f'{(x.get("tool") or "?")} {x.get("chars")} 字  {x.get("preview", "")}'
            f'\n    {os.path.join(_root(), task["id"], "spill", str(x.get("file")))}'
            for x in sp[-int(args.get('n') or 20):])
    if sec == 'all':
        return '\n\n'.join(_do_read({'id': tid, 'section': s})
                           for s in ('head', 'acceptance', 'spill', 'log'))
    return f'未知 section={sec!r}：可选 head / goal / steps / acceptance / spill / log / all'


def _do_close(args) -> str:
    """收单闸门：逐条校验验收判据是否有证据，缺证据就拒关并列出缺口。

    为什么不许「我觉得做完了」就关：这道闸门的意义是让「完成」这件事有机器判据，
    而不是模型的自我评价。force=true 是合法出路（事情真放弃了），但会留痕，
    事后审计能分清「验收通过」和「强行关闭」。
    """
    tid = str(args.get('id') or '').strip()
    task = _load(tid) if tid else current_task()
    if not task:
        return '没有活动任务可关。'
    tid = task['id']
    force = bool(args.get('force'))
    with _lock_for(tid):
        task = _load(tid) or task
        acc = task.get('acceptance') or []
        missing = [f'{i}. {a["text"]}' for i, a in enumerate(acc, 1) if not a.get('evidence')]
        steps_left = [f'{i}. {_clip(s["step"], 30)}' for i, s in enumerate(task.get('steps') or [], 1)
                      if s.get('status') != 'completed']
        if (missing or steps_left) and not force:
            lines = [f'任务 {tid} 还不能关：']
            if missing:
                lines.append(f'验收判据缺证据 {len(missing)} 条：')
                lines += ['  ' + m for m in missing[:6]]
                lines.append('给判据取证：task_step(accept=<序号>, evidence="文件:行号 / 命令输出 / 测试结果")')
            if steps_left:
                lines.append(f'步骤没走完 {len(steps_left)} 步：')
                lines += ['  ' + s for s in steps_left[:6]]
            lines.append('两条出路：① 补齐证据与步骤后重关；'
                         '② 这次不做了 → task_close(force=true)（留痕，审计能区分强行关闭）。')
            return '\n'.join(lines)
        task['status'] = 'done'
        task['closed_at'] = time.time()
        task['forced'] = bool(force and (missing or steps_left))
        task.setdefault('log', []).append({
            't': time.time(),
            'what': ('强行关闭' if task['forced'] else '验收通过') + f'（缺口 {len(missing)} 条判据）',
            'ev': ''})
        _save(task)

    pct, s_done, s_total, a_ok, a_total = _pct(task)
    if task.get('forced'):
        return (f'任务 {tid} 已强行关闭（留痕 forced=true）——'
                f'验收取证 {a_ok}/{a_total}，步骤 {s_done}/{s_total}。缺口没补上，别对外说完成了。')
    return f'任务 {tid} 验收通过并关闭：{a_total} 条判据全部有证据，步骤 {s_done}/{s_total}。'


def record_artifact(tid: str, path: str, note: str = "") -> bool:
    """登记产物文件（供 spill/导出类工具回填，失败静默）。"""
    task = _load(tid) if tid else current_task()
    if not task:
        return False
    try:
        with _lock_for(task['id']):
            task = _load(task['id']) or task
            task.setdefault('artifacts', []).append(
                {'path': str(path), 'note': str(note), 't': time.time()})
            task['artifacts'] = task['artifacts'][-50:]
            _save(task)
        return True
    except Exception:
        return False


def bump_budget(tid: str, calls: int = 0, spill_chars: int = 0) -> None:
    """累计上下文预算消耗（每次工具调用打一次点，失败静默）。"""
    task = _load(tid) if tid else current_task()
    if not task:
        return
    try:
        with _lock_for(task['id']):
            t2 = _load(task['id']) or task
            b = t2.setdefault('budget', {'tool_calls': 0, 'spill_chars': 0})
            b['tool_calls'] = int(b.get('tool_calls') or 0) + int(calls or 0)
            b['spill_chars'] = int(b.get('spill_chars') or 0) + int(spill_chars or 0)
            _save(t2)
    except Exception:
        pass


def stats() -> dict:
    """账本概览：活动任务、历史任务数、累计预算（供自检/审计用）。"""
    tasks = list_tasks()
    cur = current_task()
    return {
        'root': _root(),
        'total': len(tasks),
        'open': sum(1 for t in tasks if t.get('status') == 'open'),
        'done': sum(1 for t in tasks if t.get('status') == 'done'),
        'forced': sum(1 for t in tasks if t.get('forced')),
        'current': cur.get('id') if cur else None,
        'digest_len': len(header_digest()),
    }


HANDLERS = {
    'task_open': _do_open,
    'task_step': _do_step,
    'task_read': _do_read,
    'task_close': _do_close,
}


# ---------------------------------------------------------------- 上下文预算台账

def spill_home(default_dir) -> tuple:
    """工具结果落盘归属：有活动任务 → 该任务的 spill 子目录，否则用默认目录。

    为什么要按任务归集：落盘的原文是这次交付的证据（命令输出/测试结果/接口返回），
    散在全局目录里就只能靠哈希文件名认领；归到任务下，一个任务的证据是一处，
    收单时能整份核对。返回 (目录, task_id 或 None)，任何异常降级到默认目录。
    """
    try:
        task = current_task()
        if not task:
            return str(default_dir), None
        d = os.path.join(_root(), task['id'], 'spill')
        os.makedirs(d, exist_ok=True)
        return d, task['id']
    except Exception:
        return str(default_dir), None


def note_spill(path: str, tool: str = "", chars: int = 0, preview: str = "",
               tid: str = "") -> None:
    """登记一条落盘原文到任务账本（指针 + 预览 + 字符数），失败静默。"""
    task = _load(tid) if tid else current_task()
    if not task:
        return
    try:
        with _lock_for(task['id']):
            t = _load(task['id']) or task
            t.setdefault('spills', []).append({
                'file': os.path.basename(str(path)), 'tool': tool,
                'chars': int(chars or 0), 'preview': _clip(preview, 80),
                'ts': time.time()})
            t['spills'] = t['spills'][-50:]
            b = t.setdefault('budget', {'tool_calls': 0, 'spill_chars': 0})
            b['spill_chars'] = int(b.get('spill_chars') or 0) + int(chars or 0)
            _save(t)
    except Exception:
        pass
