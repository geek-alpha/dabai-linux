"""本地 Ollama 模型预热 / 保活。

为什么需要这层：Ollama 默认空闲 5 分钟就把权重卸出显存（`/api/ps` 清空），下次开口要先花
30~65 秒把 26.9B 权重读回来，用户看到的就是「点了没反应」。而 OpenAI 兼容层 `/v1` 不认
keep_alive 参数，只有原生 `/api` 才能设——所以这里绕到原生接口打一个空 prompt 请求。

实测（Ollama 0.40.19，2026-11-29）：空 prompt + keep_alive=30m 返回 done_reason="load"、
耗时 40.9s 完成加载；此后走 `/v1` 的请求不传 keep_alive 也把 expires_at 继续按 30 分钟往后推
（18:48:22 → 18:48:42 之后的 30 分钟），不会掉回默认 5 分钟。
"""
from __future__ import annotations

import json
import threading
import time
import urllib.request
from typing import Optional
from urllib.parse import urlparse

DEFAULT_KEEP_ALIVE = "30m"
LOAD_TIMEOUT = 300.0          # 首次把 27GB 权重读进显存可能在 40~120s，留足余量
_THROTTLE_SEC = 90.0          # 同一 (地址, 模型) 的重复预热节流，防前端连点
_last: dict = {}
_lock = threading.Lock()


def is_local_ollama(provider: Optional[dict]) -> bool:
    """该供应商是否需要预热（Ollama 本地；局域网 Ollama 同样适用）。"""
    if not isinstance(provider, dict):
        return False
    base = str(provider.get("base_url") or "").strip().lower()
    if not base:
        return False
    if str(provider.get("kind") or "").strip() == "ollama":
        return True
    return ":11434" in base


def _root(base_url: str) -> str:
    """把 OpenAI 兼容地址（.../v1）还原成 Ollama 服务根地址。"""
    base = str(base_url or "").strip().rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    try:
        u = urlparse(base)
        if not u.scheme or not u.netloc:
            return ""
        return f"{u.scheme}://{u.netloc}"
    except Exception:
        return ""


def warm(base_url: str, model: str, keep_alive: str = DEFAULT_KEEP_ALIVE,
         timeout: float = LOAD_TIMEOUT) -> dict:
    """把一个 Ollama 模型读进显存并设定保活时长。返回 {ok, ms, model, loaded, error}。"""
    root = _root(base_url)
    model = str(model or "").strip()
    if not root or not model:
        return {"ok": False, "error": "缺少 base_url 或 model", "model": model}
    body = json.dumps({
        "model": model,
        "prompt": "",
        "keep_alive": str(keep_alive or DEFAULT_KEEP_ALIVE),
        "stream": False,
    }).encode("utf-8")
    req = urllib.request.Request(
        root + "/api/generate", data=body,
        headers={"Content-Type": "application/json"}, method="POST")
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8") or "{}")
        ms = int((time.perf_counter() - t0) * 1000)
        return {"ok": True, "ms": ms, "model": model,
                "loaded": data.get("done_reason") or "", "keep_alive": keep_alive}
    except Exception as e:
        return {"ok": False, "model": model, "keep_alive": keep_alive,
                "ms": int((time.perf_counter() - t0) * 1000), "error": f"{type(e).__name__}: {e}"}


def loaded_models(base_url: str, timeout: float = 10.0) -> list:
    """查该 Ollama 当前驻留显存的模型（名字 / 过期时间 / 显存占用）。"""
    root = _root(base_url)
    if not root:
        return []
    try:
        with urllib.request.urlopen(root + "/api/ps", timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8") or "{}")
        return [{"name": m.get("name"), "expires_at": m.get("expires_at"),
                 "size_vram": m.get("size_vram")} for m in (data.get("models") or [])]
    except Exception:
        return []


def is_loaded(base_url: str, model: str) -> bool:
    name = str(model or "").strip()
    return any((m.get("name") or "") == name for m in loaded_models(base_url))


def warm_in_background(provider_or_base, model: str = "", keep_alive: str = DEFAULT_KEEP_ALIVE,
                       force: bool = False) -> bool:
    """后台线程预热，立刻返回。同一目标 90s 内重复调用被节流（force 可越过）。"""
    if isinstance(provider_or_base, dict):
        provider = provider_or_base
        if not is_local_ollama(provider):
            return False
        base = str(provider.get("base_url") or "")
        model = model or str(provider.get("default_model") or "")
    else:
        base = str(provider_or_base or "")
        provider = {"base_url": base, "kind": "ollama"}
        if not is_local_ollama(provider):
            return False
    model = str(model or "").strip()
    if not base or not model:
        return False
    key = (_root(base), model)
    now = time.time()
    with _lock:
        if not force and now - float(_last.get(key) or 0) < _THROTTLE_SEC:
            return False
        _last[key] = now

    def _run():
        res = warm(base, model, keep_alive=keep_alive)
        try:
            import logging
            lg = logging.getLogger("local_warm")
            if res.get("ok"):
                lg.info("[LocalWarm] %s 已驻留显存 %dms（keep_alive=%s, %s）",
                        model, res.get("ms", 0), keep_alive, res.get("loaded"))
            else:
                lg.warning("[LocalWarm] %s 预热失败：%s", model, res.get("error"))
        except Exception:
            pass

    threading.Thread(target=_run, name="local-warm", daemon=True).start()
    return True
