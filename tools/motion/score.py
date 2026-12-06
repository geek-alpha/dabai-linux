#!/usr/bin/env python3
"""按八幕事件合成整片音轨（纯 numpy 加法合成，零外部素材）。

为什么改成事件驱动：上一版按一条连续张力曲线铺满，
这一版八幕各讲一件事，声音必须跟着剪辑点走——
7.0s 爆胀的白闪、41.1s 超新星的爆、50.4s 太阳点燃，
这三下要落在帧上，差 0.2 秒观众就觉得"音画不同步"。

用法：
  venv\\Scripts\\python.exe tools/motion/score.py --out data/motion_out/film/score.wav
"""
import argparse
import wave

import numpy as np

SR = 48000

# 全片时长由分幕决定：7 + 8*7 + 9 = 64
TOTAL = 64.0


# ---------- 基础工具 ----------

def fade(n, a=0.0, r=0.0, p=1.6):
    e = np.ones(n, dtype=np.float64)
    na, nr = min(int(a * SR), n), min(int(r * SR), n)
    if na > 0:
        e[:na] = np.linspace(0.0, 1.0, na) ** p
    if nr > 0:
        e[-nr:] *= np.linspace(1.0, 0.0, nr) ** p
    return e


def sine(f, dur, vib=0.0, vibf=5.0):
    tt = np.arange(int(dur * SR)) / SR
    if vib > 0:
        return np.sin(2 * np.pi * f * tt + vib * np.sin(2 * np.pi * vibf * tt))
    return np.sin(2 * np.pi * f * tt)


def gliss(f0, f1, dur, shape='exp'):
    n = int(dur * SR)
    tt = np.arange(n) / SR
    f = f0 * (f1 / f0) ** (tt / dur) if shape == 'exp' else f0 + (f1 - f0) * (tt / dur)
    return np.sin(2 * np.pi * np.cumsum(f) / SR)


def noise(dur, seed=0):
    return np.random.default_rng(seed).standard_normal(int(dur * SR))


def band(x, lo, hi, slope=2.0):
    """频域带通。3M 样本的 rfft 比手写 IIR 循环快两个数量级。"""
    n = x.shape[0]
    if n == 0:
        return x
    f = np.fft.rfftfreq(n, 1.0 / SR)
    m = np.ones_like(f)
    if lo > 0:
        m *= 1.0 / (1.0 + (lo / np.maximum(f, 1e-6)) ** slope)
    if hi > 0:
        m *= 1.0 / (1.0 + (f / hi) ** slope)
    return np.fft.irfft(np.fft.rfft(x) * m, n)


def place(buf, sig, t0, gain=1.0, pan=0.0):
    i = int(t0 * SR)
    if i >= buf.shape[0] or i < 0:
        return
    n = min(sig.shape[0], buf.shape[0] - i)
    th = (pan + 1.0) * 0.25 * np.pi          # 等功率声像，pan=0 时两耳各 1.0
    buf[i:i + n, 0] += sig[:n] * gain * np.cos(th) * np.sqrt(2.0)
    buf[i:i + n, 1] += sig[:n] * gain * np.sin(th) * np.sqrt(2.0)


def ping(buf, t0, f, dur=3.0, amp=0.2, partials=(1.0, 2.01, 3.02, 4.05), pan=0.0):
    """钟：基频 + 几个非整数倍泛音，衰减各不同。整数倍会像风琴，不像钟。"""
    n = int(dur * SR)
    tt = np.arange(n) / SR
    sig = np.zeros(n)
    for k, p in enumerate(partials):
        sig += (0.62 ** k) * np.sin(2 * np.pi * f * p * tt) * np.exp(-tt * (1.6 + k * 1.9))
    place(buf, sig * fade(n, 0.004, dur * 0.5), t0, amp, pan)


# ---------- 八幕 ----------

def build():
    n_total = int(TOTAL * SR)
    buf = np.zeros((n_total, 2), dtype=np.float64)

    # 幕一 0-7 虚空：几乎没有声音。极低频 drone 从无到有 + 两下心跳
    d = np.sin(2 * np.pi * 41.0 * np.arange(int(7.0 * SR)) / SR)
    d += 0.5 * np.sin(2 * np.pi * 61.5 * np.arange(int(7.0 * SR)) / SR)
    place(buf, d * fade(d.shape[0], 2.5, 0.4, 1.2), 0.0, 0.085)
    for t0 in (2.2, 4.6):
        beat = gliss(78.0, 34.0, 0.55)
        place(buf, beat * fade(beat.shape[0], 0.005, 0.50, 2.0), t0, 0.26)
    # 火种点燃前的一丝高频微光
    sh = band(noise(2.6, 11), 5200, 13000)
    place(buf, sh * fade(sh.shape[0], 1.4, 0.6), 4.4, 0.020, 0.25)

    # 幕二 7-15 爆胀：7.0 的冲击 + 上扫 + 冷却
    boom = gliss(120.0, 26.0, 2.4)
    place(buf, boom * fade(boom.shape[0], 0.004, 2.0, 2.2), 7.0, 0.62)
    burst = band(noise(3.2, 21), 120, 14000)
    place(buf, burst * fade(burst.shape[0], 0.004, 3.0, 2.4), 7.0, 0.30)
    # riser：噪声上扫，把张力推到幕三
    r = noise(6.0, 31)
    nr = r.shape[0]
    hi = np.linspace(400, 11000, nr) ** 1.0
    raise_sig = band(r, 300, 4000) * np.linspace(0.25, 1.6, nr) ** 2
    place(buf, raise_sig * fade(nr, 1.0, 0.2), 7.6, 0.11)
    del hi

    # 幕三 15-23 放晴：宽频嘶声，高频随雾散而消失
    m = noise(8.0, 41)
    nm = m.shape[0]
    lowf = band(m, 0, 700)
    highf = band(m, 700, 15000)
    hv = np.linspace(1.0, 0.0, nm) ** 1.3
    hiss = lowf * 0.55 + highf * hv
    place(buf, hiss * fade(nm, 2.0, 1.2), 15.0, 0.16)
    # 雾散时留一个高的、很轻的音，表示"光通了"
    place(buf, sine(1320.0, 4.0) * fade(int(4.0 * SR), 2.4, 1.4), 19.4, 0.030, 0.35)

    # 幕四 23-31 点燃：先低压，27.1 点火，30.4 明亮
    d2 = sine(36.5, 8.0, vib=0.35, vibf=3.1)
    place(buf, d2 * fade(int(8.0 * SR), 2.2, 1.0, 1.4), 23.0, 0.115)
    pre = band(noise(4.6, 51), 90, 900)
    place(buf, pre * fade(pre.shape[0], 2.0, 1.0), 23.0, 0.055)
    # 点燃：上升的谐波
    ign = gliss(96.0, 240.0, 3.3, shape='lin')
    place(buf, ign * fade(ign.shape[0], 2.6, 0.6, 2.0), 27.1, 0.085)
    ping(buf, 30.4, 330.0, 3.4, 0.13, pan=0.05)
    ping(buf, 30.4, 495.0, 3.0, 0.07, pan=-0.10)

    # 幕五 31-39 熔炉：一层层加入的和声，每层对应旁白里的一种元素
    for i, (f, t0) in enumerate([(110.0, 31.35), (164.8, 32.70), (220.0, 34.10), (329.6, 35.70)]):
        seg = sine(f, 8.0 - (t0 - 31.0), vib=0.20, vibf=4.3 + i * 0.7)
        place(buf, seg * fade(seg.shape[0], 1.6, 0.8, 1.5), t0, 0.075 - i * 0.008, (i - 1.5) * 0.30)

    # 幕六 39-47 超新星：坍缩 41.1 爆
    col = gliss(130.0, 44.0, 2.1, shape='lin')
    place(buf, col * fade(col.shape[0], 0.2, 0.05, 1.2), 39.0, 0.30)
    tight = band(noise(2.1, 61), 200, 2600)
    place(buf, tight * np.linspace(0.1, 1.5, tight.shape[0]) ** 2, 39.0, 0.09)
    # 爆：低频下坠 + 全频冲击 + 长尾
    place(buf, gliss(300.0, 22.0, 3.0) * fade(int(3.0 * SR), 0.003, 2.6, 2.2), 41.1, 0.72)
    blast = band(noise(4.5, 71), 60, 16000)
    place(buf, blast * fade(blast.shape[0], 0.003, 4.2, 2.6), 41.1, 0.40)
    tail = band(noise(5.0, 81), 200, 4200)
    place(buf, tail * fade(tail.shape[0], 1.2, 3.4, 1.6), 42.4, 0.13, -0.2)
    # 中子星：每秒 11 次的脉动，给"它没有死"留耳朵听得出的伏笔
    tt = np.arange(int(4.5 * SR)) / SR
    pulse = np.sin(2 * np.pi * 440.0 * tt) * (0.5 + 0.5 * np.sin(2 * np.pi * 11.0 * tt))
    place(buf, pulse * fade(int(4.5 * SR), 0.8, 2.2) * 0.35, 42.6, 0.030, 0.15)

    # 幕七 47-55 星尘：旋转的盘，50.4 太阳点燃
    spin = np.zeros(int(8.0 * SR))
    for k, f in enumerate((220.0, 293.7, 440.0)):
        s = sine(f, 8.0, vib=0.55, vibf=0.7 + k * 0.15)
        spin += s * fade(spin.shape[0], 2.2, 1.4, 1.4)
    place(buf, spin, 47.0, 0.042)
    ping(buf, 50.40, 550.0, 4.2, 0.15, pan=0.0)
    ping(buf, 50.42, 825.0, 3.6, 0.08, pan=0.22)
    ping(buf, 54.30, 660.0, 4.4, 0.11, pan=-0.15)

    # 幕八 55-64 你：只剩三颗钟和一床低频。这里必须空，前 55 秒已经说完了
    place(buf, sine(27.5, 9.0) * fade(int(9.0 * SR), 3.0, 4.0, 1.3), 55.0, 0.095)
    ping(buf, 56.60, 440.0, 5.0, 0.115, pan=-0.12)
    ping(buf, 59.20, 554.4, 4.6, 0.090, pan=0.16)
    ping(buf, 61.60, 659.3, 4.0, 0.070, pan=-0.06)
    return buf


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default='data/motion_out/film/score.wav')
    ap.add_argument('--peak', type=float, default=0.92)
    args = ap.parse_args()

    buf = build()

    # 去掉直流漂移，再整体归一化——峰值留 8% 余量给混流后用 AAC 编码
    buf -= buf.mean(axis=0)
    peak = np.max(np.abs(buf))
    buf *= args.peak / max(peak, 1e-9)
    # 首尾各 60ms 淡入淡出，防止爆音
    n = buf.shape[0]
    ramp = int(0.06 * SR)
    buf[:ramp] *= np.linspace(0.0, 1.0, ramp)[:, None]
    buf[-ramp:] *= np.linspace(1.0, 0.0, ramp)[:, None]

    pcm = np.clip(buf, -1.0, 1.0)
    pcm16 = (pcm * 32767.0).astype('<i2')
    with wave.open(args.out, 'wb') as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm16.tobytes())

    rms = float(np.sqrt(np.mean(pcm ** 2)))
    print(f'音轨 → {args.out}  {n / SR:.2f}s / {SR}Hz / 立体声  '
          f'峰值={peak * args.peak / max(peak, 1e-9):.3f} RMS={rms:.4f}')


if __name__ == '__main__':
    main()
