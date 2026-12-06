"""卡通化实验：皮肤去毛孔+次表面、眼睛放大、柔光，验证写实网格能否转皮克斯感。
用法：blender -b data/motion_assets/mb_male_dress.blend -P tools/motion/_mb_toon.py
"""
import bpy
from mathutils import Vector

OUT = r"D:\AI\dabai\data\motion_out\mblab"
scn = bpy.context.scene
body = next(o for o in bpy.data.objects if o.type == "MESH" and o.name.startswith("m_as"))
mw = body.matrix_world
MATS = [m.name for m in body.data.materials]
print("[MATS]", MATS)

# ---- 1. 衣服恢复制服色 ----
def recolor(name, color, rough, cut_tex=True):
    m = bpy.data.materials.get(name)
    if not m or not m.use_nodes:
        print("[MISS]", name)
        return
    nt = m.node_tree
    b = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if not b:
        return
    for lk in list(b.inputs["Base Color"].links):
        nt.links.remove(lk)
    b.inputs["Base Color"].default_value = (*color, 1)
    b.inputs["Roughness"].default_value = rough
    if cut_tex:
        for sock in ("Metallic",):
            if sock in b.inputs:
                for lk in list(b.inputs[sock].links):
                    nt.links.remove(lk)
    print("[RECOLOR]", name, color)


recolor("tactical_top", (0.020, 0.030, 0.058), 0.84)
recolor("tactical", (0.050, 0.042, 0.028), 0.90)

# ---- 2. 皮肤卡通化：去毛孔法线、统一粗糙度、加次表面 ----
sk = bpy.data.materials.get("MBLab_skin3")
if sk:
    nt = sk.node_tree
    vals = {n.name: n for n in nt.nodes if n.type == "VALUE"}
    for k, v in (("skin_bump", 0.08), ("skin_freckles", 0.12), ("skin_blush", 0.38),
                 ("skin_oil", 0.22), ("skin_veins", 0.06)):
        if k in vals:
            vals[k].outputs[0].default_value = v
    print("[SKIN] 参数", {k: round(vals[k].outputs[0].default_value, 2) for k in vals})
    grp = next((n for n in nt.nodes if n.type == "GROUP"), None)
    inner = grp.node_tree if grp else None
    b = next((n for n in inner.nodes if n.type == "BSDF_PRINCIPLED"), None) if inner else None
    if b:
        if "Subsurface Weight" in b.inputs:
            b.inputs["Subsurface Weight"].default_value = 0.15
            b.inputs["Subsurface Radius"].default_value = (1.0, 0.35, 0.18)
            b.inputs["Subsurface Scale"].default_value = 0.015
        b.inputs["Roughness"].default_value = 0.46
        print("[SKIN] 组内 SSS + 均质粗慴")
    else:
        print("[SKIN] 组内无 Principled", [n.type for n in inner.nodes][:12] if inner else None)

# ---- 3. 眼球放大 ----
EYE_IDX = {2, 3, 4, 5}          # pupil / eyes / cornea / iris
SCALE = 1.26
verts = set()
for p in body.data.polygons:
    if p.material_index in EYE_IDX:
        verts.update(p.vertices)
print(f"[EYE] verts={len(verts)}")

side = {}
for vi in verts:
    x = (mw @ body.data.vertices[vi].co).x
    side.setdefault("L" if x > 0 else "R", []).append(vi)
for tag, idxs in side.items():
    c = Vector((0, 0, 0))
    for vi in idxs:
        c += mw @ body.data.vertices[vi].co
    c /= len(idxs)
    for vi in idxs:
        v = body.data.vertices[vi]
        w = mw @ v.co
        w = c + (w - c) * SCALE
        w.y -= 0.0015                       # 略前凸，皮克斯眼是鼓的
        v.co = mw.inverted() @ w
    print(f"[EYE] {tag} n={len(idxs)} center={tuple(round(x,3) for x in c)}")

# ---- 4. 柔光：加大面积、提环境 ----
for name, size, energy in (("key", 2.6, 300), ("fill", 3.4, 95), ("rim", 2.0, 200)):
    o = bpy.data.objects.get(name)
    if o and o.type == "LIGHT":
        o.data.size = size
        o.data.energy = energy
w = scn.world
bg = next(n for n in w.node_tree.nodes if n.type == "BACKGROUND")
bg.inputs[1].default_value = 0.62

scn.render.engine = "BLENDER_EEVEE_NEXT"
scn.eevee.taa_render_samples = 64
scn.render.resolution_x, scn.render.resolution_y = 900, 1500
scn.render.resolution_percentage = 80
scn.render.image_settings.file_format = "JPEG"


def shoot(tag, loc, look, lens=85.0):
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


shoot("toon_face", (0.14, -0.80, 1.665), (0, 0, 1.660), 85)
shoot("toon_bust", (0.50, -2.20, 1.500), (0, 0, 1.470), 70)

bpy.ops.wm.save_as_mainfile(filepath=r"D:\AI\dabai\data\motion_assets\mb_male_toon.blend")
print("[DONE]")
