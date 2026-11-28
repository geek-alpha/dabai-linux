"""code_edit 模糊纠偏的严格化回归：从「猜位置自动改」降级为「报候选、不改」。

背景（2026-11-25）：旧版 `_fuzzy_locate` 判据是 min_ratio=0.8、只比第一行、
不查唯一性、多行逐行独立判定。它的 docstring 自称「锚点差一两个字符时自动纠偏」，
但 0.8 的宽松度远超「差一两个字符」——实测 def foo(): / def bar(): = 0.70，
而经验库有 6 条同类事故（删函数劈签名、新旧两份叠加、上下文行被当插入内容）。

定阈值的实测依据（difflib SequenceMatcher，strip 后比较）：
    'def foo():'   vs 'def bar():'        0.70    ← 不同函数，必须拒
    'retrun 1'     vs 'return 1'          0.875   ← 真 typo，0.95 也拒（走报错路径）
    'self.x = 1'   vs 'self.y = 1'        0.9286  ← 不同变量，必须拒
    'def foo():'   vs 'def foo() :'       0.9524  ← 差一个空格，仍应命中
所以 0.95 是「只放过几乎确定同一处」的那条线：把 0.875~0.93 的猜位置全部砍掉，
代价是 typo 类改动多一轮往返，收益是永不静默改到相邻代码。

为什么不直接删掉纠偏：缺数据。`_log_fuzzy_probe` 记录 top1/top2 分布，
攒够样本再决定彻底删还是保留极窄通道——先测量，别拍脑袋。
"""
from __future__ import annotations

import difflib
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location(
    "co_fuzzy_t", ROOT / "skills" / "code_ops" / "code_ops_impl.py")
co = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(co)

FP = Path("x.py")


@pytest.fixture(autouse=True)
def _isolate_log(tmp_path, monkeypatch):
    """埋点写到 tmp，别污染真实 data/。"""
    monkeypatch.setattr(co, "_FUZZY_LOG", tmp_path / "fuzzy.jsonl")


def _run(norm, **kw):
    return co._edit_text_once(norm, co._norm_edit(kw), FP, "x.py")


def test_rejects_different_function_name():
    """不同函数名 = 不同位置：绝不能纠偏。"""
    norm = "def bar():\n    return 2\n"
    assert co._fuzzy_locate(norm, "def foo():") is None


def test_rejects_different_variable():
    """0.9286 —— 旧版会纠偏到另一个变量上，新判据必须拒。"""
    norm = "def f():\n    self.y = 1\n"
    assert co._fuzzy_locate(norm, "    self.x = 1") is None


def test_accepts_one_space_difference():
    """0.9524 —— 差一个空格属于「几乎确定同一处」，保住原本的设计意图。"""
    norm = "def foo() :\n    return 1\n"
    assert co._fuzzy_locate(norm, "def foo():") == (1, 1)


def test_rejects_when_two_lines_equally_close():
    """唯一性判据：两处都同样像 = 不可判定，猜哪一处都可能错。"""
    base = "result = compute_something(alpha, beta, gamma, 1)"
    a = base.replace("1)", "2)")
    b = base.replace("1)", "3)")
    r1 = difflib.SequenceMatcher(None, base, a).ratio()
    r2 = difflib.SequenceMatcher(None, base, b).ratio()
    assert r1 >= 0.95 and abs(r1 - r2) < 0.02, f"前置条件不成立 r1={r1} r2={r2}"
    assert co._fuzzy_locate(f"{a}\n{b}\n", base) is None


def test_rejects_partial_multiline_match():
    """多行必须整体连续命中：旧版 break 会只匹配前半段，留下新旧两份。"""
    norm = "def foo():\n    return 999\n"
    assert co._fuzzy_locate(norm, "def foo():\n    return 1") is None


def test_rejects_when_target_longer_than_file():
    """越界时整段放弃，不许把文件尾部当匹配。"""
    assert co._fuzzy_locate("a\nb", "a\nb\nc") is None


def test_syntax_guard_blocks_regression():
    """能 parse → 不能 parse，必须拒绝。"""
    bad = co._syntax_regressed(
        FP, "def foo():\n    return 1\n", "else:\ndef foo():\n    return 1\n")
    assert bad and "拒绝写入" in bad, bad


def test_syntax_guard_skips_already_broken_file():
    """改前就编不过的文件不许被锁死——否则正在修语法错的代码永远改不动。"""
    assert co._syntax_regressed(FP, "def foo(:\n", "else:\ndef foo(:\n") == ""


def test_syntax_guard_skips_non_py():
    assert co._syntax_regressed(Path("x.ts"), "const a = 1;", "if (") == ""


def test_typo_old_is_reported_not_silently_rewritten():
    """端到端：old 有 typo 时旧版会猜位置改掉，新版必须一字不动 + 给出真实内容。"""
    norm = "def foo():\n    return 1\n"
    out, notes = _run(norm, mode="replace",
                      old="def foo():\n    retrun 1", new="def foo():\n    return 2")
    assert out is None, f"本该不改，却产出了：{out!r}"
    assert "未做任何修改" in notes[0], notes
    assert "return 1" in notes[0], f"必须递回真实内容，否则模型还得再读一次：{notes}"


def test_insert_fuzzy_that_breaks_syntax_is_rejected():
    """insert 高置信纠偏也要过语法护栏：纠偏定位到的可能不是该插的位置。"""
    norm = "def foo():\n    return 1\n"
    out, notes = _run(norm, mode="insert", old="def  foo():", new="else:",
                      position="before")
    assert out is None, f"语法护栏没生效，产出了：{out!r}"
    assert "拒绝写入" in notes[0], notes


def test_probe_logs_top1_for_miss():
    """埋点落盘：没有这个分布就没法决定纠偏该删还是该留。"""
    _run("def foo():\n    return 1\n", mode="replace",
         old="def foo():\n    retrun 1", new="x")
    text = co._FUZZY_LOG.read_text(encoding="utf-8")
    assert '"top1"' in text, text
