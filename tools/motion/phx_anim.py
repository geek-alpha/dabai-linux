"""给 phx_char_v3 分件角色做 240 帧动画（无骨骼，矩阵直算）。

不用父子层级：分件模型的 object origin 多数在世界原点、顶点是世界坐标，
挂父级 + matrix_parent_inverse 在 depsgraph 未刷新时会静默错一层（实测角色
悬空 0.8m、头飞出画）。改成每个关键帧直接算世界矩阵：
    M = T(pivot) @ R @ T(-pivot)
    ob.matrix_world = M @ rest
rest 在动画前一次性记录，parent 全部清空，因此任何一帧的结果都能独立验算。
"""
import math

import bpy
from mathutils import Euler, Matrix, Vector

SCN = bpy.context.scene
FPS = 24
F0, F1 = 1, 240

HEAD = ['PHX_head', 'PHX_hair', 'PHX_eye0', 'PHX_eye1', 'PHX_iris0', 'PHX_iris1',
        'PHX_pupil0', 'PHX_pupil1', 'PHX_gloss0', 'PHX_gloss1', 'PHX_nose',
        'PHX_ala-1', 'PHX_ala1', 'PHX_earL', 'PHX_earR', 'PHX_browL', 'PHX_browR',
        'PHX_lipU', 'PHX_lipD', 'PHX_mouth']
EYES = ['PHX_eye0', 'PHX_eye1', 'PHX_iris0', 'PHX_iris1',
        'PHX_pupil0', 'PHX_pupil1', 'PHX_gloss0', 'PHX_gloss1']
def _grp(sfx):
    """按名字前缀收组：部件数随建模迭代在变，硬编码列表一改模型就 MISS。"""
    pre = ('PHX_arm' + sfx, 'PHX_cuff' + sfx, 'PHX_palm' + sfx,
           'PHX_thumb' + sfx, 'PHX_finger' + sfx)
    return [o.name for o in bpy.data.objects
            if o.type in ('MESH', 'CURVE') and o.name.startswith(pre)]


def _hand(sfx):
    pre = ('PHX_palm' + sfx, 'PHX_thumb' + sfx, 'PHX_finger' + sfx)
    return [o.name for o in bpy.data.objects
            if o.type in ('MESH', 'CURVE') and o.name.startswith(pre)]


ARM_P = _grp('1')
ARM_N = _grp('-1')
HAND_P = _hand('1')
HAND_N = _hand('-1')
BODY = ['PHX_torso', 'PHX_collar', 'PHX_neck', 'PHX_leg1', 'PHX_leg-1',
        'PHX_shoe1', 'PHX_shoe-1']

HIP = Vector((0.0, 0.0, 0.800))
NECK = Vector((0.0, 0.008, 1.290))
SHOULDER_P = Vector((0.118, 0.0, 1.185))
SHOULDER_N = Vector((-0.118, 0.0, 1.185))
WRIST_P = Vector((0.158, 0.004, 0.842))
WRIST_N = Vector((-0.158, 0.004, 0.842))

REST = {}
EYE_SCALE = {}


def snap_rest():
    bpy.context.view_layer.update()
    # 先存世界矩阵再断父级，否则 parent=None 后世界矩阵变成旧 local（坐标系），
    # REST 记错一层，后面每帧都绕着错的原点转。
    saved = {}
    for ob in bpy.data.objects:
        if ob.type in ('MESH', 'CURVE'):
            saved[ob.name] = ob.matrix_world.copy()
    for ob in bpy.data.objects:
        if ob.type in ('MESH', 'CURVE'):
            ob.parent = None
            ob.matrix_parent_inverse.identity()
            ob.matrix_world = saved[ob.name]
    bpy.context.view_layer.update()
    for ob in bpy.data.objects:
        if ob.type in ('MESH', 'CURVE'):
            REST[ob.name] = ob.matrix_world.copy()
    for n in EYES:
        ob = bpy.data.objects.get(n)
        if ob:
            EYE_SCALE[n] = tuple(ob.scale)
    print('REST_N', len(REST))


def clear_anim():
    for ob in bpy.data.objects:
        ob.animation_data_clear()
    for a in list(bpy.data.actions):
        bpy.data.actions.remove(a)


def apply(group, frame, pivot, rot=(0.0, 0.0, 0.0), offset=(0.0, 0.0, 0.0), pre=None):
    """把 group 里每个部件的世界矩阵按枢轴旋转写到 frame 的关键帧。

    pre 是父级（肩）已算好的世界矩阵，用来叠腕部这类二级枢轴；不传就是顶层。
    """
    R = Euler(rot, 'XYZ').to_matrix().to_4x4()
    M = (Matrix.Translation(Vector(offset) + pivot) @ R
         @ Matrix.Translation(-pivot))
    if pre is not None:
        M = pre @ M
    for n in group:
        ob = bpy.data.objects.get(n)
        if not ob:
            print('MISS', n)
            continue
        ob.matrix_world = M @ REST[n]
        ob.keyframe_insert('location', frame=frame)
        ob.rotation_mode = 'XYZ'
        ob.keyframe_insert('rotation_euler', frame=frame)


def breathe():
    # 一个呼吸周期 72 帧；4mm 起伏对躯干足够，头部/手臂不叠加（幅度远小于误差）
    for f in range(F0, F1 + 1, 12):
        t = (f - F0) / 72.0 * 2 * math.pi
        dz = 0.004 * math.sin(t)
        dy = 0.0014 * math.cos(t)
        apply(BODY, f, HIP, offset=(0.0, dy, dz))


def head_motion():
    marks = [
        (F0, (0.0, 0.0, 0.0)),
        (28, (0.05, 0.0, -0.07)),
        (52, (-0.02, 0.0, 0.34)),
        (84, (-0.05, 0.03, 0.40)),
        (108, (0.03, 0.0, 0.10)),
        (132, (0.0, 0.0, -0.02)),
        (176, (-0.10, 0.0, 0.07)),
        (208, (0.02, 0.0, 0.0)),
        (F1, (0.0, 0.0, 0.0)),
    ]
    for f, rot in marks:
        apply(HEAD, f, NECK, rot=rot)


WAVE = [
    (F0, (0.0, 0.0, 0.0)),
    (118, (0.0, 0.0, 0.0)),
    (146, (0.0, -1.58, -0.50)),
    (158, (0.0, -1.95, -0.62)),
    (170, (0.0, -1.72, -0.50)),
    (182, (0.0, -1.98, -0.64)),
    (194, (0.0, -1.75, -0.52)),
    (206, (0.0, -1.92, -0.60)),
    (218, (0.0, -1.20, -0.42)),
    (234, (0.0, 0.0, 0.0)),
    (F1, (0.0, 0.0, 0.0)),
]


def arm_wave():
    for f, rot in WAVE:
        apply(ARM_P, f, SHOULDER_P, rot=rot)


def wrist_wave():
    """挥手时腕部跟着扭，掌心转向镜头。

    手是臂组的成员、已按肩枢轴转过，这里必须用同一帧的肩矩阵当 pre 叠腕旋转，
    否则手会被拉回垂下的朝向，看着像从袖子里掉出来的零件。
    """
    wrot = {146: (0.10, 0.0, 0.30), 158: (0.20, 0.0, 0.52), 170: (0.16, 0.0, 0.36),
            182: (0.21, 0.0, 0.54), 194: (0.15, 0.0, 0.38), 206: (0.20, 0.0, 0.50),
            218: (0.09, 0.0, 0.22), 234: (0.0, 0.0, 0.0)}
    for f, srot in WAVE:
        R = Euler(srot, 'XYZ').to_matrix().to_4x4()
        pre = Matrix.Translation(SHOULDER_P) @ R @ Matrix.Translation(-SHOULDER_P)
        apply(HAND_P, f, WRIST_P, rot=wrot.get(f, (0.0, 0.0, 0.0)), pre=pre)


def arm_idle():
    marks = [(F0, (0.0, 0.0, 0.0)), (96, (0.0, -0.07, 0.0)),
             (168, (0.0, 0.05, 0.0)), (F1, (0.0, 0.0, 0.0))]
    for f, rot in marks:
        apply(ARM_N, f, SHOULDER_N, rot=rot)


def blink():
    for f in (34, 178, 184):
        for n, s in EYE_SCALE.items():
            ob = bpy.data.objects[n]
            for df, k in ((-3, 1.0), (0, 0.10), (3, 1.0)):
                ob.scale = (s[0], s[1], s[2] * k)
                ob.keyframe_insert('scale', frame=f + df)
            ob.scale = s


def camera():
    cd = bpy.data.cameras.get('PHX_camdata')
    if cd is None:
        cd = bpy.data.cameras.new('PHX_camdata')
    cd.lens = 50
    cd.sensor_fit = 'VERTICAL'
    cd.sensor_height = 24.0
    cam = bpy.data.objects.get('PHX_cam')
    if cam is None:
        cam = bpy.data.objects.new('PHX_cam', cd)
        SCN.collection.objects.link(cam)
    cam.data = cd
    SCN.camera = cam
    tgt = Vector((0.0, 0.0, 0.86))

    def aim(f, loc):
        cam.location = Vector(loc)
        d = tgt - cam.location
        cam.rotation_euler = d.to_track_quat('-Z', 'Y').to_euler()
        cam.keyframe_insert('location', frame=f)
        cam.keyframe_insert('rotation_euler', frame=f)

    aim(F0, (0.46, -4.45, 1.02))
    aim(120, (0.28, -4.05, 1.00))
    aim(F1, (0.10, -3.95, 1.04))
    return cam


def lights():
    for n, e in (('PHX_key', 52), ('PHX_fill', 16), ('PHX_rim', 58), ('PHX_bounce', 8)):
        o = bpy.data.objects.get(n)
        if o and o.data:
            o.data.energy = e


def setup_scene():
    SCN.render.engine = 'BLENDER_EEVEE_NEXT'
    SCN.eevee.taa_render_samples = 48
    SCN.render.resolution_x = 720
    SCN.render.resolution_y = 1080
    SCN.render.resolution_percentage = 100
    SCN.render.fps = FPS
    SCN.frame_start = F0
    SCN.frame_end = F1
    SCN.render.image_settings.file_format = 'FFMPEG'
    SCN.render.ffmpeg.format = 'MPEG4'
    SCN.render.ffmpeg.codec = 'H264'
    SCN.render.ffmpeg.constant_rate_factor = 'HIGH'
    SCN.render.filepath = r'D:\AI\dabai\data\motion_out\phx_anim_v3.mp4'
    if not bpy.data.objects.get('PHX_ground'):
        me = bpy.data.meshes.new('PHX_ground')
        me.from_pydata([(-6, -6, 0), (6, -6, 0), (6, 6, 0), (-6, 6, 0)], [], [(0, 1, 2, 3)])
        me.update()
        g = bpy.data.objects.new('PHX_ground', me)
        SCN.collection.objects.link(g)
        m = bpy.data.materials.new('PHX_groundmat')
        m.use_nodes = True
        b = next((n for n in m.node_tree.nodes if n.bl_idname == 'ShaderNodeBsdfPrincipled'), None)
        if b:
            b.inputs['Base Color'].default_value = (0.055, 0.060, 0.070, 1.0)
            b.inputs['Roughness'].default_value = 0.70
        me.materials.append(m)


def tone():
    # 线性值按 sRGB 换算后偏亮：皮肤 0.52/0.295/0.225 出图是粉白，不是肉色
    b = bpy.data.materials.get('PHX_skin')
    if b and b.use_nodes:
        n = next((x for x in b.node_tree.nodes if x.bl_idname == 'ShaderNodeBsdfPrincipled'), None)
        if n:
            n.inputs['Base Color'].default_value = (0.40, 0.215, 0.160, 1.0)
            n.inputs['Roughness'].default_value = 0.52


def build():
    clear_anim()
    snap_rest()
    breathe()
    head_motion()
    arm_wave()
    wrist_wave()
    arm_idle()
    blink()
    camera()
    lights()
    tone()
    setup_scene()
    print('BUILD_OK')


if __name__ == '__main__':
    build()
