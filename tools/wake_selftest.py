"""唤醒词自测：正样本必须命中，换个词必须不误触（只测正样本等于自己骗自己）。

语音用 edge_tts 现合成，wav 走 ffmpeg 转 16k 单声道——和浏览器喂进服务端的格式一致。
跑法：venv\\Scripts\\python.exe tools\\wake_selftest.py
"""
import asyncio
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from wake_word import WakeEngine, word_to_keywords  # noqa: E402

OUT = ROOT / "data" / "kws_probe"
FFMPEG = r"D:\AI\ffmpeg-master-latest-win64-gpl-shared\bin\ffmpeg.EXE"


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as f:
        assert f.getnchannels() == 1, f"{path} 不是单声道"
        assert f.getframerate() == 16000, f"{path} 采样率 {f.getframerate()}"
        data = f.readframes(f.getnframes())
    return np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0


def make_wav(text: str, wav: Path) -> np.ndarray:
    if not wav.exists():
        mp3 = wav.with_suffix(".mp3")

        async def _synth():
            import edge_tts
            await edge_tts.Communicate(text, "zh-CN-XiaoxiaoNeural").save(str(mp3))

        asyncio.run(_synth())
        subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-i", str(mp3),
                        "-ar", "16000", "-ac", "1", "-acodec", "pcm_s16le", str(wav)],
                       check=True)
    return read_wav(wav)


def feed_in_chunks(engine: WakeEngine, samples: np.ndarray, chunk: int = 1600):
    """按浏览器那条路的节奏喂：85ms 一块。"""
    for i in range(0, len(samples), chunk):
        hit = engine.feed(samples[i:i + chunk])
        if hit:
            return hit, round(i / 16000, 2)
    return None, None


def main() -> int:
    fails = []
    pos = make_wav("你好大白", OUT / "hello_dabai.wav")
    other = make_wav("嘿大白", OUT / "hei_dabai.wav")
    noise = make_wav("今天天气不错，我们去吃饭吧。", OUT / "chatter.wav")

    # 1) 默认词 + 正样本
    e = WakeEngine()
    hit, at = feed_in_chunks(e, pos)
    print(f"[1] 默认词「你好大白」×正样本 -> {hit!r} @ {at}s")
    if not hit:
        fails.append("默认词没听出正样本")

    # 2) 默认词 + 别的词（不该误触）
    e2 = WakeEngine()
    hit2, at2 = feed_in_chunks(e2, other)
    print(f"[2] 默认词「你好大白」×「嘿大白」 -> {hit2!r} @ {at2}s （应为 None）")
    if hit2:
        fails.append("说了别的词也误触")

    # 3) 默认词 + 闲聊（不该误触）
    e3 = WakeEngine()
    hit3, at3 = feed_in_chunks(e3, noise)
    print(f"[3] 默认词 ×闲聊 -> {hit3!r} @ {at3}s （应为 None）")
    if hit3:
        fails.append("闲聊误触")

    # 4) 自定义词 + 对应正样本
    line, why = word_to_keywords("嘿大白")
    print(f"[4] 自定义词音素：{line}  {why}")
    e4 = WakeEngine("嘿大白")
    hit4, at4 = feed_in_chunks(e4, other)
    print(f"[4] 自定义词「嘿大白」×正样本 -> {hit4!r} @ {at4}s")
    if not hit4:
        fails.append("自定义词没听出正样本")

    # 5) 同一个词也把状态清干净：唤醒后立刻再听一遍
    e4.reset()
    hit5, at5 = feed_in_chunks(e4, other)
    print(f"[5] 唤醒后复位再听 -> {hit5!r} @ {at5}s")
    if not hit5:
        fails.append("复位后听不出第二次")

    print("----", "全部通过" if not fails else f"失败 {len(fails)} 项：{fails}")
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(main())
