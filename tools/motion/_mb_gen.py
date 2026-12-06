"""MB-Lab 出图测试：生成人体 + 三点光渲一张正/侧脸。"""
import math
import os
import sys

import addon_utils
import bpy
from mathutils import Vector

sys.path.insert(0, r"D:\blender\4.5\scripts\addons")
MB = addon_utils.enable("MB_Lab", default_set=False, persistent=True)

OUT = r"D:\AI\dabai\data\motion_out\mblab"
os.makedirs(OUT, exist_ok=True)

PHENO = "m_as01"

scn = bpy.context.scene
for _o in list(bpy.data.objects):
    if _o.name in ("Cube", "Light", "Camera"):
        bpy.data.objects.remove(_o, do_unlink=True)

# 4.5 里 BLENDER_EEVEE 已改名，addon 那一行会对不存在的引擎报错，先绕开
scn.mblab_use_cycles = False
scn.mblab_use_eevee = False
scn.mblab_use_lamps = False
scn.mblab_character_name = PHENO
# remove_censors 从 preferences.addons["MB_Lab"] 取偏好；无头模式下这个条目不存在，
# 而它只是删遮罩物体，跳过不影响生成
MB.algorithms.remove_censors = lambda: None
MB.start_lab_session()
print("[INIT] has_data =", MB.mblab_humanoid.has_data)
print("[R]", bpy.ops.mbast.character_generator())
for o in bpy.data.objects:
    n = len(o.data.vertices) if hasattr(o.data, "vertices") else 0
    print(f"[O] {o.name} {o.type} v={n}")

body = max((o for o in bpy.data.objects if o.type == "MESH"),
           key=lambda o: len(o.data.vertices), default=None)
if body is None:
    raise SystemExit("[ERR] 没生成网格")
print("[MAT]", [m.name for m in body.data.materials])
zs = [(body.matrix_world @ v.co).z for v in body.data.vertices]
print(f"[H] {min(zs):.3f} .. {max(zs):.3f}")

# 场景
scn.render.engine = "BLENDER_EEVEE_NEXT"
scn.eevee.taa_render_samples = 48
scn.render.resolution_x, scn.render.resolution_y = 900, 1500
scn.render.resolution_percentage = 80
scn.render.image_settings.file_format = "JPEG"
scn.view_settings.view_transform = "AgX"
scn.view_settings.look = "AgX - Medium High Contrast"

w = bpy.data.worlds.new("W")
w.use_nodes = True
bg = next(n for n in w.node_tree.nodes if n.type == "BACKGROUND")
bg.inputs[0].default_value = (0.30, 0.32, 0.36, 1)
bg.inputs[1].default_value = 0.4
scn.world = w


def rig(name, loc, rot, energy, size, color):
    ld = bpy.data.lights.new(name, "AREA")
    ld.energy, ld.size, ld.color = energy, size, color
    lo = bpy.data.objects.new(name, ld)
    bpy.context.collection.objects.link(lo)
    lo.location = loc
    lo.rotation_euler = rot
    return lo


rig("key", (-1.9, -2.3, 2.5), (math.radians(58), 0, math.radians(-38)), 260, 1.5,
    (1.0, 0.95, 0.88))
rig("fill", (2.5, -2.0, 1.6), (math.radians(74), 0, math.radians(48)), 70, 2.0,
    (0.78, 0.86, 1.0))
rig("rim", (1.3, 2.7, 2.2), (math.radians(118), 0, math.radians(160)), 170, 1.0,
    (0.72, 0.84, 1.0))


def shoot(tag, loc, look, lens=85.0):
    cd = bpy.data.cameras.new("c")
    cd.lens = lens
    co = bpy.data.objects.new("c", cd)
    bpy.context.collection.objects.link(co)
    co.location = loc
    co.rotation_euler = (Vector(look) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()
    scn.camera = co
    scn.render.filepath = os.path.join(OUT, f"{tag}.jpg")
    bpy.ops.render.render(write_still=True)
    print(f"[W] {tag}.jpg")


zt = max(zs)
zb = min(zs)
mid = (zt + zb) * 0.5
h = zt - zb
xs = [(body.matrix_world @ v.co).x for v in body.data.vertices]
ys = [(body.matrix_world @ v.co).y for v in body.data.vertices]
print(f"[Z] z={zb:.2f}..{zt:.2f} x={min(xs):.2f}..{max(xs):.2f} "
      f"y={min(ys):.2f}..{max(ys):.2f}")
print("[ROT]", tuple(round(a, 3) for a in body.rotation_euler),
      "[LOC]", tuple(round(a, 3) for a in body.location),
      "[SCL]", tuple(round(a, 3) for a in body.scale),
      "[PARENT]", body.parent.name if body.parent else None)

def fix_eyes(iris=(0.145, 0.080, 0.045)):
    """MB-Lab 默认虹膜贴图偏青，加上角膜 Metallic=1，渲出来是一对荧光绿眼球。
    断开虹膜贴图直接给色，角膜换成真玻璃：Metallic 0 + 全透射。"""
    m = bpy.data.materials.get("MBLab_Iris_V4")
    if m:
        b = next(n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
        for lk in list(b.inputs["Base Color"].links):
            m.node_tree.links.remove(lk)
        b.inputs["Base Color"].default_value = (*iris, 1)
        b.inputs["Roughness"].default_value = 0.22
        print("[FIX] iris")
    m = bpy.data.materials.get("MBlab_cornea")
    if m:
        b = next(n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
        b.inputs["Metallic"].default_value = 0.0
        b.inputs["Base Color"].default_value = (1, 1, 1, 1)
        b.inputs["Roughness"].default_value = 0.02
        if "Transmission Weight" in b.inputs:
            b.inputs["Transmission Weight"].default_value = 1.0
        if "IOR" in b.inputs:
            b.inputs["IOR"].default_value = 1.376
        print("[FIX] cornea")
    m = bpy.data.materials.get("MBlab_human_eyes")
    if m:
        b = next(n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
        b.inputs["Roughness"].default_value = 0.14
        print("[FIX] sclera")


fix_eyes()

# 角色面朝 -y（+y 侧是后脑勺）
shoot("face", (0.18, -0.95, zt - h * 0.070), (0, 0, zt - h * 0.080), lens=85)
shoot("bust", (0.55, -2.30, zt - h * 0.160), (0, 0, zt - h * 0.200), lens=70)
shoot("full", (0, -zt * 2.7, zt * 0.50), (0, 0, zt * 0.50), lens=50)

bpy.ops.wm.save_as_mainfile(filepath=r"D:\AI\dabai\data\motion_assets\mb_male_as.blend")
print("[DONE]")
