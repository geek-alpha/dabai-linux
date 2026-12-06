"""给角色换制服色 + 加粒子头发。
用法：blender -b data/motion_assets/mb_male_dress.blend -P tools/motion/_mb_hair.py
"""
import bmesh
import bpy
from mathutils import Vector

OUT = r"D:\AI\dabai\data\motion_out\mblab"
scn = bpy.context.scene
body = next(o for o in bpy.data.objects if o.type == "MESH" and o.name.startswith("m_as"))
skel = next(o for o in bpy.data.objects if o.type == "ARMATURE")
print(f"[BODY] {body.name}")

zs = [(body.matrix_world @ v.co).z for v in body.data.vertices]
zt, zb = max(zs), min(zs)
h = zt - zb
print(f"[Z] {zb:.3f}..{zt:.3f}")


def recolor(mat_name, color, rough, keep_normal=True):
    m = bpy.data.materials.get(mat_name)
    if not m:
        print(f"[MISS] {mat_name}")
        return
    nt = m.node_tree
    b = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if not b:
        print(f"[SKIP] {mat_name} 无 principled")
        return
    for lk in list(b.inputs["Base Color"].links):
        nt.links.remove(lk)
    b.inputs["Base Color"].default_value = (*color, 1)
    b.inputs["Roughness"].default_value = rough
    if not keep_normal:
        for lk in list(b.inputs["Normal"].links):
            nt.links.remove(lk)
    print(f"[RECOLOR] {mat_name} -> {color}")


recolor("tactical_top", (0.022, 0.032, 0.062), 0.82)     # 深藏蓝制服
recolor("tactical", (0.055, 0.045, 0.030), 0.88)          # 深卡其裤

# ---- 头皮发射体：head 组 + 发际线以上 ----
GI = {vg.name: vg.index for vg in body.vertex_groups}
hair = body.copy()
hair.data = body.data.copy()
hair.name = hair.data.name = "scalp_hair"
bpy.context.collection.objects.link(hair)
# 清掉除 head 外的所有顶点组/材质，只留头皮面
gset = {GI["head"]}
LINE = zb + h * 0.945          # 发际线≈1.67，避开耳朵
bm = bmesh.new()
bm.from_mesh(hair.data)
bm.normal_update()
dv = bm.verts.layers.deform.active
dead = []
for f in bm.faces:
    c = f.calc_center_median()
    if c.z < LINE or min(sum(w for i, w in v[dv].items() if i in gset) for v in f.verts) < 0.9:
        dead.append(f)
bmesh.ops.delete(bm, geom=dead, context="FACES")
keep = [f for f in bm.faces if f.is_valid]
print(f"[SCALP] faces={len(keep)} line={LINE:.3f}")
bm.to_mesh(hair.data)
bm.free()
hair.data.materials.clear()

def hair_shader(name, melanin, redness):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    hb = nt.nodes.new("ShaderNodeBsdfHairPrincipled")
    hb.parametrization = "MELANIN"
    hb.inputs["Melanin"].default_value = melanin
    hb.inputs["Melanin Redness"].default_value = redness
    hb.inputs["Roughness"].default_value = 0.32
    hb.inputs["Radial Roughness"].default_value = 0.42
    hb.inputs["Coat"].default_value = 0.10
    nt.links.new(hb.outputs[0], out.inputs[0])
    return m


# 头皮本体不参与渲染：它只是发射体，Hair BSDF 铺在面片上会糊成一片条纹
hair.data.materials.clear()
hair.data.materials.append(bpy.data.materials.new("scalp_hidden"))

ps_mod = hair.modifiers.new("hairps", "PARTICLE_SYSTEM")
ps = ps_mod.particle_system
st = ps.settings
st.type = "HAIR"
st.count = 2600
st.hair_length = 0.035
st.emit_from = "FACE"
st.use_emit_random = True
st.normal_factor = 0.55
st.child_type = "INTERPOLATED"
st.rendered_child_count = 10
st.child_length = 0.92
st.clump_factor = 0.22
st.roughness_1 = 0.0006
st.roughness_1_size = 0.6
st.root_radius = 1.0
st.tip_radius = 0.0
st.radius_scale = 0.0035
ps.seed = 7
bpy.context.view_layer.objects.active = hair
for o in bpy.data.objects:
    o.select_set(False)
hair.select_set(True)
try:
    bpy.ops.particle.connect_hair(all=True)
    print("[HAIR] connected")
except Exception as e:                                    # noqa: BLE001
    print("[HAIR] connect failed", e)
hair.show_instancer_for_viewport = False
hair.show_instancer_for_render = False
# 毛发材质挂在粒子系统上（settings.material 要的是材质槽索引）
hair.data.materials.append(hair_shader("hair_mat", 0.72, 0.28))
hair.particle_systems[0].settings.material = 1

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


shoot("hair_face", (0.18, -0.95, zt - h * 0.070), (0, 0, zt - h * 0.080), 85)
shoot("hair_bust", (0.55, -2.30, zt - h * 0.160), (0, 0, zt - h * 0.200), 70)

bpy.ops.wm.save_as_mainfile(filepath=r"D:\AI\dabai\data\motion_assets\mb_male_hair.blend")
print("[DONE]")
