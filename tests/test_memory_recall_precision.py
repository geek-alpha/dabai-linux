# -*- coding: utf-8 -*-
"""召回精度与记忆抽取的回归测试。

两个真实症状，各锁一组：
1. 「不该记的突然提起」——泛词命中（这个/帮我）就能把无关记忆塞进上下文，且打分没有下限。
   旧实现的半衰期常量 RECALL_RECENCY_HALF_LIFE_DAYS 定义了从没被使用。
2. 「该记的不记」——用户对被要求的工作方式（"以后别问我"）不在抽取范围里，
   下一轮又得被纠正一遍。
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import memory as M  # noqa: E402

DAY = 86400.0


def _tokens(text):
    return M.ChatMemory._tokenize(text) - M._RECALL_STOP_TOKENS


def _q(text):
    return _tokens(text)


def test_泛词查询召不回无关记忆():
    """查询里全是虚词时，只共享虚词的记忆必须 0 分。

    2-gram 对中文会切出跳词噪声片段（“个帮”“看怎”），停用词永远追不完，
    所以这里锁的是行为：虚词命中不得分，而不是苛求分词集合为空。
    """
    q = _q("这个帮我看看怎么弄")
    now = time.time()
    assert M._recall_score(_tokens("这个就是那样的东西"), q, len(q), now, now) == 0.0


def test_只有泛词命中的记忆得零分():
    q = _q("帮我改一下这个代码")
    mem = _tokens("这个就是那样的东西")   # 只共享虚词
    assert M._recall_score(mem, q, len(q), 0.0, time.time()) == 0.0


def test_内容词命中得分高于泛词命中():
    q = _q("推荐点周杰伦的歌")
    now = time.time()
    good = M._recall_score(_tokens("用户喜欢周杰伦"), q, len(q), now, now)
    junk = M._recall_score(_tokens("这个帮我看看"), q, len(q), now, now)
    assert good > junk
    assert junk == 0.0


def test_时间衰减让它降权_半衰期生效():
    """旧记忆同等相关度要打折：两个半衰期（28 天）后应为 1/4。"""
    q = _q("周杰伦的歌")
    now = time.time()
    fresh = M._recall_score(_tokens("用户喜欢周杰伦"), q, len(q), now, now)
    old = M._recall_score(_tokens("用户喜欢周杰伦"), q, len(q), now - 28 * DAY, now)
    assert old > 0.0 and fresh > 0.0
    assert abs(old / fresh - 0.25) < 0.01


def test_衰减常量真的被接线():
    """常量在旧实现里只定义未使用，等于注释骗人。"""
    q = _q("周杰伦")
    now = time.time()
    half = now - M.RECALL_RECENCY_HALF_LIFE_DAYS * DAY
    a = M._recall_score(_tokens("用户喜欢周杰伦"), q, len(q), now, now)
    b = M._recall_score(_tokens("用户喜欢周杰伦"), q, len(q), half, now)
    assert abs(b / a - 0.5) < 0.01


def test_绝对下限切掉弱相关():
    weak = [{"text": "无关内容", "score": M.RECALL_MIN_SCORE * 0.5}]
    assert M._recall_cutoff(weak, 6) == []


def test_相对下限切掉明显更差的():
    items = [{"text": "最相关", "score": 0.8}, {"text": "一半", "score": 0.3},
             {"text": "很近", "score": 0.7}]
    kept = [r["text"] for r in M._recall_cutoff(items, 6)]
    assert kept == ["最相关", "很近"]


def test_真实场景仍能召回_阈值没调到失忆():
    """防过度收紧：明确相关的一对必须命中，否则就是该记的不记。"""
    q = _q("帮我找几首周杰伦的歌")
    now = time.time()
    score = M._recall_score(_tokens("用户喜欢周杰伦"), q, len(q), now, now)
    assert score >= M.RECALL_MIN_SCORE


def test_行为要求被确定性提取():
    """用户对我说的工作方式要求，正则必须抓到，且不被当成普通偏好。"""
    msg = "你去一次改完并验证不要总是问我"
    hits = [m.group(0) for m in M._DIRECTIVE_RE.finditer(msg)]
    assert hits, "行为要求没被识别"


def test_普通陈述不误判为行为要求():
    for text in ("我今天去了公司", "这个函数返回 None", "周杰伦的歌很好听"):
        assert not M._DIRECTIVE_RE.search(text), f"误判：{text}"


def test_行为要求权重高于普通偏好():
    assert M.DIRECTIVE_IMPORTANCE > 0.7


def test_瞬时任务状态被认定():
    for text in ("用户正在刷设备固件", "用户在调试语音唤醒功能", "用户正在尝试接通电源"):
        assert M._is_transient_memory(text), f"没识别成瞬时：{text}"


def test_长期事业不被当成瞬时状态():
    """「在做 XX 项目」是持续事实，降权它比不降权更伤——这是第一次跑存量时踩的坑。"""
    for text in ("用户在做闲鱼相关项目，涉及生图、发布、客服功能",
                 "用户在开发或改进名为“大白”的智能体框架",
                 "用户在做油管视频汉化项目",
                 "用户同时在做小红书和哔站的发布"):
        assert not M._is_transient_memory(text), f"误判为瞬时：{text}"


def test_工作方式记忆不被瞬时规则误伤():
    assert not M._is_transient_memory("你不要总是问我，改完一次性验证")
    assert M.DIRECTIVE_IMPORTANCE > M.TRANSIENT_IMPORTANCE
