"""把 MB-Lab 官方服装 proxy append 到角色上并渲染，验证贴合。
用法：blender -b data/motion_assets/mb_male_as.blend -P tools/motion/_mb_dress.py
"""
import os
import sys

import bpy
from mathutils import Vector

OUT = r"D:\AI\dabai\data\motion_out\mblab"
CLO = r"D:\AI\dabai\data\motion_assets\mb_clothes"
os.makedirs(OUT, exist_ok=True)
scn = bpy.context.scene

body = max((o for o in bpy.data.objects if o.type == "MESH"
            and o.name.startswith("m_")), key=lambda o: len(o.data.vertices))
skel = next(o for o in bpy.data.objects if o.type == "ARMATURE")
print(f"[BODY] {body.name} v={len(body.data.vertices)}  skel={skel.name}")


def grab(fn, want):
    """从服装 blend 里 append 指定名字的 mesh 物体。"""
    path = os.path.join(CLO, fn)
    if not os.path.exists(path):
        print(f"[MISS] {fn}")
        return []
    before = set(bpy.data.objects)
    with bpy.data.libraries.load(path, link=False) as (src, dst):
        dst.objects = [n for n in src.objects]
    got = []
    for o in dst.objects:
        if o and o.type == "MESH":
            bpy.context.collection.objects.link(o)
            got.append(o)
            print(f"[ADD] {o.name} from {fn} v={len(o.data.vertices)}")
    return got


wear = grab("m_top.blend", None) + grab("m_btm.blend", None)
for o in wear:
    zs = [(o.matrix_world @ v.co).z for v in o.data.vertices]
    print(f"[FIT] {o.name} z={min(zs):.3f}..{max(zs):.3f} "
          f"mat={[m.name if m else None for m in o.data.materials]}")

# 服装绑定：Data Transfer 把身体顶点组权重传过去，再挂骨架
for o in wear:
    dt = o.modifiers.new("dt", "DATA_TRANSFER")
    dt.object = body
    dt.use_vert_data = True
    dt.data_types_verts = {"VGROUP_WEIGHTS"}
    dt.vert_mapping = "POLYINTERP_NEAREST"
    dt.layers_vgroup_select_src = "ALL"
    dt.layers_vgroup_select_dst = "NAME"
    bpy.context.view_layer.objects.active = o
    bpy.ops.object.modifier_apply(modifier="dt")
    am = o.modifiers.new("arm", "ARMATURE")
    am.object = skel
    print(f"[BIND] {o.name} vg={len(o.vertex_groups)}")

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


zs = [(body.matrix_world @ v.co).z for v in body.data.vertices]
zt, zb = max(zs), min(zs)
h = zt - zb
shoot("dress_bust", (0.55, -2.30, zt - h * 0.160), (0, 0, zt - h * 0.200), 70)
shoot("dress_full", (0, -zt * 2.7, zt * 0.50), (0, 0, zt * 0.50), 50)

bpy.ops.wm.save_as_mainfile(filepath=r"D:\AI\dabai\data\motion_assets\mb_male_dress.blend")
print("[DONE]")
