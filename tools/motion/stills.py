#!/usr/bin/env python3
"""一次启动浏览器，把场景在多个时刻的静帧全吐出来。

渲染一帧要 0.5 秒，但每次启动浏览器要 2 秒；调镜头时来回跑十几次，
启动开销比渲染还贵。这个工具把 N 个时刻压进一次会话。

用法：
  venv\\Scripts\\python.exe tools/motion/stills.py tools/motion/scenes/s02_awakening.html 0.8 2.5 4.5
  ... --out data/motion_out/stills --size 1920x1080
"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from render import (CANVAS_JS, PAUSE_JS, READY_JS, SEEK_JS, _launch,  # noqa: E402
                    parse_size, read_spec)


def grab(scene: Path, times, out_dir: Path, size=None, gpu=True):
    from playwright.sync_api import sync_playwright

    spec = read_spec(scene)
    w, h = parse_size(size if size else spec["size"])
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []

    with sync_playwright() as p:
        browser = _launch(p, gpu=gpu)
        ctx = browser.new_context(viewport={"width": w, "height": h},
                                  device_scale_factor=1,
                                  reduced_motion="no-preference")
        page = ctx.new_page()
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))
        page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
        page.add_init_script(CANVAS_JS)
        page.goto(scene.resolve().as_uri(), wait_until="load", timeout=60000)
        try:
            page.evaluate(READY_JS)
        except Exception as e:
            raise RuntimeError("场景就绪失败：" + str(e)[:600]
                               + ("\n" + "\n".join(errs[-6:]) if errs else "")) from e
        if errs:
            print("⚠ 浏览器报错：\n  " + "\n  ".join(errs[-5:]))
        page.evaluate(PAUSE_JS)

        for t in times:
            page.evaluate(SEEK_JS, float(t) * 1000.0)
            shot = page.screenshot(type="png", animations="allow", caret="hide")
            dst = out_dir / f"{scene.stem}_t{float(t):05.2f}.png"
            dst.write_bytes(shot)
            paths.append(dst)
            print(f"  {t:>5.2f}s → {dst.name}")
        ctx.close()
        browser.close()
    return paths


def main():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description="多时刻静帧（单次浏览器会话）")
    ap.add_argument("scene")
    ap.add_argument("times", nargs="+", type=float)
    ap.add_argument("--out", default="data/motion_out/stills")
    ap.add_argument("--size")
    ap.add_argument("--no-gpu", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    grab(Path(a.scene), a.times, Path(a.out), a.size, gpu=not a.no_gpu)
    print(f"完成，{len(a.times)} 帧 / {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
