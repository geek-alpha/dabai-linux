#!/usr/bin/env python3
"""定位渲染慢的根因：同一个场景，分别测「启动开销」和「单帧成本」。

headless Chromium 不给 gl 参数会掉进 SwiftShader 软渲染，
所以这里把 GPU 是否真的生效也一起打出来（读 WebGL renderer 字符串）。
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from render import CANVAS_JS, PAUSE_JS, READY_JS, SEEK_JS, _launch, parse_size, read_spec  # noqa: E402

GPU_JS = """
() => {
  const c = document.createElement('canvas');
  const gl = c.getContext('webgl2') || c.getContext('webgl');
  if (!gl) return 'NO_WEBGL';
  const d = gl.getExtension('WEBGL_debug_renderer_info');
  return d ? gl.getParameter(d.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER);
}"""


def bench(scene: Path, mode: str, frames: int = 10, gpu: bool = True):
    from playwright.sync_api import sync_playwright

    spec = read_spec(scene)
    w, h = parse_size(spec["size"])
    fps = int(spec["fps"])
    t0 = time.time()
    with sync_playwright() as p:
        browser = _launch(p, headless=(mode != "headful"), gpu=gpu)
        ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=1,
                                  reduced_motion="no-preference")
        page = ctx.new_page()
        page.add_init_script(CANVAS_JS)
        page.goto(scene.resolve().as_uri(), wait_until="load", timeout=60000)
        gl = page.evaluate(GPU_JS)
        page.evaluate(READY_JS)
        page.evaluate(PAUSE_JS)
        t_boot = time.time() - t0

        page.evaluate(SEEK_JS, 0.0)
        page.screenshot(type="png")          # 预热一帧，把首帧的字体/路径缓存摊掉
        t_seek = t_shot = 0.0
        for i in range(frames):
            a = time.time()
            page.evaluate(SEEK_JS, i * 1000.0 / fps)
            b = time.time()
            page.screenshot(type="png", animations="allow", caret="hide")
            c = time.time()
            t_seek += b - a
            t_shot += c - b
        per = (t_seek + t_shot) / frames
        # 同一帧再截一次 jpeg：照片编码和 PNG 的差价就是编码开销
        page.evaluate(SEEK_JS, 0.0)
        t_j = time.time()
        for i in range(frames):
            page.screenshot(type="jpeg", quality=95, animations="allow", caret="hide")
        per_j = (time.time() - t_j) / frames
        # 只 seek 不截图：纯绘制 + 往返成本
        t_o = time.time()
        for i in range(frames):
            page.evaluate(SEEK_JS, i * 1000.0 / fps)
        per_o = (time.time() - t_o) / frames
        ctx.close()
        browser.close()
    print(f"[{mode:>8} gpu={gpu}] 启动={t_boot:>5.2f}s  单帧={per * 1000:>7.1f}ms "
          f"(seek={per_o * 1000:.0f} + 截图={(per - per_o) * 1000:.0f}，jpeg={per_j * 1000:.0f})  "
          f"GL={gl}", flush=True)
    return per


if __name__ == "__main__":
    scene = Path(sys.argv[1] if len(sys.argv) > 1 else
                 "tools/motion/scenes/modern/01_crowd.html")
    if not scene.is_file():
        scene = Path(__file__).parent / "scenes/modern/01_crowd.html"
    for mode, gpu in (("headless", True), ("headful", True)):
        try:
            bench(scene, mode, gpu=gpu)
        except Exception as e:  # noqa: BLE001
            print(f"[{mode}] 失败：{str(e)[:300]}", flush=True)
