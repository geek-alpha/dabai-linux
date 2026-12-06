#!/usr/bin/env python3
"""《摩登时代 · 一个零件》全片音轨：纯 numpy 加法合成，零外部素材。

默片的配乐不是背景，是解说员：画面不敢说破的话由钢琴替它说。
所以这里按幕分段写，每个剪辑点都要有对应的重音——

  幕1 0-11.5    脚步 + 稀疏钢琴，远处一声汽笛
  幕2 11.5-22.5 钟表滴答压成节拍，机械咔嗒，越走越紧
  幕3 22.5-37.5 传送带的规律咔嗒，然后同一拍子被催快、催散
  幕4 37.5-51.5 滑稽的木琴 + 液压声，故障时变尖叫
  幕5 51.5-62.5 低频碾压，金属尖叫，火星噼啪
  幕6 62.5-75.5 街上空荡的单音钢琴，最后一声钟

用法：
  venv\\Scripts\\python.exe tools/motion/score_modern.py --out data/motion_out/modern/score.wav
"""
import argparse
import wave

import numpy as np

SR = 48000
TOTAL = 75.5

# 幕起点（与场景 duration 一致）
CUT = [0.0, 11.5, 22.5, 37.5, 51.5, 62.5, 75.5]


# ---------- 基础音色 ----------

def piano(f, dur, amp=0.4, decay=4.2):
    """钢琴：基频 + 逐级更快衰减的泛音。衰减速度差是它听起来像琴而不是像笛的关键。"""
    n = int(dur * SR)
    if n <= 0:
        return np.zeros(1)
    t = np.arange(n) / SR
    x = np.sin(2 * np.pi * f * t)
    x += 0.40 * np.sin(2 * np.pi * f * 2.0 * t + 0.3) * np.exp(-t * 6.5)
    x += 0.20 * np.sin(2 * np.pi * f * 3.0 * t + 1.1) * np.exp(-t * 9.0)
    x += 0.09 * np.sin(2 * np.pi * f * 4.02 * t + 2.0) * np.exp(-t * 12.0)
    return x * np.exp(-t * decay) * amp


def click(amp=0.30, dur=0.035, tone=2600):
    n = int(dur * SR)
    t = np.arange(n) / SR
    x = np.random.randn(n) * np.exp(-t * 190)
    x += 0.6 * np.sin(2 * np.pi * tone * t) * np.exp(-t * 240)
    return x * amp


def thud(f=68, dur=0.30, amp=0.55):
    n = int(dur * SR)
    t = np.arange(n) / SR
    x = np.sin(2 * np.pi * f * t * np.exp(-t * 2.2))
    return x * np.exp(-t * 9) * amp


def rumble(dur, amp=0.5, f=44):
    """低频碾压：噪声 + 正弦，做两级一阶低通把高频磨掉。"""
    n = int(dur * SR)
    t = np.arange(n) / SR
    x = np.sin(2 * np.pi * f * t) * (0.62 + 0.38 * np.sin(2 * np.pi * 2.7 * t))
    x += np.random.randn(n) * 0.55
    for _ in range(2):
        x = np.convolve(x, np.ones(24) / 24, mode="same")
    env = np.minimum(1, t * 6) * np.minimum(1, (dur - t) * 4)
    return x * env * amp


def hiss(dur, amp=0.2, lo=0.0, hi=1.0):
    n = int(dur * SR)
    x = np.random.randn(n)
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(n, 1 / SR)
    m = np.ones_like(f)
    if lo > 0:
        m *= 1 / (1 + (lo / np.maximum(f, 1)) ** 4)
    if hi < SR / 2:
        m *= 1 / (1 + (f / max(hi, 1)) ** 4)
    x = np.fft.irfft(X * m, n)
    env = np.minimum(1, np.arange(n) / SR * 5) * np.minimum(1, (dur - np.arange(n) / SR) * 3)
    return x * env * amp


def whistle(dur, amp=0.14, f0=210, f1=150):
    n = int(dur * SR)
    t = np.arange(n) / SR
    f = f0 + (f1 - f0) * (t / dur)
    ph = 2 * np.pi * np.cumsum(f) / SR
    x = np.sin(ph) + 0.3 * np.sin(2 * ph)
    env = np.minimum(1, t * 2.5) * np.minimum(1, (dur - t) * 2.0)
    return x * env * amp


def bell(f, dur=1.6, amp=0.35):
    n = int(dur * SR)
    t = np.arange(n) / SR
    x = np.sin(2 * np.pi * f * t) + 0.5 * np.sin(2 * np.pi * f * 2.76 * t) * np.exp(-t * 3)
    x += 0.25 * np.sin(2 * np.pi * f * 5.4 * t) * np.exp(-t * 6)
    return x * np.exp(-t * 2.0) * amp


# ---------- 合成 ----------

def build():
    n_total = int(TOTAL * SR)
    L = np.zeros(n_total + SR * 2)
    R = np.zeros(n_total + SR * 2)

    def put(x, at, pan=0.0, gain=1.0):
        """pan: -1 左 / +1 右。按等功率分配，避免中间声像发虚。"""
        i = int(at * SR)
        if i < 0 or i >= len(L):
            return
        m = min(len(x), len(L) - i)
        gl = gain * np.sqrt((1 - pan) / 2)
        gr = gain * np.sqrt((1 + pan) / 2)
        L[i:i + m] += x[:m] * gl
        R[i:i + m] += x[:m] * gr

    # ===== 幕1 排队进城（0 - 11.5）=====
    # 脚步：整段最稳定的声音，因为这是全片唯一还在"按人的节奏"走的一段
    t = 0.5
    while t < 10.8:
        put(thud(74, 0.22, 0.30), t, pan=-0.25)
        t += 0.615
    # 稀疏钢琴：一个不肯落地的动机
    for i, (at, f) in enumerate([(1.4, 196.0), (3.1, 233.1), (4.9, 196.0),
                                 (6.6, 174.6), (8.3, 233.1), (9.9, 196.0)]):
        put(piano(f, 2.2, 0.22), at, pan=-0.15)
        put(piano(f * 1.5, 1.8, 0.11), at + 0.06, pan=0.2)
    # 远处汽笛：工业城的天亮
    put(whistle(3.4, 0.10), 2.2, pan=0.5)
    put(hiss(11.0, 0.035, lo=300, hi=6000), 0.0, pan=0.0)

    # ===== 幕2 打卡钟（11.5 - 22.5）=====
    # 滴答先是四分音符，后半段变成八分——时间在收紧
    tt = CUT[1] + 0.8
    step = 0.52
    while tt < CUT[2] - 0.4:
        prog = (tt - CUT[1]) / 11.0
        put(click(0.26, 0.03, 3100), tt, pan=-0.45)
        put(click(0.20, 0.03, 2500), tt + step * 0.5, pan=0.45)
        step = 0.52 - 0.26 * max(0.0, prog - 0.35)
        tt += step
    # 低音踏板：一条压在所有滴答下的持续音
    put(rumble(10.6, 0.20, 55), CUT[1], pan=0.0)
    for i, f in enumerate([146.8, 174.6, 196.0, 174.6, 146.8]):
        put(piano(f, 1.6, 0.26), CUT[1] + 1.2 + i * 1.9, pan=0.1)
    put(thud(52, 0.5, 0.45), CUT[2] - 0.55, pan=0.0)

    # ===== 幕3 流水线（22.5 - 37.5）=====
    # 咔嗒跟着带子的速度走：先把 bandPos 的节奏抄一遍
    base = CUT[2] + 1.3
    tt = base
    gap = 0.42
    while tt < CUT[3] - 0.2:
        lt = tt - base
        if lt < 6:
            gap = 0.42
        else:
            gap = max(0.085, 0.42 - (lt - 6) * 0.075)
        put(click(0.30, 0.028, 2100 + int(600 * min(1, lt / 9))), tt, pan=-0.35)
        put(click(0.16, 0.022, 3400), tt + gap * 0.5, pan=0.4)
        tt += gap
    # 带子底噪：从平稳到失控
    put(hiss(7.0, 0.05, lo=180, hi=4200), base, pan=0.0)
    put(hiss(9.0, 0.11, lo=240, hi=5200), base + 6.0, pan=0.0)
    # 齿轮咬合的重音
    for at, a in [(base + 1.2, 0.30), (base + 4.4, 0.34), (base + 7.6, 0.44), (base + 9.8, 0.52)]:
        put(thud(58, 0.34, a), at, pan=-0.1)
    # 工人的抽搐：短促的木琴式上行，越到后面越乱
    for i in range(26):
        at = base + 8.2 + i * 0.19
        if at > CUT[3] - 0.3:
            break
        f = 420 + (i * 137) % 520
        put(piano(f, 0.34, 0.16, decay=9), at, pan=0.35 * np.sin(i * 1.7))
    put(thud(44, 0.8, 0.55), CUT[3] - 1.0, pan=0.0)

    # ===== 幕4 喂饭机（37.5 - 51.5）=====
    base = CUT[3] + 1.2
    # 转盘每转 1/4 圈来一次滑稽的三连音
    tt = base
    k = 0
    while tt < CUT[4] - 0.4:
        spin = (tt - base) * 0.85 if (tt - base) < 8 else 6.8 + (tt - base - 8) ** 2 * 1.65
        put(piano(392.0 * (1 + (k % 4) * 0.25), 0.5, 0.20, decay=7), tt, pan=0.3 * np.cos(k * 0.9))
        gap = 0.52 if (tt - base) < 8 else max(0.06, 0.52 - (tt - base - 8) * 0.09)
        tt += gap
        k += 1
    # 液压/马达
    put(rumble(9.2, 0.26, 62), base, pan=0.0)
    # 故障：尖叫 + 失速
    put(whistle(2.6, 0.13, 720, 1080), base + 9.4, pan=-0.3)
    put(whistle(2.2, 0.11, 1080, 420), base + 10.4, pan=0.35)
    put(hiss(3.0, 0.13, lo=600, hi=7000), base + 9.6, pan=0.0)
    # 老板的鼓掌：干、短、慢半拍
    for i in range(7):
        at = base + 0.9 + i * 0.83
        if at > CUT[4] - 0.3:
            break
        put(click(0.20, 0.04, 1500), at, pan=0.6)
        put(click(0.17, 0.04, 1700), at + 0.075, pan=0.6)
    put(thud(46, 0.7, 0.42), CUT[4] - 0.7, pan=0.0)

    # ===== 幕5 齿轮（51.5 - 62.5）=====
    base = CUT[4] + 1.3
    put(rumble(10.4, 0.46, 38), base, pan=0.0)
    # 齿轮每咬一齿一次低频，转速 0.78rad/s、22 齿
    tt = base
    while tt < CUT[5] - 0.3:
        put(thud(50, 0.26, 0.30), tt, pan=0.15 * np.sin(tt * 3))
        tt += 6.2832 / 22 / 0.78
    # 金属尖叫与被碾的重音
    put(whistle(3.2, 0.10, 380, 900), base + 1.6, pan=-0.4)
    put(thud(40, 0.9, 0.60), base + 2.6, pan=0.0)
    put(thud(36, 1.1, 0.55), base + 3.5, pan=0.0)
    # 火星：一串极短的金属点
    for i in range(34):
        at = base + 1.2 + i * 0.11
        if at > base + 4.6:
            break
        put(click(0.13, 0.02, 4200 + (i * 311) % 2600), at, pan=-0.7 + (i % 7) * 0.2)
    # 被吐出来：一声闷响加弹簧
    put(thud(64, 0.6, 0.5), base + 4.9, pan=0.1)
    put(piano(196.0, 1.4, 0.16, decay=5), base + 5.2, pan=0.2)
    put(thud(42, 0.8, 0.4), CUT[5] - 0.6, pan=0.0)

    # ===== 幕6 痉挛（62.5 - 75.5）=====
    base = CUT[5] + 1.2
    # 街上空荡：脚步留下，钢琴只剩单音
    for i, (at, f) in enumerate([(0.4, 196.0), (2.4, 174.6), (4.3, 196.0),
                                 (6.2, 146.8), (8.0, 174.6), (9.8, 130.8)]):
        put(piano(f, 2.6, 0.20, decay=2.6), base + at, pan=-0.2)
    tt = base + 0.3
    while tt < base + 9.6:
        put(thud(72, 0.20, 0.22), tt, pan=0.3)
        tt += 0.60
    # 抽搐：几下不规律的高音点缀
    for i, at in enumerate([1.9, 3.05, 3.4, 5.2, 5.55, 5.9, 7.2]):
        put(piano(523.0 + (i * 173) % 400, 0.28, 0.13, decay=11), base + at, pan=0.5)
    # 警察：低音加重，脚步变沉
    for i in range(5):
        at = base + 6.8 + i * 0.58
        put(thud(52, 0.34, 0.34), at, pan=-0.5)
    # 收场：一声钟，然后只剩空气
    put(bell(174.6, 3.4, 0.30), base + 10.0, pan=0.0)
    put(hiss(3.0, 0.05, lo=200, hi=5000), base + 10.2, pan=0.0)

    # ---- 母带处理 ----
    x = np.stack([L[:n_total], R[:n_total]], axis=1)

    # 整体淡入淡出
    n = len(x)
    fi = int(0.35 * SR)
    fo = int(1.5 * SR)
    x[:fi] *= np.linspace(0, 1, fi)[:, None]
    x[-fo:] *= np.linspace(1, 0, fo)[:, None]

    # 软限幅：默片音轨本来就带轻微失真，但不能削平
    peak = np.max(np.abs(x))
    x = x / max(peak, 1e-6) * 1.25
    x = np.tanh(x)

    # 归一化到 -1.5dB
    x = x / np.max(np.abs(x)) * 0.84
    return x


def write_wav(path, x):
    pcm = (np.clip(x, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/motion_out/modern/score.wav")
    args = ap.parse_args()

    from pathlib import Path
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    x = build()
    write_wav(out, x)

    dur = len(x) / SR
    peak = float(np.max(np.abs(x)))
    rms = float(np.sqrt(np.mean(x ** 2)))
    print(f"音轨 → {out}  {dur:.2f}s / {SR}Hz / 立体声  峰值={peak:.3f} RMS={rms:.4f}")

    # 逐幕 RMS：整片有声不等于每一幕都有声，静默的一幕要在交付前被发现
    for i in range(len(CUT) - 1):
        a, b = int(CUT[i] * SR), int(CUT[i + 1] * SR)
        seg = x[a:b]
        print(f"  幕{i + 1} {CUT[i]:5.1f}-{CUT[i + 1]:5.1f}s  RMS={np.sqrt(np.mean(seg ** 2)):.4f}")


if __name__ == "__main__":
    main()
