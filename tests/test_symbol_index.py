# -*- coding: utf-8 -*-
"""符号级影响面：改了被别处调用的定义，却没读过调用方 → 提醒。

模块级提示只问「谁 import 了这个文件」，两处失灵：改私有实现也会被提醒；
改一个被 20 处调用的公共函数，看过一个调用方就不再提醒。这里锁符号层：
只有 def/class 定义真的变了才记、按名字找引用方、提示优先走符号级。
"""
import os
import sys
from pathlib import Path
from types import SimpleNamespace

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from harness import symbol_index as SI  # noqa: E402


def test_签名改动被识别():
    old = "def greet(name):\n    return name\n"
    new = "def greet(name, loud=False):\n    return name\n"
    assert SI.changed_symbols(old, new) == ["greet"]


def test_函数体改动不算符号变化():
    old = "def greet(name):\n    return name\n"
    new = "def greet(name):\n    return name.strip()\n"
    assert SI.changed_symbols(old, new) == []


def test_改名同时给出旧名与新名():
    old = "def a_fn(x):\n    pass\n"
    new = "def b_fn(x):\n    pass\n"
    assert SI.changed_symbols(old, new) == ["a_fn", "b_fn"]


def test_类定义变化被识别():
    old = "class Foo:\n    pass\n"
    new = "class Foo(Base):\n    pass\n"
    assert SI.changed_symbols(old, new) == ["Foo"]


def test_空片段不炸():
    assert SI.changed_symbols("", "") == []
    assert SI.changed_symbols(None, None) == []


def test_按符号找引用方且跳过venv(tmp_path):
    (tmp_path / "a.py").write_text("def greet():\n    pass\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("from a import greet\ngreet()\n", encoding="utf-8")
    (tmp_path / "venv").mkdir()
    (tmp_path / "venv" / "c.py").write_text("greet()\n", encoding="utf-8")
    got = {os.path.basename(p) for p in SI.referencing_files(str(tmp_path), "greet")}
    assert got == {"a.py", "b.py"}


def test_非法符号名返回空(tmp_path):
    assert SI.referencing_files(str(tmp_path), "a b") == []
    assert SI.referencing_files(str(tmp_path), "") == []


def test_编辑片段抽取旧新文本():
    import agent as ag
    chunks = ag._edit_symbol_chunks("code_edit", {
        "file": "a.py", "old": "def f(x):", "new": "def f(x, y):",
        "edits": [{"line_start": 3, "old": "class A:", "new": "class A(B):"}],
    })
    assert chunks == [("def f(x):", "def f(x, y):"), ("class A:", "class A(B):")]
    # 追加/新建注入的全是新定义，没有「调用方可能失效」的信号
    assert ag._edit_symbol_chunks("code_append", {"path": "a.py", "content": "def g():"}) == []
    assert ag._edit_symbol_chunks("code_create_file", {"path": "a.py", "content": "def g():"}) == []


def test_patch模式按增删行比较():
    import agent as ag
    patch = "--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-def f(x):\n+def f(x, y):\n"
    assert ag._edit_symbol_chunks("code_patch", {"patch": patch}) == \
        [("def f(x):", "def f(x, y):")]


def test_提示优先符号级且排除定义文件自身(tmp_path):
    (tmp_path / "a.py").write_text("def greet(name):\n    return name\n", encoding="utf-8")
    (tmp_path / "caller.py").write_text("from a import greet\ngreet('x')\n", encoding="utf-8")
    (tmp_path / "other.py").write_text("import a\n", encoding="utf-8")
    import agent as ag
    fake = SimpleNamespace(
        _impact_files=[str(tmp_path / "a.py")],
        _impact_symbols={str(tmp_path / "a.py"): ["greet"]},
        _impact_hint_done=False,
        _read_files=set(),
    )
    out = ag.AIAgent._impact_edit_hint(fake)
    assert "greet" in out and "caller.py" in out
    # 符号级命中后不再退回模块级：只 import 模块、没用到 greet 的文件不该被点名
    assert "other.py" not in out
    assert "a.py ←" not in out, "定义文件自身不是调用方"


def _load_agent_mod():
    import importlib.util
    spec = importlib.util.spec_from_file_location("_agent_sym", BASE / "agent.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _mk_watch_stub():
    s = SimpleNamespace(
        _read_files=set(), _read_spans={}, _blind_edits=0, _blind_blocks=0,
        _blind_lineno=0, _blind_noline=0, _edit_calls=0, _blind_edit_note=None,
        _inject_lines=0, _comment_lines=0, _placeholder_comments=0)
    return s


def test_编辑调用登记变更符号并按轮清空(tmp_path):
    mod = _load_agent_mod()
    s = _mk_watch_stub()
    mod.AIAgent._reset_read_edit_watch(s)
    f = str(tmp_path / "a.py")
    mod.AIAgent._watch_read_edit(s, "code_edit", {
        "file": f, "old": "def f(x):\n    pass", "new": "def f(x, y):\n    pass"})
    assert s._impact_symbols.get(f) == ["f"]
    # 纯实现改动不登记符号（不产生「调用方可能失效」的信号）
    mod.AIAgent._watch_read_edit(s, "code_edit", {
        "file": f, "old": "    return x", "new": "    return x + 1"})
    assert s._impact_symbols.get(f) == ["f"]
    mod.AIAgent._reset_read_edit_watch(s)
    assert s._impact_symbols == {} and s._impact_files == []
