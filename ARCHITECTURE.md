# 大白 架构地图

> 本文件由 `tools/architecture_map.py` 自动生成，不要手改。
> 重新生成：`venv/Scripts/python tools/architecture_map.py`；只做断言：`--check`。

## 一、四层上下文（谁承载什么）

| 层 | 职责 | 承载模块 |
|---|---|---|
| L0 规则层 | 身份/规则/技能提示词——每轮都重发的稳定前缀 | `agent.py`、`settings.json`、`skills/*/skill.json` |
| L1 决策层 | 主对话：判断、结论、指针。执行细节不该堆在这 | `agent.py`、`memory.py` |
| L2 任务层 | 一次交付的账本：目标/验收判据/步骤/证据/预算 | `harness/task_context.py`、`skills/tasks/plan_impl.py`、`tools/long_horizon.py`、`tools/conviction.py` |
| L3 执行层 | 工具结果落盘 + 子智能体 + 任务系统 | `harness/tasks.py`、`sub_agents.py`、`tools/` |

## 二、上下文预算（实测）

- 任务摘要注入：**0 字符**（硬上限 DIGEST_CAP=300）
- 轮内压缩预算 mid_turn_max_tokens：80000
- 模型上下文窗口 context_window：1000000
- 技能 22 个 / 工具 220 个（其中任务层 4 个：task_close、task_open、task_read、task_step）

## 三、枢纽文件（被最多模块依赖＝改动影响面最大）

| 文件 | 行数 | 被依赖 |
|---|---|---|
| `agent.py` | 8067 | 47 |
| `harness/core.py` | 805 | 25 |
| `memory.py` | 3175 | 21 |
| `peer_mesh.py` | 1222 | 14 |
| `peer_ledger.py` | 1003 | 13 |
| `server.py` | 8996 | 13 |
| `sandbox.py` | 328 | 12 |
| `auth_core.py` | 512 | 10 |
| `platform_compat.py` | 594 | 10 |
| `sub_agents.py` | 1101 | 9 |
| `tool_validation.py` | 324 | 8 |
| `user_store.py` | 82 | 8 |

## 四、最大的文件（越大越不该在里面盲改）

| 文件 | 行数 |
|---|---|
| `server.py` | 8996 |
| `agent.py` | 8067 |
| `_head_agent.py` | 7826 |
| `skills/code_ops/code_ops_impl.py` | 3307 |
| `memory.py` | 3175 |
| `codex_runner.py` | 1944 |
| `tools/vendor_ots/git/cmd.py` | 1915 |
| `harness/tasks.py` | 1885 |
| `deploy/release/update.py` | 1827 |
| `skills/media/video_lib.py` | 1818 |

## 五、状态落盘面（谁写哪个文件）

| 路径 | 写入方 | 用途 |
|---|---|---|
| `data/task_context/*.json` | `harness/task_context.py` | 任务账本（L2，交付级） |
| `data/task_context/<id>/spill/` | `memory.py` | 该任务落盘的工具结果原文（证据一处） |
| `skills/tasks/data/agent_plan.json` | `skills/tasks/plan_impl.py` | 工作清单（L1，轮级） |
| `long_horizon.json` | `tools/long_horizon.py` | 长期事业台账（项目级） |
| `lessons.json` | `tools/lesson_add.py` | 经验库 |
| `data/tool_spill/*.txt` | `agent.py` | 工具结果原文落盘（超长结果指针化） |
| `data/hist_view_state.json` | `agent.py` | 滞回历史视图状态 |
| `data/turn_checkpoints/` | `agent.py` | 断点续跑快照 |
| `data/turn_snapshots/` | `harness/turn_snapshot.py` | 轮级改动快照（code_undo_turn） |

## 六、改动纪律（这张图怎么用）

1. 动手前先看第三节：要改的文件被多少人依赖，就知道影响面多大；
2. 新增一类状态，必须同时登记到第五节的 STATE_MAP，否则图会失真；
3. 新增一层上下文能力，先回答「它属于 L0~L3 哪一层」，答不出就别加；
4. 改完跑 `--check`：预算超限、层缺锚点、任务工具没注册都会红。
