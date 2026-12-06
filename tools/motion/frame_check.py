#!/usr/bin/env python3
"""分析渲染出的帧：亮度分布、结构丰富度、帧间运动、是否有色彩。

黑屏、纯噪声、过曝、全灰雾这四种失败在数值上长得都不一样，分开测。
"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image


def stats(p: Path) -> dict:
    im = Image.open(p).convert("RGB")
    a = np.asarray(im, dtype=np.float32) / 255.0
    lum = 0.2126 * a[..., 0] + 0.7152 * a[..., 1] + 0.0722 * a[..., 2]

    # 拉普拉斯方差：有结构才有高频，纯色/纯噪声都低但方向不同
    k = lum[1:-1, 1:-1] * 4 - lum[:-2, 1:-1] - lum[2:, 1:-1] - lum[1:-1, :-2] - lum[1:-1, 2:]
    lap_var = float(k.var())

    # 饱和度：判断是不是退化成灰阶了
    mx = a.max(axis=2)
    mn = a.min(axis=2)
    sat = np.where(mx > 1e-4, (mx - mn) / np.maximum(mx, 1e-4), 0.0)

    # 高光占比：HDR 过曝时会大量贴 1.0
    blown = float((lum > 0.985).mean())
    dark = float((lum < 0.01).mean())

    return {
        "name": p.name,
        "mean": round(float(lum.mean()), 4),
        "p50": round(float(np.percentile(lum, 50)), 4),
        "p90": round(float(np.percentile(lum, 90)), 4),
        "p99": round(float(np.percentile(lum, 99)), 4),
        "max": round(float(lum.max()), 4),
        "lap_var": round(lap_var, 6),
        "sat_mean": round(float(sat[lum > 0.02].mean() if (lum > 0.02).any() else 0), 4),
        "blown_ratio": round(blown, 5),
        "dark_ratio": round(dark, 4),
    }


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    d = Path(sys.argv[1] if len(sys.argv) > 1 else "data/motion_out/_s01chk")
    files = sorted(d.glob("*.png"))
    if not files:
        sys.exit(f"没有 PNG：{d}")

    rows, arrs = [], []
    for f in files:
        rows.append(stats(f))
        arrs.append(np.asarray(Image.open(f).convert("RGB"), dtype=np.float32) / 255.0)

    for r in rows:
        print(f"{r['name']}  亮度 mean={r['mean']:.4f} p50={r['p50']:.3f} p90={r['p90']:.3f} "
              f"p99={r['p99']:.3f} max={r['max']:.3f} | "
              f"结构 lap_var={r['lap_var']:.6f} | 饱和={r['sat_mean']:.3f} | "
              f"过曝={r['blown_ratio']*100:.2f}% 死黑={r['dark_ratio']*100:.1f}%")

    if len(arrs) > 1:
        for i in range(1, len(arrs)):
            diff = np.abs(arrs[i] - arrs[i - 1])
            print(f"帧 {i-1}→{i} 变化：{float(diff.mean())*100:.3f}% 像素均值，"
                  f"最大 {float(diff.max())*100:.1f}%")
    # 同名帧再渲一次是否一致，由外部比较；这里只报内容特征
    verdict = []
    r0 = rows[0]
    if r0["mean"] < 0.005:
        verdict.append("⚠ 画面几乎是黑的（mean<0.005）")
    if r0["lap_var"] < 1e-5:
        verdict.append("⚠ 几乎没有结构（可能只有纯色）")
    if r0["blown_ratio"] > 0.15:
        verdict.append("⚠ 大面积过曝（>15% 像素贴白）")
    if r0["dark_ratio"] > 0.9:
        verdict.append("⚠ 90% 以上是死黑")
    if r0["sat_mean"] < 0.03:
        verdict.append("⚠ 退化成灰阶")
    print("判定：" + ("；".join(verdict) if verdict else "✅ 有亮度层次、有结构、有色彩"))


if __name__ == "__main__":
    main()
