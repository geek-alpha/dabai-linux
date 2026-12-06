#!/usr/bin/env python3
"""核验成片音轨相对源 WAV 的滞后（A/V 同步）。

为什么要单独验：脚步是按落脚帧算准了才写进 WAV 的，但 AAC 编码器自带
1024~2048 样本的编码延迟，mp4 封装没把它补偿掉的话，成片里就会整体晚
40ms 左右——差不多一帧，耳朵正好能听出"脚踩空了"。

用法：venv\\Scripts\\python.exe tools/motion/_avsync.py <mp4> <wav>
"""
import subprocess
import sys
import tempfile
import wave

import numpy as np

SR = 48000


def read_mono(path):
    with wave.open(path, 'rb') as w:
        ch = w.getnchannels()
        n = w.getnframes()
        x = np.frombuffer(w.readframes(n), dtype='<i2').astype(np.float64)
    return x.reshape(-1, ch).mean(axis=1)


def main():
    mp4, src = sys.argv[1], sys.argv[2]
    tmp = tempfile.mktemp(suffix='.wav')
    subprocess.run(['D:\\AI\\ffmpeg-master-latest-win64-gpl-shared\\bin\\ffmpeg.exe',
                    '-y', '-v', 'error', '-i', mp4, '-vn', '-ac', '1',
                    '-ar', str(SR), '-c:a', 'pcm_s16le', tmp], check=True)
    a = read_mono(tmp)
    b = read_mono(src)
    n = min(len(a), len(b))
    a, b = a[:n], b[:n]

    # 用包络做互相关：直接相关会被相位和编码噪声干扰
    ea = np.abs(a)
    eb = np.abs(b)
    k = 256
    ea = np.convolve(ea, np.ones(k) / k, mode='same')
    eb = np.convolve(eb, np.ones(k) / k, mode='same')
    ea -= ea.mean()
    eb -= eb.mean()
    size = 1 << int(np.ceil(np.log2(2 * n)))
    cc = np.fft.irfft(np.fft.rfft(ea, size) * np.conj(np.fft.rfft(eb, size)), size)
    lag = int(np.argmax(np.r_[cc[-SR:], cc[:SR]])) - SR
    print('AVSYNC lag=%d samples = %.1f ms  (%.2f 帧 @24fps)'
          % (lag, lag * 1000.0 / SR, lag * 24.0 / SR))
    print('AVSYNC peak_corr=%.3f' % float(cc.max() / (np.std(ea) * np.std(eb) * n)))
    ok = abs(lag) <= int(0.012 * SR)
    print('AVSYNC %s' % ('OK' if ok else 'DRIFT'))


if __name__ == '__main__':
    main()
