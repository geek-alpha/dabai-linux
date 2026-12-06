"""早点验证唤醒词模型：离线 sherpa-onnx KWS 能不能听出「你好大白」。

正样本用 edge_tts 合成（电脑上的嗓子），负样本用模型自带的 wav，
两边都跑一遍才知道阈值该定多少——只测正样本等于自己骗自己。
"""
import asyncio
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
import sherpa_onnx

BASE = Path(r"D:\AI\pocketvr-native\models\kws\sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20")
OUT = Path(r"D:\AI\dabai\data\kws_probe")
FFMPEG = r"D:\AI\ffmpeg-master-latest-win64-gpl-shared\bin\ffmpeg.EXE"

KEYWORD_PINYIN = "n ǐ h ǎo d à b ái"
KEYWORD_LABEL = "你好大白"


def read_wav(path: Path):
    with wave.open(str(path), "rb") as f:
        assert f.getnchannels() == 1, f"{path} 不是单声道"
        assert f.getframerate() == 16000, f"{path} 采样率 {f.getframerate()}"
        data = f.readframes(f.getnframes())
    return np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0


async def synth(text: str, mp3: Path):
    import edge_tts
    await edge_tts.Communicate(text, "zh-CN-XiaoxiaoNeural", rate="+0%").save(str(mp3))


def to_wav(mp3: Path, wav: Path):
    subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-i", str(mp3),
                    "-ar", "16000", "-ac", "1", "-acodec", "pcm_s16le", str(wav)],
                   check=True)


def build_spotter(keywords_file: Path, threshold: float = 0.25):
    return sherpa_onnx.KeywordSpotter(
        tokens=str(BASE / "tokens.txt"),
        encoder=str(BASE / "encoder-epoch-13-avg-2-chunk-8-left-64.int8.onnx"),
        decoder=str(BASE / "decoder-epoch-13-avg-2-chunk-8-left-64.onnx"),
        joiner=str(BASE / "joiner-epoch-13-avg-2-chunk-8-left-64.int8.onnx"),
        num_threads=2,
        max_active_paths=4,
        keywords_file=str(keywords_file),
        keywords_score=1.0,
        keywords_threshold=threshold,
        num_trailing_blanks=1,
        provider="cpu",
    )


def spot(kws, samples, chunk=1600):
    """按 100ms 一帧喂进去，返回命中的关键词（和它在第几秒）。"""
    stream = kws.create_stream()
    hits = []
    for i in range(0, len(samples), chunk):
        stream.accept_waveform(16000, samples[i:i + chunk])
        while kws.is_ready(stream):
            kws.decode_stream(stream)
        r = kws.get_result(stream)
        if r:
            hits.append((r, round(i / 16000, 2)))
            kws.reset_stream(stream)
    stream.accept_waveform(16000, np.zeros(8000, dtype=np.float32))
    stream.input_finished()
    while kws.is_ready(stream):
        kws.decode_stream(stream)
    r = kws.get_result(stream)
    if r:
        hits.append((r, "tail"))
    return hits


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    kw = OUT / "keywords.txt"
    kw.write_text(f"{KEYWORD_PINYIN} @{KEYWORD_LABEL}\n", encoding="utf-8")
    print("[keywords]", kw.read_text(encoding="utf-8").strip())

    pos = OUT / "hello_dabai.wav"
    if not pos.exists():
        mp3 = OUT / "hello_dabai.mp3"
        asyncio.run(synth(KEYWORD_LABEL, mp3))
        to_wav(mp3, pos)
    print("[pos]", pos, pos.stat().st_size, "bytes")

    for th in (0.25, 0.15, 0.10, 0.05):
        kws = build_spotter(kw, th)
        hits = spot(kws, read_wav(pos))
        print(f"[threshold {th}] 正样本命中: {hits or '无'}")

    best = 0.10
    kws = build_spotter(kw, best)
    print(f"--- 负样本误触发检查（threshold={best}）---")
    bad = 0
    for w in sorted((BASE / "test_wavs").glob("*.wav")):
        hits = spot(kws, read_wav(w))
        if hits:
            bad += 1
            print(f"  !! {w.name}: {hits}")
    total = len(list((BASE / 'test_wavs').glob('*.wav')))
    print(f"负样本 {total} 条，误触发 {bad} 条")


if __name__ == "__main__":
    sys.exit(main())
