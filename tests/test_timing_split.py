#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单次 LLM 调用的时间构成：ttft（prefill 侧）与 gen（输出生成侧）的入账。

背景（2026-11-25）：实测 29.6 次调用 / 689.3 秒 ≈ 23.3 秒一次往返，稳态缓存
命中 99.9%、每次新增 miss 仅 96 token。这时"慢"只可能出自两处之一：
  · prefill / 排队（ttft）
  · 逐 token 生成（gen）
没有这两个数就只能靠猜该砍 prompt 还是砍输出长度——方向猜反了，
砍掉的每一字节都是白砍，还降质量。

口径约定（锁在这里，改口径必须改测试）：
  · ttft_ms / gen_ms 是**一轮内全部流式调用的累计值**，不是单次均值；
  · 分母 timed_calls 只含走过流式计时的调用，非流式分支不计入；
  · 老记录（埋点上线前）没有这两个字段 → 聚合返回 None，而不是 0。
    0 会被读成"瞬时完成"，None 才如实表达"没测过"。
"""
import json
import sys
from pathlib import Path

import pytest

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import turn_metrics  # noqa: E402


@pytest.fixture()
def metrics_file(tmp_path, monkeypatch):
    path = tmp_path / "turn_metrics.jsonl"
    monkeypatch.setattr(turn_metrics, "METRICS_PATH", str(path))
    return path


def _write(path, rows):
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
                    encoding="utf-8")


def test_时间构成均值按调用数摊(metrics_file):
    _write(metrics_file, [
        {"tool_rounds": 2, "llm_calls": 4, "timed_calls": 4,
         "ttft_ms": 4000.0, "gen_ms": 36000.0},
        {"tool_rounds": 1, "llm_calls": 2, "timed_calls": 2,
         "ttft_ms": 2000.0, "gen_ms": 18000.0},
    ])
    s = turn_metrics.summarize()
    assert s["timed_calls"] == 6
    # (4000+2000)/6 = 1000ms， (36000+18000)/6 = 9000ms
    assert s["ttft_ms_avg"] == 1000
    assert s["gen_ms_avg"] == 9000
    # 输出侧占 54/60 = 0.9
    assert s["gen_share"] == 0.9


def test_非流式调用不进分母(metrics_file):
    """llm_calls 6 但只有 2 次走流式计时：均值按 2 摊，不是按 6。"""
    _write(metrics_file, [
        {"tool_rounds": 1, "llm_calls": 6, "timed_calls": 2,
         "ttft_ms": 2000.0, "gen_ms": 8000.0},
    ])
    s = turn_metrics.summarize()
    assert s["timed_calls"] == 2
    assert s["ttft_ms_avg"] == 1000
    assert s["gen_ms_avg"] == 4000
    assert s["llm_calls"] == 6


def test_埋点前的老记录返回None(metrics_file):
    """无 timed_calls 的旧行：返回 None 表达"没测过"，绝不冒充 0。"""
    _write(metrics_file, [
        {"tool_rounds": 1, "llm_calls": 3, "duration_ms": 9000},
    ])
    s = turn_metrics.summarize()
    assert s["ttft_ms_avg"] is None
    assert s["gen_ms_avg"] is None
    assert s["gen_share"] is None
    assert s["timed_calls"] == 0


def test_全零跨度不除零(metrics_file):
    """timed_calls > 0 但两个时长都是 0（时钟精度/极端快）：gen_share 必须是 None。"""
    _write(metrics_file, [
        {"tool_rounds": 1, "llm_calls": 1, "timed_calls": 1,
         "ttft_ms": 0, "gen_ms": 0},
    ])
    s = turn_metrics.summarize()
    assert s["gen_share"] is None
    assert s["ttft_ms_avg"] == 0


def test_agent打卡三个字段():
    """契约：agent.py 的轮次指标里必须带上这三个键，否则 summarize 永远 None。"""
    src = (BASE / "agent.py").read_text(encoding="utf-8")
    for key in ('"ttft_ms":', '"gen_ms":', '"timed_calls":'):
        assert key in src, f"agent.py 的轮次指标缺 {key}"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
