#!/usr/bin/env python3
"""《最后一舞》整片编排：11 镜、2016 帧、84 秒。

场景/灯光来自 phx_stage，演员是自建的 PHX 19 骨（phx_build + phx_rig），
动作靠 phx_retarget 从两个 mixamorig: donor 搬过来：
  X_*  = Xbot.glb 的 idle / walk / agree / sad_pose（站、走、鞠躬前的迟疑）
  M_*  = Michelle.glb 的 SambaDance（438 帧，全片唯一的舞蹈来源）

镜头之间是硬切，所以每镜独立取源帧、不需要姿势过渡——这正是分镜表的设计，
也省掉最容易出穿帮的插值环节。切镜靠 timeline marker 绑相机。

用法：
    blender.exe -b -P tools\\motion\\phx_lastdance.py            # 全片渲帧
    blender.exe -b -P tools\\motion\\phx_lastdance.py -- stills   # 每镜首帧各渲一张
    blender.exe -b -P tools\\motion\\phx_lastdance.py -- lowsamp  # 半分辨率低采样预览
"""
import sys

import bpy
from mathutils import Vector

sys.path.insert(0, r'D:\AI\dabai\tools\motion')

import phx_build            # noqa: E402
import phx_retarget         # noqa: E402
import phx_rig              # noqa: E402
import phx_stage            # noqa: E402

ASSETS = r'D:\AI\dabai\data\motion_assets'
OUT = r'D:\AI\dabai\data\motion_out\last'
FRAMES = r'D:\AI\dabai\data\motion_out\last_frames'
BLEND = r'D:\AI\dabai\data\motion_out\last.blend'
FPS = 24
LAST_FRAME = 2016

RAW = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
STILLS = 'stills' in RAW
LOWSAMP = 'lowsamp' in RAW
PROBE = 'probe' in RAW      # 不渲图，量每镜中间帧的接地/身高，判断动作有没有飘
SAVE = 'save' in RAW        # 存成 .blend，之后调灯/机位开这个文件，不必重烘 2016 帧

# 头身比修正：4.7 头身在剪影里读成小孩，缩 head 骨到 0.74 头身≈6.3。
CRAFT = {'head': (0.74, (0.0, 0.0, -0.022))}

# 机位：(名, 相机位置, 看向, 焦距, f-stop, 对焦距离)。az 都在观众席一侧。
CAMS = {
    'far':     ((3.1, -14.6, 3.9), (0.0, 0.4, 1.15), 35, None, None),
    'full_low': ((0.0, -55.0 / 10, 0.12), (0.0, 0.2, 1.05), 32, None, None),
    'mid_side': ((-4.2, -5.2, 1.35), (0.0, 0.2, 1.00), 40, None, None),
    'full':    ((0.0, -4.6, 1.05), (0.0, 0.2, 0.98), 45, None, None),
    'waist':   ((-3.6, -6.0, 1.02), (0.0, 0.2, 0.95), 50, None, None),
    # 镜6：她伸手向空座位，人和空椅子同框，30mm 广角装得下两者。
    'invite':  ((3.4, -2.2, 2.3), (-0.6, -5.5, 1.0), 30, None, None),
    'blackout': ((0.0, -4.2, 1.02), (0.0, 0.2, 1.0), 42, None, None),
    'dark_mid': ((-4.6, -5.6, 1.20), (0.0, 0.2, 1.00), 45, None, None),
    'bow':     ((2.6, -5.4, 1.55), (0.0, 0.6, 1.05), 45, None, None),
}

# 每镜：(起帧, 止帧, 机位, donor, 动作, 源起帧, 源帧推进速度, 起点位移, 终点位移)
# 位移是 (x, y) 台面坐标；源帧 = 源起帧 + (f-起帧)*速度。
SHOTS = [
    (1,    96,  'far',     'X', 'X_idle',       0,   1.0, (1.05, 1.30), (1.05, 1.30)),
    (97,   216, 'full_low', 'X', 'X_walk',      0,   1.6, (1.05, 1.30), (0.05, 0.25)),
    (217,  336, 'mid_side', 'X', 'X_idle',      0,   0.9, (0.05, 0.25), (0.0, 0.2)),
    (337,  528, 'full',    'M', 'M_SambaDance', 30,  1.0, (0.0, 0.2),    (0.0, 0.2)),
    (529,  744, 'waist',   'M', 'M_SambaDance', 222, 1.0, (0.0, 0.2),    (0.0, 0.2)),
    (745,  888, 'invite',  'M', 'M_SambaDance', 60,  1.0, (0.0, 0.2),    (0.0, 0.2)),
    (889,  1080, 'blackout', 'X', 'X_idle',     0,   0.7, (0.0, 0.2),    (0.0, 0.2)),
    (1081, 1296, 'dark_mid', 'M', 'M_SambaDance', 100, 1.0, (0.0, 0.2),  (0.0, 0.2)),
    (1297, 1536, 'full',   'M', 'M_SambaDance', 200, 1.0, (0.0, 0.2),    (0.0, 0.2)),
    (1537, 1776, 'bow',    'X', 'X_agree',      0,   0.8, (0.0, 0.2),    (-2.1, 1.4)),
    (1777, LAST_FRAME, 'bow', 'X', 'X_agree',   0,   0.0, (-2.1, 1.4),   (-2.1, 1.4)),
]


def strip_set():
    """进剧场前清场：phx_build 的棚拍灯/相机，以及 -b 默认场景里那个 2m 的 Cube。

    那个 Cube 只删 PHX_* 是删不掉的，它会正好把角色腰以下包住，渲出来像锯断。
    """
    for ob in [o for o in bpy.data.objects
               if o.type in ('LIGHT', 'CAMERA')
               or (o.type == 'MESH' and not o.name.startswith('PHX_'))]:
        bpy.data.objects.remove(ob, do_unlink=True)


def load_src(path, prefix, park_at=60.0):
    """导入一个 mixamorig: donor，只留骨架和动作，挪出取景框。"""
    before = set(bpy.data.objects)
    before_ac = set(bpy.data.actions)
    bpy.ops.import_scene.gltf(filepath=path)
    new = [o for o in bpy.data.objects if o not in before]
    arm = next(o for o in new if o.type == 'ARMATURE' and o.parent is None)
    for a in [a for a in bpy.data.actions if a not in before_ac]:
        a.name = prefix + a.name
        a.use_fake_user = True
    arm.location.x += park_at
    for o in new:
        if o is not arm:
            o.hide_render = True
            o.location.x += park_at
    acts = {a.name: a for a in bpy.data.actions if a.name.startswith(prefix)}
    return arm, acts


def use_action(donor, act):
    ad = donor.animation_data or donor.animation_data_create()
    ad.use_nla = False
    ad.action = act
    if hasattr(ad, 'action_slot') and list(act.slots):
        ad.action_slot = list(act.slots)[0]


def setup():
    """搭好整个片子需要的世界，返回 (演员骨架, donor 表, retarget 表, 灯)。"""
    phx_build.build_all(head_only=False)
    strip_set()
    arm = phx_rig.rig_all()
    phx_rig.hide_face_details()
    for pb in arm.pose.bones:
        pb.rotation_mode = 'QUATERNION'
    arm.animation_data_create()

    donors, retargets = {}, {}
    for key, fname, prefix in (('X', r'\Xbot.glb', 'X_'),
                               ('M', r'\Michelle.glb', 'M_')):
        donor, acts = load_src(ASSETS + fname, prefix)
        donors[key] = (donor, acts)
        retargets[key] = phx_retarget.Retarget(arm, donor)
        print('DONOR %s acts=%s' % (key, sorted(acts)))

    lights = phx_stage.build_stage()
    phx_stage.setup_render()
    return arm, donors, retargets, lights


import math

from mathutils import Quaternion

SCN = bpy.context.scene


def _env(f, keys):
    """线性包络，keys=[(frame, value), ...]。"""
    if f <= keys[0][0]:
        return keys[0][1]
    for (fa, va), (fb, vb) in zip(keys, keys[1:]):
        if fa <= f <= fb:
            return va if fb == fa else va + (vb - va) * (f - fa) / (fb - fa)
    return keys[-1][1]


REST_FOOT_Z = 0.075   # foot 骨 head 在 rest 姿态下的高度


def _foot_low(arm):
    """两脚里位置更低的那只脚的离地高度。"""
    return min((arm.matrix_world @ arm.pose.bones[n].head).z
               for n in ('foot.L', 'foot.R'))


def bake_pose(arm, donors, retargets):
    """逐帧把 11 镜的动作烘成关键帧。镜头之间硬切，所以不需要姿势过渡。

    每镜烘两遍：第一遍不带竖向下移，只量这一镜里最低的脚点；第二遍把这个差值
    当成恒定 hip 偏移写进关键帧。Mixamo 动作的骨盆高度和自建骨 rest 不一样，
    不补就会整整一镜浮空 8cm（probe 里 s05 的 minz=+0.082 就是它）。
    """
    for f0, f1, _cam, dk, act_name, s0, speed, p0, p1 in SHOTS:
        donor, acts = donors[dk]
        act = acts.get(act_name)
        if act is None:
            print('MISS_ACT', act_name, sorted(acts))
            continue
        use_action(donor, act)
        rt = retargets[dk]
        rt.craft = CRAFT
        span = max(1, f1 - f0)

        low = 1e9
        for f in range(f0, f1 + 1):
            rt.apply(s0 + (f - f0) * speed)
            low = min(low, _foot_low(arm))
        dz = REST_FOOT_Z - low

        for f in range(f0, f1 + 1):
            t = (f - f0) / span
            off = Vector((p0[0] + (p1[0] - p0[0]) * t,
                          p0[1] + (p1[1] - p0[1]) * t, dz))
            rt.apply(s0 + (f - f0) * speed, hip_offset=off)
            for pb in arm.pose.bones:
                pb.keyframe_insert('rotation_quaternion', frame=f, group=pb.name)
                pb.keyframe_insert('location', frame=f, group=pb.name)
                pb.keyframe_insert('scale', frame=f, group=pb.name)
        print('BAKED %d-%d %s dz=%+.3f' % (f0, f1, act_name, dz))


def add_bow(arm):
    """镜10 的鞠躬。源库里没有鞠躬（X_agree 只是个点头），叠一个前倾包络
    比硬塞一段不匹配的动作干净：走路的动作照放，上半身自己折下去。"""
    curve = [(1537, 0.0), (1600, 1.0), (1690, 1.0), (1740, 0.0)]
    for f in range(1537, 1777):
        w = _env(f, curve)
        for name, share in (('chest', 0.55), ('spine', 0.30), ('neck', 0.15)):
            pb = arm.pose.bones[name]
            pb.rotation_quaternion = pb.rotation_quaternion.copy() @ Quaternion(
                (1.0, 0.0, 0.0), math.radians(46.0) * w * share)
            pb.keyframe_insert('rotation_quaternion', frame=f, group=name)


def bake_lights():
    """灯是本片的第二个演员：44 秒灯灭、64 秒灯回、最后逐格熄。

    镜7 的「脚下余光」单独一盏窄角灯——用主光调低能量做不到那个效果，
    主光是宽角，压低只会让整个台面发灰。
    """
    phx_stage.add_spot('ST_L_foot', (0.0, 0.9, 4.9), (0.0, 0.2, 0.12), 0.0,
                       angle=13, blend=0.7)
    plan = {
        'ST_L_key':   [(1, 4200), (888, 4200), (891, 0), (1296, 0), (1299, 4200),
                       (1636, 4200), (1640, 0)],
        'ST_L_spill': [(1, 780), (888, 780), (891, 150), (1296, 150), (1299, 780),
                       (1660, 780), (1664, 210)],
        'ST_L_rim2':  [(1, 700), (888, 700), (891, 0), (1296, 0), (1299, 700),
                       (1704, 700), (1708, 0)],
        'ST_L_rim':   [(1, 1600), (888, 1600), (891, 0), (1296, 0), (1299, 1600),
                       (1748, 1600), (1752, 0)],
        'ST_L_foot':  [(1, 0), (891, 1500), (1296, 1500), (1299, 0)],
    }
    for name, keys in plan.items():
        ld = bpy.data.lights.get(name)
        if ld is None:
            print('MISS_LIGHT', name)
            continue
        for f, e in keys:
            ld.energy = e
            ld.keyframe_insert('energy', frame=f)
    print('LIGHTS_BAKED')


def make_cam(name, loc, tgt, lens, fstop=None):
    cd = bpy.data.cameras.new('CAM_' + name)
    cd.lens = lens
    cd.sensor_fit = 'HORIZONTAL'
    cd.sensor_width = 36.0
    cd.clip_start = 0.05
    cd.clip_end = 90.0
    ob = bpy.data.objects.new('CAM_' + name, cd)
    SCN.collection.objects.link(ob)
    ob.location = Vector(loc)
    ob.rotation_euler = (Vector(tgt) - ob.location).to_track_quat('-Z', 'Y').to_euler()
    if fstop:
        cd.dof.use_dof = True
        cd.dof.aperture_fstop = fstop
        cd.dof.focus_distance = (Vector(tgt) - ob.location).length
    return ob


def bake_cams():
    cams = {name: make_cam(name, s[0], s[1], s[2], s[3])
            for name, s in CAMS.items()}
    for shot in SHOTS:
        m = SCN.timeline_markers.new('cam_%d' % shot[0], frame=shot[0])
        m.camera = cams[shot[2]]
    print('CAMS_BAKED', len(cams))
    return cams


import os


def render_stills():
    """每镜中间帧各渲一张，先把构图/灯/姿势过一遍，别拿 1776 帧试错。"""
    os.makedirs(OUT, exist_ok=True)
    for i, shot in enumerate(SHOTS, 1):
        SCN.frame_set(shot[0] + (shot[1] - shot[0]) // 2)
        SCN.render.filepath = os.path.join(OUT, 's%02d.png' % i)
        bpy.ops.render.render(write_still=True)
        print('STILL s%02d' % i)


def probe_pose(arm):
    """量接地：每镜中间帧算全体 PHX_* 网格的世界 z 范围。

    脚底建模在 z=0，正常站姿 minz 必须贴 0（|minz|<0.03）；maxz 是头顶，
    约 1.55（head 骨缩到 0.74 后）。minz 飞天或 maxz 忽然掉到 0.5，说明
    那一段动作的 up 轴搬错了——横躺、悬浮都是这么读出来的。
    """
    dg = bpy.context.evaluated_depsgraph_get()
    for i, shot in enumerate(SHOTS, 1):
        f = shot[0] + (shot[1] - shot[0]) // 2
        SCN.frame_set(f)
        dg.update()
        zs = []
        for ob in bpy.data.objects:
            if ob.type != 'MESH' or not ob.name.startswith('PHX_'):
                continue
            ev = ob.evaluated_get(dg)
            me = ev.to_mesh()
            mw = ev.matrix_world
            zs.extend((mw @ v.co).z for v in me.vertices)
            ev.to_mesh_clear()
        if not zs:
            print('PROBE s%02d NO_MESH' % i)
            continue
        hips = arm.pose.bones['hips']
        print('PROBE s%02d f=%d minz=%+.3f maxz=%+.3f h=%+.3f '
              'hips=(%.2f,%.2f,%.2f)' % (
                  i, f, min(zs), max(zs), max(zs) - min(zs),
                  *(arm.matrix_world @ hips.head)))


def render_all():
    os.makedirs(FRAMES, exist_ok=True)
    SCN.frame_start = 1
    SCN.frame_end = LAST_FRAME
    SCN.render.filepath = os.path.join(FRAMES, 'f_')
    SCN.render.image_settings.file_format = 'PNG'
    if LOWSAMP:
        SCN.render.resolution_percentage = 50
        SCN.eevee.taa_render_samples = 8
    bpy.ops.render.render(animation=True)
    print('RENDER_DONE', FRAMES)


def main():
    arm, donors, retargets, lights = setup()
    bake_pose(arm, donors, retargets)
    add_bow(arm)
    bake_lights()
    bake_cams()
    if PROBE:
        probe_pose(arm)
    elif SAVE and not STILLS:
        bpy.ops.wm.save_as_mainfile(filepath=BLEND)
        print('SAVED', BLEND)

    if STILLS:
        render_stills()
    elif not PROBE:
        render_all()
    print('LASTDANCE_OK')


if __name__ == '__main__':
    main()
