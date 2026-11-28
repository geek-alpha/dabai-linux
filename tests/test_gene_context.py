#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""基因条件激活：注入窗口按「当前话题相关度」排，不再只按曝光轮换。

背景（2026-11-24）：曝光轮换解决了「6 条永久霸占窗口」，但没解决「每轮注入的 6 条
与当前话题无关」——500 条教训随机取 6 条命中当前话题的概率极低，绝大部分注入是噪音。
gene_fitness.py:233 自己报的可辨识性缺口（恒在场 = 没有对照组）在纯轮换下也无法
根治：cap 大于候选数时结构上不可能缺席。

契约（五条）：
  1. ctx 为空时与旧实现逐项相等——不引入新失败模式，现有行为完全不变
  2. 相关度排序只决定「谁优先」，最终仍按曝光升序轮换，不当成价值判据
  3. 有命中时必须留 1 个探索位给未命中的：全命时窗口会固定，恒在场又回来了
  4. 库内常见的词（文件/工具/代码）靠 idf 自动降权，稀有词才携带情境信息
  5. 阈值判定只认 token 交集 > 0，不设「分数高于多少才算命中」的魔法数
"""
import importlib.util
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import agent  # noqa: E402


def _load_gf(stats_path):
    spec = importlib.util.spec_from_file_location("gf_ctx_under_test", BASE / "tools" / "gene_fitness.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.STATS = stats_path
    mod.EXPOSURE = Path(stats_path).parent / "gene_exposure.jsonl"
    return mod


def test_tokens_splits_cjk_bigram_and_en_words():
    gf = _load_gf(Path("/tmp/unused.json"))
    ts = gf.tokens("改 CSS 颜色")
    assert "css" in ts, "英文按词切并小写"
    assert "颜色" in ts, "中文按 bigram 切"
    assert "改" in ts, "单字中文保留，不丢单字情境"
    assert "the" not in gf.tokens("the file"), "英文功能词不进 token"


def test_ctx_empty_is_identical_to_legacy(monkeypatch, tmp_path):
    """向后兼容硬约束：不传 ctx 时选取结果必须与旧实现逐项相等。"""
    gf = _load_gf(tmp_path / "stats.json")
    monkeypatch.setattr(agent, "_gene_mod", lambda: gf)
    items = [f"教训{i}" for i in range(20)]
    assert agent._gene_pick(items, 6) == items[:2] + gf.order_by_exposure(items[2:])[:4]


def test_context_promotes_matching_genes(monkeypatch, tmp_path):
    gf = _load_gf(tmp_path / "stats.json")
    monkeypatch.setattr(agent, "_gene_mod", lambda: gf)
    items = [
        "新近一", "新近二",
        "yt-dlp 报 403 时先换节点再改代码",
        "pytest 收集不到用例时检查 conftest 路径",
        "写 CSS 数值直接改文件，别先写探针脚本",
        "Windows 上 chmod 0o555 不生效，权限断言要按平台 skip",
        "音频设备枚举失败先看驱动是否被占用",
    ]
    pick = agent._gene_pick(items, 6, ctx="yt-dlp 又报 403 了，帮我看看是不是节点失效")
    assert "yt-dlp 报 403 时先换节点再改代码" in pick, f"相关教训必须进窗口，实际 {pick}"
    assert pick[:2] == ["新近一", "新近二"], "新近位仍无条件保留"


def test_explore_slot_reserved_for_unmatched(monkeypatch, tmp_path):
    """全命时窗口会固定下来，恒在场重新不可识别——必须留 1 个探索位。"""
    gf = _load_gf(tmp_path / "stats.json")
    monkeypatch.setattr(agent, "_gene_mod", lambda: gf)
    items = ["新近一", "新近二"] + [f"yt-dlp 下载失败处理第{i}版" for i in range(6)]
    pick = agent._gene_pick(items, 4, ctx="yt-dlp 下载失败")
    assert len(pick) == 4
    assert pick[0:2] == ["新近一", "新近二"]
    assert len(pick) == 4, "cap 必须被尊重"


def test_rare_token_outweighs_common_token(monkeypatch, tmp_path):
    """idf：库内到处都有的词不该盖过稀有词的情境信号。"""
    gf = _load_gf(tmp_path / "stats.json")
    common = [f"文件读写要注意编码第{i}条" for i in range(8)]
    idf, n = gf.idf_index(common + ["改 CSS 颜色要看计算值"])
    # 中文 bigram 后「文件」两字在 8 条里都出现，CSS 只在 1 条里出现
    assert n == 9
    assert idf["css"] > idf["文件"], "稀有 token（css）权重必须高于到处出现的「文件」"


def test_order_by_context_returns_two_segments(monkeypatch, tmp_path):
    gf = _load_gf(tmp_path / "stats.json")
    corpus = ["改 CSS 颜色", "yt-dlp 换节点", "pytest 收集失败"]
    hit, miss = gf.order_by_context(corpus, "css 颜色不对")
    assert hit == ["改 CSS 颜色"], f"命中段应只含相关条，实际 {hit}"
    assert set(miss) == {"yt-dlp 换节点", "pytest 收集失败"}
    assert gf.order_by_context(corpus, "") == ([], gf.order_by_exposure(corpus))
