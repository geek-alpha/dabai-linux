# -*- coding: utf-8 -*-
"""子智能体交付报告（REPORT stage）的回归测试。

判据来自 dsh 的 Report：自由文本汇报没法机械判断「它是要人做决定、还是做完了」，
主控只能整段读一遍再猜。这里锁两件事——标签解析得对，解析结果真的驱动了汇报文本
和每轮注入的运行状态（只解析不使用等于没做）。
"""
import asyncio
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import sub_agents as S  # noqa: E402


@pytest.mark.parametrize("line,stage", [
    ("REPORT: ready | 改完并验证 | pytest 12 passed", "ready"),
    ("REPORT: blocked | 要不要删库 | 需要主人确认", "blocked"),
    ("REPORT：failed | 依赖装不上 | pip 报 SSL", "failed"),
    ("**REPORT:** dropped | 该文件不存在 | rg 无结果", "dropped"),
    ("- REPORT: READY | 全绿", "ready"),
    ("> REPORT: done | 不在白名单", ""),
])
def test_末尾标签能认出来(line, stage):
    assert S.parse_report(f"正文\n{line}")["stage"] == stage


def test_summary与依据分开():
    rp = S.parse_report("结论……\nREPORT: ready | 改动三处 | tests 17 passed")
    assert rp["summary"] == "改动三处"
    assert rp["detail"] == "tests 17 passed"


def test_blocked带出问题():
    rp = S.parse_report("REPORT: blocked | 要不要覆盖 settings.json | 需要主人点头")
    assert rp["stage"] == "blocked"
    assert rp["question"] == "要不要覆盖 settings.json"


def test_没有标签返回空():
    assert S.parse_report("我干完了，一切正常")["stage"] == ""


def test_多条取最后一条():
    body = ("这里介绍格式\nREPORT: ready | 示例\n"
            "……实际结论……\nREPORT: failed | 接口 500 | 日志第 3 行")
    rp = S.parse_report(body)
    assert rp["stage"] == "failed"
    assert rp["summary"] == "接口 500"


def test_空输入不炸():
    assert S.parse_report("")["stage"] == ""
    assert S.parse_report(None)["stage"] == ""


@pytest.fixture
def mgr(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "_HIST_FILE", tmp_path / "hist.jsonl")
    m = S.SubAgentManager()

    async def _noop(*a, **k):
        return None

    monkeypatch.setattr(m, "_mirror_finish", _noop)
    return m


def test_完成时把报告挂到worker上(mgr):
    w = S.SubAgent("测试任务", "测试标题", ws=None)
    asyncio.run(mgr._finish(w, S.ST_DONE, result="干完了\nREPORT: ready | 三处改动 | 测试全绿"))
    assert w.report["stage"] == "ready"
    assert w.snapshot()["report"]["summary"] == "三处改动"


def test_blocked汇报直接给出问题(mgr):
    got = []

    async def handler(worker, text):
        got.append(text)

    mgr._report_handler = handler
    w = S.SubAgent("测试任务", "改生产配置", ws=object())
    asyncio.run(mgr._finish(
        w, S.ST_DONE, result="……\nREPORT: blocked | 要不要改生产配置 | 涉及重启服务"))
    assert got and "要不要改生产配置" in got[0]
    assert "需要你决定" in got[0]


def test_没打标签仍按原格式汇报(mgr):
    got = []

    async def handler(worker, text):
        got.append(text)

    mgr._report_handler = handler
    w = S.SubAgent("测试任务", "老格式任务", ws=object())
    asyncio.run(mgr._finish(w, S.ST_DONE, result="完成了，产物在 out/x.png"))
    assert got and "已完成" in got[0] and "out/x.png" in got[0]


def test_active_text提示等你决定(mgr):
    w = S.SubAgent("t", "改配置", ws=None)
    w.status = S.ST_DONE
    w.report = {"stage": "blocked", "summary": "要不要动生产",
                "question": "要不要动生产", "detail": ""}
    w.updated_at = time.time()
    mgr._workers[w.id] = w
    text = mgr.active_text()
    assert "等你决定" in text and "要不要动生产" in text


def test_过期blocked不重复注入(mgr):
    w = S.SubAgent("t", "改配置", ws=None)
    w.status = S.ST_DONE
    w.report = {"stage": "blocked", "summary": "要不要动生产", "question": "要不要动生产"}
    w.updated_at = time.time() - 3600
    mgr._workers[w.id] = w
    assert mgr.active_text() == ""


def test_ready的不进等你决定(mgr):
    w = S.SubAgent("t", "跑测试", ws=None)
    w.status = S.ST_DONE
    w.report = {"stage": "ready", "summary": "全绿"}
    w.updated_at = time.time()
    mgr._workers[w.id] = w
    assert mgr.active_text() == ""


# ---------- 交付证据抽查：报 ready 时点名的文件必须真的在磁盘上 ----------

def test_claim_paths只认像路径的交付物():
    got = S.claimed_paths(
        "产物 out/x.png，见 http://a.com/b.png，配置 settings.json，脚本 scripts/run.py:12",
        "/repo")
    names = {os.path.basename(p) for p in got}
    assert "x.png" in names and "run.py" in names
    assert "b.png" not in names, "URL 不是交付物"
    assert "settings.json" not in names and "a.py" not in names, "裸文件名信息量太低，误报代价更大"


def test_ready但点名的文件都不存在降级blocked(mgr, tmp_path):
    w = S.SubAgent("t", "写文件", ws=str(tmp_path),
                   extra={"contract": {"acceptance": ["产出 a.py"]}})
    asyncio.run(mgr._finish(
        w, S.ST_DONE,
        result=f"写好了\nREPORT: ready | 已写 | {tmp_path / 'a.py'}"))
    assert w.report["stage"] == S.RP_BLOCKED
    assert "a.py" in w.report["detail"]


def test_ready且点名的文件存在保持ready(mgr, tmp_path):
    f = tmp_path / "done.py"
    f.write_text("x = 1\n", encoding="utf-8")
    w = S.SubAgent("t", "写文件", ws=str(tmp_path),
                   extra={"contract": {"acceptance": ["产出 done.py"]}})
    asyncio.run(mgr._finish(w, S.ST_DONE, result=f"完成\nREPORT: ready | 已写 | {f}"))
    assert w.report["stage"] == S.RP_READY


def test_无验收判据时纯文本结论不抽查(mgr, tmp_path):
    """没契约的调研类任务允许只交结论，不能因为提到一个路径就判未完成。"""
    w = S.SubAgent("t", "调研", ws=str(tmp_path))
    asyncio.run(mgr._finish(
        w, S.ST_DONE, result=f"看过了\nREPORT: ready | 查完 | {tmp_path / 'nope.py'}"))
    assert w.report["stage"] == S.RP_READY


def test_ready但没点名文件不降级(mgr, tmp_path):
    """验收判据不一定落成文件（跑通测试、答出结论），无声明时不做存在性判断。"""
    w = S.SubAgent("t", "跑测试", ws=str(tmp_path),
                   extra={"contract": {"acceptance": ["pytest 全绿"]}})
    asyncio.run(mgr._finish(
        w, S.ST_DONE, result="跑完了\nREPORT: ready | 全绿 | 271 passed"))
    assert w.report["stage"] == S.RP_READY


# ---------- 项目契约注入：并行子智能体共用同一套目录/接口与验收命令 ----------

def test_project_contract_injected(monkeypatch):
    from harness import task_context as tc
    monkeypatch.setattr(tc, "current_task", lambda: {
        "goal": "做报价导出",
        "acceptance": [{"text": "CSV 含 42 行真实报价"}],
        "layout": "src/store.py：数据层\nsrc/api.py：接口，返回 dict",
        "verify": "pytest -q tests/",
    })
    text = S._project_contract_text()
    assert "src/store.py" in text and "src/api.py" in text
    assert "pytest -q tests/" in text and "CSV 含 42 行真实报价" in text


def test_project_contract_empty_without_task(monkeypatch):
    from harness import task_context as tc
    monkeypatch.setattr(tc, "current_task", lambda: None)
    assert S._project_contract_text() == ""
