#!/usr/bin/env python3
"""合成整片音轨（无外部素材，纯 numpy 加法合成）。

设计思路：影像是"一颗熔核苏醒 → 过载 → 碎裂 → 光流 → 归一成环"，
声音就走同一条张力曲线：
  0-5   低频 drone 从无到有，心跳脉冲稀疏
  5-10  drone 加厚，高频 shimmer 渗入
  10-17 噪声上扫（riser），张力堆到临界
  17.5  闪白冲击：全频噪声爆 + 低频下坠
  18-23 流动段：带通噪声做"呼吸"滤波
  23-28 光环成形：纯正弦泛音，一切噪声退场，最后收干净

用法：
  venv\\Scripts\\python.exe tools/motion/audio_gen.py --duration 28 --out data/motion_out/film/score.wav
"""
import argparse
import sys
import wave
from pathlib import Path

import numpy as np

SR = 48000


def env(t, points):
    """折线包络。points 形如 [(秒, 值), ...]，超出范围取端点值。"""
    ts = np.array([p[0] for p in points], dtype=np.float64)
    vs = np.array([p[1] for p in points], dtype=np.float64)
    return np.interp(t, ts, vs)


def bandpass(x, lo, hi, sr=SR):
    """FFT 带通。numpy 循环滤波太慢，频域一刀切又快又准。"""
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1.0 / sr)
    mask = ((f >= lo) & (f <= hi)).astype(np.float64)
    return np.fft.irfft(X * mask, len(x))


def build(duration):
    n = int(SR * duration)
    t = np.arange(n) / SR
    rng = np.random.default_rng(20261125)

    # ---- 低频 drone：36/54/81Hz 构成五度叠置，缓慢微失谐产生拍频 ----
    detune = 1.0 + 0.0016 * np.sin(2 * np.pi * 0.07 * t)
    drone = (np.sin(2 * np.pi * 36.0 * t * detune) * 0.52
             + np.sin(2 * np.pi * 54.0 * t) * 0.30
             + np.sin(2 * np.pi * 81.0 * t) * 0.14)
    drone *= env(t, [(0, 0), (2.5, 0.30), (7, 0.46), (13, 0.70),
                     (17.0, 0.92), (17.6, 0.18), (23, 0.20), (26.5, 0.10), (duration, 0)])

    # ---- 心跳脉冲：0-16s 稀疏，越到后面越密 ----
    pulse = np.zeros(n)
    beat = 0.62
    while beat < 16.5:
        idx = int(beat * SR)
        ln = int(0.42 * SR)
        if idx + ln < n:
            seg = np.arange(ln) / SR
            # 每隔一拍加一个二连击，模仿心跳的 lub-dub
            body = np.sin(2 * np.pi * 46 * seg) * np.exp(-seg * 14)
            pulse[idx:idx + ln] += body * 0.34
            d2 = idx + int(0.17 * SR)
            if d2 + ln < n:
                pulse[d2:d2 + ln] += body * 0.20
        beat += 1.55 if beat < 9 else 0.92

    # ---- 高频 shimmer：6-11kHz 噪声，慢速幅度调制 ----
    white = rng.standard_normal(n)
    shim = bandpass(white, 6000, 11000)
    shim *= env(t, [(0, 0), (5, 0), (9, 0.22), (15, 0.40), (17.4, 0.55), (17.8, 0.0),
                    (23, 0.0), (duration, 0)])
    shim *= 0.55 + 0.45 * np.sin(2 * np.pi * 0.23 * t)

    # ---- riser：10-17.5s 带通中心一路上扫，用三段拼接近似滑音 ----
    riser = np.zeros(n)
    for lo, hi, t0, t1, gain in [(300, 900, 10.0, 13.0, 0.30),
                                 (700, 2200, 12.5, 15.2, 0.42),
                                 (1500, 5200, 14.5, 17.4, 0.55)]:
        seg_noise = rng.standard_normal(n)
        band = bandpass(seg_noise, lo, hi)
        riser += band * env(t, [(0, 0), (t0, 0), (t1, gain), (t1 + 0.35, 0), (duration, 0)])

    # ---- 冲击（17.5s）：全频爆 + 低频下坠 ----
    impact = np.zeros(n)
    t0 = 17.45
    ln = int(2.4 * SR)
    i0 = int(t0 * SR)
    if i0 + ln < n:
        seg = np.arange(ln) / SR
        burst = rng.standard_normal(ln) * np.exp(-seg * 9.0)
        burst = bandpass(burst, 30, 12000) * 0.75
        # 下坠的 sub：从 90Hz 滑到 28Hz，是"坠落"而不是"爆炸"
        sweep = np.sin(2 * np.pi * (90 * np.exp(-seg * 1.1) + 28) * seg) * np.exp(-seg * 1.6)
        impact[i0:i0 + ln] += burst + sweep * 0.9

    # ---- 流动段（18-23s）：带通噪声做呼吸滤波 ----
    flow = bandpass(rng.standard_normal(n), 180, 2600)
    flow *= env(t, [(0, 0), (17.9, 0), (18.6, 0.30), (20.0, 0.34), (22.4, 0.20),
                    (23.6, 0.0), (duration, 0)])
    flow *= 0.55 + 0.45 * np.sin(2 * np.pi * 0.42 * t + 1.1)

    # ---- 结尾泛音（23s+）：纯正弦，噪声全部退场 ----
    final = np.zeros(n)
    k = t >= 22.5
    tt = t[k] - 22.5
    for f, a in [(72.0, 0.40), (108.0, 0.22), (144.0, 0.14), (216.0, 0.07)]:
        final[k] += np.sin(2 * np.pi * f * tt) * a * np.exp(-tt * 0.55)

    mix = drone + pulse * 0.8 + shim + riser + impact + flow + final

    # 整体淡入淡出：片头从绝对静默起，片尾收干净
    mix *= env(t, [(0, 0.0), (0.8, 1.0), (duration - 1.4, 1.0), (duration, 0.0)])

    # 软削波：加法合成容易在冲击点堆出尖峰，tanh 压一下比硬裁好听
    mix = np.tanh(mix * 1.15) * 0.82
    peak = np.max(np.abs(mix))
    if peak > 0:
        mix = mix / peak * 0.89

    # 轻微立体声展开：右声道延时 11ms，制造宽度而不糊中频
    delay = int(0.011 * SR)
    left = mix
    right = np.concatenate([np.zeros(delay), mix[:-delay]]) * 0.965
    return np.stack([left, right], axis=1)


def write_wav(path, stereo):
    data = (np.clip(stereo, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(data.tobytes())


def main():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--duration", type=float, default=28.0)
    ap.add_argument("--out", default="data/motion_out/film/score.wav")
    a = ap.parse_args()
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    audio = build(a.duration)
    write_wav(out, audio)
    dur = len(audio) / SR
    peak = float(np.max(np.abs(audio)))
    rms = float(np.sqrt(np.mean(audio ** 2)))
    print(f"音轨 → {out}  {dur:.2f}s / {SR}Hz / 立体声  峰值={peak:.3f} RMS={rms:.4f}")


if __name__ == "__main__":
    main()
