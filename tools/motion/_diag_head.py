"""诊断：头部逐顶点变形到底有没有生效。纯球的话 y_max 应等于 r。"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bpy  # noqa: E402
import _bl_char as C  # noqa: E402

C.clear_scene()
P = dict(C.PROFILES["chen"])
hh = P["H"] / P["head_n"]
r = hh * 0.5
head = C.build_head(P, "chen", C.mat_solid("t", (0.8, 0.6, 0.5)))

me = head.data
ys = [v.co.y for v in me.vertices]
xs = [v.co.x for v in me.vertices]
zs = [v.co.z for v in me.vertices]
print(f"[d] head_h={hh:.4f} r={r:.4f} verts={len(me.vertices)}")
print(f"[d] bbox x=[{min(xs):.4f},{max(xs):.4f}] y=[{min(ys):.4f},{max(ys):.4f}] z=[{min(zs):.4f},{max(zs):.4f}]")
print(f"[d] 纯球应为 ±{r:.4f}；y_max 多出的量就是鼻尖凸出 = {max(ys) - r:.4f} m")

# 沿中线取最靠前的顶点，看 z 分布：鼻尖应在 z≈-0.02r，下巴在 -0.6r
mid = sorted([v.co for v in me.vertices if abs(v.co.x) < r * 0.05], key=lambda p: -p.y)[:6]
for p in mid:
    print(f"[d] 中线最前点 y={p.y:.4f} z={p.z:.4f}  (y/r={p.y / r:.3f}, z/r={p.z / r:.3f})")
