# -*- coding: utf-8 -*-
"""规格化构建的验收硬门槛：

- PASS 前必须核对「模块声明的产出文件」真的落盘（防空口白话验收）；
- 同一模块连续失败到上限要熔断，避免「失败→原样重试→再失败」烧钱；
- 熔断只能靠显式 project_next(module_id=...) 重开（=已决定换思路）。
"""
import importlib.util
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

_spec = importlib.util.spec_from_file_location(
    "project_build_impl", BASE / "skills" / "project_build" / "project_build_impl.py")
PB = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(PB)

IDEA = ("做一个记账系统：数据用 sqlite 数据库存储，核心逻辑算月度收支，"
        "提供 HTTP 接口，界面显示报表，支持导入导出，写测试和文档")


def _init(tmp_path):
    out = PB.project_spec_init({"idea": IDEA, "project_dir": str(tmp_path), "name": "demo"})
    assert "规格已建立" in out
    return json.loads((tmp_path / ".project_build" / "spec.json").read_text(encoding="utf-8"))


def test_pass_rejected_when_declared_files_missing(tmp_path):
    spec = _init(tmp_path)
    mod = spec["modules"][0]
    out = PB.project_verify({
        "project_dir": str(tmp_path), "module_id": mod["id"],
        "evidence": "pytest -q 全绿"})
    assert "产出文件不存在或为空" in out
    saved = json.loads((tmp_path / ".project_build" / "spec.json").read_text(encoding="utf-8"))
    assert all(f["status"] != "verified" for f in saved["features"])


def test_pass_accepted_once_file_exists(tmp_path):
    spec = _init(tmp_path)
    mod = spec["modules"][0]
    target = tmp_path / mod["files"][0]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("# 实现\n", encoding="utf-8")
    out = PB.project_verify({
        "project_dir": str(tmp_path), "module_id": mod["id"],
        "evidence": "pytest -q 全绿"})
    assert "验收通过" in out
    saved = json.loads((tmp_path / ".project_build" / "spec.json").read_text(encoding="utf-8"))
    assert PB._find_module(saved, mod["id"])["status"] in ("done", "doing")


def test_fail_streak_blocks_and_needs_explicit_reopen(tmp_path):
    spec = _init(tmp_path)
    mid = spec["modules"][0]["id"]
    for _ in range(PB.FAIL_STREAK_LIMIT):
        out = PB.project_verify({"project_dir": str(tmp_path), "module_id": mid,
                                 "evidence": "AssertionError: expected 42", "result": "fail"})
    assert "熔断" in out
    saved = json.loads((tmp_path / ".project_build" / "spec.json").read_text(encoding="utf-8"))
    mod = PB._find_module(saved, mid)
    assert mod["status"] == "blocked" and mod["fail_streak"] == PB.FAIL_STREAK_LIMIT
    assert mid in PB._matrix(saved)["blocked_ids"]

    # 自动选模块不会把熔断的再捡回来
    nxt = PB.project_next({"project_dir": str(tmp_path)})
    assert "已熔断" in nxt

    # 显式点名 = 决定换思路重开：解除熔断并清零
    reopened = PB.project_next({"project_dir": str(tmp_path), "module_id": mid})
    assert "当前模块" in reopened
    saved = json.loads((tmp_path / ".project_build" / "spec.json").read_text(encoding="utf-8"))
    mod = PB._find_module(saved, mid)
    assert mod["status"] == "doing" and mod["fail_streak"] == 0


def test_matrix_renders_blocked_line(tmp_path):
    spec = _init(tmp_path)
    spec["modules"][0]["status"] = "blocked"
    text = PB._render_matrix(spec)
    assert "已熔断" in text
