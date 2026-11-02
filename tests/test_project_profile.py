# -*- coding: utf-8 -*-
"""项目档案 / 工作记忆的回归测试。

重点不在「能写能读」，在三条防伪：
  1. 无证据的事实不能进事实层（否则下次拿猜测当依据动手）
  2. 占位测试脚本（"no test specified" && exit 1）不能被当成验法
  3. 探测所得必须标「未确认」，不许伪装成人工确认值
"""
import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools import project_profile as P  # noqa: E402


@pytest.fixture()
def store(tmp_path, monkeypatch):
    """把档案指到临时文件，别写真实 project_profiles.json。"""
    f = tmp_path / "project_profiles.json"
    monkeypatch.setattr(P, "FILE", f)
    return f


def _root(tmp_path, **files):
    for name, content in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return tmp_path


# ---------------------------------------------------------------- 探测真实性

def test_占位测试脚本不当验法(tmp_path):
    r = _root(tmp_path, **{
        "package.json": json.dumps({
            "scripts": {"test": 'echo "Error: no test specified" && exit 1',
                        "dev": "vite"}}),
    })
    out = P.probe_root(r)
    assert not out.get("verify"), f"占位脚本被当成验法了：{out.get('verify')}"
    assert any("npm run dev" in x for x in out.get("run") or [])


def test_有pytest时优先报pytest(tmp_path):
    r = _root(tmp_path, **{
        "package.json": json.dumps({"scripts": {"dev": "vite"}}),
        "tests/test_a.py": "def test_x():\n    assert 1\n",
    })
    out = P.probe_root(r)
    assert any("pytest" in x for x in out["verify"]), out.get("verify")


def test_目录不存在时报错不猜(tmp_path):
    out = P.probe_root(tmp_path / "不存在")
    assert "error" in out
    assert "stack" not in out


# ---------------------------------------------------------------- 防伪写入

def test_无证据的事实被拒(store):
    class A:
        id, text, ev = "p", "我觉得它是这么跑的", ""
    assert P.cmd_fact(A) == 2
    d = P.load()
    assert not (d.get("projects") or {}).get("p", {}).get("facts")


def test_无理由的决策被拒(store):
    class A:
        id, text, why = "p", "把缓存砍掉", ""
    assert P.cmd_decision(A) == 2
    assert not (P.load().get("projects") or {}).get("p", {}).get("decisions")


def test_带证据的事实落盘(store):
    class A:
        id, text, ev = "p", "接口超时是 30s", "config.py:42"
    assert P.cmd_fact(A) == 0
    facts = P.load()["projects"]["p"]["facts"]
    assert facts[0]["ev"] == "config.py:42" and facts[0]["t"]


# ---------------------------------------------------------------- 渲染

def test_探测值标未确认(store):
    class A:
        id, text, ev = "p", "事实", "ev"
    P.cmd_fact(A)
    d = P.load()
    d["projects"]["p"]["probed"] = {"run": "npm run dev"}
    P.save(d)
    s = P.render(P.load()["projects"]["p"])
    assert "npm run dev" in s and "未确认" in s


def test_brief有行数上限():
    p = {"id": "x", "root": "D:/x", "run": "run", "verify": "verify",
         "facts": [{"t": "2026-01-01", "text": f"事实{i}"} for i in range(9)],
         "focus": {"now": "在做某事", "t": P.today(), "open": ["未解1", "未解2", "未解3"]}}
    assert len(P.brief(p).splitlines()) <= P.BRIEF_MAX_LINES


def test_陈旧焦点被标出():
    old = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400 * 10))
    p = {"id": "x", "focus": {"now": "十天前就在做这个", "t": old}}
    assert "陈旧" in P.brief(p)


def test_空档案给出建库指引(store):
    s = P.render({"id": "new"})
    assert "probe" in s or "还没有沉淀" in s


# ---------------------------------------------------------------- 接线

def test_context_read按节取档案(store, monkeypatch):
    """渐进披露：裸 id 给目录，`#facts` 给单节，`#all` 给全档。"""
    from harness import self_state as S

    class A:
        id, text, ev = "dabai-core", "有 9426 个 py/ts 文件", "probe"
    P.cmd_fact(A)
    monkeypatch.setattr(S, "_base_dir", lambda: store.parent)
    assert S.normalize("project") == "project"
    assert S.normalize("档案") == "project"
    assert S.normalize("项目") == "project"
    idx = S.read("project", "dabai-core")
    assert "事实 1" in idx and "9426" not in idx      # 目录只报条数，不压正文
    assert "9426" in S.read("project", "dabai-core#facts")
    assert "9426" in S.read("project", "dabai-core#all")
    assert "没有这一节" in S.read("project", "dabai-core#nope")


# ---------------------------------------------------------------- 项目会话
# 核心诉求：没进项目时是轻简通用助手，进不进由大白自己决定（不按工作区自动带入）；
# 进去之后才加载完整档案 + 项目纪律。

@pytest.fixture()
def sess(tmp_path, monkeypatch):
    """档案与会话状态都指到 tmp_path，别碰真实数据。"""
    from harness import project_session as PS
    from harness import self_state as S

    monkeypatch.setattr(PS, "_base_dir", lambda: tmp_path)
    monkeypatch.setattr(S, "_PROFILE_MOD", P)
    return PS


def _put(tmp_path, pid, root, **extra):
    f = tmp_path / "project_profiles.json"
    d = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"projects": {}}
    d.setdefault("projects", {})[pid] = {"id": pid, "root": str(root), **extra}
    f.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")


def test_没进项目只报一行清单不给档案正文(sess, tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    _put(tmp_path, "p", root, run="npm start", verify="npm test")
    txt = sess.block()
    assert "npm start" not in txt          # 项目正文一个字都不进上下文
    assert "project_session" in txt        # 但我得知道有东西可进
    assert "p" in txt


def test_进入项目给目录和纪律而不是整份档案(sess, tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    _put(tmp_path, "p", root, run="npm start", verify="npm test",
         facts=[{"t": "2026-01-01", "text": "正文事实不该常驻", "ev": "x"}])
    sess.enter("p")
    txt = sess.block()
    assert "已进入项目：p" in txt
    assert "npm start" in txt and "npm test" in txt   # 动手前必须知道的留着
    assert "本项目纪律" in txt
    assert "正文事实不该常驻" not in txt               # 正文按需取，不压每轮成本
    assert "事实 1" in txt and "#facts" in txt        # 但目录告诉我有多少、怎么取


def test_退出后回到轻量形态(sess, tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    _put(tmp_path, "p", root, run="npm start")
    sess.enter("p")
    assert sess.active().get("id") == "p"
    sess.leave()
    assert sess.active() == {}
    assert "npm start" not in sess.block()


def test_进不存在的项目会被拒并给出建档案的方法(sess, tmp_path):
    _put(tmp_path, "p", tmp_path / "proj", run="x")
    msg = sess.enter("nope")
    assert "没有 nope" in msg and "probe" in msg
    assert sess.active() == {}


def test_档案消失后会话自动作废(sess, tmp_path):
    """状态不能指向不存在的档案：否则每轮都在渲染一个不存在的项目。"""
    root = tmp_path / "proj"
    root.mkdir()
    _put(tmp_path, "p", root, run="npm start")
    sess.enter("p")
    (tmp_path / "project_profiles.json").write_text('{"projects": {}}', encoding="utf-8")
    assert sess.active().get("missing") is True
    assert "已经不在了" in sess.block()
    assert sess.active() == {}


def test_不给id时按工作区猜要进哪个(sess, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    (a / "src").mkdir(parents=True)
    b.mkdir()
    _put(tmp_path, "pa", a, run="run-a")
    _put(tmp_path, "pb", b, run="run-b")
    assert sess.guess(str(a / "src")) == "pa"
    assert sess.guess(str(b)) == "pb"
    assert sess.guess(str(tmp_path / "elsewhere")) is None


def test_猜不出来时拒绝进入(sess, tmp_path):
    _put(tmp_path, "pa", tmp_path / "a", run="run-a")
    msg = sess.enter("", cwd=str(tmp_path / "nowhere"))
    assert "猜不出来" in msg
    assert sess.active() == {}

