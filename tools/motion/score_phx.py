#!/usr/bin/env python3
"""PHX 短片音轨：脚步踩真实落脚帧 + 环境床 + 90BPM 配乐。纯 numpy 合成，零外部素材。

脚步为什么必须从 Blender 导出、不能按步速推：X_walk 实测只有 24 帧一个循环、
X_run 只有 18 帧，成片里分别循环 4.3 / 3 次。用「1.65 m/s ÷ 24fps」去算落脚时刻，
误差会累加到两三帧，人耳就听得出脚没踩在地上。phx_film.py -- bakeonly 把 toe 骨骼
逐帧世界 z 写成 phx_foot.json，这里按「z 落回地面相位的第一帧」判落脚点。

用法：
  venv\\Scripts\\python.exe tools/motion/score_phx.py
"""
import argparse
import json
import wave

import numpy as np

SR = 48000
BPM = 90.0
BEAT = 60.0 / BPM          # 90BPM → 一拍 0.6667s = 整 16 帧，正好落在帧上
BAR = BEAT * 4.0
GROUND = 0.012             # 与 phx_film.measure_step 的落脚判据同口径（米）
FOOT_ACTS = ('X_walk', 'X_run', 'M_SambaDance')
FOOT_GAIN = {'X_walk': 0.62, 'X_run': 0.92, 'M_SambaDance': 0.50}


# ---------- 基础工具 ----------

def bp(x, lo, hi, sr=SR):
    """FFT 带通。时域逐样本滤波在 numpy 里太慢，频域一刀切又快又准。"""
    n = len(x)
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(n, 1.0 / sr)
    return np.fft.irfft(X * ((f >= lo) & (f <= hi)), n)


def place(mix, x, at, gain=1.0, pan=0.0):
    """按等功率声像把一段单声道素材叠到混音里。pan=-1 全左、+1 全右。"""
    i = int(round(at * SR))
    if i < 0:
        x = x[-i:]
        i = 0
    n = mix.shape[1]
    if i >= n or len(x) == 0:
        return
    x = x[:n - i]
    th = (pan + 1.0) * np.pi / 4.0
    mix[0, i:i + len(x)] += x * gain * np.cos(th)
    mix[1, i:i + len(x)] += x * gain * np.sin(th)


def fade_head(x, sec=0.0035):
    """起始几个样本必须压到零，否则每一下都是咔哒声。"""
    k = min(int(sec * SR), len(x))
    if k > 1:
        x[:k] *= np.linspace(0.0, 1.0, k)
    return x


# ---------- 音色 ----------

def kick(amp=0.85):
    t = np.arange(int(0.30 * SR)) / SR
    f = 45.0 + 75.0 * np.exp(-t * 32.0)
    x = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 9.0)
    return fade_head(x) * amp


def snare(seed=0, amp=0.42):
    t = np.arange(int(0.18 * SR)) / SR
    nz = bp(np.random.default_rng(seed).standard_normal(len(t)), 900.0, 6500.0)
    body = np.sin(2 * np.pi * 190.0 * t) * np.exp(-t * 26.0)
    return fade_head(nz * np.exp(-t * 22.0) * 0.8 + body * 0.5) * amp


def hat(seed=0, amp=0.15, dur=0.05):
    t = np.arange(int(dur * SR)) / SR
    nz = bp(np.random.default_rng(seed).standard_normal(len(t)), 7000.0, 15000.0)
    return fade_head(nz * np.exp(-t * 60.0), 0.001) * amp


def bass(f, dur, amp=0.40):
    t = np.arange(int(dur * SR)) / SR
    x = (np.sin(2 * np.pi * f * t) + 0.28 * np.sin(4 * np.pi * f * t)
         + 0.10 * np.sin(6 * np.pi * f * t))
    return fade_head(x * np.exp(-t * 2.2) * amp, 0.012)


def pad(freqs, dur, amp=0.26, att=0.30, rel=0.55):
    """每个泛音轻微失谐：纯正弦叠起来太像风琴，失谐拍频才有空气感。"""
    t = np.arange(int(dur * SR)) / SR
    x = np.zeros(len(t))
    for k, f in enumerate(freqs):
        det = 1.0 + 0.0025 * np.sin(2 * np.pi * (0.11 + 0.03 * k) * t + k)
        x += np.sin(2 * np.pi * f * t * det + 0.7 * k)
    e = np.ones(len(t))
    na = min(int(att * SR), len(t))
    nr = min(int(rel * SR), len(t))
    e[:na] = np.linspace(0.0, 1.0, na) ** 1.5
    e[len(t) - nr:] *= np.linspace(1.0, 0.0, nr) ** 1.5
    return x / len(freqs) * e * amp


def footstep(seed=0, amp=0.6, weight=1.0):
    """脚掌落地：鞋底擦地的高频 + 体重压下的低频冲击。

    两个成分必须同时起、低频衰减更慢——只有高频像拍手，只有低频像鼓。
    """
    t = np.arange(int(0.20 * SR)) / SR
    rng = np.random.default_rng(seed)
    grit = bp(rng.standard_normal(len(t)), 250.0, 3200.0) * np.exp(-t * 34.0)
    f = 55.0 + 45.0 * np.exp(-t * 26.0)
    thump = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 17.0)
    return fade_head(grit * 0.75 * weight + thump * 0.65) * amp


def surdo(amp=0.40):
    """桑巴低音鼓：比 kick 松、尾巴长，撑住整段的底盘。"""
    t = np.arange(int(0.35 * SR)) / SR
    f = 58.0 + 30.0 * np.exp(-t * 20.0)
    return fade_head(np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 8.0)) * amp


def agogo(f=1020.0, amp=0.13):
    t = np.arange(int(0.18 * SR)) / SR
    x = np.sin(2 * np.pi * f * t) + 0.5 * np.sin(2 * np.pi * f * 1.5 * t)
    return fade_head(x * np.exp(-t * 28.0), 0.001) * amp


def shaker(seed=0, amp=0.085):
    t = np.arange(int(0.06 * SR)) / SR
    nz = bp(np.random.default_rng(seed).standard_normal(len(t)), 5000.0, 12000.0)
    return fade_head(nz * np.exp(-t * 70.0), 0.001) * amp


def swell(dur, amp=0.10, seed=3):
    """剪辑点前的推气：能量在终点最大，听起来是「被推向下一个镜头」。"""
    t = np.arange(int(dur * SR)) / SR
    nz = np.random.default_rng(seed).standard_normal(len(t))
    p = t / max(dur, 1e-6)
    x = bp(nz, 300.0, 1200.0) * (1.0 - p) + bp(nz, 1200.0, 6000.0) * p
    return x * p ** 2 * amp


def ambience(n, seed=11):
    """户外院子：低频轰隆 + 空气声，两条错开呼吸的慢包络。"""
    rng = np.random.default_rng(seed)
    brown = np.cumsum(rng.standard_normal(n))
    brown -= brown.mean()
    brown /= np.max(np.abs(brown)) + 1e-9
    brown = bp(brown, 30.0, 260.0)
    air = bp(rng.standard_normal(n), 1800.0, 9000.0)
    t = np.arange(n) / SR
    swell_ = 0.72 + 0.28 * np.sin(2 * np.pi * 0.13 * t + 1.2)
    return brown * 0.30 * swell_ + air * 0.030 * (1.4 - swell_)


# ---------- 落脚点与分镜 ----------

def load_foot(path):
    with open(path, encoding='utf-8') as f:
        d = json.load(f)
    fps = float(d['fps'])
    shots = [(s['f0'], s['f1'], s['act']) for s in d['shots']]
    return d, fps, shots


def find_steps(d, fps):
    """判落脚：toe 世界 z 回到「贴地相位」的第一帧就是脚踩下去的那一帧。

    阈值取本镜头内该脚 z 的最小值 +12mm，和 phx_film.measure_step 同一口径，
    所以落脚帧和测步速时认的落脚帧是同一批。
    """
    out = []
    for sh in d['foot']:
        act = sh['act']
        if act not in FOOT_ACTS:
            continue
        z = np.asarray(sh['z'], dtype=float)
        f0 = sh['f0']
        for bi, bn in enumerate(sh['bones']):
            col = z[:, bi]
            mask = col <= col.min() + GROUND
            # i==0 一律跳过：镜头切进来时脚往往已经踩在地上，那不是一次落脚
            for i in range(1, len(col)):
                if not mask[i] or mask[i - 1]:
                    continue
                out.append(((f0 + i - 1) / fps,
                            -0.35 if 'Left' in bn else 0.35, act))
    out.sort()
    # 同一只脚 120ms 内只算一次：逐帧 z 在阈値附近抖动会重复登计
    keep = []
    for tm, pan, act in out:
        if any(k[1] == pan and tm - k[0] < 0.12 for k in keep[-4:]):
            continue
        keep.append((tm, pan, act))
    return keep


# ---------- 编曲 ----------

PROG = [[220.00, 261.63, 329.63],    # Am  A3 C4 E4
        [174.61, 220.00, 261.63],    # F   F3 A3 C4
        [261.63, 329.63, 392.00],    # C   C4 E4 G4
        [196.00, 246.94, 293.66]]    # G   G3 B3 D4
ROOT = [110.00, 87.31, 130.81, 98.00]  # A2 F2 C3 G2


def build(dur, steps, cuts):
    n = int(round(dur * SR))
    mix = np.zeros((2, n))

    # 环境床：左右两条独立噪声。单声道复制会听出「中间一坨」的假立体。
    mix[0] += ambience(n, 11)
    mix[1] += ambience(n, 12)

    for tm, pan, act in steps:
        place(mix, footstep(int(tm * 1000) % 997), tm,
              gain=FOOT_GAIN[act], pan=pan)

    # 每个硬切前一记推气：让切点有「被推过去」的感觉，而不是硬跳
    for t_cut in cuts[1:]:
        place(mix, swell(0.30, 0.075, seed=int(t_cut * 10) % 90 + 3), t_cut - 0.30)

    t_walk, t_run, t_dance = cuts[2], cuts[5], cuts[6]

    # ---- 开场：低频落地 + Am 长音铺到走路镜头 ----
    place(mix, kick(0.50), 0.0)
    place(mix, pad(PROG[0], t_walk + 0.25, amp=0.30, att=1.4, rel=0.6), 0.0)

    # ---- 走路段：90BPM 律动进来 ----
    bar, b = 0, t_walk
    while b < t_run - 1e-6:
        i = bar % 4
        place(mix, pad(PROG[i], BAR * 1.12, amp=0.17, att=0.10, rel=0.45), b)
        place(mix, bass(ROOT[i], BEAT * 1.6, 0.34), b)
        place(mix, bass(ROOT[i], BEAT * 0.8, 0.24), b + BEAT * 2.5)
        place(mix, kick(0.80), b)
        place(mix, kick(0.60), b + BEAT * 2.0)
        place(mix, kick(0.46), b + BEAT * 3.5)
        place(mix, snare(bar), b + BEAT)
        place(mix, snare(bar + 50), b + BEAT * 3.0)
        for h in range(8):
            place(mix, hat(bar * 8 + h, 0.13 if h % 2 == 0 else 0.075),
                  b + h * BEAT * 0.5)
        bar += 1
        b += BAR

    # ---- 跑步段：踩点加密到十六分，气声推起来 ----
    b, k = t_run, 0
    while b < t_dance - 1e-6:
        place(mix, kick(0.88), b)
        for h in range(4):
            place(mix, hat(int(b * 100) + h, 0.075), b + h * BEAT * 0.25)
        if k % 2 == 0:
            place(mix, snare(70 + k, 0.46), b + BEAT * 0.5)
        place(mix, bass(ROOT[0], BEAT * 0.45, 0.30), b)
        b += BEAT
        k += 1
    place(mix, swell(t_dance - t_run, 0.18, seed=9), t_run)

    # ---- 舞蹈段：桑巴。surdo 撑 1/3 拍，agogo 切分，shaker 十六分 ----
    bar, b = 0, t_dance
    while b < dur - 0.35:
        i = 2 + (bar % 2)
        place(mix, pad(PROG[i], BAR * 0.95, amp=0.23, att=0.06, rel=0.35), b)
        place(mix, surdo(0.52), b)
        place(mix, surdo(0.34), b + BEAT * 2.0)
        place(mix, kick(0.55), b + BEAT * 1.0)
        place(mix, kick(0.50), b + BEAT * 3.0)
        place(mix, snare(90 + bar, 0.28), b + BEAT * 1.0)
        place(mix, snare(95 + bar, 0.28), b + BEAT * 3.0)
        for pos, f in ((0.75, 1360.0), (1.5, 1020.0), (2.75, 1360.0),
                       (3.25, 1020.0)):
            place(mix, agogo(f, 0.115), b + BEAT * pos)
        for h in range(16):
            place(mix, shaker(bar * 16 + h, 0.115 if h % 4 == 0 else 0.082),
                  b + h * BEAT * 0.25)
        for pos in (0.0, 0.75, 1.5, 2.0, 2.75, 3.5):
            place(mix, bass(ROOT[i], BEAT * 0.42, 0.30), b + BEAT * pos)
        bar += 1
        b += BAR

    # ---- 收尾：最后一记落在稳压上，然后收干净 ----
    place(mix, surdo(0.55), dur - 0.55)
    place(mix, pad(PROG[0], 0.75, amp=0.28, att=0.02, rel=0.55), dur - 0.60)

    nr = min(int(0.40 * SR), n)
    mix[:, n - nr:] *= np.linspace(1.0, 0.0, nr) ** 1.2
    return mix


def write_wav(path, x):
    pcm = (np.clip(x, -1.0, 1.0).T * 32767.0).astype('<i2')
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--foot', default=r'D:\AI\dabai\data\motion_out\phx_foot.json')
    ap.add_argument('--out', default=r'D:\AI\dabai\data\motion_out\phx_score.wav')
    a = ap.parse_args()

    d, fps, shots = load_foot(a.foot)
    dur = d['frames'] / fps
    cuts = [(f0 - 1) / fps for (f0, _f1, _act) in shots]
    steps = find_steps(d, fps)
    print('FOOT_STEPS', len(steps),
          ' '.join('%.3f%s' % (s[0], 'R' if s[2] == 'X_run' else '.') for s in steps))
    print('CUTS', ' '.join('%.3f' % c for c in cuts), 'dur=%.4f' % dur)

    mix = build(dur, steps, cuts)
    mix /= max(float(np.max(np.abs(mix))), 1e-9)
    mix = np.tanh(mix * 1.10)
    mix /= max(float(np.max(np.abs(mix))), 1e-9)
    mix *= 10 ** (-1.5 / 20.0)

    write_wav(a.out, mix)
    pk = 20 * np.log10(max(float(np.max(np.abs(mix))), 1e-9))
    rms = 20 * np.log10(max(float(np.sqrt(np.mean(mix ** 2))), 1e-9))
    # 分段电平：确认「安静开场 → 律动 → 高潮」真做出来了，而不是整片一条平线
    for nm, s0, s1 in (('intro', 0.0, cuts[2]), ('walk', cuts[2], cuts[3]),
                       ('agree', cuts[3], cuts[4]), ('head', cuts[4], cuts[5]),
                       ('run', cuts[5], cuts[6]), ('dance', cuts[6], dur)):
        seg = mix[:, int(s0 * SR):int(s1 * SR)]
        print('SECTION %-6s %5.2f-%5.2f  %5.1f dBFS'
              % (nm, s0, s1, 20 * np.log10(
                  max(float(np.sqrt(np.mean(seg ** 2))), 1e-9))))
    print('AUDIO_OK %s  dur=%.4fs  peak=%.1f dBFS  rms=%.1f dBFS'
          % (a.out, len(mix[0]) / SR, pk, rms))


if __name__ == '__main__':
    main()
