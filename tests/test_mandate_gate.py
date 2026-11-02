# -*- coding: utf-8 -*-
"""授权门禁（gate）的回归测试：从「提示词里写着」变成「工具真的拦」。

判据来自 dsh-superagent-prototype 的 Mandate：观察可以无限，执行必须持票。
这组测试锁的是链路而不是单点——一条任务从工具层到子代理执行，任何一层漏判都算失败。
"""
import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "skills" / "agent_ops"))

import long_horizon as L  # noqa: E402
import sub_agents as SA  # noqa: E402
import sub_agents_impl as IMPL  # noqa: E402


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    """台账指向临时文件。

    子代理模块用 `from tools.long_horizon import ...` 导入，和生产代码一样：
    tools 是 namespace package 时那是另一个模块对象，所以两个都要指到同一文件，
    否则门禁读的是真台账，测试就变成了对环境的断言。
    """
    import importlib
    f = tmp_path / "long_horizon.json"
    mods = [L]
    try:
        mods.append(importlib.import_module("tools.long_horizon"))
    except Exception:
        pass
    for m in mods:
        monkeypatch.setattr(m, "FILE", f, raising=False)

    def _save(strength):
        L.save({"projects": [{
            "id": "p1", "title": "T", "stage": "active", "progress": 0,
            "done_when": "跑通 A", "next": "", "log": [],
            "mandate": ({"strength": strength, "by": "主人", "quote": "干吧", "rev": 1}
                        if strength else None),
        }], "questions": [], "archived": []})

    _save("observe")
    return _save


# ---------- gate：动手才要票 ----------

def test_无项目绑定时放行():
    assert L.gate("", "write") == (True, "", "")


def test_observe下写被拒读放行(ledger):
    ok, st, why = L.gate("p1", "write")
    assert (ok, st) == (False, "observe") and "p1" in why
    assert L.gate("p1", "read")[0] is True
    assert L.gate("p1", "research")[0] is True


def test_auto下写放行(ledger):
    ledger("auto")
    assert L.gate("p1", "write")[0] is True


def test_off下连读都不该动手_但read仍放行(ledger):
    ledger("off")
    assert L.gate("p1", "write")[:2] == (False, "off")
    assert L.gate("p1", "read")[0] is True


def test_不存在的项目一律拒绝(ledger):
    ok, st, why = L.gate("不存在", "write")
    assert ok is False and "没有这个长期项目" in why


def test_拒绝时给出怎么拿授权的下一步(ledger):
    assert "--strength auto --quote" in L.gate_hint("p1")


def test_cli_gate退出码与结论一致(ledger, capsys):
    rc = L.cmd_gate(type("A", (), {"id": "p1", "action": "write"})())
    assert rc == 1 and "拒绝" in capsys.readouterr().out
    ledger("auto")
    rc = L.cmd_gate(type("A", (), {"id": "p1", "action": "write"})())
    assert rc == 0 and "放行" in capsys.readouterr().out


# ---------- 子代理层：spawn 收口 + 只读模式拦写工具 ----------

class _W:
    def __init__(self, extra):
        self.extra = extra


def test_spawn门禁_observe项目拒绝写任务(ledger):
    assert SA._mandate_gate("p1")[0] is False
    assert SA._mandate_gate("p1", readonly=True)[0] is True
    ledger("auto")
    assert SA._mandate_gate("p1")[0] is True


def test_只读模式下写工具被拦_读工具放行():
    w = _W({"mandate_readonly": True, "horizon": "p1"})
    assert "被授权门禁拦截" in SA._blocked_tool(w, "shell_run")
    assert "被授权门禁拦截" in SA._blocked_tool(w, "code_edit")
    assert SA._blocked_tool(w, "code_read") == ""
    assert SA._blocked_tool(w, "code_search") == ""


def test_非只读模式不拦():
    assert SA._blocked_tool(_W({"horizon": "p1"}), "code_edit") == ""


def test_边界声明把observe项目列成不可改(ledger):
    txt = SA._mandate_boundary_text()
    assert "p1" in txt and "不许改" in txt
    ledger("auto")
    assert "可以动手的" in SA._mandate_boundary_text()


# ---------- 工具层：模型忘了传参也要认领项目 ----------

def test_显式horizon优先(ledger):
    assert IMPL._detect_horizon({"horizon": "手工指定"}, "无关任务") == "手工指定"


def test_从任务文本自动认领(ledger):
    assert IMPL._detect_horizon({}, "在 p1 上把授权门禁补齐") == "p1"


def test_多个命中取最长防前缀撞车(ledger):
    import importlib
    m = importlib.import_module("tools.long_horizon")
    m.save({"projects": [
        {"id": "dsh", "stage": "active"}, {"id": "dsh-crew", "stage": "active"},
    ], "questions": [], "archived": []})
    assert IMPL._detect_horizon({}, "给 dsh-crew 写文档") == "dsh-crew"


def test_任务没提项目就不绑定(ledger):
    assert IMPL._detect_horizon({}, "帮我查一下明天的天气") == ""


def test_工具层把识别结果和只读标记透传(ledger):
    import json
    out = json.loads(IMPL.sub_agent_spawn({"task": "调研 p1 的授权现状", "readonly": True}))
    assert out["horizon"] == "p1" and out["mandate_readonly"] is True
    assert "只读模式" in out["message"]


# ---------- 端到端：被拒的子代理要登记成失败并说明原因 ----------

def test_spawn被拒时登记失败并汇报原因(ledger, monkeypatch):
    mgr = SA.SubAgentManager()

    async def _noop(*a, **k):
        return None

    monkeypatch.setattr(mgr, "_mirror_create", _noop)
    monkeypatch.setattr(mgr, "_mirror_finish", _noop)
    monkeypatch.setattr(mgr, "_emit", _noop)
    monkeypatch.setattr(SA, "_hist_record", lambda *a, **k: None)

    w = asyncio.run(mgr.spawn(None, None, "改造 p1 的授权门禁",
                              extra={"horizon": "p1"}))
    assert w.status == SA.ST_ERROR
    assert "授权门禁拦截" in w.error and "mandate" in w.error
    assert w.loop_task is None          # 一枪没开就结束，不能真跑起来
