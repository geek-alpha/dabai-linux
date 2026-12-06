"""开放式任务的交付框架与任务账本约束。"""
from pathlib import Path
import sys

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from harness import engineering, task_context  # noqa: E402


def test_open_ended_request_gets_result_first_frame():
    msg = "你可以提升一下大白的能力吗？现在很多大任务做得一般，速度也慢"
    assert engineering.needs_frame(msg)
    block = engineering.frame_block(msg)
    assert "真实结果" in block
    assert "必须保留" in block
    assert "影响面" in block
    assert "完成证据" in block


def test_corrective_feedback_gets_frame():
    msg = "怎么搞的？我要的是大眼睛那个固件，你怎么又烧成轮播图片了"
    assert engineering.needs_frame(msg)
    assert engineering.frame_block(msg)


def test_small_anchored_typo_is_not_over_engineered():
    msg = "把 README.md 第 12 行的错别字改掉"
    assert not engineering.needs_frame(msg)
    assert engineering.frame_block(msg) == ""


def test_task_context_keeps_intent_and_constraints(tmp_path):
    task_context.reset_root(str(tmp_path))
    try:
        out = task_context._do_open({
            "goal": "优化设备启动体验",
            "intent": "用户开机后能看清设备码并完成激活",
            "constraints": ["不破坏现有烧录流程"],
            "risks": ["启动页与设备码显示共用状态"],
            "acceptance": ["启动页显示完整设备码"],
            "steps": ["定位启动页", "修复显示", "真机检查"],
        })
        assert "真实意图" in out and "必须保留" in out
        task = task_context.current_task()
        assert task["intent"].startswith("用户开机后")
        assert task["constraints"] == ["不破坏现有烧录流程"]
        digest = task_context.header_digest()
        assert "待验收" in digest and "须保留" in digest
        head = task_context._do_read({"section": "head"})
        assert "启动页与设备码显示共用状态" in head
    finally:
        task_context.reset_root("")


def test_agent_wires_frame_and_final_verification_gate():
    src = (BASE / "agent.py").read_text(encoding="utf-8")
    assert "_engineering_frame_block(message)" in src
    assert "_delivery.unverified_needed" in src
    assert "_delivery.unverified_prompt" in src
    assert 'stop_reason = "verify_failed"' in src
