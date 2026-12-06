"""诊断 body 的 transform 与发际线选面：世界坐标 vs 局部坐标。"""
import bmesh
import bpy

body = next(o for o in bpy.data.objects if o.type == "MESH" and o.name.startswith("m_as"))
mw = body.matrix_world
print("[MW]", [tuple(round(x, 4) for x in r) for r in mw])
print("[LOC]", tuple(round(x, 4) for x in body.location))
print("[ROT]", tuple(round(x, 4) for x in body.rotation_euler))
print("[SCL]", tuple(round(x, 4) for x in body.scale))
print("[DIM]", tuple(round(x, 4) for x in body.dimensions))

GI = {vg.name: vg.index for vg in body.vertex_groups}
zs_w = [(mw @ v.co).z for v in body.data.vertices]
zs_l = [v.co.z for v in body.data.vertices]
print(f"[ZW] {min(zs_w):.3f}..{max(zs_w):.3f}")
print(f"[ZL] {min(zs_l):.3f}..{max(zs_l):.3f}")

bm = bmesh.new()
bm.from_mesh(body.data)
bm.normal_update()
dv = bm.verts.layers.deform.active
gidx = GI["head"]
zt = max(zs_w)
for frac in (0.88, 0.90, 0.92, 0.93, 0.94, 0.95):
    line = zt * frac
    n = 0
    for f in bm.faces:
        wz = (mw @ f.calc_center_median()).z
        if wz < line:
            continue
        if min(sum(w for i, w in v[dv].items() if i == gidx) for v in f.verts) < 0.9:
            continue
        n += 1
    print(f"[CUT] frac={frac} world_z={line:.3f} faces={n}")
bm.free()
