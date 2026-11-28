# -*- coding: utf-8 -*-
"""技能索引 / skill_find / 项目 skills_allow 白名单（P1）。

要点：
- 技能一多，system prompt 不再全量罗列技能名，改由 skill_find 本地检索；
- 检索要能按技能名、用途（description）、触发词命中，无命中时给可用清单；
- 项目 profile 的 skills_allow 非空时，名单外技能一律按 on_demand 处理
  （不常驻工具与 prompt，但仍可经 skill_help 按需加载）。
"""
import json
import types

import pytest

import agent as ag
import harness.core as core
import harness.project_session as ps
from harness.skills import SkillRegistry, SKILL_LIST_INLINE_LIMIT


class _Harness:
    """SkillRegistry 只需要 state + record + _rebuild_index 三个依赖。"""

    def __init__(self, base_dir):
        from harness.state import StateStore

        self.state = StateStore(base_dir / "harness_state.json")
        self.events = []

    def record(self, kind, message):
        self.events.append((kind, message))

    def _rebuild_index(self):
        pass


def _mk_skill(root, name, *, title="", desc="", disclosure="full",
              triggers=None, tools=None, domain="", prompt=""):
    d = root / "skills" / name
    d.mkdir(parents=True)
    manifest = {
        "name": name,
        "title": title or name,
        "version": "1.0.0",
        "description": desc,
        "enabled": True,
        "disclosure": disclosure,
        "domain": domain,
        "prompt": prompt,
        "tools": [
            {"type": "function",
             "function": {"name": t, "description": "测试工具", "parameters":
                          {"type": "object", "properties": {}}}}
            for t in (tools or [])
        ],
    }
    if triggers:
        manifest["triggers"] = triggers
    (d / "skill.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def registry(tmp_path):
    _mk_skill(tmp_path, "code_ops", title="代码工程", desc="改代码/查代码/重构/跑测试",
              disclosure="on_demand", triggers=["代码", "重构"], tools=["code_edit"])
    _mk_skill(tmp_path, "media", title="视频媒体", desc="下载视频、剪辑、转码、配音",
              disclosure="on_demand", triggers=["视频", "下载", "video"], tools=["video_dl"])
    _mk_skill(tmp_path, "lark", title="飞书协作", desc="发飞书消息、写云文档、排日程",
              disclosure="on_demand", tools=["lark_send"])
    return SkillRegistry(_Harness(tmp_path), tmp_path, tmp_path / "skills")


# ---------- 索引与检索 ----------

def test_index_contains_manifest_fields(registry):
    idx = {x["name"]: x for x in registry.skill_index()}
    assert set(idx) == {"code_ops", "media", "lark"}
    assert idx["code_ops"]["title"] == "代码工程"
    assert idx["code_ops"]["disclosure"] == "on_demand"
    assert idx["code_ops"]["triggers"] == ["代码", "重构"]
    assert idx["code_ops"]["enabled"] is True


@pytest.mark.parametrize("query, expect, absent", [
    ("下载视频", "media", "lark"),
    ("改代码", "code_ops", "media"),
    ("发飞书", "lark", "code_ops"),
    ("video", "media", "lark"),
])
def test_find_hits(registry, query, expect, absent):
    text = registry.find(query)
    assert expect in text
    assert 'skill_help("' in text
    # 不应把不相关的技能排到结果里（中文 2-gram 会误命中单字，靠阈值挡掉）
    assert f"- {absent}（" not in text


def test_find_no_hit_lists_available(registry):
    text = registry.find("量子纠缠计算")
    assert "没有技能命中" in text
    assert "code_ops" in text and "media" in text and "lark" in text
    assert "skill_find" not in text or "换个关键词" in text


def test_find_empty_query(registry):
    text = registry.find("   ")
    assert "请给出检索关键词" in text
    assert "3" in text


def test_find_respects_limit(registry):
    text = registry.find("视频 代码 飞书", limit=1)
    assert text.count("- ") == 1


# ---------- 技能过多时的摘要收敛 ----------

def test_brief_over_threshold_uses_domain_summary(tmp_path):
    for i in range(SKILL_LIST_INLINE_LIMIT + 5):
        _mk_skill(tmp_path, f"s{i:02d}", desc=f"用途{i}", disclosure="on_demand",
                  domain="代码" if i % 2 else "媒体")
    reg = SkillRegistry(_Harness(tmp_path), tmp_path, tmp_path / "skills")
    text = reg.brief_extras()
    assert f"共 {SKILL_LIST_INLINE_LIMIT + 5} 个" in text
    assert "能力域" in text and "skill_find" in text
    # 逐条技能名清单不再出现（这正是提示词膨胀的来源）
    assert "s00（" not in text and "s44（" not in text


def test_brief_under_threshold_keeps_name_list(tmp_path):
    _mk_skill(tmp_path, "a", desc="改代码", disclosure="on_demand")
    _mk_skill(tmp_path, "b", desc="发消息", disclosure="on_demand")
    reg = SkillRegistry(_Harness(tmp_path), tmp_path, tmp_path / "skills")
    text = reg.brief_extras()
    assert "动手前先扫一遍这份清单" in text
    assert "skill_find" not in text


# ---------- 项目 skills_allow 白名单 ----------

def test_allow_filters_resident_tools(tmp_path):
    _mk_skill(tmp_path, "A", desc="甲能力", tools=["a_tool"])
    _mk_skill(tmp_path, "B", desc="乙能力", tools=["b_tool"])
    reg = SkillRegistry(_Harness(tmp_path), tmp_path, tmp_path / "skills")

    all_names = {t["function"]["name"] for t in reg.tool_specs_progressive()}
    assert all_names == {"a_tool", "b_tool"}

    allowed = {t["function"]["name"] for t in reg.tool_specs_progressive(["A"])}
    assert allowed == {"a_tool"}


def test_allow_moves_outside_skill_to_on_demand(tmp_path):
    _mk_skill(tmp_path, "A", desc="甲能力", prompt="A 的常驻说明")
    _mk_skill(tmp_path, "B", desc="乙能力", prompt="B 的常驻说明")
    reg = SkillRegistry(_Harness(tmp_path), tmp_path, tmp_path / "skills")

    # 未定义白名单：full 技能的 prompt 常驻（行为不变）
    plain = reg.brief_extras()
    assert "A 的常驻说明" in plain and "B 的常驻说明" in plain

    # 白名单只有 A：B 按 on_demand 处理，prompt 不再常驻，只出现在清单里
    text = reg.brief_extras(allow=["A"])
    assert "A 的常驻说明" in text
    assert "B 的常驻说明" not in text
    assert "B" in text


# ---------- core 接线 ----------

class _Plugins:
    def tool_specs(self):
        return []

    def prompt_extras(self):
        return ""


def _core_stub(reg, allow, progressive=False):
    return types.SimpleNamespace(
        skills=reg,
        plugins=_Plugins(),
        ensure_loaded=lambda: None,
        _progressive_enabled=lambda: progressive,
        _project_skills_allow=lambda: list(allow),
    )


def test_core_registers_skill_find(tmp_path):
    _mk_skill(tmp_path, "A", desc="甲能力", tools=["a_tool"])
    reg = SkillRegistry(_Harness(tmp_path), tmp_path, tmp_path / "skills")
    tools = core.Harness.collect_tool_specs(_core_stub(reg, []))
    names = {(t.get("function") or {}).get("name") for t in tools}
    assert "skill_find" in names and "skill_help" in names


def test_core_allow_forces_progressive_even_if_switch_off(tmp_path):
    _mk_skill(tmp_path, "A", desc="甲能力", tools=["a_tool"], prompt="A 说明")
    _mk_skill(tmp_path, "B", desc="乙能力", tools=["b_tool"], prompt="B 说明")
    reg = SkillRegistry(_Harness(tmp_path), tmp_path, tmp_path / "skills")

    stub = _core_stub(reg, ["A"], progressive=False)
    names = {(t.get("function") or {}).get("name")
             for t in core.Harness.collect_tool_specs(stub)}
    assert "a_tool" in names and "b_tool" not in names

    extras = core.Harness.collect_prompt_extras(stub)
    assert "A 说明" in extras and "B 说明" not in extras


def test_core_skill_find_executes(tmp_path):
    import asyncio

    _mk_skill(tmp_path, "media", desc="下载视频、剪辑", disclosure="on_demand",
              tools=["video_dl"])
    reg = SkillRegistry(_Harness(tmp_path), tmp_path, tmp_path / "skills")
    text, source = asyncio.run(core.Harness.execute_tool(
        _core_stub(reg, []), "skill_find", {"query": "下载视频"}))
    assert source == "harness"
    assert "media" in text


def test_agent_project_tools_key(monkeypatch):
    monkeypatch.setattr(ps, "context",
                        lambda: {"id": "A", "skills_allow": ["code_ops"]})
    assert ag.AIAgent._project_tools_key(object()) == ("A", ("code_ops",))
