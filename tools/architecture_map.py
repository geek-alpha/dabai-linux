"""全盘架构地图生成器 —— 防「局部打补丁」的自我审计工具。

为什么需要它：没有一张从上往下看的图，改动就总是落在「用户刚说的那一处」，
架构会慢慢漂成一堆互不相干的小修小补。本工具把四类事实画到一张纸上：

1. 四层上下文各自由谁承载（L0 规则 / L1 决策 / L2 任务 / L3 执行）；
2. 模块级 import 关系：谁被最多人依赖＝改动影响面最大（枢纽文件）；
3. 数据落盘面：每类状态存在哪个文件、谁写它（状态散落是最容易失控的一环）；
4. 上下文预算：每层实测占用字符数 / token 上限（预算是会花的钱，不是抽象名词）。

输出 ARCHITECTURE.md（进 git，可 diff、可 review）。`--check` 只做断言不改文件，
失败返回非零退出码——闸门要能被 CI 和自检脚本调用。

用法：
    venv/Scripts/python tools/architecture_map.py            # 重新生成 ARCHITECTURE.md
    venv/Scripts/python tools/architecture_map.py --check     # 只断言，非零=不合格
"""
from __future__ import annotations

import ast
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "ARCHITECTURE.md"

SKIP_DIRS = {"venv", ".git", "__pycache__", "data", "node_modules", ".pytest_cache",
             "dabai_worktrees", "backup", "backups", "dist", "build", ".venv",
             # 不是大白的架构：归档副本、用户项目、第三方 vendored 组件。
             # 不排掉它们，「最大的文件」榜首全是别人的代码，这张图就白画了。
             ".archive", "projects", "managed_components"}

# 四层上下文的承载模块：改这四行 = 改架构，review 时一眼看到。
LAYERS = [
    ("L0 规则层", "身份/规则/技能提示词——每轮都重发的稳定前缀",
     ["agent.py", "settings.json", "skills/*/skill.json"]),
    ("L1 决策层", "主对话：判断、结论、指针。执行细节不该堆在这",
     ["agent.py", "memory.py"]),
    ("L2 任务层", "一次交付的账本：目标/验收判据/步骤/证据/预算",
     ["harness/task_context.py", "skills/tasks/plan_impl.py",
      "tools/long_horizon.py", "tools/conviction.py"]),
    ("L3 执行层", "工具结果落盘 + 子智能体 + 任务系统",
     ["harness/tasks.py", "sub_agents.py", "tools/"],
     ),
]

# 状态落盘面：谁在写哪个文件（新增状态文件时请同时登记，否则这张图会失真）
STATE_MAP = [
    ("data/task_context/*.json", "harness/task_context.py", "任务账本（L2，交付级）"),
    ("data/task_context/<id>/spill/", "memory.py", "该任务落盘的工具结果原文（证据一处）"),
    ("skills/tasks/data/agent_plan.json", "skills/tasks/plan_impl.py", "工作清单（L1，轮级）"),
    ("long_horizon.json", "tools/long_horizon.py", "长期事业台账（项目级）"),
    ("lessons.json", "tools/lesson_add.py", "经验库"),
    ("data/tool_spill/*.txt", "agent.py", "工具结果原文落盘（超长结果指针化）"),
    ("data/hist_view_state.json", "agent.py", "滞回历史视图状态"),
    ("data/turn_checkpoints/", "agent.py", "断点续跑快照"),
    ("data/turn_snapshots/", "harness/turn_snapshot.py", "轮级改动快照（code_undo_turn）"),
]


def _iter_py():
    for p in ROOT.rglob("*.py"):
        if any(part in SKIP_DIRS for part in p.relative_to(ROOT).parts):
            continue
        yield p


def _mod_name(path: Path) -> str:
    rel = path.relative_to(ROOT).with_suffix("")
    return ".".join(rel.parts)


def scan() -> dict:
    """扫一遍全仓 .py：行数、项目内 import（文件级）、被依赖次数。"""
    files = {}
    local_names = {}
    for p in _iter_py():
        rel = str(p.relative_to(ROOT)).replace("\\", "/")
        try:
            src = p.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(src)
        except Exception:
            continue
        files[rel] = {"lines": src.count("\n") + 1, "imports": set(), "inbound": 0}
        local_names[_mod_name(p)] = rel
        # 顶层包名也登记（from harness import x / import harness.tasks）
        parts = _mod_name(p).split(".")
        for i in range(1, len(parts) + 1):
            local_names.setdefault(".".join(parts[:i]), rel)

    for rel, info in files.items():
        p = ROOT / rel
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        for node in ast.walk(tree):
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                mods = [node.module]
            for m in mods:
                tgt = local_names.get(m)
                if tgt and tgt != rel:
                    info["imports"].add(tgt)
    for rel, info in files.items():
        for tgt in info["imports"]:
            files[tgt]["inbound"] += 1
    return files


def measure() -> dict:
    """实测上下文预算（不猜、不写死）：任务摘要、token 上限、技能工具数。"""
    out = {"digest_len": None, "digest_cap": None, "context_window": None,
           "mid_turn_max_tokens": None, "skills": 0, "tools": 0, "task_tools": []}
    try:
        sys.path.insert(0, str(ROOT))
        from harness import task_context as tc
        out["digest_cap"] = tc.DIGEST_CAP
        out["digest_len"] = len(tc.header_digest())
        out["task_tools"] = sorted(tc.HANDLERS)
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
    try:
        cfg = json.loads((ROOT / "settings.json").read_text(encoding="utf-8"))
        out["mid_turn_max_tokens"] = (cfg.get("agent") or {}).get("mid_turn_max_tokens")
        out["context_window"] = (cfg.get("usage") or {}).get("context_window")
    except Exception:
        pass
    skills_dir = ROOT / "skills"
    if skills_dir.is_dir():
        for sj in skills_dir.glob("*/skill.json"):
            out["skills"] += 1
            try:
                data = json.loads(sj.read_text(encoding="utf-8"))
                out["tools"] += len(data.get("tools") or [])
            except Exception:
                pass
    return out


def _anchor_exists(pat: str) -> bool:
    return any(ROOT.glob(pat))


def render(files: dict, m: dict) -> str:
    lines = ["# 大白 架构地图", "",
             "> 本文件由 `tools/architecture_map.py` 自动生成，不要手改。",
             "> 重新生成：`venv/Scripts/python tools/architecture_map.py`；"
             "只做断言：`--check`。", ""]

    lines += ["## 一、四层上下文（谁承载什么）", "",
              "| 层 | 职责 | 承载模块 |", "|---|---|---|"]
    for name, duty, anchors in ((l[0], l[1], l[2]) for l in LAYERS):
        got = [a for a in anchors if _anchor_exists(a)]
        miss = [a for a in anchors if a not in got]
        cell = "、".join(f"`{a}`" for a in got) or "⚠ 无"
        if miss:
            cell += "；⚠ 缺 " + "、".join(f"`{a}`" for a in miss)
        lines.append(f"| {name} | {duty} | {cell} |")

    lines += ["", "## 二、上下文预算（实测）", ""]
    if m.get("digest_len") is not None:
        lines.append(f"- 任务摘要注入：**{m['digest_len']} 字符**"
                     f"（硬上限 DIGEST_CAP={m['digest_cap']}）")
    elif m.get("error"):
        lines.append(f"- 任务摘要注入：测量失败（{m['error']}）")
    lines.append(f"- 轮内压缩预算 mid_turn_max_tokens：{m.get('mid_turn_max_tokens')}")
    lines.append(f"- 模型上下文窗口 context_window：{m.get('context_window')}")
    lines.append(f"- 技能 {m['skills']} 个 / 工具 {m['tools']} 个"
                 f"（其中任务层 {len(m['task_tools'])} 个：{'、'.join(m['task_tools']) or '无'}）")

    top_in = sorted(files.items(), key=lambda kv: -kv[1]["inbound"])[:12]
    lines += ["", "## 三、枢纽文件（被最多模块依赖＝改动影响面最大）", "",
              "| 文件 | 行数 | 被依赖 |", "|---|---|---|"]
    lines += [f"| `{r}` | {i['lines']} | {i['inbound']} |" for r, i in top_in]

    big = sorted(files.items(), key=lambda kv: -kv[1]["lines"])[:10]
    lines += ["", "## 四、最大的文件（越大越不该在里面盲改）", "",
              "| 文件 | 行数 |", "|---|---|"]
    lines += [f"| `{r}` | {i['lines']} |" for r, i in big]

    lines += ["", "## 五、状态落盘面（谁写哪个文件）", "",
              "| 路径 | 写入方 | 用途 |", "|---|---|---|"]
    lines += [f"| `{p}` | `{w}` | {d} |" for p, w, d in STATE_MAP]

    lines += ["", "## 六、改动纪律（这张图怎么用）", "",
              "1. 动手前先看第三节：要改的文件被多少人依赖，就知道影响面多大；",
              "2. 新增一类状态，必须同时登记到第五节的 STATE_MAP，否则图会失真；",
              "3. 新增一层上下文能力，先回答「它属于 L0~L3 哪一层」，答不出就别加；",
              "4. 改完跑 `--check`：预算超限、层缺锚点、任务工具没注册都会红。", ""]
    return "\n".join(lines)


def check(files: dict, m: dict) -> list:
    """断言式自检：返回问题清单（空＝合格）。"""
    bad = []
    if m.get("error"):
        bad.append(f"任务层测量失败：{m['error']}")
    if m.get("digest_len") is not None and m.get("digest_cap"):
        if m["digest_len"] > m["digest_cap"]:
            bad.append(f"任务摘要 {m['digest_len']} 字符 > 上限 {m['digest_cap']}")
    for name, _duty, anchors in ((l[0], l[1], l[2]) for l in LAYERS):
        miss = [a for a in anchors if not _anchor_exists(a)]
        if miss:
            bad.append(f"{name} 缺承载锚点：{miss}")
    if set(m.get("task_tools") or []) != {"task_open", "task_step", "task_read", "task_close"}:
        bad.append(f"任务层工具不全：{m.get('task_tools')}")
    try:
        sj = json.loads((ROOT / "skills/tasks/skill.json").read_text(encoding="utf-8"))
        names = {t["function"]["name"] for t in sj.get("tools") or []}
        for n in ("task_open", "task_step", "task_read", "task_close"):
            if n not in names:
                bad.append(f"skills/tasks/skill.json 缺工具定义：{n}")
    except Exception as e:  # noqa: BLE001
        bad.append(f"skills/tasks/skill.json 读不了：{e}")
    agent_src = ""
    try:
        agent_src = (ROOT / "agent.py").read_text(encoding="utf-8", errors="replace")
    except Exception:
        bad.append("agent.py 读不了")
    if agent_src and agent_src.count("_harness_task_block()") < 3:
        bad.append("agent.py 的任务摘要注入点少于 2 处（含定义应 >=3 次出现）")
    return bad


def main(argv) -> int:
    files = scan()
    m = measure()
    if "--check" in argv:
        bad = check(files, m)
        if bad:
            print("架构自检不合格：")
            for b in bad:
                print("  ✘", b)
            return 1
        print(f"架构自检通过：{len(files)} 个模块，任务摘要 {m.get('digest_len')} 字符，"
              f"四层锚点齐备，任务工具已注册。")
        return 0
    OUT.write_text(render(files, m), encoding="utf-8")
    bad = check(files, m)
    print(f"已生成 {OUT.relative_to(ROOT)}（{len(files)} 个模块，"
          f"任务摘要 {m.get('digest_len')} 字符）")
    if bad:
        print("但自检有问题：")
        for b in bad:
            print("  ✘", b)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
