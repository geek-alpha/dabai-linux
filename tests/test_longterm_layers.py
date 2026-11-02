# -*- coding: utf-8 -*-
"""长期事业只当支线记忆：注入段是索引，不是内容摘要。

用户的原话：「除了目前聊天框存入的上下文，其他应该都只是支线记忆，难道不应该
区分并且按需读取即可？」上一版做成「核心项目给全文、业务项目给一行」，仍然把
内容灌进每轮上下文——这次改成纯索引：只有 id + 进度 + 怎么拉。
"""
import agent
import tools.long_horizon as lh


def _block():
    return agent._harness_longterm_block()


def test_every_active_project_is_in_the_index():
    """所有 active 项目都得在索引里露 id——索引漏项，按需拉取就永远拉不到。"""
    s = _block()
    d = lh.load()
    ids = [p["id"] for p in d["projects"] if p.get("stage") == "active"]
    assert ids, "台账里得有 active 项目，否则这个测试没意义"
    assert len(s) < 800, f"索引段 {len(s)} 字符，超预算：每个 id 都在里面就够"
    missing = [i for i in ids if i not in s]
    assert not missing, f"索引缺项：{missing}"


def test_content_is_not_injected():
    """内容（接力棒/最近 log/价值）一个字都不许进上下文：那是要拉的，不是要带着的。"""
    s = _block()
    d = lh.load()
    leaked = []
    for p in d["projects"]:
        if p.get("stage") != "active":
            continue
        for field in ("next", "value"):
            v = (p.get(field) or "").strip()
            if len(v) >= 20 and v[:20] in s:
                leaked.append(f"{p['id']}.{field}")
        for item in (p.get("log") or [])[:1]:
            what = (item.get("what") or "").strip()
            if len(what) >= 20 and what[:20] in s:
                leaked.append(f"{p['id']}.log")
    assert not leaked, f"内容还是被注入了：{leaked}"


def test_lazy_read_hatch_is_present():
    """必须写清『按需拉』的两件事：不相关就别拉、以及拉取命令长什么样。"""
    s = _block()
    assert "按需拉取" in s
    assert "context_read" in s and "long_horizon" in s


def test_kind_defaults_to_product(tmp_path, monkeypatch):
    """新项目默认 product：不显式标 core 就不许抢注意力。"""
    assert lh.DEFAULT_KIND == "product"
    assert "core" in lh.KINDS and "external" in lh.KINDS
