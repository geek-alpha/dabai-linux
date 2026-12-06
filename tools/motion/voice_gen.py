#!/usr/bin/env python3
"""《回信》配音 + 音效轨：台词按时间码落到 68 秒轨道上。

做法：每句单独合成 → ffmpeg 转 48k 单声道 wav → numpy 按起始秒叠加。
不用一条长文本让 TTS 自己断句，那样拿不到每句的精确帧位，
画面就没法跟着表演走。

用法：
  venv\\Scripts\\python.exe tools/motion/voice_gen.py --out data/motion_out/reply/voice.wav
"""
import argparse
import asyncio
import subprocess
import wave
from pathlib import Path

import numpy as np

SR = 48000
TOTAL = 68.0
FFMPEG = r"D:\AI\ffmpeg-master-latest-win64-gpl-shared\bin\ffmpeg.exe"

# 角色 → 语音 / 语速 / 音高。陈叔压低压低再压慢，小满抬高，旁白居中偏沉。
VOICES = {
    "narr":  ("zh-CN-YunyangNeural", "-10%", "-3Hz"),
    "chen":  ("zh-CN-YunjianNeural", "-16%", "-8Hz"),
    "man":   ("zh-CN-YunxiaNeural", "+2%", "+20Hz"),
    "mom":   ("zh-CN-XiaoxiaoNeural", "-8%", "+6Hz"),
    "grown": ("zh-CN-XiaoyiNeural", "-4%", "+2Hz"),
}

# (起始秒, 角色, 台词)。起始秒就是画面帧号 / 24，配乐和动作都对着它排。
LINES = [
    (1.2,  "narr",  "镇上只有一间邮局，一个人。"),
    (8.6,  "narr",  "每周三下午，她会来寄一封信。"),
    (13.8, "man",   "叔叔，这封信能到吗？"),
    (16.9, "chen",  "能到。"),
    (21.2, "narr",  "收件地址那一行，她写的是，天上。"),
    (27.4, "narr",  "这个地址，寄不到。"),
    (32.6, "narr",  "那天晚上，陈叔替她写了回信。"),
    (38.6, "mom",   "宝贝，妈妈在这里很好。"),
    (47.0, "narr",  "一封信，写了十年。"),
    (56.6, "narr",  "后来，她穿上了那身制服。"),
    (62.4, "grown", "陈叔，这封我来寄。"),
    (65.4, "narr",  "收件地址，还是天上。"),
]

GAIN = {"narr": 0.72, "chen": 0.86, "man": 0.80, "mom": 0.70, "grown": 0.82}


def synth(text, voice, rate, pitch, dst):
    import edge_tts

    mp3 = dst.with_suffix(".mp3")

    async def go():
        c = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
        await c.save(str(mp3))

    asyncio.run(go())
    subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-i", str(mp3),
                    "-ar", str(SR), "-ac", "1", str(dst)], check=True)
    mp3.unlink(missing_ok=True)
    return dst


def read_wav(path):
    with wave.open(str(path), "rb") as w:
        assert w.getframerate() == SR and w.getnchannels() == 1
        raw = w.readframes(w.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0


def write_wav(path, stereo):
    data = np.clip(stereo, -1.0, 1.0)
    pcm = (data * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


# ---------------------------------------------------------------- 音效

def sfx_doorbell(dur=1.6):
    """门铃：两声金属打击，衰减快，带一点房间混响尾巴。"""
    n = int(SR * dur)
    t = np.arange(n) / SR
    out = np.zeros(n)
    for k, (start, f0) in enumerate(((0.0, 1180.0), (0.42, 1560.0))):
        i0 = int(start * SR)
        tl = t[:n - i0]
        env = np.exp(-tl * 5.5)
        tone = (np.sin(2 * np.pi * f0 * tl) * 0.6
                + np.sin(2 * np.pi * f0 * 2.76 * tl) * 0.22
                + np.sin(2 * np.pi * f0 * 5.4 * tl) * 0.10)
        out[i0:] += tone * env * (0.9 if k == 0 else 0.7)
    return out


def sfx_stamp(dur=0.55):
    """盖章：低频闷响 + 短促噪声，衰减极快。整个片子最重的一下。"""
    n = int(SR * dur)
    t = np.arange(n) / SR
    env = np.exp(-t * 22.0)
    thud = np.sin(2 * np.pi * 92 * t) * 0.9 + np.sin(2 * np.pi * 148 * t) * 0.35
    rng = np.random.default_rng(11)
    noise = rng.standard_normal(n) * np.exp(-t * 60.0) * 0.5
    return (thud + noise) * env * 0.85


def sfx_paper(dur=0.7):
    """翻纸：带通噪声做几段断续，模拟纸张摩擦。"""
    n = int(SR * dur)
    rng = np.random.default_rng(23)
    x = rng.standard_normal(n)
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(n, 1.0 / SR)
    X *= ((f > 1800) & (f < 7000)).astype(np.float64)
    x = np.fft.irfft(X, n)
    t = np.arange(n) / SR
    gate = (np.sin(2 * np.pi * 7.0 * t) > 0.2).astype(np.float64)
    gate *= np.exp(-t * 3.0)
    return x * gate * 0.16


def sfx_clock(dur=1.2):
    n = int(SR * dur)
    t = np.arange(n) / SR
    return np.sin(2 * np.pi * 2100 * t) * np.exp(-t * 34.0) * 0.10


# ---------------------------------------------------------------- 主流程

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/motion_out/reply/voice.wav")
    ap.add_argument("--work", default="data/motion_out/reply/_vo")
    args = ap.parse_args()

    out = Path(args.out)
    work = Path(args.work)
    out.parent.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)

    track = np.zeros(int(SR * TOTAL))
    prev_end = 0.0
    report = []
    for i, (start, who, text) in enumerate(LINES):
        voice, rate, pitch = VOICES[who]
        dst = work / f"vo{i:02d}_{who}.wav"
        synth(text, voice, rate, pitch, dst)
        sig = read_wav(dst)
        dur = len(sig) / SR
        end = start + dur
        # 重叠检查：后一句压到前一句尾巴上时人耳听不清，必须提前报出来
        flag = "  <<< 与上一句重叠" if start < prev_end else ""
        report.append(f"{start:5.1f}s {who:6s} {dur:4.1f}s  {text}{flag}")
        prev_end = end

        i0 = int(start * SR)
        n = min(len(sig), len(track) - i0)
        track[i0:i0 + n] += sig[:n] * GAIN[who]

    # 音效铺底
    sfx = [
        (8.2, sfx_doorbell()), (20.6, sfx_paper()), (26.9, sfx_paper()),
        (33.4, sfx_paper()), (44.8, sfx_stamp()), (52.2, sfx_stamp()),
        (55.8, sfx_clock()), (0.6, sfx_clock()),
    ]
    for start, sig in sfx:
        i0 = int(start * SR)
        n = min(len(sig), len(track) - i0)
        track[i0:i0 + n] += sig[:n] * 0.55

    peak = np.max(np.abs(track))
    if peak > 0.89:
        track *= 0.89 / peak
        peak = 0.89

    stereo = np.stack([track, track], axis=1)
    write_wav(out, stereo)

    print("\n".join(report))
    print(f"\n音轨 → {out}  {TOTAL:.1f}s / {SR}Hz / 立体声  峰值={peak:.3f}")


if __name__ == "__main__":
    main()
