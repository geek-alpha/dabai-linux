"""本机唤醒词：sherpa-onnx 的 KWS 模型在电脑上听，声音由浏览器按 16k 单声道 PCM 喂进来。

模型和手机端同一个（3M 中英双语 zipformer），常驻跑只占一个核的零头，
声音不出本机。唤醒词来自角色卡片，先转带调拼音、再按 tokens.txt 校验收成音素串
——KWS 不认识汉字，它只认这张表里有的音素。

词串在 create_stream 里传，所以换唤醒词只重建 stream，不重载模型。
"""
from __future__ import annotations

import os
import threading
from pathlib import Path

import numpy as np

DEFAULT_MODEL_DIR = Path(
    r"D:\AI\pocketvr-native\models\kws\sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20"
)
ENCODER = "encoder-epoch-13-avg-2-chunk-8-left-64.int8.onnx"
DECODER = "decoder-epoch-13-avg-2-chunk-8-left-64.onnx"
JOINER = "joiner-epoch-13-avg-2-chunk-8-left-64.int8.onnx"

DEFAULT_WORD = "大白"
SAMPLE_RATE = 16000
MAX_SYLLABLES = 8
THRESHOLD = 0.25
# 喂入块上限：一次 accept_waveform 塞整段会让 is_ready 永不成立、命中永远出不来
# （实测 1.5s 整段灌进去 hits=[]，按 800/1600 分块立刻命中）。0.1s 一块最稳。
FEED_CHUNK = 1600

# 声母表：两字母的排前面，切音节时靠这个顺序做最长匹配
_INITIALS = (
    "zh", "ch", "sh",
    "b", "p", "m", "f", "d", "t", "n", "l", "g", "k", "h",
    "j", "q", "x", "r", "z", "c", "s", "y", "w",
)


def model_dir() -> Path:
    return Path(os.environ.get("DABAI_KWS_MODEL") or DEFAULT_MODEL_DIR)


def _tokens() -> set:
    p = model_dir() / "tokens.txt"
    try:
        return {ln.split(" ")[0] for ln in p.read_text("utf-8").splitlines() if ln.strip()}
    except Exception:
        return set()


def _split_syllable(syl: str, tokens: set):
    """一个带调音节切成 KWS 认识的音素；切不出来返 None。"""
    if syl in tokens:
        return [syl]
    for ini in _INITIALS:
        if len(syl) > len(ini) and syl.startswith(ini):
            rest = syl[len(ini):]
            if rest in tokens and ini in tokens:
                return [ini, rest]
    return None


def word_to_keywords(word: str, tokens: set | None = None):
    """中文唤醒词 → KWS 的 keywords 行（音素串 + @显示名）。返回 (行|None, 原因)。"""
    word = (word or "").strip()
    if not word:
        return None, "唤醒词是空的"
    tokens = tokens if tokens is not None else _tokens()
    if not tokens:
        return None, "找不到 KWS 模型的 tokens.txt"
    try:
        from pypinyin import Style, lazy_pinyin
    except Exception:
        return None, "没装 pypinyin，装一下才能把中文切成拼音"
    syls = [s for s in lazy_pinyin(word, style=Style.TONE, errors="ignore") if s]
    if not syls:
        return None, "唤醒词里没有可识别的中文"
    if len(syls) > MAX_SYLLABLES:
        return None, f"唤醒词太长（{len(syls)} 个音节，最多 {MAX_SYLLABLES}）"
    parts = []
    for s in syls:
        got = _split_syllable(s, tokens)
        if not got:
            return None, f"模型不认「{s}」这个音，换个词试试"
        parts.extend(got)
    return " ".join(parts) + " @" + word, ""


class WakeEngine:
    """一个常驻的 KWS。feed() 线程安全，命中返回唤醒词原文。"""

    def __init__(self, word: str = DEFAULT_WORD):
        self._lock = threading.RLock()
        self._spotter = None
        self._stream = None
        self._tokens = set()
        self._word = ""
        self._line = ""
        self._err = ""
        self._hits = 0
        self.word = word or DEFAULT_WORD

    # ---------- 模型 ----------
    def available(self):
        d = model_dir()
        for name in (ENCODER, DECODER, JOINER, "tokens.txt"):
            if not (d / name).exists():
                return False, f"KWS 模型缺文件：{d / name}"
        try:
            import sherpa_onnx  # noqa: F401
        except Exception as e:
            return False, f"没装 sherpa-onnx：{e}"
        return True, ""

    @staticmethod
    def _keywords_file(line: str) -> Path:
        """keywords_file 必须真实存在，而且它里面的词会**一直生效**（不只是占位）。

        实测：换成「嘿大白」后「你好大白」照样能唤醒，因为文件里还写着它。
        所以每次建 spotter 前都把文件改写成当前词，让文件与 create_stream 的词一致。
        """
        import tempfile

        f = Path(tempfile.gettempdir()) / "dabai_kws_bootstrap.txt"
        f.write_text(line + "\n", "utf-8")
        return f

    def _ensure(self) -> bool:
        if self._spotter is not None and self._stream is not None:
            return True
        ok, why = self.available()
        if not ok:
            self._err = why
            return False
        try:
            import sherpa_onnx

            d = model_dir()
            self._tokens = _tokens()
            line, why = word_to_keywords(self._word, self._tokens)
            if not line:
                # 卡片写的词模型念不出来：退回默认词，原因留着给人看
                self._err = why
                line, why = word_to_keywords(DEFAULT_WORD, self._tokens)
                if not line:
                    self._err = why
                    return False
                self._word = DEFAULT_WORD
            self._line = line
            # keywords_file 绝不能传空串：native 层会直接 abort（手机端踩过同一个坑）
            kf = self._keywords_file(line)
            self._spotter = sherpa_onnx.KeywordSpotter(
                tokens=str(d / "tokens.txt"),
                encoder=str(d / ENCODER),
                decoder=str(d / DECODER),
                joiner=str(d / JOINER),
                keywords_file=str(kf),
                num_threads=2,
                sample_rate=SAMPLE_RATE,
                feature_dim=80,
                max_active_paths=4,
                keywords_score=1.0,
                keywords_threshold=THRESHOLD,
                num_trailing_blanks=1,
                provider="cpu",
            )
            self._stream = self._spotter.create_stream(keywords=line)
            self._err = ""
            return True
        except Exception as e:
            self._err = f"KWS 起不来：{e}"
            self._spotter = None
            self._stream = None
            return False

    # ---------- 对外 ----------
    @property
    def word(self) -> str:
        return self._word

    @word.setter
    def word(self, value: str):
        value = (value or "").strip() or DEFAULT_WORD
        with self._lock:
            self._word = value
            self._line = ""
            self._err = ""
            if self._spotter is not None:
                # 旧词会跟着旧 spotter 一起留在内存里，只能整个重建
                self._spotter = None
                self._stream = None
                self._ensure()

    def reset(self):
        """丢掉当前半句的识别状态（唤醒成功 / 这段不听）"""
        with self._lock:
            if self._spotter is not None and self._stream is not None:
                try:
                    self._spotter.reset_stream(self._stream)
                except Exception:
                    self._stream = None

    def feed(self, samples):
        """喂一段 16k float32 单声道样本；听到唤醒词返回词，否则 None。"""
        if samples is None or len(samples) == 0:
            return None
        with self._lock:
            if not self._ensure() or self._stream is None:
                return None
            try:
                arr = np.asarray(samples, dtype=np.float32)
                for i in range(0, len(arr), FEED_CHUNK):
                    self._stream.accept_waveform(SAMPLE_RATE, arr[i:i + FEED_CHUNK])
                    while self._spotter.is_ready(self._stream):
                        self._spotter.decode_stream(self._stream)
                    hit = self._spotter.get_result(self._stream)
                    if hit:
                        self._hits += 1
                        self._spotter.reset_stream(self._stream)
                        return str(hit)
            except Exception as e:
                self._err = f"KWS 解码出错：{e}"
                self._stream = None
            return None

    def status(self) -> dict:
        return {
            "word": self._word,
            "phonemes": self._line,
            "hits": self._hits,
            "error": self._err,
            "model_dir": str(model_dir()),
        }


_engine: WakeEngine | None = None


def get_engine() -> WakeEngine:
    global _engine
    if _engine is None:
        _engine = WakeEngine()
    return _engine
