"""探针：头部顶点归属（骨骼权重）+ 侧脸轮廓，为雕刻变形定坐标。

用法：blender -b data/motion_assets/mb_male_dress.blend -P tools/motion/_mb_sculpt_probe.py
"""
import bpy
from mathutils import Vector

body = next(o for o in bpy.data.objects if o.type == "MESH" and o.name.startswith("m_as"))
mw = body.matrix_world
me = body.data
print("[V]", len(me.vertices), "verts")

# 有哪些顶点组（骨骼）
vn = [g.name for g in body.vertex_groups]
print("[VG] total", len(vn))
for key in ("head", "jaw", "neck", "eye", "nose", "lip", "chin", "cheek", "ear", "brow", "hand"):
    hit = [n for n in vn if key in n.lower()]
    print("[VG]", key, "->", hit[:8])

# 头部顶点：head 组权重 > 0.5
def group_idx(name):
    g = body.vertex_groups.get(name)
    return g.index if g else -1


gi = group_idx("head")
if gi < 0:
    cand = [g for g in body.vertex_groups if "head" in g.name.lower()]
    gi = cand[0].index if cand else -1
print("[HEAD] group index", gi)

head_v = []
for v in me.vertices:
    w = 0.0
    for ge in v.groups:
        if ge.group == gi:
            w = ge.weight
            break
    if w > 0.5:
        head_v.append(v.index)
zs = [(mw @ me.vertices[i].co).z for i in head_v]
ys = [(mw @ me.vertices[i].co).y for i in head_v]
print(f"[HEAD] n={len(head_v)} z={min(zs):.4f}..{max(zs):.4f} y={min(ys):.4f}..{max(ys):.4f}")

# 侧脸轮廓：把头部按 z 分 18 层，每层取最前(y最小)的点
if head_v:
    z0, z1 = min(zs), max(zs)
    N = 18
    print("[PROFILE] z_pct  z      y_front   x_at_front")
    for k in range(N):
        lo = z0 + (z1 - z0) * k / N
        hi = z0 + (z1 - z0) * (k + 1) / N
        sl = [i for i in head_v if lo <= (mw @ me.vertices[i].co).z < hi]
        if not sl:
            continue
        best = min(sl, key=lambda i: (mw @ me.vertices[i].co).y)
        w = mw @ me.vertices[best].co
        print(f"[PROFILE] {k/N:.2f}  {w.z:.4f}  {w.y:.4f}  {w.x:.4f}  n={len(sl)}")

# 鼻尖：头部里 y 最小的 20 个点（限制在脸中下部）
midz = [i for i in head_v if 1.60 < (mw @ me.vertices[i].co).z < 1.72]
print("[NOSE] midz count", len(midz))
if midz:
    front = sorted(midz, key=lambda i: (mw @ me.vertices[i].co).y)[:20]
    for i in front[:6]:
        w = mw @ me.vertices[i].co
        print(f"[NOSE] v{i} ({w.x:.4f},{w.y:.4f},{w.z:.4f})")

# 全脸 y 最前的点（鼻尖）
allf = min(head_v, key=lambda i: (mw @ me.vertices[i].co).y)
w = mw @ me.vertices[allf].co
print(f"[TIP] nose tip v{allf} ({w.x:.4f},{w.y:.4f},{w.z:.4f})")

# 眼睛中心：眼材质顶点
EYE_IDX = {2, 3, 4, 5}
ev = {v for p in me.polygons if p.material_index in EYE_IDX for v in p.vertices}
print("[EYE] verts", len(ev))
for tag, sl in (("L", [i for i in ev if (mw @ me.vertices[i].co).x > 0]),
                ("R", [i for i in ev if (mw @ me.vertices[i].co).x <= 0])):
    if not sl:
        continue
    c = Vector((0, 0, 0))
    for i in sl:
        c += mw @ me.vertices[i].co
    c /= len(sl)
    xs = [abs((mw @ me.vertices[i].co).x) for i in sl]
    print(f"[EYE] {tag} c=({c.x:.4f},{c.y:.4f},{c.z:.4f}) r_x~{max(xs)-min(xs):.4f}")

# 骨骼位置（头/颈/下巴）
arm = next(o for o in bpy.data.objects if o.type == "ARMATURE")
for b in arm.data.bones:
    if any(k in b.name.lower() for k in ("head", "neck", "jaw", "eye", "lip", "chin", "brow")):
        h = arm.matrix_world @ b.head_local
        t = arm.matrix_world @ b.tail_local
        print(f"[BONE] {b.name:24s} head=({h.x:.3f},{h.y:.3f},{h.z:.3f}) tail=({t.x:.3f},{t.y:.3f},{t.z:.3f})")

# 手指骨骼
fingers = [b.name for b in arm.data.bones if any(k in b.name.lower() for k in ("finger", "thumb", "index", "pinky", "middle", "ring"))]
print("[FINGER] n=", len(fingers), fingers[:12])
print("[DONE]")
