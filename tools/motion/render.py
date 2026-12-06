#!/usr/bin/env python3
"""HTML 场景 → MP4：确定性逐帧渲染。

不用录屏的原因：录屏依赖实时帧率，掉帧、字体加载抖动、合成顺序都会写进画面，
同一份场景两次跑出不同结果。这里把时间轴钉死——每帧先 seek 到精确时刻再截图，
产物只由场景 HTML 决定。

用法：
  venv\\Scripts\\python.exe tools/motion/render.py --scene tools/motion/scenes/demo.html
  ... --duration 12 --fps 60 --size 1920x1080 --audio bgm.mp3 --out data/motion_out/x.mp4

场景契约（都可选，缺省即最简场景）：
  <meta name="motion" content='{"duration":12,"fps":30,"size":"1920x1080"}'>
  window.__seek(ms)    自定义时间轴（GSAP 等）；不提供则统一 seek 所有 WAAPI/CSS 动画
  window.__waitFor()   异步就绪钩子（等图片/字体/接口数据）
"""
import argparse
import json
import re
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FFMPEG = "ffmpeg"

DEFAULT_SPEC = {"duration": 8.0, "fps": 30, "size": "1920x1080"}

# 帧号 → 毫秒。第 0 帧是 t=0，最后一帧是 (n-1)/fps，避免尾帧越过时长。
SEEK_JS = """(ms) => {
  if (typeof window.__seek === 'function') { window.__seek(ms); return 'custom'; }
  let n = 0;
  for (const a of document.getAnimations()) { a.pause(); a.currentTime = ms; n++; }
  return n;
}"""

PAUSE_JS = """() => { for (const a of document.getAnimations()) a.pause(); }"""

READY_JS = """async () => {
  await document.fonts.ready;
  if (window.__error) throw new Error('\u573a\u666f\u521d\u59cb\u5316\u5931\u8d25\uff1a' + window.__error);
  if (typeof window.__waitFor === 'function') await window.__waitFor();
  await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
  return document.getAnimations().length;
}"""

# 渲染器负责画布纪律：页面自己写 body 样式也不会带出边距和滚动条
CANVAS_JS = """
(() => {
  const css = 'html,body{margin:0;padding:0;height:100%;overflow:hidden!important;'
            + 'background:#000}*{-webkit-font-smoothing:antialiased}';
  const put = () => {
    const s = document.createElement('style');
    s.textContent = css;
    document.head ? document.head.appendChild(s) : document.documentElement.appendChild(s);
  };
  if (document.head) put(); else document.addEventListener('DOMContentLoaded', put);
})();
"""

CHROMIUM_ARGS = [
    "--force-color-profile=srgb",
    "--disable-lcd-text",       # 灰阶抗锯齿：次像素渲染进视频会变成彩边
    "--hide-scrollbars",
    "--font-render-hinting=none",
    "--disable-dev-shm-usage",
]

# headless Chromium 不给 gl 参数时走 SwiftShader 软渲染（实测 2411ms/帧），
# 显式指定 d3d11 才拿得到真显卡（实测 12ms/帧，快 197 倍）。
GPU_ARGS = ["--use-angle=d3d11", "--enable-gpu"]


class _MetaParser(HTMLParser):
    """只捞 <meta name="motion">。正则会被 content 里的引号坑掉，用解析器。"""

    def __init__(self):
        super().__init__()
        self.spec = None

    def handle_starttag(self, tag, attrs):
        if tag != "meta":
            return
        d = dict(attrs)
        if d.get("name") == "motion" and d.get("content"):
            try:
                self.spec = json.loads(d["content"])
            except json.JSONDecodeError:
                pass


def read_spec(scene: Path) -> dict:
    p = _MetaParser()
    p.feed(scene.read_text(encoding="utf-8", errors="replace"))
    spec = dict(DEFAULT_SPEC)
    if p.spec:
        spec.update({k: v for k, v in p.spec.items() if k in DEFAULT_SPEC})
    return spec


def parse_size(s) -> tuple[int, int]:
    if isinstance(s, (list, tuple)):
        return int(s[0]), int(s[1])
    m = re.fullmatch(r"\s*(\d+)\s*[x×*]\s*(\d+)\s*", str(s))
    if not m:
        raise ValueError(f"尺寸格式应为 WxH，收到 {s!r}")
    return int(m.group(1)), int(m.group(2))


def _launch(p, headless=True, gpu=True):
    """内置 chromium 优先，退到系统 Edge / Chrome（Windows 上常只有后者）。"""
    args = CHROMIUM_ARGS + (GPU_ARGS if gpu else [])
    last = None
    for kw in ({}, {"channel": "msedge"}, {"channel": "chrome"}):
        try:
            return p.chromium.launch(headless=headless, args=args, **kw)
        except Exception as e:  # noqa: BLE001 - 逐个候选试，最后统一报错
            last = e
    raise RuntimeError(f"找不到可用浏览器（chromium/msedge/chrome 都启动失败）：{last}")


def render(scene, out, duration=None, fps=None, size=None, audio=None,
           crf=18, preset="medium", limit=None, frames_dir=None, quiet=False,
           gpu=True, at=None, imgfmt="png", quality=100, headless=True):
    from playwright.sync_api import sync_playwright

    scene = Path(scene).resolve()
    out = Path(out).resolve()
    if not scene.is_file():
        raise FileNotFoundError(f"场景不存在：{scene}")

    spec = read_spec(scene)
    duration = float(duration if duration is not None else spec["duration"])
    fps = int(fps if fps is not None else spec["fps"])
    w, h = parse_size(size if size is not None else spec["size"])

    total = int(round(duration * fps))
    if total <= 0:
        raise ValueError(f"时长/帧率算出来是 {total} 帧，检查 --duration/--fps")

    # --at 从某个时刻开渲：验收中间镜头时不该被迫渲完前面所有帧
    start = int(round(float(at) * fps)) if at is not None else 0
    stop = total
    if limit:
        stop = min(total, start + int(limit))
    if start >= stop:
        raise ValueError(f"--at {at}s 超出片长 {duration}s")

    out.parent.mkdir(parents=True, exist_ok=True)
    silent = out if not audio else out.with_suffix(".video.mp4")
    log = (lambda *a: None) if quiet else (lambda *a: print(*a, flush=True))

    log(f"场景 {scene.name} → {w}x{h} @ {fps}fps, {stop - start} 帧 "
        f"({start / fps:.2f}s~{stop / fps:.2f}s / 全片 {total / fps:.2f}s)")

    fdir = Path(frames_dir).resolve() if frames_dir else None
    if fdir:
        fdir.mkdir(parents=True, exist_ok=True)

    cmd = [FFMPEG, "-y", "-v", "error",
           "-f", "image2pipe", "-framerate", str(fps), "-i", "-",
           "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
           "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(silent)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    try:
        with sync_playwright() as p:
            browser = _launch(p, gpu=gpu, headless=headless)
            ctx = browser.new_context(
                viewport={"width": w, "height": h},
                device_scale_factor=1,
                reduced_motion="no-preference",  # 否则隐藏动画会被禁掉
            )
            page = ctx.new_page()
            page_errors = []
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.on("console", lambda m: page_errors.append(m.text)
                    if m.type == "error" else None)
            page.add_init_script(CANVAS_JS)
            page.goto(scene.as_uri(), wait_until="load", timeout=60000)
            try:
                n_anim = page.evaluate(READY_JS)
            except Exception as e:
                raise RuntimeError(
                    "场景就绪失败：" + str(e)[:800]
                    + ("\n浏览器错误：\n" + "\n".join(page_errors[-8:]) if page_errors else "")
                ) from e
            if page_errors:
                log("⚠ 浏览器报错：\n  " + "\n  ".join(page_errors[-5:]))
            page.evaluate(PAUSE_JS)  # 先整体停住，之后每帧只推时间
            log(f"就绪：{n_anim} 条动画进入受控时间轴")

            step = max(1, (stop - start) // 10)
            for i in range(start, stop):
                t_ms = i * 1000.0 / fps
                page.evaluate(SEEK_JS, t_ms)
                # 截图编码是整条渲染链的唯一瓶颈：同一帧 PNG 要 1370ms，JPEG 只要 82ms，
                # 而 seek（含绘制）只有 4ms。黑白卡通几乎没有色阶，JPEG q=100 的误差看不出来。
                shot = page.screenshot(type=imgfmt, animations="allow", caret="hide",
                                       **({} if imgfmt == "png" else {"quality": quality}))
                if fdir:
                    (fdir / f"{i:05d}.png").write_bytes(shot)
                proc.stdin.write(shot)
                if i % step == 0 or i == stop - 1:
                    log(f"  {i + 1}/{stop} 帧 ({t_ms / 1000:.2f}s)")

            ctx.close()
            browser.close()
    except Exception:
        proc.kill()
        raise
    finally:
        try:
            proc.stdin.close()
        except Exception:  # noqa: BLE001 - 进程可能已死
            pass

    stderr = proc.stderr.read().decode("utf-8", "replace")
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"ffmpeg 编码失败 (rc={rc})：\n{stderr[-2000:]}")

    if audio:
        audio = Path(audio).resolve()
        mux = subprocess.run(
            [FFMPEG, "-y", "-v", "error", "-i", str(silent), "-i", str(audio),
             "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
             "-shortest", "-movflags", "+faststart", str(out)],
            capture_output=True)
        if mux.returncode != 0:
            raise RuntimeError(f"混音失败：\n{mux.stderr.decode('utf-8', 'replace')[-2000:]}")
        silent.unlink(missing_ok=True)

    size_mb = out.stat().st_size / 1024 / 1024
    log(f"完成 → {out}  ({size_mb:.1f} MB)")
    return {"out": str(out), "frames": stop - start, "fps": fps, "size": f"{w}x{h}",
            "duration": (stop - start) / fps}


def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description="HTML 场景 → MP4（确定性逐帧）")
    ap.add_argument("--scene", help="场景 html（可带 meta name=motion 自描述规格）")
    ap.add_argument("--init", metavar="NAME",
                    help="从 demo 复制一份场景骨架到 scenes/NAME.html，然后退出")
    ap.add_argument("--out", default=None, help="输出 mp4（默认 data/motion_out/<场景名>.mp4）")
    ap.add_argument("--duration", type=float, help="覆盖时长（秒）")
    ap.add_argument("--fps", type=int, help="覆盖帧率")
    ap.add_argument("--size", help="覆盖尺寸，如 1920x1080")
    ap.add_argument("--audio", help="音轨文件，最后混流")
    ap.add_argument("--crf", type=int, default=18, help="x264 质量，越小越好（默认 18）")
    ap.add_argument("--preset", default="medium", help="x264 preset")
    ap.add_argument("--limit", type=int, help="只渲染 N 帧（试片用）")
    ap.add_argument("--at", type=float, metavar="SEC",
                    help="从第 SEC 秒开渲（验收镜头中段画面用）")
    ap.add_argument("--frames-dir", help="同时把每帧 PNG 存到这个目录（排错用）")
    ap.add_argument("--no-gpu", action="store_true",
                    help="强制软渲染（默认走硬件 GPU，没有可用显卡时才需要）")
    ap.add_argument("--imgfmt", choices=["png", "jpeg"], default="png",
                    help="截图编码：jpeg 快 17 倍（推荐），png 无损但每帧 1.4 秒")
    ap.add_argument("--quality", type=int, default=100, help="jpeg 质量（默认 100）")
    ap.add_argument("--headful", action="store_true",
                    help="有头模式：截图链路快一倍，但会弹浏览器窗口")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    if args.init:
        src = Path(__file__).parent / "scenes" / "demo.html"
        dst = Path(__file__).parent / "scenes" / f"{args.init}.html"
        if dst.exists():
            sys.exit(f"已存在，换个名字：{dst}")
        dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
        print(f"场景骨架 → {dst}\n改完文案直接跑：--scene {dst}")
        return
    if not args.scene:
        ap.error("要么给 --scene 渲染，要么给 --init 建新场景")

    scene = Path(args.scene)
    out = args.out or (ROOT / "data" / "motion_out" / f"{scene.stem}.mp4")
    render(scene, out, duration=args.duration, fps=args.fps, size=args.size,
           audio=args.audio, crf=args.crf, preset=args.preset, limit=args.limit,
           frames_dir=args.frames_dir, quiet=args.quiet, gpu=not args.no_gpu,
           at=args.at, imgfmt=args.imgfmt, quality=args.quality,
           headless=not args.headful)


if __name__ == "__main__":
    main()
