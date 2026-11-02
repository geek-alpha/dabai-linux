# -*- coding: utf-8 -*-
"""台账自动退役的判据：该退的退掉，不该退的一条都不许动。

用户的原话：「可以定时清掉很多没必要的台账」。定时清理的风险全在误判——
所以每条保护规则都要有测试盯着，尤其是 core（主线）和 block（等主人）。
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import long_horizon as lh  # noqa: E402


def _proj(pid, **kw):
    base = {"id": pid, "title": pid, "kind": "product", "stage": "active",
            "progress": 0, "log": []}
    base.update(kw)
    return base


def _ages(p, days):
    """把一个项目的最后活动时间推到 days 天前。"""
    import time
    t = time.mktime(time.strptime(lh.today(), "%Y-%m-%d")) - days * 86400
    p["log"] = [{"t": time.strftime("%Y-%m-%d", time.localtime(t)), "what": "x", "ev": "y"}]
    return p


def test_core_never_pruned():
    """主线项目再冷也不许自动退役——那 30% 的「冻结」是主线的常态，不是没用。"""
    assert lh._prune_reason(_ages(_proj("dabai-core", kind="core"), 300)) is None


def test_blocked_never_pruned():
    """等主人的项目不是没必要：自动退掉它就永远等不到主人那一步。"""
    p = _ages(_proj("pdd-cs"), 300)
    p["block"] = "主人没给商品资料"
    assert lh._prune_reason(p) is None


def test_done_pruned_regardless_of_age():
    p = _ages(_proj("old-thing", stage="done"), 1)
    assert "已完成" in lh._prune_reason(p)


def test_shell_needs_age():
    """刚立项的空壳（不到 SHELL_DAYS）不许退：谁都还没开始，凭什么说没用。"""
    fresh = _proj("fresh", created=lh.today())
    assert lh._prune_reason(fresh) is None
    old = _ages(_proj("old", created="2020-01-01"), lh.SHELL_DAYS + 5)
    old["log"] = []
    assert "空壳" in lh._prune_reason(old)


def test_frozen_needs_both_age_and_low_progress():
    """冻结判据要两条同时成立：光冷不算，光低也不算。"""
    assert lh._prune_reason(_ages(_proj("a"), lh.FREEZE_DAYS - 1)) is None       # 冷得不够
    hot = _ages(_proj("b", progress=80), lh.FREEZE_DAYS + 10)
    assert lh._prune_reason(hot) is None                                          # 进度够高
    assert "冻结" in lh._prune_reason(_ages(_proj("c"), lh.FREEZE_DAYS + 10))


def test_prune_caps_and_keeps_floor(monkeypatch):
    """一次最多 MAX_PRUNE 个，且不许把活跃项目清到 MIN_ACTIVE 以下。"""
    projs = [_ages(_proj(f"p{i}"), 100 + i) for i in range(9)]
    projs += [_proj(f"core{i}", kind="core") for i in range(2)]
    n0 = len(projs)          # 必须先存：d["projects"] 就是 projs 本身，退完 len 会跟着变
    d = {"projects": projs, "questions": [], "archived": []}
    monkeypatch.setattr(lh, "load", lambda: d)
    monkeypatch.setattr(lh, "save", lambda x: None)
    lh.cmd_prune(type("A", (), {"dry": False})())
    assert len(d["projects"]) == n0 - lh.MAX_PRUNE
    assert all(p.get("archive_why") for p in d["archived"])


def test_prune_dry_does_not_touch(monkeypatch):
    d = {"projects": [_ages(_proj("dead"), 200)], "questions": [], "archived": []}
    monkeypatch.setattr(lh, "load", lambda: d)
    monkeypatch.setattr(lh, "save", lambda x: pytest.fail("--dry 不许写台账"))
    assert lh.cmd_prune(type("A", (), {"dry": True})()) == 0
    assert len(d["projects"]) == 1


def test_prune_floor_stops_short(monkeypatch):
    """活跃项目已经只剩 MIN_ACTIVE 个时必须停手，哪怕候选还排着队。"""
    d = {"projects": [_ages(_proj("dead"), 200)] + [_proj(f"ok{i}") for i in range(lh.MIN_ACTIVE - 1)],
         "questions": [], "archived": []}
    monkeypatch.setattr(lh, "load", lambda: d)
    monkeypatch.setattr(lh, "save", lambda x: None)
    lh.cmd_prune(type("A", (), {"dry": False})())
    assert len(d["projects"]) == lh.MIN_ACTIVE, "退到低于下限就是清过头"
    assert not d["archived"]
