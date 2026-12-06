# -*- coding: utf-8 -*-
"""授权凭据（mandate）与重校验的回归测试。

判据来自 dsh-superagent-prototype 的 revalidation：凭据只对「授权当时那个条件」有效，
条件变了必须退回 observe，不能跨会话把旧同意当通行证。
"""
import json
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"
sys.path.insert(0, str(TOOLS))

import long_horizon as L  # noqa: E402


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    f = tmp_path / "long_horizon.json"
    monkeypatch.setattr(L, "FILE", f)
    L.save({
        "projects": [{
            "id": "p1", "title": "T", "stage": "active", "progress": 0,
            "done_when": "跑通 A", "next": "", "log": [],
        }],
        "questions": [], "archived": [],
    })
    return f


def _p():
    return L.find(L.load(), "p1")


def test_无凭据默认observe(ledger):
    assert L._mandate_check(_p()) == ("observe", "没有凭据：默认只观察")


def test_有凭据按强度生效(ledger):
    L.cmd_mandate(type("A", (), {
        "id": "p1", "by": "", "quote": "动手", "scope": "改代码",
        "strength": "auto", "expires": ""})())
    strength, why = L._mandate_check(_p())
    assert strength == "auto" and why == ""


def test_缺原话拒绝授权(ledger):
    rc = L.cmd_mandate(type("A", (), {
        "id": "p1", "by": "", "quote": "", "scope": "",
        "strength": "auto", "expires": ""})())
    assert rc == 2
    assert "mandate" not in _p()


def test_过期即失效(ledger):
    p = _p()
    p["mandate"] = {"strength": "auto", "expires": "2000-01-01"}
    assert L._mandate_check(p)[0] == "off"


def test_等主人期间授权暂停(ledger):
    p = _p()
    p["mandate"] = {"strength": "auto"}
    p["owner_block"] = {"why": "扫码"}
    assert L._mandate_check(p) == ("off", "目标标记为等主人，授权暂停")


def test_验收判据变了要重授权(ledger):
    p = _p()
    p["mandate"] = {"strength": "auto", "done_when": "跑通 A"}
    p["done_when"] = "跑通 B"
    strength, why = L._mandate_check(p)
    assert strength == "observe" and "重新授权" in why


def test_非法强度退回off(ledger):
    p = _p()
    p["mandate"] = {"strength": "hack"}
    assert L._mandate_check(p)[0] == "off"


def _patch(**kw):
    d = L.load()
    L.find(d, "p1").update(kw)
    L.save(d)


def test_check_fix把失效凭据降级落盘(ledger):
    _patch(mandate={"strength": "auto", "expires": "2000-01-01"})
    L.cmd_check(type("A", (), {"id": "", "fix": True})())
    m = _p()["mandate"]
    assert m["strength"] == "off" and m["downgraded"]["from"] == "auto"


def test_unblock恢复时重校验(ledger, capsys):
    _patch(mandate={"strength": "auto", "expires": "2000-01-01"},
           owner_block={"why": "扫码"})
    L.cmd_unblock(type("A", (), {"id": "p1"})())
    out = capsys.readouterr().out
    assert "授权重校验" in out and "已过期" in out


# ---------- 注入段必须与工具判据同源 ----------

def test_注入段强度与工具判据逐项一致(real_ledger):
    """注入段是我每轮唯一真看到的授权来源；它若与 check 判定不同，我照它动手就是越权。

    这条不变量比任何单点断言都重要：它锁死「两处各写一套判定」的回归。
    """
    import agent
    s = agent._harness_longterm_block()
    if not s:
        pytest.skip("注入段为空（台账无 active 项目），本条不适用")
    d = L.load()
    for p in d["projects"]:
        if p.get("stage") != "active":
            continue
        st, why = L._mandate_check(p)
        had = bool((p.get("mandate") or {}).get("strength"))
        want = f"{p['id']}[{p.get('progress', 0)}%|{st}{'!' if (why and had) else ''}]"
        assert want in s, f"{p['id']} 注入段强度与判据不一致，应含 {want}"


@pytest.fixture
def real_ledger(tmp_path, monkeypatch):
    """给注入段一个临时 base，里面放真台账的副本。

    早期版本是「备份真文件 → 改 → finally 还原」：24 路 xdist 一并发，三条用例
    互相覆盖对方写下的 mandate，读到的就是另一个用例的中间态；中途崩溃还会把主人
    真实的 long_horizon.json 留成「凭据过期」。真文件在这里只读。
    """
    import types

    import harness as H

    base = tmp_path / "base"
    base.mkdir()
    copy = base / "long_horizon.json"
    copy.write_text(L.FILE.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(
        H, "get_harness", lambda *a, **k: types.SimpleNamespace(base_dir=str(base)))
    monkeypatch.setattr(L, "FILE", copy)
    return copy


def _first_active():
    d = L.load()
    p = next((x for x in d["projects"] if x.get("stage") == "active"), None)
    assert p, "台账里没有 active 项目，这条测试没前提"
    return p["id"]


def test_凭据过期时注入段立刻降级带感叹号(real_ledger):
    """过期凭据不许在注入段里继续显示 auto——那正是「三天前的同意当今天的通行证」。"""
    pid = _first_active()
    d = L.load()
    p = L.find(d, pid)
    p["mandate"] = {"strength": "auto", "by": "主人", "quote": "动手",
                    "expires": "2000-01-01", "rev": 1}
    L.save(d)
    s = agent_block()
    assert f"{pid}[{p.get('progress', 0)}%|off!]" in s, f"过期凭据没在注入段降级：{s}"


def test_验收判据被改后注入段带感叹号(real_ledger):
    """授权后 done_when 变了 = 主人当初同意的范围变了，必须回到 observe 并显式提醒。"""
    pid = _first_active()
    d = L.load()
    p = L.find(d, pid)
    p["mandate"] = {"strength": "auto", "by": "主人", "quote": "动手",
                    "expires": "2099-01-01", "rev": 1,
                    "done_when": str(p.get("done_when") or "")}
    L.save(d)
    tag = f"{pid}[{p.get('progress', 0)}%|auto]"
    assert tag in agent_block(), "凭据新鲜时理应是 auto"
    d = L.load()
    L.find(d, pid)["done_when"] = "判据改成别的了"
    L.save(d)
    assert f"{pid}[{p.get('progress', 0)}%|observe!]" in agent_block(), "判据漂移后注入段没降级"


def agent_block():
    import agent
    return agent._harness_longterm_block()
