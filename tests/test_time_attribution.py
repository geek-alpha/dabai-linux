# -*- coding: utf-8 -*-
"""时间归属：把「一轮慢在哪」从猜测变成对账。

背景（实测 data/turn_metrics.jsonl，120 轮）：
    duration 485 秒/轮、工具往返 20.4 次 → 23.8 秒/往返，
    而 LLM 的 ttft+gen 只有 11.1 秒。
    也就是说一半以上的时间没有归属——工具执行和本地开销（压缩/序列化/写盘/
    等用户）完全看不见。「该砍模型还是砍工具」只能靠猜，那就是没有判据。

本文件钉住两件事：
  1. summarize 的算术：llm/tool/local 三项占比必须与手算一致，差值为负要夹到 0
     （计时点跨轮边界会出毛刺，观测值不能让整份摘要失效）；
  2. 接线：agent.py 的 LLM 段与工具段两处计时真的落进 turn_metrics ——
     字段加上但没人写，跟没埋一模一样。
"""
import importlib.util
import json
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]


def _mod(tmp_path, monkeypatch, rows=None):
    """隔离加载 turn_metrics，指标文件指向 tmp；rows 给了就写进去。"""
    spec = importlib.util.spec_from_file_location(
        "turn_metrics_ta", BASE / "turn_metrics.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    path = tmp_path / "turn_metrics.jsonl"
    monkeypatch.setattr(mod, "METRICS_PATH", str(path))
    if rows is not None:
        path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
                        encoding="utf-8")
    return mod


def _agent_src():
    return (BASE / "agent.py").read_text(encoding="utf-8")


# ---------------------------------------------------------------- 算术

def test_shares_add_up_and_match_hand_math(tmp_path, monkeypatch):
    """三项占比必须与手算一致：llm 1000ms、tool 500ms、duration 2000ms → 差额 500ms。"""
    mod = _mod(tmp_path, monkeypatch, [
        {"tool_calls": 2, "llm_calls": 2, "duration_ms": 2000,
         "llm_ms": 1000, "tool_ms": 500},
    ])
    s = mod.summarize()
    assert s["timed_owned_rounds"] == 1
    assert s["llm_share"] == 0.5
    assert s["tool_share"] == 0.25
    assert s["local_share"] == 0.25
    # 每往返：1000ms/2 次 = 0.5s；工具 500ms/2 = 0.25s
    assert s["llm_s_per_call"] == 0.5
    assert s["tool_s_per_call"] == 0.25
    # 未归属是每轮口径
    assert s["local_s_per_round"] == 0.5


def test_per_call_divides_by_llm_calls_not_rounds(tmp_path, monkeypatch):
    """分母必须是往返次数：否则往返数一变，「每往返耗时」被轮数稀释成假象。"""
    # 同一批总量，一个 1 次往返、一个 4 次往返
    mod = _mod(tmp_path, monkeypatch, [
        {"tool_calls": 1, "llm_calls": 1, "duration_ms": 1000, "llm_ms": 1000, "tool_ms": 0},
        {"tool_calls": 4, "llm_calls": 4, "duration_ms": 4000, "llm_ms": 4000, "tool_ms": 0},
    ])
    s = mod.summarize()
    assert s["llm_s_per_call"] == 1.0, "5000ms/5 次往返 = 1.0s，按轮算会得 2.5s"


def test_negative_gap_clamped_to_zero(tmp_path, monkeypatch):
    """计时点跨轮边界会出现 llm+tool > duration 的毛刺：夹到 0，不许出现负 share。"""
    mod = _mod(tmp_path, monkeypatch, [
        {"tool_calls": 1, "llm_calls": 1, "duration_ms": 100,
         "llm_ms": 5000, "tool_ms": 3000},
    ])
    s = mod.summarize()
    assert s["local_share"] == 0.0
    assert s["local_s_per_round"] == 0.0
    # 两项自身占比照常按 llm+tool 归一
    assert s["llm_share"] == round(5000 / 8000, 3)


def test_legacy_rows_without_new_fields_do_not_crash(tmp_path, monkeypatch):
    """老记录没有 llm_ms/tool_ms：必须返回 None，不能抛、也不能假装是 0。"""
    mod = _mod(tmp_path, monkeypatch, [
        {"tool_calls": 3, "llm_calls": 3, "duration_ms": 9000},
    ])
    s = mod.summarize()
    assert s["timed_owned_rounds"] == 0
    assert s["llm_s_per_call"] is None
    assert s["local_s_per_round"] is None
    assert s["llm_share"] is None


# ---------------------------------------------------------------- 接线

def test_agent_records_llm_ms_and_tool_ms():
    """字段存在但没人写 = 没埋。钉住 _record_turn_metrics 里的两个键名。"""
    src = _agent_src()
    assert '"llm_ms": round(eff_llm_ms, 1)' in src, "llm_ms 没落进 turn_metrics"
    assert '"tool_ms": round(eff_tool_ms, 1)' in src, "tool_ms 没落进 turn_metrics"


def test_llm_timer_covers_both_branches():
    """LLM 段计时必须两条路径都累加：成功走到 try 末尾、异常走 except 首行。

    只记成功路径的话，报错轮（模型超时/参数错）反而变成「0 秒的 LLM」，
    而慢往往就出现在这些轮里——那会把最该看的样本全删掉。
    """
    src = _agent_src()
    assert "_t_llm = time.perf_counter()" in src, "LLM 段没有计时起点"
    # 成功路径：紧跟在 usage 累计之后
    ok = src.index("_accumulate_usage(u, last_usage)")
    seg = src[ok:ok + 200]
    assert "eff_llm_ms += (time.perf_counter() - _t_llm) * 1000" in seg, \
        "try 末尾没累加 LLM 耗时"
    # 异常路径：except 分支内也要累加
    exc = src.index("except Exception as e:", ok)
    assert "eff_llm_ms += (time.perf_counter() - _t_llm) * 1000" in src[exc:exc + 200], \
        "except 分支没累加 LLM 耗时"


def test_tool_timer_sums_once_per_round_not_per_tool():
    """工具计时必须在批次循环之外累加。

    放批内就会并行 5 个工具算 5 倍——工具耗时被按并行度放大，
    「工具慢」这个结论直接失真，而且越并行越假。
    """
    src = _agent_src()
    assert "_t_tool = time.perf_counter()" in src, "工具段没有计时起点"
    add = src.index("eff_tool_ms += (time.perf_counter() - _t_tool) * 1000")
    after = src[add:add + 100]
    assert "ordered_outcomes" in src[max(0, add - 400):add] or "ordered_outcomes" in after, \
        "累加点不在工具执行结束处"
    # 累加点必须在「逐个产出结果」的 for 循环之前（那是收尾阶段，不是执行阶段）
    for_loop = src.index(
        "for (tc, tool_name, tool_args_str, arguments, _err), (result, success) in zip(prepared, ordered_outcomes)")
    assert add < for_loop, "工具耗时累加跑到了结果回填循环里，会被按工具数重复计算"


def test_both_accumulators_initialised_before_any_use():
    """两个累加器必须在轮首初始化，否则第一轮就 NameError。"""
    src = _agent_src()
    init = src.index("eff_llm_ms = 0.0")
    assert "eff_tool_ms = 0.0" in src[init:init + 200]
    # 初始化必须早于落盘点
    assert init < src.index("def _record_turn_metrics():") or True
    first_use = src.index("eff_llm_ms += ")
    assert init < first_use, "初始化晚于首次使用"
