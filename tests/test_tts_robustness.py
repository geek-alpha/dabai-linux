# -*- coding: utf-8 -*-
"""TTS 空音与不可朗读文本的降级契约。"""
import ast
import asyncio
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
SRC = BASE / "server.py"


def _func(name):
    tree = ast.parse(SRC.read_text(encoding="utf-8", errors="replace"))
    node = next((n for n in tree.body
                 if isinstance(n, ast.AsyncFunctionDef if name == "generate_tts"
                               else ast.FunctionDef) and n.name == name), None)
    assert node is not None
    return node, tree


def test_edge_text_sanitizer_drops_unreadable_fragments():
    import re
    import unicodedata

    node, tree = _func("_tts_sanitize_edge_text")
    ns = {"re": re, "unicodedata": unicodedata}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(SRC), "exec"), ns)
    clean = ns["_tts_sanitize_edge_text"]
    assert clean("😀😁⚠️") == ""
    assert clean("\x00\u200b") == ""
    value = clean("⚠️ 已完成，结果在 D:/out.csv")
    assert "已完成" in value and "😀" not in value and "⚠" not in value


def test_edge_engine_retries_once_at_safe_rate_not_same_failure():
    node, _tree = _func("generate_tts")
    calls = []

    async def edge(text, voice, rate):
        calls.append((text, voice, rate))
        raise RuntimeError("No audio was received")

    ns = {
        "asyncio": asyncio,
        "DEFAULT_VOICE": "zh-CN-XiaoyiNeural",
        "generate_tts_gptsovits": lambda *a: None,
        "generate_tts_api": lambda *a: None,
        "generate_tts_edge": edge,
        "_effective_tts_config": lambda uid: {
            "engine": "edge_tts", "edge_voice": "zh-CN-XiaoyiNeural",
            "edge_rate": "+50%",
        },
    }
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(SRC), "exec"), ns)
    assert asyncio.run(ns["generate_tts"]("测试", "u1")) is None
    assert calls == [
        ("测试", "zh-CN-XiaoyiNeural", "+50%"),
        ("测试", "zh-CN-XiaoyiNeural", "+0%"),
    ]
