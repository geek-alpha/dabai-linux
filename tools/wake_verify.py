"""唤醒词引擎真机喂音验收：正例两次、负例一次，词可换。"""
import sys
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import wake_word  # noqa: E402


def load(p):
    w = wave.open(str(p))
    sr, ch = w.getframerate(), w.getnchannels()
    d = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        d = d.reshape(-1, ch).mean(axis=1)
    if sr != 16000:
        d = d[(np.arange(int(len(d) * 16000 / sr)) * sr) // 16000]
    return d


def run(word, cases):
    eng = wake_word.get_engine()
    eng.word = word or wake_word.DEFAULT_WORD
    print("word:", eng.word, "| phonemes:", eng.status()["phonemes"])
    for label, path in cases:
        eng.reset()
        d = load(ROOT / path)
        print(f"  {label:12s} {path}  dur={len(d)/16000:.2f}s  hit={eng.feed(d)!r}")
    st = eng.status()
    print("  status:", {k: st[k] for k in ("word", "hits", "error")})


CASES = [
    ("pos hello", "data/kws_probe/hello_dabai.wav"),
    ("pos hei", "data/kws_probe/hei_dabai.wav"),
    ("neg chatter", "data/kws_probe/chatter.wav"),
]

if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else "", CASES)
