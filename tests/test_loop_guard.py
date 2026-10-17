"""自循环闸门的回归护栏。

期望值是手工推的，不是从实现里抄的：放行 2 次、第 3 次拒；写工具落盘后归零；
豁免工具与 _repeat_ok 逃逸；跨轮重置；参数序列化失败放行；开关可关。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from harness import loop_guard as lg          # noqa: E402
from harness import turn_snapshot as ts       # noqa: E402


@pytest.fixture(autouse=True)
def _clean():
    lg.reset()
    ts.set_turn("t-clean")
    yield
    lg.reset()


def test_第三次相同调用被拒():
    assert lg.check("code_search", {"query": "foo", "paths": "src"}) is None
    assert lg.check("code_search", {"query": "foo", "paths": "src"}) is None
    deny = lg.check("code_search", {"query": "foo", "paths": "src"})
    assert deny is not None
    assert "自循环闸门" in deny
    assert "第 3 次" in deny


def test_参数不同不拦():
    for i in range(5):
        assert lg.check("code_search", {"query": f"foo{i}"}) is None


def test_键序不同视为同一次调用():
    assert lg.check("code_read", {"files": "a.py", "max_lines": 10}) is None
    assert lg.check("code_read", {"max_lines": 10, "files": "a.py"}) is None
    assert lg.check("code_read", {"max_lines": 10, "files": "a.py"}) is not None


def test_写工具落盘后计数归零():
    args = {"command": "npm run build"}
    assert lg.check("shell_run", args) is None
    assert lg.check("shell_run", args) is None
    lg.after("code_edit")                    # 中间改了代码 → 状态变了
    assert lg.check("shell_run", args) is None
    assert lg.check("shell_run", args) is None
    assert lg.check("shell_run", args) is not None


def test_非写工具的after不归零():
    args = {"query": "bar"}
    assert lg.check("code_search", args) is None
    assert lg.check("code_search", args) is None
    lg.after("code_verify")                  # 只读类工具不该归零
    assert lg.check("code_search", args) is not None


def test_豁免工具永不拦():
    for _ in range(10):
        assert lg.check("plan_show", {}) is None
        assert lg.check("system_check", {"port": "8188"}) is None


def test_跨轮重置():
    args = {"query": "baz"}
    assert lg.check("code_search", args) is None
    assert lg.check("code_search", args) is None
    ts.set_turn("t-next")
    assert lg.check("code_search", args) is None
    assert lg.check("code_search", args) is None
    assert lg.check("code_search", args) is not None


def test_repeat_ok逃逸且不计数():
    args = {"query": "qux", "_repeat_ok": True}
    for _ in range(5):
        assert lg.check("code_search", args) is None
    # 逃逸标记只作用于带标记的调用，不带标记的仍是独立签名
    plain = {"query": "qux"}
    assert lg.check("code_search", plain) is None
    assert lg.check("code_search", plain) is None
    assert lg.check("code_search", plain) is not None


def test_参数序列化失败时放行不崩():
    class Bad:
        def __str__(self):
            raise RuntimeError("boom")

    for _ in range(5):
        assert lg.check("code_search", {"query": Bad()}) is None


def test_空参数重复也拦():
    assert lg.check("code_graph", {}) is None
    assert lg.check("code_graph", {}) is None
    assert lg.check("code_graph", {}) is not None


def test_开关关闭时全放行(tmp_path, monkeypatch):
    (tmp_path / "settings.json").write_text(
        json.dumps({"agent": {"loop_guard": False}}), encoding="utf-8")
    monkeypatch.setattr(lg, "BASE_DIR", tmp_path)
    args = {"query": "off"}
    for _ in range(6):
        assert lg.check("code_search", args) is None


def test_上限可由配置放宽(tmp_path, monkeypatch):
    (tmp_path / "settings.json").write_text(
        json.dumps({"agent": {"loop_guard_max": 4}}), encoding="utf-8")
    monkeypatch.setattr(lg, "BASE_DIR", tmp_path)
    args = {"query": "wide"}
    for _ in range(4):
        assert lg.check("code_search", args) is None
    assert lg.check("code_search", args) is not None
