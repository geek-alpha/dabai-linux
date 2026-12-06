"""量头部尺寸，供帽子参数化用。"""
import bmesh
import bpy

body = next(o for o in bpy.data.objects if o.type == "MESH" and o.name.startswith("m_as"))
GI = {vg.name: vg.index for vg in body.vertex_groups}
gi = GI["head"]
mw = body.matrix_world

bm = bmesh.new()
bm.from_mesh(body.data)
dv = bm.verts.layers.deform.active
pts = []
for v in bm.verts:
    if sum(w for i, w in v[dv].items() if i == gi) > 0.9:
        pts.append(mw @ v.co)
xs = [p.x for p in pts]
ys = [p.y for p in pts]
zs = [p.z for p in pts]
print(f"[HEAD] n={len(pts)}")
print(f"  x {min(xs):.4f}..{max(xs):.4f} w={max(xs)-min(xs):.4f}")
print(f"  y {min(ys):.4f}..{max(ys):.4f} d={max(ys)-min(ys):.4f}")
print(f"  z {min(zs):.4f}..{max(zs):.4f} h={max(zs)-min(zs):.4f}")
print(f"  cx={(min(xs)+max(xs))/2:.4f} cy={(min(ys)+max(ys))/2:.4f}")

# 各高度的横截面宽度，用来定发际线/帽口
for frac in (0.70, 0.78, 0.85, 0.90, 0.95, 0.99):
    zc = min(zs) + (max(zs) - min(zs)) * frac
    band = [p for p in pts if abs(p.z - zc) < 0.008]
    if band:
        bx = [p.x for p in band]
        by = [p.y for p in band]
        print(f"  z={zc:.3f} n={len(band):4d} xw={max(bx)-min(bx):.4f} yd={max(by)-min(by):.4f}")
bm.free()
