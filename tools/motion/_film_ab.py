"""观感 A/B：同一个姿势、同一个构图框，逐项隔离变量。

V0 = 现状（深灰纯色世界 + 棋盘地面 + Filmic + 正前方机位）
V1 = V0 + HDRI 环境光 + AgX 色彩管理
V2 = V1 + 真实地面材质 + 远景纵深几何（去棋盘格）
V3 = V2 + 机位绕 40 度（侧前方，不再是正面单轴）

一次渲 4 张，用来判断"效果差"差在哪一环，别凭感觉调参数。
用法：blender.exe -b -P tools/motion/_film_ab.py
"""
import math

import bpy
from mathutils import Vector

ASSETS = r'D:\AI\dabai\data\motion_assets'
OUT = r'D:\AI\dabai\data\motion_out'
HDRI = r'D:\blender\4.5\datafiles\studiolights\world'
SENSOR_H = 24.0
POSE_SRC = 'M_SambaDance'
POSE_FRAME = 60

for ob in list(bpy.data.objects):
    bpy.data.objects.remove(ob, do_unlink=True)

SCN = bpy.context.scene


def import_glb(path, prefix):
    """只保留本次导入的骨架与蒙皮网格，动作加前缀避免多个 glb 撞名。"""
    before_ob = set(bpy.data.objects)
    before_ac = set(bpy.data.actions)
    bpy.ops.import_scene.gltf(filepath=path)
    new = [o for o in bpy.data.objects if o not in before_ob]
    arm = next(o for o in new if o.type == 'ARMATURE' and o.parent is None)
    meshes = [o for o in new if o.type == 'MESH' and any(
        mo.type == 'ARMATURE' and mo.object == arm for mo in o.modifiers)]
    for o in [x for x in new if x.type == 'MESH' and x not in meshes]:
        bpy.data.objects.remove(o, do_unlink=True)
    for a in [a for a in bpy.data.actions if a not in before_ac]:
        a.name = prefix + a.name
        a.use_fake_user = True
    return arm, meshes


mic, mic_meshes = import_glb(ASSETS + r'\Michelle.glb', 'M_')


def attach(arm, action, frame):
    """把动作挂上去并定到某帧，之后构图按这个姿势的包围盒算。"""
    ad = arm.animation_data or arm.animation_data_create()
    ad.use_nla = False
    ad.action = action
    if hasattr(ad, 'action_slot'):
        sl = list(action.slots)
        if sl:
            ad.action_slot = sl[0]
    SCN.frame_set(frame)
    bpy.context.view_layer.update()


act = bpy.data.actions.get(POSE_SRC)
if act is None:
    print('MISS_ACT', POSE_SRC, [a.name for a in bpy.data.actions])
    raise SystemExit(1)
s0 = int(round(act.frame_range[0]))
attach(mic, act, s0 + POSE_FRAME)


def world_bbox(meshes):
    dg = bpy.context.evaluated_depsgraph_get()
    lo = [1e9] * 3
    hi = [-1e9] * 3
    for m in meshes:
        ev = m.evaluated_get(dg)
        me = ev.to_mesh()
        mw = ev.matrix_world
        for v in me.vertices:
            w = mw @ v.co
            for i in range(3):
                lo[i] = min(lo[i], w[i])
                hi[i] = max(hi[i], w[i])
        ev.to_mesh_clear()
    return lo, hi


BLO, BHI = world_bbox(mic_meshes)
Z_LO, Z_HI = BLO[2], BHI[2]
X_MID = (BLO[0] + BHI[0]) / 2.0
print('BBOX z=%.3f..%.3f h=%.3f x_mid=%.3f' % (Z_LO, Z_HI, Z_HI - Z_LO, X_MID))


# ---- 灯光（四个变体共用，隔离变量） ----
def area(name, loc, target, energy, size, color=(1, 1, 1)):
    ld = bpy.data.lights.new(name, 'AREA')
    ld.energy = energy
    ld.size = size
    ld.color = color
    ob = bpy.data.objects.new(name, ld)
    SCN.collection.objects.link(ob)
    ob.location = Vector(loc)
    ob.rotation_euler = (Vector(target) - ob.location).to_track_quat(
        '-Z', 'Y').to_euler()
    return ob


area('key', (-1.5, -1.8, 2.1), (0, 0, 1.0), 380, 1.6, (1.0, 0.96, 0.90))
area('fill', (1.9, -1.4, 1.1), (0, 0, 1.0), 200, 2.2, (0.86, 0.92, 1.0))
area('rim', (0.6, 2.0, 2.3), (0, 0, 1.3), 380, 1.4, (0.92, 0.96, 1.0))
area('face', (0.35, -2.3, 1.55), (0.35, 0, 1.0), 420, 3.4, (1.0, 0.98, 0.95))


# ---- 世界 ----
def world_flat(rgb):
    w = bpy.data.worlds.new('W_flat')
    SCN.world = w
    w.use_nodes = True
    bg = next(n for n in w.node_tree.nodes if n.type == 'BACKGROUND')
    bg.inputs[0].default_value = (*rgb, 1.0)
    bg.inputs[1].default_value = 1.0


def world_hdri(name, strength=1.0):
    path = HDRI + '\\' + name + '.exr'
    w = bpy.data.worlds.new('W_' + name)
    SCN.world = w
    w.use_nodes = True
    nt = w.node_tree
    nt.nodes.clear()
    out = nt.nodes.new('ShaderNodeOutputWorld')
    bg = nt.nodes.new('ShaderNodeBackground')
    env = nt.nodes.new('ShaderNodeTexEnvironment')
    tc = nt.nodes.new('ShaderNodeTexCoord')
    mp = nt.nodes.new('ShaderNodeMapping')
    try:
        env.image = bpy.data.images.load(path, check_existing=True)
    except Exception as e:
        print('HDRI_FAIL', path, e)
        return
    mp.inputs['Rotation'].default_value = (0.0, 0.0, 0.7)
    nt.links.new(tc.outputs['Generated'], mp.inputs['Vector'])
    nt.links.new(mp.outputs['Vector'], env.inputs['Vector'])
    nt.links.new(env.outputs['Color'], bg.inputs['Color'])
    nt.links.new(bg.outputs['Background'], out.inputs['Surface'])
    bg.inputs['Strength'].default_value = strength
    print('HDRI_OK', name)


# ---- 地面 ----
def ground_checker():
    bpy.ops.mesh.primitive_plane_add(size=30, location=(0, 0, 0))
    gm = bpy.data.materials.new('ground_checker')
    gm.use_nodes = True
    nt = gm.node_tree
    gb = next(n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED')
    coord = nt.nodes.new('ShaderNodeTexCoord')
    chk = nt.nodes.new('ShaderNodeTexChecker')
    chk.inputs['Scale'].default_value = 2.0
    chk.inputs['Color1'].default_value = (0.155, 0.160, 0.172, 1)
    chk.inputs['Color2'].default_value = (0.118, 0.123, 0.133, 1)
    nt.links.new(coord.outputs['Object'], chk.inputs['Vector'])
    nt.links.new(chk.outputs['Color'], gb.inputs['Base Color'])
    gb.inputs['Roughness'].default_value = 0.40
    bpy.context.object.data.materials.append(gm)
    return bpy.context.object


def ground_real():
    """水泥/沥青地面：噪波打散色值、粗糙度局部下压出湿痕，没有棋盘格的测试感。"""
    bpy.ops.mesh.primitive_plane_add(size=60, location=(0, 0, 0))
    ob = bpy.context.object
    m = bpy.data.materials.new('ground_real')
    m.use_nodes = True
    nt = m.node_tree
    gb = next(n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED')
    coord = nt.nodes.new('ShaderNodeTexCoord')
    noise = nt.nodes.new('ShaderNodeTexNoise')
    noise.inputs['Scale'].default_value = 3.2
    noise.inputs['Detail'].default_value = 8.0
    nt.links.new(coord.outputs['Object'], noise.inputs['Vector'])
    ramp = nt.nodes.new('ShaderNodeValToRGB')
    ramp.color_ramp.elements[0].position = 0.36
    ramp.color_ramp.elements[0].color = (0.085, 0.088, 0.095, 1)
    ramp.color_ramp.elements[1].position = 0.72
    ramp.color_ramp.elements[1].color = (0.215, 0.212, 0.205, 1)
    nt.links.new(noise.outputs['Fac'], ramp.inputs['Fac'])
    nt.links.new(ramp.outputs['Color'], gb.inputs['Base Color'])
    rgh = nt.nodes.new('ShaderNodeMapRange')
    rgh.inputs['To Min'].default_value = 0.14
    rgh.inputs['To Max'].default_value = 0.52
    nt.links.new(noise.outputs['Fac'], rgh.inputs['Value'])
    nt.links.new(rgh.outputs['Result'], gb.inputs['Roughness'])
    bump = nt.nodes.new('ShaderNodeBump')
    bump.inputs['Strength'].default_value = 0.12
    nt.links.new(noise.outputs['Fac'], bump.inputs['Height'])
    nt.links.new(bump.outputs['Normal'], gb.inputs['Normal'])
    ob.data.materials.append(m)
    return ob


def far_backdrop():
    """远景纵深：几根柱体拉开空间层次，让画面不是"人悬浮在空地上"。"""
    m = bpy.data.materials.new('far_concrete')
    m.use_nodes = True
    b = next(n for n in m.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
    b.inputs['Base Color'].default_value = (0.20, 0.20, 0.205, 1)
    b.inputs['Roughness'].default_value = 0.75
    cols = [(-6.5, 7.0, 4.6), (5.2, 8.5, 3.4), (-2.0, 12.0, 6.2),
            (8.0, 14.0, 5.0), (-9.5, 16.0, 4.0)]
    for i, (x, y, h) in enumerate(cols):
        bpy.ops.mesh.primitive_cube_add(size=1.0,
                                        location=(x, y, h / 2.0))
        c = bpy.context.object
        c.name = 'col_%d' % i
        c.scale = (0.9, 0.9, h)
        c.data.materials.append(m)


# ---- 机位 ----
def make_cam(lens, cover, az_deg, z0, z1, x_off=0.26):
    """az=0 在正前（-Y），az>0 绕角色转到侧前方；视线始终看向同一构图中心。"""
    d = cover * lens / SENSOR_H
    cz = (z0 + z1) / 2.0
    cx = X_MID + x_off
    az = az_deg * 3.14159265 / 180.0
    loc = (cx + d * math.sin(az), -d * math.cos(az), cz)
    cd = bpy.data.cameras.new('CAM')
    cd.sensor_fit = 'VERTICAL'
    cd.sensor_height = SENSOR_H
    cd.lens = lens
    cd.dof.use_dof = True
    cd.dof.aperture_fstop = 5.6
    ob = bpy.data.objects.new('CAM', cd)
    SCN.collection.objects.link(ob)
    ob.location = Vector(loc)
    ob.rotation_euler = (Vector((X_MID, 0.0, cz)) - ob.location).to_track_quat(
        '-Z', 'Y').to_euler()
    cd.dof.focus_distance = (Vector((X_MID, 0.0, cz)) - ob.location).length
    return ob


# ---- 渲染设置（共用） ----
SCN.render.engine = 'BLENDER_EEVEE_NEXT'
SCN.eevee.taa_render_samples = 48
SCN.render.resolution_x = 720
SCN.render.resolution_y = 1080
SCN.render.resolution_percentage = 100
SCN.render.image_settings.file_format = 'PNG'
LENS = 52.0
COVER = (Z_HI + 0.30) - (Z_LO - 0.24)

VARIANTS = [
    # tag, world, ground, backdrop, az, view_transform, look
    ('V0_asis',   ('flat', (0.075, 0.080, 0.095)), 'checker', False, 0.0,
     'Filmic', 'Medium High Contrast'),
    ('V1_hdri',   ('hdri', 'sunset', 1.0), 'checker', False, 0.0,
     'AgX', 'AgX - Medium High Contrast'),
    ('V2_set',    ('hdri', 'sunset', 1.0), 'real', True, 0.0,
     'AgX', 'AgX - Medium High Contrast'),
    ('V3_side',   ('hdri', 'sunset', 1.0), 'real', True, 40.0,
     'AgX', 'AgX - Medium High Contrast'),
]

for tag, wspec, gkind, backdrop, az, vt, look in VARIANTS:
    # 清掉上一轮的地面/远景/相机
    for o in [o for o in bpy.data.objects
              if o.name.startswith(('col_', 'Plane', 'CAM'))]:
        bpy.data.objects.remove(o, do_unlink=True)

    if wspec[0] == 'flat':
        world_flat(wspec[1])
    else:
        world_hdri(wspec[1], wspec[2])

    if gkind == 'checker':
        ground_checker()
    else:
        ground_real()
    if backdrop:
        far_backdrop()

    cam = make_cam(LENS, COVER, az, Z_LO - 0.24, Z_HI + 0.30)
    SCN.camera = cam

    try:
        SCN.view_settings.view_transform = vt
    except Exception as e:
        print('VT_FAIL', tag, vt, e)
    try:
        SCN.view_settings.look = look
    except Exception as e:
        print('LOOK_FAIL', tag, look, e)
    print('SET', tag, 'vt=%s look=%s az=%.0f world=%s ground=%s'
          % (SCN.view_settings.view_transform, SCN.view_settings.look,
             az, wspec[0], gkind))

    SCN.render.filepath = OUT + r'\ab_%s.png' % tag
    bpy.ops.render.render(write_still=True)
    print('AB_OK', tag, SCN.render.filepath, 'cam=(%.2f,%.2f,%.2f)'
          % (cam.location.x, cam.location.y, cam.location.z))
