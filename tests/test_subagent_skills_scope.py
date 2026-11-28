# -*- coding: utf-8 -*-
"""子智能体技能工具收敛（方案 A）。

背景：`_tools_base()` 原先把全部技能工具无条件塞给每个 worker，当前 212 个工具
≈ 106k 字符（已超主智能体 80k 上限），技能涨到几百个时派活请求会先在这里爆掉。

收敛规则：
- 基础工具（插件/内置）+ 基本生存技能(code_ops) 常驻；
- 项目 skills_allow 非空时是硬边界，档案声明的名单外技能也不得常驻；
- 档案声明的技能优先，全能力场景才补其余技能；
- 超字符预算从最低优先级技能开始跳过，生存技能永不掉；
- 工具缓存随项目签名/技能目录变化失效。
"""
import json
import pathlib
import sys

import pytest

BASE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

import agent  # noqa: E402
import agent_profiles  # noqa: E402
import harness  # noqa: E402
import harness.project_session as ps  # noqa: E402
import sub_agents  # noqa: E402


def _spec(name, pad=0):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": "测试工具" + "x" * pad,
            "parameters": {"type": "object", "properties": {}},
        },
    }


class _FakeSkills:
    def __init__(self, mapping, triggers=None):
        self.mapping = mapping
        self.triggers = triggers or {}

    def list_info(self):
        return [{"name": n, "enabled": True, "broken": False} for n in self.mapping]

    def tool_specs_for(self, name):
        return [_spec(t) for t in self.mapping.get(name, [])]

    def match(self, query, limit=5):
        q = str(query or "").lower()
        hits = [n for n, ts in self.mapping.items()
                if n.lower() in q
                or any(t.lower() in q for t in ts)
                or any(w.lower() in q for w in self.triggers.get(n, ()))]
        return hits[:limit]


class _FakeHarness:
    def __init__(self, mapping, triggers=None):
        self.skills = _FakeSkills(mapping, triggers)


def _names(tools):
    return {str((t.get("function") or {}).get("name") or "") for t in tools}


@pytest.fixture
def env(monkeypatch, tmp_path):
    mapping = {
        "code_ops": ["shell_run", "code_edit", "code_read"],
        "lark": ["lark_send"],
        "media": ["video_dl"],
        "vision": ["image_gen"],
    }
    monkeypatch.setattr(harness, "get_harness",
                        lambda: _FakeHarness(mapping, {
                            "media": ["视频"],
                            "lark": ["飞书"],
                            "vision": ["图片"],
                        }))
    monkeypatch.setattr(agent_profiles, "SKILLS_DIR", tmp_path)
    monkeypatch.setattr(agent_profiles, "all_skill_tools",
                        lambda: {t for ts in mapping.values() for t in ts})
    monkeypatch.setattr(agent_profiles, "skill_tool_map", lambda: dict(mapping))
    # load_local_tools 里混着 full 技能工具：基础工具装配时必须剥掉后按白名单重装
    monkeypatch.setattr(agent, "load_local_tools",
                        lambda: [_spec("plugin_tool"), _spec("image_gen"), _spec("lark_send")])
    monkeypatch.setattr(agent, "load_config", lambda: {})
    state = {"ctx": {"id": "", "skills_allow": []}}
    monkeypatch.setattr(ps, "context", lambda: dict(state["ctx"]))
    return sub_agents.SubAgentManager(), state, mapping


def test_base_only_keeps_survival_skills(env):
    mgr, _state, _mapping = env
    names = _names(mgr._tools_base())
    assert "shell_run" in names and "code_edit" in names
    assert "plugin_tool" in names
    # 非白名单技能不再无条件常驻
    assert "lark_send" not in names and "video_dl" not in names


def test_project_allow_is_hard_boundary(env):
    mgr, state, _mapping = env
    state["ctx"] = {"id": "P1", "skills_allow": ["lark"]}
    names = _names(mgr._tool_defs(None))
    assert "lark_send" in names
    assert "video_dl" not in names and "image_gen" not in names
    assert "shell_run" in names, "项目白名单不能把基本生存能力也砍掉"


def test_project_allow_overrides_profile(env):
    mgr, state, _mapping = env
    state["ctx"] = {"id": "P1", "skills_allow": ["lark"]}
    profile = {"id": "coder", "skills": ["media"]}
    names = _names(mgr._tool_defs(profile))
    assert "video_dl" not in names, "项目白名单外的档案技能也不得常驻"
    assert "lark_send" in names


def test_profile_skills_priority(env):
    mgr, _state, _mapping = env
    names = _names(mgr._tool_defs({"id": "media_worker", "skills": ["media"]}))
    assert "video_dl" in names
    assert "lark_send" not in names
    assert "shell_run" in names


def test_full_capability_covers_all_skills(env):
    mgr, _state, _mapping = env
    names = _names(mgr._tool_defs(None))
    assert {"video_dl", "lark_send", "image_gen", "shell_run"} <= names


def test_char_budget_trims_low_priority_skills(monkeypatch, tmp_path):
    mapping = {f"s_{c}": [f"tool_{c}"] for c in "abcde"}
    fake = _FakeHarness(mapping)
    monkeypatch.setattr(harness, "get_harness", lambda: fake)
    monkeypatch.setattr(agent_profiles, "SKILLS_DIR", tmp_path)
    monkeypatch.setattr(agent_profiles, "all_skill_tools", lambda: set())
    monkeypatch.setattr(agent_profiles, "skill_tool_map", lambda: dict(mapping))
    monkeypatch.setattr(agent, "load_local_tools", lambda: [])
    monkeypatch.setattr(agent, "load_config",
                        lambda: {"subagents": {"max_tools_chars": 20000}})
    monkeypatch.setattr(ps, "context", lambda: {"id": "", "skills_allow": []})
    # 每个技能工具 8k 字符：预算 20k 只能装下前两个，后面的必须被跳过
    fake.skills.mapping = mapping
    fake.skills.tool_specs_for = lambda name: [_spec(t, pad=8000)
                                               for t in mapping.get(name, [])]
    mgr = sub_agents.SubAgentManager()
    names = _names(mgr._tool_defs(None))
    assert "tool_a" in names and "tool_b" in names
    assert "tool_e" not in names, "超预算时必须从低优先级技能开始砍"


def test_execution_evidence_not_in_scope(env):
    """预算再紧，生存技能 (code_ops) 也不参与裁剪。"""
    mgr, _state, _mapping = env
    names = _names(mgr._tool_defs(None))
    assert "shell_run" in names and "code_edit" in names


def test_task_routing_narrows_universal_worker(env):
    """全能力 worker 按任务只拿 top-K 技能，不再铺全部。"""
    mgr, _state, _mapping = env
    names = _names(mgr._tool_defs(None, "帮我下载视频并转码"))
    assert "video_dl" in names
    assert "lark_send" not in names and "image_gen" not in names
    assert "shell_run" in names


def test_task_routing_keeps_profile_skills(env):
    """档案技能 + 任务命中技能都要在（档案不被任务检索挤掉）。"""
    mgr, _state, _mapping = env
    names = _names(mgr._tool_defs({"id": "media_worker", "skills": ["media"]},
                                  "发飞书给老板"))
    assert "video_dl" in names, "档案技能必须保留"
    assert "lark_send" in names, "任务命中的技能也要补进来"


def test_task_routing_respects_project_allow(env):
    """任务检索不能绕过项目白名单。"""
    mgr, state, _mapping = env
    state["ctx"] = {"id": "P1", "skills_allow": ["lark"]}
    names = _names(mgr._tool_defs(None, "下载视频"))
    assert "video_dl" not in names
    assert "lark_send" in names


def test_task_routing_falls_back_when_no_match(env):
    """检索零命中 → 退回全部技能（无法判断时宁可多给）。"""
    mgr, _state, _mapping = env
    names = _names(mgr._tool_defs(None, "量子纠缠计算"))
    assert {"video_dl", "lark_send", "image_gen"} <= names


def test_cache_invalidated_on_project_change(env):
    mgr, state, _mapping = env
    first = _names(mgr._tool_defs(None))
    assert "video_dl" in first, "无项目限制时全能力 worker 应拿到全部技能"
    state["ctx"] = {"id": "P2", "skills_allow": ["lark"]}
    second = _names(mgr._tool_defs(None))
    assert "lark_send" in second, "项目切换后必须重算工具集，不能命中旧缓存"
    assert "video_dl" not in second
    assert json.dumps(sorted(second)) != json.dumps(sorted(first))
