"""MB-Lab 角色加服装：复制身体网格，按骨骼权重切出衬衫/裤子区域，
沿法线外扩 + Solidify，得到贴身不穿插的衣服。
用法：blender -b data/motion_assets/mb_male_as.blend -P tools/motion/_mb_cloth.py
"""
import os
import sys

import bmesh
import bpy
from mathutils import Vector

OUT = r"D:\AI\dabai\data\motion_out\mblab"
os.makedirs(OUT, exist_ok=True)
scn = bpy.context.scene

body = max((o for o in bpy.data.objects if o.type == "MESH"),
           key=lambda o: len(o.data.vertices))
print(f"[BODY] {body.name} v={len(body.data.vertices)}")
GI = {vg.name: vg.index for vg in body.vertex_groups}


def cloth(name, groups, off, thick, mat_name, color, rough, gate=None):
    """groups: 顶点组名列表；off: 沿法线外扩距离；thick: 布料厚度。"""
    obj = body.copy()
    obj.data = body.data.copy()
    obj.name = obj.data.name = name
    bpy.context.collection.objects.link(obj)

    gset = {GI[g] for g in groups if g in GI}
    print(f"[{name}] groups={sorted(g for g in groups if g in GI)}")

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.normal_update()
    dv = bm.verts.layers.deform.active

    def w(v):
        return sum(x for i, x in v[dv].items() if i in gset)

    dead = []
    for f in bm.faces:
        if min(w(v) for v in f.verts) < 0.45:
            dead.append(f)
            continue
        if gate and not gate(f.calc_center_median()):
            dead.append(f)
    bmesh.ops.delete(bm, geom=dead, context="FACES")
    keep = [f for f in bm.faces if f.is_valid]
    print(f"[{name}] faces keep={len(keep)}")
    if not keep:
        bpy.data.objects.remove(obj, do_unlink=True)
        return None

    for v in bm.verts:
        if v.is_valid:
            v.co += v.normal * off
    bm.to_mesh(obj.data)
    bm.free()

    m = bpy.data.materials.new(mat_name)
    m.use_nodes = True
    b = next(n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    b.inputs["Base Color"].default_value = (*color, 1)
    b.inputs["Roughness"].default_value = rough
    if "Sheen Weight" in b.inputs:
        b.inputs["Sheen Weight"].default_value = 0.35
    nt = m.node_tree
    tex = nt.nodes.new("ShaderNodeTexNoise")
    tex.inputs["Scale"].default_value = 320.0
    tex.inputs["Detail"].default_value = 6.0
    bump = nt.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.14
    nt.links.new(tex.outputs["Fac"], bump.inputs["Height"])
    nt.links.new(bump.outputs["Normal"], b.inputs["Normal"])
    obj.data.materials.clear()
    obj.data.materials.append(m)

    sm = obj.modifiers.new("solid", "SOLIDIFY")
    sm.thickness = thick
    sm.offset = -1.0
    sm.use_rim = True
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.modifier_apply(modifier="solid")
    obj.modifiers.new("smooth", "SMOOTH") if False else None
    return obj


def zrange_of(o):
    zs = [(o.matrix_world @ v.co).z for v in o.data.vertices]
    return min(zs), max(zs)


zb, zt = zrange_of(body)
h = zt - zb
print(f"[Z] {zb:.3f}..{zt:.3f} h={h:.3f}")

# 衬衫：躯干 + 上臂，下摆到胯部上方 0.14h
shirt = cloth(
    "shirt",
    ["spine01", "spine02", "spine03", "clavicle_L", "clavicle_R",
     "upperarm_L", "upperarm_R"],
    0.013, 0.010, "cloth_shirt", (0.055, 0.075, 0.115), 0.78,
    gate=lambda c: c.z > zb + h * 0.135,
)
# 裤子：大腿 + 小腿，腰部到脚踝上方
pants = cloth(
    "pants",
    ["thigh_L", "thigh_R", "calf_L", "calf_R", "pelvis"],
    0.015, 0.012, "cloth_pants", (0.035, 0.032, 0.030), 0.85,
    gate=lambda c: zb + h * 0.055 < c.z < zb + h * 0.60,
)
for o in (shirt, pants):
    if o:
        print(f"[{o.name}] v={len(o.data.vertices)} z={zrange_of(o)}")

# 渲染：半身 + 全身
scn.render.engine = "BLENDER_EEVEE_NEXT"
scn.eevee.taa_render_samples = 48
scn.render.resolution_x, scn.render.resolution_y = 900, 1500
scn.render.resolution_percentage = 80
scn.render.image_settings.file_format = "JPEG"


def shoot(tag, loc, look, lens=70.0):
    cd = bpy.data.cameras.new("cc")
    cd.lens = lens
    co = bpy.data.objects.new("cc", cd)
    bpy.context.collection.objects.link(co)
    co.location = loc
    co.rotation_euler = (Vector(look) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()
    scn.camera = co
    scn.render.filepath = os.path.join(OUT, f"{tag}.jpg")
    bpy.ops.render.render(write_still=True)
    print(f"[W] {tag}.jpg")


shoot("cloth_bust", (0.55, -2.30, zt - h * 0.160), (0, 0, zt - h * 0.200), 70)
shoot("cloth_full", (0, -zt * 2.7, zt * 0.50), (0, 0, zt * 0.50), 50)
shoot("cloth_side", (zt * 2.0, -zt * 1.2, zt * 0.50), (0, 0, zt * 0.50), 55)

bpy.ops.wm.save_as_mainfile(filepath=r"D:\AI\dabai\data\motion_assets\mb_male_cloth.blend")
print("[DONE]")
