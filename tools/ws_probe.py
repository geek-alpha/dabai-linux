import asyncio, json, ssl, sys

import websockets


async def main():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    url = "wss://127.0.0.1:8008/ws"
    try:
        async with websockets.connect(url, ssl=ctx, open_timeout=10) as ws:
            print("OPEN ok", flush=True)
            await ws.send(json.dumps({"type": "set_user", "user_id": "pocketvr"}))
            await asyncio.sleep(0.3)
            await ws.send(json.dumps({"type": "text", "content": "你好，在吗"}))
            print("SENT", flush=True)
            n_audio = 0
            got_end = False
            idle = 0
            for _ in range(300):
                try:
                    m = await asyncio.wait_for(ws.recv(), 10)
                    idle = 0
                except asyncio.TimeoutError:
                    idle += 1
                    print("idle", idle, "audio_chunks=", n_audio, flush=True)
                    if idle >= 12:
                        break
                    continue
                s = m if isinstance(m, str) else m.decode("utf-8", "replace")
                try:
                    j = json.loads(s)
                    t = j.get("type")
                    if t == "audio_chunk":
                        n_audio += 1
                        continue
                    print("RX", t, str(j.get("text") or j.get("full_text") or "")[:60], flush=True)
                    if t == "audio_end":
                        got_end = True
                        break
                except Exception:
                    print("RX-RAW", s[:120], flush=True)
            print("SUMMARY audio_chunks=", n_audio, "audio_end=", got_end, flush=True)
    except Exception as e:
        print("FAIL", type(e).__name__, e, flush=True)
        return 1
    return 0


sys.exit(asyncio.run(main()))
