# -*- coding: utf-8 -*-
"""改动影响面：改了被别处 import 的 .py，却一轮没读调用方 → 提醒一次。

这层只提醒、不拦截，所以用例钉的是三件事：能识别导入方、读过就不吵、
私有实现（不导出任何公开符号）不算影响面。
"""
import os
import sys
from types import SimpleNamespace

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from harness.impact import importers, project_root  # noqa: E402


def test_project_root_prefers_git_root(tmp_path):
    """外部工程要按它自己的根算影响面，不能拿大白的仓库根去扫。"""
    (tmp_path / ".git").mkdir()
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    f = pkg / "a.py"
    f.write_text("class Foo:\n    pass\n", encoding="utf-8")
    assert os.path.normcase(project_root(str(f))) == os.path.normcase(str(tmp_path))


def _repo(tmp_path, files):
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    return tmp_path


def test_finds_importers(tmp_path):
    _repo(tmp_path, {
        "a.py": "class Foo:\n    pass\n",
        "b.py": "from a import Foo\n",
        "c.py": "import a\n",
        "d.py": "print('无关')\n",
    })
    got = {os.path.basename(p) for p in importers(str(tmp_path), str(tmp_path / "a.py"))}
    assert got == {"b.py", "c.py"}


def test_private_module_has_no_impact(tmp_path):
    """只有私有符号的文件不导出能力，改它不必要求读调用方。"""
    _repo(tmp_path, {
        "a.py": "def _hidden():\n    pass\n",
        "b.py": "import a\n",
    })
    assert importers(str(tmp_path), str(tmp_path / "a.py")) == []


def test_agent_hint_skips_when_callers_already_read(tmp_path, monkeypatch):
    _repo(tmp_path, {
        "a.py": "class Foo:\n    pass\n",
        "b.py": "from a import Foo\n",
    })
    import agent as ag
    monkeypatch.setattr(ag, "BASE_DIR", tmp_path)
    fake = SimpleNamespace(
        _impact_files=[str(tmp_path / "a.py")],
        _impact_hint_done=False,
        _read_files={os.path.normcase(str(tmp_path / "b.py"))},
    )
    assert ag.AIAgent._impact_edit_hint(fake) == ""


def test_agent_hint_reports_once(tmp_path, monkeypatch):
    _repo(tmp_path, {
        "a.py": "class Foo:\n    pass\n",
        "b.py": "from a import Foo\n",
    })
    import agent as ag
    monkeypatch.setattr(ag, "BASE_DIR", tmp_path)
    fake = SimpleNamespace(
        _impact_files=[str(tmp_path / "a.py")],
        _impact_hint_done=False,
        _read_files=set(),
    )
    out = ag.AIAgent._impact_edit_hint(fake)
    assert "改动影响面" in out and "b.py" in out
    # 一轮只报一次：第二次即使条件仍成立也不再刷屏
    assert ag.AIAgent._impact_edit_hint(fake) == ""
