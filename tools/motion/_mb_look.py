"""定妆照：制服 + 卡通虹膜 + 修好的邮差帽 + 电影级光照 + 浅景深。
用法：blender -b data/motion_assets/mb_male_dress.blend -P tools/motion/_mb_look.py
"""
import json
import math

import bmesh
import bpy
from mathutils import Vector, noise

OUT = r"D:\AI\dabai\data\motion_out\mblab"
ANCHOR = r"D:\AI\dabai\data\motion_assets\mb_anchors.json"

# 头上的一切（帽子、相机取景）按实测锚点推导，换头形不必再改坐标
_A = json.load(open(ANCHOR, encoding="utf-8"))
_T = _A["toon"]
TOP, BOT, H = _T["top"], _T["bot"], _T["h"]
HALFW, YCEN = _T["halfw"], _T["ycen"]
EYE = Vector(_T["eye"][0])
EYE_R = _T["eye_r"]
K = H / _A["old"]["h"]                 # 相对原始写实头的倍率
EYE_OLD = Vector(_A["old"]["eye"])


def hx(p):
    """相对眼中心的偏移按头大小缩放：改头形后构图不跑"""
    return EYE + (Vector(p) - EYE_OLD) * K

scn = bpy.context.scene
body = next(o for o in bpy.data.objects if o.type == "MESH" and o.name.startswith("m_as"))
skel = next(o for o in bpy.data.objects if o.type == "ARMATURE")
mw = body.matrix_world


def principled(mat):
    if not mat or not mat.use_nodes:
        return None
    return next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)


def recolor(name, color, rough):
    m = bpy.data.materials.get(name)
    b = principled(m)
    if not b:
        print("[MISS]", name)
        return
    nt = m.node_tree
    for lk in list(b.inputs["Base Color"].links):
        nt.links.remove(lk)
    b.inputs["Base Color"].default_value = (*color, 1)
    b.inputs["Roughness"].default_value = rough
    print("[RECOLOR]", name)


recolor("tactical_top", (0.018, 0.028, 0.055), 0.86)
recolor("tactical", (0.048, 0.040, 0.026), 0.90)

# 皮肤：去毛孔、加血色、次表面
sk = bpy.data.materials.get("MBLab_skin3")
if sk:
    nt = sk.node_tree
    vals = {n.name: n for n in nt.nodes if n.type == "VALUE"}
    for k, v in (("skin_bump", 0.02), ("skin_freckles", 0.0), ("skin_blush", 0.45),
                 ("skin_oil", 0.18), ("skin_veins", 0.0)):
        if k in vals:
            vals[k].outputs[0].default_value = v
    grp = next((n for n in nt.nodes if n.type == "GROUP"), None)
    inner = grp.node_tree if grp else None
    b = next((n for n in inner.nodes if n.type == "BSDF_PRINCIPLED"), None) if inner else None
    if b:
        b.inputs["Subsurface Weight"].default_value = 0.32
        b.inputs["Subsurface Radius"].default_value = (1.0, 0.42, 0.22)
        b.inputs["Subsurface Scale"].default_value = 0.030
        b.inputs["Roughness"].default_value = 0.52
    print("[SKIN] ok")


def mat_like(*keys):
    for m in bpy.data.materials:
        n = m.name.lower()
        if all(k in n for k in keys):
            return m
    return None


# ---- 角膜：Transmission=1 就是个玻璃罩，渲出来必然像乒乓球；改成半透膜 ----
ce = principled(mat_like("cornea"))
if ce:
    ce.inputs["Transmission Weight"].default_value = 0.10
    ce.inputs["Roughness"].default_value = 0.12
    ce.inputs["IOR"].default_value = 1.40
    print("[CORNEA] ok")
else:
    print("[CORNEA] miss", [m.name for m in bpy.data.materials])

# ---- 巩膜：哑光米白 + 边缘压暗（眼睑阴影），不是高光白球 ----
se_m = mat_like("human_eyes") or mat_like("sclera")
se = principled(se_m)
if se_m and se:
    nt = se_m.node_tree
    b = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED" and n.inputs["Base Color"].is_linked), se)
    for lk in list(b.inputs["Base Color"].links):
        nt.links.remove(lk)
    b.inputs["Base Color"].default_value = (0.62, 0.575, 0.535, 1)
    b.inputs["Roughness"].default_value = 0.38
    b.inputs["Specular IOR Level"].default_value = 0.25
    lw = nt.nodes.new("ShaderNodeLayerWeight")
    lw.inputs["Blend"].default_value = 0.30
    mix = nt.nodes.new("ShaderNodeMixRGB")
    mix.blend_type = "MULTIPLY"
    mix.inputs["Color1"].default_value = (0.62, 0.575, 0.535, 1)
    mix.inputs["Color2"].default_value = (0.16, 0.13, 0.11, 1)
    nt.links.new(lw.outputs["Facing"], mix.inputs["Fac"])
    nt.links.new(mix.outputs["Color"], b.inputs["Base Color"])
    print("[SCLERA] ok", se_m.name)
else:
    print("[SCLERA] miss")

i_m = principled(mat_like("iris"))
if i_m:
    i_m.inputs["Base Color"].default_value = (0.085, 0.045, 0.022, 1)
    i_m.inputs["Roughness"].default_value = 0.35
    print("[IRIS] ok")

# 虹膜+瞳孔放大（眼球本体不动，避免穿出眼睑）
EYE_ALL = {2, 3, 4, 5}
IRIS = {2, 5}
allv = set()
for p in body.data.polygons:
    if p.material_index in EYE_ALL:
        allv.update(p.vertices)
irisv = {v for p in body.data.polygons if p.material_index in IRIS for v in p.vertices}
cen = {}
for vi in allv:
    x = (mw @ body.data.vertices[vi].co).x
    cen.setdefault("L" if x > 0 else "R", []).append(vi)
C = {}
for tag, idxs in cen.items():
    c = Vector((0, 0, 0))
    for vi in idxs:
        c += mw @ body.data.vertices[vi].co
    C[tag] = c / len(idxs)
    print(f"[EYE] {tag} n={len(idxs)} c={tuple(round(x,3) for x in C[tag])}")
for vi in irisv:
    v = body.data.vertices[vi]
    w = mw @ v.co
    tag = "L" if w.x > 0 else "R"
    w = C[tag] + (w - C[tag]) * 1.70
    v.co = mw.inverted() @ w
print(f"[EYE] iris/pupil scaled 1.70 n={len(irisv)}")

# ---- 邮差帽：立体扁冠 + 前檐，帽口只在头顶下 13% ----
CX, CY = 0.0, YCEN
Z0 = TOP - 0.26 * H
RX, RY, RZ = HALFW * 1.01, HALFW * 1.06, 0.48 * H


def hat_mat(name, color, rough, scale=520.0):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    b = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
    b.inputs["Base Color"].default_value = (*color, 1)
    b.inputs["Roughness"].default_value = rough
    if "Sheen Weight" in b.inputs:
        b.inputs["Sheen Weight"].default_value = 0.10
    tex = nt.nodes.new("ShaderNodeTexNoise")
    tex.inputs["Scale"].default_value = scale
    tex.inputs["Detail"].default_value = 8.0
    bp = nt.nodes.new("ShaderNodeBump")
    bp.inputs["Strength"].default_value = 0.45
    nt.links.new(tex.outputs["Fac"], bp.inputs["Height"])
    nt.links.new(bp.outputs["Normal"], b.inputs["Normal"])
    return m


HM = hat_mat("hat_wool", (0.012, 0.017, 0.038), 0.88)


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


def crown():
    bm = bmesh.new()
    bmesh.ops.create_uvsphere(bm, u_segments=48, v_segments=24, radius=1.0)
    bmesh.ops.delete(bm, geom=[v for v in bm.verts if v.co.z < -0.20], context="VERTS")
    for v in bm.verts:
        v.co.z = min(v.co.z, 0.72)      # 截平顶，别成飞碟/头盔
        t = max(0.0, v.co.z)
        v.co.x = v.co.x * RX * (1 + 0.10 * t)
        v.co.y = v.co.y * RY * (1 + 0.12 * t) - 0.004 * K * t * t   # 帽顶前倾
        v.co.z = v.co.z * RZ if v.co.z > 0 else v.co.z * RZ * 0.60   # 下半段当帽墙
        v.co += Vector((CX, CY, Z0))
    return new_obj(bm, "hat_crown", HM)


def band():
    bm = bmesh.new()
    bmesh.ops.create_cone(bm, cap_ends=False, segments=48,
                          radius1=1.0, radius2=0.99, depth=0.012 * K)
    for v in bm.verts:
        v.co.x = v.co.x * RX * 1.004
        v.co.y = v.co.y * RY * 1.004
        v.co.z += Z0 - 0.006 * K
        v.co += Vector((CX, CY, 0))
    return new_obj(bm, "hat_band", HM)


def brim():
    """手工网格帽檐：从帽口前沿向前伸出并下弯，前窄后宽。"""
    ROWS, COLS = 8, 13
    Y0, Y1 = -RY * 0.92, -RY - 0.10 * K   # 檐长 16cm，短了就是一根棍
    bm = bmesh.new()
    grid = []
    for i in range(ROWS + 1):
        t = i / ROWS
        y = Y0 + (Y1 - Y0) * t
        halfw = 0.115 * K * (1.0 - 0.34 * t * t)   # 前端收狭
        drop = -0.030 * K * t * t                    # 下弯
        row = []
        for j in range(COLS):
            u = j / (COLS - 1) * 2 - 1
            v = bm.verts.new((halfw * u, y, drop + 0.005 * K * u * u))
            row.append(v)
        grid.append(row)
    for i in range(ROWS):
        for j in range(COLS - 1):
            bm.faces.new((grid[i][j], grid[i][j + 1], grid[i + 1][j + 1], grid[i + 1][j]))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    o = new_obj(bm, "hat_brim", HM)
    o.location = (CX, CY, Z0)
    bpy.context.view_layer.objects.active = o
    sm = o.modifiers.new("solid", "SOLIDIFY")
    sm.thickness = 0.006 * K             # 檐要薄，厚了像木板
    sm.offset = 0.0
    bpy.ops.object.modifier_apply(modifier="solid")
    bpy.ops.object.shade_smooth()
    return o


# ---- 头发：球壳挖出脸开口 + 噪波蓬松。没头发就是光头，卡通感全无 ----
BROW_Z = EYE.z + 0.085 * H


def hair_mat(name, color, rough):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    b = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
    b.inputs["Base Color"].default_value = (*color, 1)
    b.inputs["Roughness"].default_value = rough
    tex = nt.nodes.new("ShaderNodeTexNoise")
    tex.inputs["Scale"].default_value = 900.0
    tex.inputs["Detail"].default_value = 10.0
    bp = nt.nodes.new("ShaderNodeBump")
    bp.inputs["Strength"].default_value = 0.35
    nt.links.new(tex.outputs["Fac"], bp.inputs["Height"])
    nt.links.new(bp.outputs["Normal"], b.inputs["Normal"])
    return m


HAIR_M = hair_mat("hair", (0.020, 0.012, 0.008), 0.62)
_hb = next(n for n in HAIR_M.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
_hb.inputs["Roughness"].default_value = 0.85    # 太光滑会被侧灯打成灰白
_hb.inputs["Specular IOR Level"].default_value = 0.15


def hair():
    bm = bmesh.new()
    bmesh.ops.create_uvsphere(bm, u_segments=64, v_segments=96, radius=1.0)
    HC = Vector((0.0, YCEN + 0.010, (TOP + BOT) / 2))
    RXh, RYh, RZh = HALFW * 1.05, HALFW * 1.10, H * 0.55
    kill = []
    for v in bm.verts:
        u = v.co.copy()
        p = Vector((u.x * RXh, u.y * RYh, u.z * RZh)) + HC
        fwd = -u.y                       # 1=正前 / -1=正后
        up = u.z
        # 发际线用方向判定，边界天然是斜曲线，不会出现方切口
        if fwd > 0.10 and up < -0.05 + 0.45 * fwd:      # 越靠前发际线越高，额头要露出来
            kill.append(v)
        elif fwd > 0.25 and up < -0.62:
            kill.append(v)
        else:
            n = (p - HC).normalized()
            d = noise.noise(p * 26.0) * 0.010 + noise.noise(p * 70.0) * 0.004
            v.co = p + n * d
    bmesh.ops.delete(bm, geom=kill, context="VERTS")
    o = new_obj(bm, "hair_cap", HAIR_M)
    sm = o.modifiers.new("solid", "SOLIDIFY")
    sm.thickness = 0.014
    sm.offset = -1.0                     # 向内长厚，单层壳会看到内壁
    return o


for o in (crown(), band(), brim(), hair()):
    o.vertex_groups.new(name="head").add(list(range(len(o.data.vertices))), 1.0, "REPLACE")
    o.modifiers.new("arm", "ARMATURE").object = skel
    print(f"[HAT] {o.name} v={len(o.data.vertices)}")

# ---- 电影光 ----
for name, size, energy, color, loc, rot in (
    ("key", 3.0, 340, (1.0, 0.94, 0.86), (-1.9, -2.3, 2.5), (58, 0, -38)),
    ("fill", 4.0, 70, (0.72, 0.82, 1.0), (2.5, -2.0, 1.6), (74, 0, 48)),
    ("rim", 1.6, 420, (0.85, 0.90, 1.0), (0.9, 2.4, 2.6), (118, 0, 158)),
):
    o = bpy.data.objects.get(name)
    if o and o.type == "LIGHT":
        o.data.size = size
        o.data.energy = energy
        o.data.color = color
        o.location = loc
        o.rotation_euler = tuple(math.radians(a) for a in rot)

bg = next(n for n in scn.world.node_tree.nodes if n.type == "BACKGROUND")
bg.inputs[1].default_value = 0.45

scn.render.engine = "BLENDER_EEVEE_NEXT"
scn.eevee.taa_render_samples = 96
scn.render.resolution_x, scn.render.resolution_y = 900, 1500
scn.render.resolution_percentage = 80
scn.render.image_settings.file_format = "JPEG"
scn.view_settings.view_transform = "AgX"
scn.view_settings.look = "AgX - Medium High Contrast"


def shoot(tag, loc, look, lens=85.0, dof=None):
    cd = bpy.data.cameras.new("cc")
    cd.lens = lens
    co = bpy.data.objects.new("cc", cd)
    bpy.context.collection.objects.link(co)
    co.location = loc
    co.rotation_euler = (Vector(look) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()
    if dof:
        cd.dof.use_dof = True
        cd.dof.focus_distance = (Vector(look) - Vector(loc)).length
        cd.dof.aperture_fstop = dof
    scn.camera = co
    scn.render.filepath = OUT + "\\" + tag + ".jpg"
    bpy.ops.render.render(write_still=True)
    print(f"[W] {tag}.jpg")


shoot("toon2_face", tuple(hx((0.16, -0.90, 1.672))), tuple(hx((0, -0.01, 1.655))), 85, 2.2)
shoot("toon2_port", tuple(hx((0.62, -2.60, 1.560))), tuple(hx((0, 0, 1.520))), 85, 2.8)
shoot("toon2_side", tuple(hx((1.45, -0.75, 1.660))), tuple(hx((0, -0.02, 1.650))), 85, 2.2)
shoot("toon2_full", (0.0, -4.40, 0.95), (0, 0, 0.93), 50)

bpy.ops.wm.save_as_mainfile(filepath=r"D:\AI\dabai\data\motion_assets\mb_toon2_look.blend")
print("[DONE]")
