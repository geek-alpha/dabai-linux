"""给角色生成邮差帽（帽顶 + 帽箍 + 前檐），绑到 head 骨骼。
用法：blender -b data/motion_assets/mb_male_dress.blend -P tools/motion/_mb_hat.py
"""
import math

import bmesh
import bpy
from mathutils import Vector

OUT = r"D:\AI\dabai\data\motion_out\mblab"
scn = bpy.context.scene
body = next(o for o in bpy.data.objects if o.type == "MESH" and o.name.startswith("m_as"))
skel = next(o for o in bpy.data.objects if o.type == "ARMATURE")

# 实测头型（_mb_headsz.py 输出）
CX, CY = 0.0, -0.0562
Z0 = 1.700                    # 帽口高度
RX, RY = 0.0875, 0.0975       # 帽口椭圆半轴（头围 + 8mm 余量）
RZ = 0.098                    # 帽顶高度
BR_Y = 0.072                  # 帽檐前伸
BR_DROP = 0.026               # 帽檐下弯


def new_obj(bm, name, mat):
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    o = bpy.data.objects.new(name, me)
    bpy.context.collection.objects.link(o)
    o.data.materials.append(mat)
    for p in o.data.polygons:
        p.use_smooth = True
    return o


def cloth_mat(name, color, rough, noise_scale=520.0, bump=0.18):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    b = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
    b.inputs["Base Color"].default_value = (*color, 1)
    b.inputs["Roughness"].default_value = rough
    if "Sheen Weight" in b.inputs:
        b.inputs["Sheen Weight"].default_value = 0.5
    tex = nt.nodes.new("ShaderNodeTexNoise")
    tex.inputs["Scale"].default_value = noise_scale
    tex.inputs["Detail"].default_value = 8.0
    bp = nt.nodes.new("ShaderNodeBump")
    bp.inputs["Strength"].default_value = bump
    nt.links.new(tex.outputs["Fac"], bp.inputs["Height"])
    nt.links.new(bp.outputs["Normal"], b.inputs["Normal"])
    return m


MAT = cloth_mat("hat_wool", (0.014, 0.020, 0.042), 0.86)


def crown():
    bm = bmesh.new()
    bmesh.ops.create_uvsphere(bm, u_segments=48, v_segments=24, radius=1.0)
    bmesh.ops.delete(bm, geom=[v for v in bm.verts if v.co.z < -0.03], context="VERTS")
    for v in bm.verts:
        t = max(0.0, v.co.z)                      # 越靠顶越鼓
        v.co.x = v.co.x * RX * (1 + 0.06 * t)
        v.co.y = v.co.y * RY * (1 + 0.06 * t)
        v.co.z = v.co.z * RZ
        v.co += Vector((CX, CY, Z0))
    return new_obj(bm, "hat_crown", MAT)


def band():
    """帽箍：帽口向下延伸一圈，压住发际线。"""
    bm = bmesh.new()
    bmesh.ops.create_cone(bm, cap_ends=False, segments=48,
                          radius1=1.0, radius2=0.985, depth=0.026)
    for v in bm.verts:
        v.co.x = v.co.x * RX * 1.002
        v.co.y = v.co.y * RY * 1.002
        v.co.z += Z0 - 0.010
        v.co += Vector((CX, CY, 0))
    return new_obj(bm, "hat_band", MAT)


def brim():
    bm = bmesh.new()
    bmesh.ops.create_circle(bm, cap_ends=True, segments=64, radius=1.0)
    for v in bm.verts:
        v.co.x *= 0.098
        v.co.y *= 0.098
    bmesh.ops.delete(bm, geom=[v for v in bm.verts if v.co.y > 0.012], context="VERTS")
    for v in bm.verts:
        k = max(0.0, -v.co.y) / 0.098            # 0=帽口, 1=檐尖
        v.co.y -= BR_Y * k * 0.55
        v.co.z = -BR_DROP * k * k
        v.co.x *= 1.0 + 0.10 * k
    o = new_obj(bm, "hat_brim", MAT)
    o.location = (CX, CY - 0.004, Z0 + 0.004)
    bpy.context.view_layer.objects.active = o
    sm = o.modifiers.new("solid", "SOLIDIFY")
    sm.thickness = 0.007
    sm.offset = 0.0
    bpy.ops.object.modifier_apply(modifier="solid")
    return o


hats = [crown(), band(), brim()]
for o in hats:
    vg = o.vertex_groups.new(name="head")
    vg.add(list(range(len(o.data.vertices))), 1.0, "REPLACE")
    o.modifiers.new("arm", "ARMATURE").object = skel
    zs = [(o.matrix_world @ v.co).z for v in o.data.vertices]
    xs = [(o.matrix_world @ v.co).x for v in o.data.vertices]
    ys = [(o.matrix_world @ v.co).y for v in o.data.vertices]
    print(f"[HAT] {o.name} v={len(o.data.vertices)} z={min(zs):.3f}..{max(zs):.3f} "
          f"x={min(xs):.3f}..{max(xs):.3f} y={min(ys):.3f}..{max(ys):.3f}")

scn.render.engine = "BLENDER_EEVEE_NEXT"
scn.eevee.taa_render_samples = 64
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
    scn.render.filepath = OUT + "\\" + tag + ".jpg"
    bpy.ops.render.render(write_still=True)
    print(f"[W] {tag}.jpg")


zt = 1.765
h = zt + 0.003
shoot("hat_face", (0.18, -0.95, zt - h * 0.070), (0, 0, zt - h * 0.080), 85)
shoot("hat_bust", (0.55, -2.30, zt - h * 0.160), (0, 0, zt - h * 0.200), 70)
shoot("hat_side", (1.30, -0.55, zt - h * 0.090), (0, -0.02, zt - h * 0.100), 85)

bpy.ops.wm.save_as_mainfile(filepath=r"D:\AI\dabai\data\motion_assets\mb_male_hat.blend")
print("[DONE]")
