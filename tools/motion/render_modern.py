#!/usr/bin/env python3
"""《摩登时代 · 一个零件》全片一键出片：六幕 → 拼接 → 混音。

设计成一条命令跑完全程，是为了让「总耗时」变成可见的数字：
每一幕渲完都打一行带秒数的日志，瓶颈永远出现在日志里最慢的那一行。

  venv\\Scripts\\python.exe tools\\motion\\render_modern.py
  ... --crf 20 --preset medium --jobs 1
"""
import argparse
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
from render import render  # noqa: E402

SCENES = ["01_crowd", "02_clock", "03_assembly", "04_feeding", "05_gears", "06_spasm"]
OUTDIR = ROOT / "data" / "motion_out" / "modern"


def stamp(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--crf", type=int, default=20)
    ap.add_argument("--preset", default="medium")
    ap.add_argument("--imgfmt", default="jpeg", choices=["png", "jpeg"])
    ap.add_argument("--only", help="只渲这几幕（逗号分隔，如 01,05）")
    ap.add_argument("--no-mux", action="store_true", help="只渲不拼接混音")
    a = ap.parse_args()

    OUTDIR.mkdir(parents=True, exist_ok=True)
    want = SCENES
    if a.only:
        keys = [k.strip() for k in a.only.split(",")]
        want = [s for s in SCENES if any(s.startswith(k) for k in keys)]

    t_all = time.time()
    parts = []
    for name in want:
        scene = HERE / "scenes" / "modern" / f"{name}.html"
        if not scene.is_file():
            stamp(f"缺场景 {scene.name}，跳过")
            continue
        out = OUTDIR / f"{name}.mp4"
        stamp(f"START {name}")
        t0 = time.time()
        render(scene, out, crf=a.crf, preset=a.preset, imgfmt=a.imgfmt,
               quality=100, quiet=True)
        stamp(f"DONE  {name}  {time.time() - t0:.1f}s  {out.stat().st_size / 1e6:.1f}MB")
        parts.append(out)

    if a.no_mux or not parts:
        stamp(f"全部完成（仅渲染） 总耗时 {time.time() - t_all:.1f}s")
        return

    # 不能 -c copy：各幕是独立 x264 编码，SPS/PPS 与新实例都不一致，
    # concat demuxer 直接 copy 会在拼接点爆炸（Invalid NAL unit size）。
    # 用 concat filter 重编码一次，代价约 90 秒，换来一定能出片。
    video = OUTDIR / "_v.mp4"
    stamp(f"拼接中（{len(parts)} 幕，重编码）")
    ins = []
    for p in parts:
        ins += ["-i", str(p)]
    chain = "".join(f"[{i}:v]" for i in range(len(parts)))
    subprocess.run(["ffmpeg", "-y", "-v", "error", *ins,
                    "-filter_complex", f"{chain}concat=n={len(parts)}:v=1:a=0[v]",
                    "-map", "[v]", "-c:v", "libx264", "-crf", str(a.crf),
                    "-preset", a.preset, "-pix_fmt", "yuv420p", str(video)], check=True)

    audio = OUTDIR / "score.wav"
    final = OUTDIR / "MODERN_TIMES.mp4"
    if audio.is_file():
        stamp("混入音轨")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-i", str(audio),
                        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest",
                        "-movflags", "+faststart", str(final)], check=True)
    else:
        video.replace(final)

    dur = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "csv=p=0", str(final)],
                         capture_output=True, text=True).stdout.strip()
    stamp(f"成片 {final.name}  {dur}s  {final.stat().st_size / 1e6:.1f}MB  "
          f"总耗时 {time.time() - t_all:.1f}s")


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    main()
