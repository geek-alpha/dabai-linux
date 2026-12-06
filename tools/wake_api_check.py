"""唤醒词 HTTP 接口冒烟：状态 / 校验 / 切词 / 拒废词。"""
import json
import sys
import urllib.parse
import urllib.request

BASE = "http://127.0.0.1:8008"


def call(path, body=None):
    req = urllib.request.Request(
        BASE + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="GET" if body is None else "POST",
    )
    return json.loads(urllib.request.urlopen(req, timeout=30).read())


def main() -> int:
    fails = []
    st = call("/api/wake")
    print("GET  /api/wake        ", {k: st.get(k) for k in ("ok", "enabled", "available", "word", "hits", "error")})
    if not st.get("ok") or not st.get("available"):
        fails.append("引擎不可用: " + str(st.get("unavailable_reason") or st.get("error")))

    ok_word = call("/api/wake/check?word=" + urllib.parse.quote("嘿大白"))
    print("GET  /api/wake/check   ", ok_word)
    if not ok_word.get("ok"):
        fails.append("「嘿大白」被判念不出来")

    bad = call("/api/wake", {"word": "嘶嘶嘶嘶嘶"})
    print("POST 废词            ", bad)
    if bad.get("ok"):
        fails.append("废词没被拒")

    good = call("/api/wake", {"word": "嘿大白"})
    print("POST /api/wake        ", good)
    if not good.get("ok") or good.get("word") != "嘿大白":
        fails.append("切词失败")

    back = call("/api/wake", {"word": "你好大白"})
    print("POST 切回默认          ", back)
    if not back.get("ok"):
        fails.append("切回默认失败")

    print("----", "全部通过" if not fails else f"失败：{fails}")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
