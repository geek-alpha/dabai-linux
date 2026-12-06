#!/usr/bin/env python3
"""《最后一舞》场景与机位验证：建空剧场 + Michelle 站姿，渲 4 张关键构图。

跑法：blender.exe -b -P tools/motion/_diag_stage.py

坐标系（沿用 phx_film.py）：角色脚底在 z=0，面朝 -Y。所以观众席铺在 -Y 一侧，
舞台后墙在 +Y。观众席地面比台面低 0.95m——低机位仰拍才有"台上"的压迫感。
"""
import bmesh
import math
import sys

import bpy
from mathutils import Vector

ASSETS = r'D:\AI\dabai\data\motion_assets'
OUT = r'D:\AI\dabai\data\motion_out'

SCN = bpy.context.scene
for ob in list(bpy.data.objects):
    bpy.data.objects.remove(ob, do_unlink=True)

STAGE_Z = 0.0
AUD_Z = -0.95
AUD_FRONT = -6.2      # 第一排。台唇到首排留出乐池宽度，真实剧场是这样的，
                      # 而且椅子贴得太近时，仰拍会看到一排排方块顶面，穿帮
AUD_ROWS = 12
ROW_PITCH = 0.86
SEATS = 16
SEAT_PITCH = 0.56


def link(ob):
    SCN.collection.objects.link(ob)
    return ob


def box(bm, cx, cy, cz, sx, sy, sz):
    """往同一个 bmesh 里丢一个轴对齐方块，中心 + 尺寸。"""
    verts = []
    for dz in (-0.5, 0.5):
        for dy in (-0.5, 0.5):
            for dx in (-0.5, 0.5):
                verts.append(bm.verts.new((cx + dx * sx, cy + dy * sy, cz + dz * sz)))
    idx = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1),
           (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    for f in idx:
        try:
            bm.faces.new([verts[i] for i in f])
        except ValueError:
            pass


def mesh_from(name, fill, mat):
    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    fill(bm)
    bm.to_mesh(me)
    bm.free()
    ob = link(bpy.data.objects.new(name, me))
    ob.data.materials.append(mat)
    return ob


def mat(name, color, rough=0.6, metal=0.0, emit=None, emit_str=0.0):
    m = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    m.use_nodes = True
    # 节点名会随界面语言变，按类型取，别按名字
    bsdf = next(n for n in m.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
    bsdf.inputs['Base Color'].default_value = (*color, 1.0)
    bsdf.inputs['Roughness'].default_value = rough
    bsdf.inputs['Metallic'].default_value = metal
    if emit is not None:
        bsdf.inputs['Emission Color'].default_value = (*emit, 1.0)
        bsdf.inputs['Emission Strength'].default_value = emit_str
    return m


M_SEAT = mat('ST_seat', (0.030, 0.018, 0.016), 0.75)
M_FLOOR = mat('ST_floor', (0.020, 0.016, 0.014), 0.9)
M_STAGE = mat('ST_stage', (0.030, 0.021, 0.016), 0.82)
M_WALL = mat('ST_wall', (0.014, 0.013, 0.013), 0.95)
M_CURTAIN = mat('ST_curtain', (0.075, 0.010, 0.012), 0.85)


# ---- 观众席：一排排空椅子，是本片最重要的道具 ----
def fill_seats(bm):
    for r in range(AUD_ROWS):
        y = AUD_FRONT - r * ROW_PITCH
        for s in range(SEATS):
            x = (s - (SEATS - 1) / 2.0) * SEAT_PITCH
            box(bm, x, y, AUD_Z + 0.44, SEAT_PITCH * 0.82, 0.46, 0.10)   # 座面
            box(bm, x, y - 0.21, AUD_Z + 0.72, SEAT_PITCH * 0.82, 0.07, 0.52)  # 靠背
    return


mesh_from('ST_seats', fill_seats, M_SEAT)

mesh_from('ST_audfloor', lambda bm: box(
    bm, 0, AUD_FRONT - (AUD_ROWS - 1) * ROW_PITCH / 2 - 1.2, AUD_Z - 0.02,
    5.4, AUD_ROWS * ROW_PITCH + 3.0, 0.04), M_FLOOR)

# 台面 + 台唇：台比观众席高 0.95，边沿要看得见，不然像飘在空中
mesh_from('ST_stagefloor', lambda bm: box(
    bm, 0, 0.6, STAGE_Z - 0.06, 5.0, 4.0, 0.12), M_STAGE)
mesh_from('ST_stagelip', lambda bm: box(
    bm, 0, AUD_FRONT + 0.55, (AUD_Z + STAGE_Z) / 2, 5.0, 0.22,
    STAGE_Z - AUD_Z), M_STAGE)

# 后墙与侧幕
mesh_from('ST_backwall', lambda bm: box(
    bm, 0, 4.2, 1.6, 12.0, 0.15, 4.4), M_WALL)
for sx in (-1, 1):
    mesh_from('ST_curtain_%d' % sx, lambda bm, sx=sx: box(
        bm, sx * 2.85, 1.9, 1.5, 0.30, 3.6, 4.2), M_CURTAIN)

# 顶光灯具本体（看得见的那盏灯）
mesh_from('ST_lamp', lambda bm: box(
    bm, 0, 0.9, 5.1, 0.5, 0.5, 0.28), M_WALL)


# ---- 体积雾：没有它就没有"光柱"，空场也不显大 ----
def fill_fog(bm):
    box(bm, 0, -4.0, 1.8, 13.0, 24.0, 6.4)


fog_ob = mesh_from('ST_fog', fill_fog, mat('ST_fog_mat', (0.5, 0.5, 0.5), 1.0))
m = fog_ob.data.materials[0]
nt = m.node_tree
vol = nt.nodes.new('ShaderNodeVolumePrincipled')
vol.inputs['Density'].default_value = 0.022
vol.inputs['Color'].default_value = (0.9, 0.92, 1.0, 1.0)
outn = next(n for n in nt.nodes if n.type == 'OUTPUT_MATERIAL')
nt.links.new(vol.outputs['Volume'], outn.inputs['Volume'])
fog_ob.visible_shadow = False


# ---- 灯光 ----
def add_spot(name, loc, target, energy, angle=24.0, blend=0.35, color=(1, 1, 1)):
    ld = bpy.data.lights.get(name) or bpy.data.lights.new(name, 'SPOT')
    ld.energy = energy
    ld.spot_size = math.radians(angle)
    ld.spot_blend = blend
    ld.color = color
    ld.shadow_soft_size = 0.10
    ob = link(bpy.data.objects.new(name, ld))
    ob.location = Vector(loc)
    d = Vector(target) - ob.location
    ob.rotation_euler = d.to_track_quat('-Z', 'Y').to_euler()
    return ob


# 顶光：主光源。blend 从 0.25 提到 0.55——0.25 时地面那个光斑是个硬白圆，
# 像贴了张纸，真实顶灯是边缘化开的。
KEY = add_spot('L_key', (0.0, 0.9, 5.0), (0.0, 0.0, 0.9), 4200, angle=26, blend=0.55)
# 漏光：真实剧场里观众席是被舞台漏出来的光照亮的。没有这盏，观众席全黑，
# 「一排排空椅子」这个全片最重要的意象就看不见了。
SPILL = add_spot('L_spill', (0.0, 2.1, 4.6), (0.0, -9.0, -0.3), 780,
                 angle=48, blend=0.9, color=(0.60, 0.70, 1.0))
SPILL.data.use_shadow = False
# 正后方逆光：把人压成剪影。这是绕开「脸还不会演」的办法——观众看见轮廓
# 和动作，看不见塑料质感。
RIM = add_spot('L_rim', (0.0, 3.9, 2.3), (0.0, -0.6, 1.05), 1600,
               angle=34, blend=0.5, color=(1.0, 0.90, 0.78))
# 主光已经给了一个影子，逆光再投一个就成双影了，穿帮。
RIM.data.use_shadow = False
# 侧逆光：勾一条肩线，不然剪影是块平黑。
RIM2 = add_spot('L_rim2', (-3.4, 2.2, 2.8), (0.0, 0.0, 1.1), 700,
                angle=26, blend=0.6, color=(0.92, 0.94, 1.0))

world = bpy.data.worlds.get('World') or bpy.data.worlds.new('World')
SCN.world = world
world.use_nodes = True
world.node_tree.nodes['Background'].inputs['Color'].default_value = (0.004, 0.005, 0.008, 1)
world.node_tree.nodes['Background'].inputs['Strength'].default_value = 1.0


# ---- 角色：Michelle + 一帧 idle 站姿 ----
def import_glb(path, prefix):
    before_ob = set(bpy.data.objects)
    before_ac = set(bpy.data.actions)
    bpy.ops.import_scene.gltf(filepath=path)
    new = [o for o in bpy.data.objects if o not in before_ob]
    arm = next(o for o in new if o.type == 'ARMATURE' and o.parent is None)
    for o in [x for x in new if x.type == 'MESH' and x.parent is not arm]:
        bpy.data.objects.remove(o, do_unlink=True)
    for a in [a for a in bpy.data.actions if a not in before_ac]:
        a.name = prefix + a.name
        a.use_fake_user = True
    return arm


xbot = import_glb(ASSETS + r'\Xbot.glb', 'X_')
mic = import_glb(ASSETS + r'\Michelle.glb', 'M_')
for o in list(bpy.data.objects):
    if o is xbot or o.parent is xbot:
        o.location.x += 80.0
        if o.type == 'MESH':
            o.hide_render = True

idle = bpy.data.actions.get('X_idle')
src = 12
ad = xbot.animation_data or xbot.animation_data_create()
ad.action = idle
if hasattr(ad, 'action_slot') and list(idle.slots):
    ad.action_slot = list(idle.slots)[0]
SCN.frame_set(src)
bpy.context.view_layer.update()
pose = {pb.name: pb.rotation_quaternion.copy() for pb in xbot.pose.bones}

mic.animation_data_clear()
for pb in mic.pose.bones:
    if pb.name in pose:
        pb.rotation_mode = 'QUATERNION'
        pb.rotation_quaternion = pose[pb.name]
bpy.context.view_layer.update()


# ---- 渲染设置 ----
try:
    SCN.render.engine = 'BLENDER_EEVEE_NEXT'
except TypeError:
    SCN.render.engine = 'BLENDER_EEVEE'
ev = SCN.eevee
for attr, val in (('taa_render_samples', 64), ('use_raytracing', True),
                  ('volumetric_tile_size', '4'), ('volumetric_samples', 128),
                  ('volumetric_start', 0.4), ('volumetric_end', 22.0)):
    if hasattr(ev, attr):
        try:
            setattr(ev, attr, val)
        except Exception:
            pass
SCN.render.resolution_x = 1280
SCN.render.resolution_y = 720
SCN.render.film_transparent = False
SCN.view_settings.view_transform = 'AgX'
SCN.view_settings.look = 'AgX - Medium High Contrast'


def shot(name, loc, target, lens=40, fstop=None, focus=None):
    cd = bpy.data.cameras.get('stag_cam') or bpy.data.cameras.new('stag_cam')
    cam = bpy.data.objects.get('stag_cam')
    if cam is None:
        cam = link(bpy.data.objects.new('stag_cam', cd))
    cam.data = cd
    cam.data.lens = lens
    cam.data.sensor_fit = 'HORIZONTAL'
    cam.data.sensor_width = 36.0
    cam.data.clip_start = 0.05
    SCN.camera = cam
    cam.location = Vector(loc)
    d = Vector(target) - cam.location
    cam.rotation_euler = d.to_track_quat('-Z', 'Y').to_euler()
    cam.data.dof.use_dof = fstop is not None
    if fstop is not None:
        cam.data.dof.focus_object = None
        cam.data.dof.focus_distance = (Vector(focus) - cam.location).length
        cam.data.dof.aperture_fstop = fstop
    SCN.render.filepath = OUT + '\\' + name
    bpy.ops.render.render(write_still=True)
    print('SHOT', name)


# 镜1 大远景：观众席背影占下半，她在光柱里很小
shot('phx_stage_s1.png', (3.1, -14.6, 3.9), (0.0, 0.4, 1.15), lens=35)
# 镜2 全景低机位：仰，台沿压在前景
shot('phx_stage_s2.png', (0.0, -5.5, 0.12), (0.0, 0.2, 1.05), lens=32)
# 镜4 正面全景：舞蹈主镜头
shot('phx_stage_s4.png', (0.0, -4.6, 1.05), (0.0, 0.2, 0.98), lens=45)
# 镜6 近景：不走正面。正面就是那张塑料脸，走 3/4 侧背面，只给下颌到肩的轮廓
shot('phx_stage_s6.png', (1.05, -2.35, 1.62), (0.0, 0.15, 1.40), lens=85,
     fstop=2.0, focus=(0.0, 0.15, 1.42))
# 镜5 肩上方中近景：跳开之后的重点镜头，身体要大、脸入黑
shot('phx_stage_s5.png', (-1.55, -2.55, 1.85), (0.10, 0.05, 1.15), lens=65,
     fstop=2.4, focus=(0.10, 0.05, 1.20))
print('DIAG_STAGE_OK')
