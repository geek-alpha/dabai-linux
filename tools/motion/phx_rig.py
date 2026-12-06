"""给 PHX 分件角色建骨架 + 几何式蒙皮权重。

不用 parent_set(ARMATURE_AUTO)：headless 下热扩散在分离部件上常直接抛
'Bone Heat Weighting: failed to find solution'，失败点不可控。这里按顶点到
骨段的距离自己算权重；每个部件只在自己的候选骨里分配，左右按 object 名隔离，
不会出现"左腿顶点被右腿骨拉走"。

权重口径：距离骨段越近权重越高（power=3），只保留最近 2 根骨。膝/肘正好
两根骨等距，自然得到 50/50 过渡，弯关节时是平滑弧而不是折角。
"""
import bpy
from mathutils import Vector

RIG_NAME = 'PHX_rig'

# (骨名, head, tail, parent)  —— 坐标从 phx_build.py 的 loft 环反推：
# 髋 z=0.800、膝 z=0.430（腿 loft 0.400 环）、踝 z=0.075、肩 z=1.185、肘 z=1.000
SPINE = [
    ('hips',  (0.0, 0.0, 0.800), (0.0, 0.0, 0.920), None),
    ('spine', (0.0, 0.0, 0.920), (0.0, 0.0, 1.060), 'hips'),
    ('chest', (0.0, 0.0, 1.060), (0.0, 0.0, 1.190), 'spine'),
    ('neck',  (0.0, 0.008, 1.190), (0.0, 0.008, 1.290), 'chest'),
    ('head',  (0.0, 0.008, 1.290), (0.0, 0.008, 1.450), 'neck'),
]

LIMB = []
for _s, _x in ((1, 'L'), (-1, 'R')):
    LIMB += [
        ('shoulder.' + _x, (_s * 0.030, 0.0, 1.170), (_s * 0.118, 0.0, 1.185), 'chest'),
        ('upperarm.' + _x, (_s * 0.118, 0.0, 1.185), (_s * 0.152, 0.010, 1.000), 'shoulder.' + _x),
        ('forearm.' + _x, (_s * 0.152, 0.010, 1.000), (_s * 0.158, 0.004, 0.842), 'upperarm.' + _x),
        ('hand.' + _x, (_s * 0.158, 0.004, 0.842), (_s * 0.158, 0.004, 0.665), 'forearm.' + _x),
        ('thigh.' + _x, (_s * 0.062, 0.000, 0.800), (_s * 0.062, 0.004, 0.430), 'hips'),
        ('shin.' + _x, (_s * 0.062, 0.004, 0.430), (_s * 0.062, -0.006, 0.075), 'thigh.' + _x),
        ('foot.' + _x, (_s * 0.062, -0.006, 0.075), (_s * 0.062, -0.135, 0.040), 'shin.' + _x),
    ]

BONES = SPINE + LIMB
SEG = {n: (Vector(a), Vector(b)) for n, a, b, _p in BONES}
PARENT = {n: p for n, _a, _b, p in BONES}

# 每个变形部件允许的候选骨：越界就窜到别的肢体上，所以必须白名单
CAND = {
    'PHX_leg1': ['hips', 'thigh.L', 'shin.L', 'foot.L'],
    'PHX_leg-1': ['hips', 'thigh.R', 'shin.R', 'foot.R'],
    'PHX_arm1': ['chest', 'shoulder.L', 'upperarm.L', 'forearm.L', 'hand.L'],
    'PHX_arm-1': ['chest', 'shoulder.R', 'upperarm.R', 'forearm.R', 'hand.R'],
    'PHX_torso': ['hips', 'spine', 'chest'],
    'PHX_collar': ['chest', 'neck'],
    'PHX_neck': ['chest', 'neck', 'head'],
}

RIGID_PRE = [
    ('PHX_shoe1', 'foot.L'), ('PHX_shoe-1', 'foot.R'),
    ('PHX_cuff1', 'forearm.L'), ('PHX_cuff-1', 'forearm.R'),
    ('PHX_palm1', 'hand.L'), ('PHX_thumb1', 'hand.L'),
    ('PHX_palm-1', 'hand.R'), ('PHX_thumb-1', 'hand.R'),
]
HEAD_PRE = ('PHX_head', 'PHX_hair', 'PHX_eye', 'PHX_iris', 'PHX_pupil',
            'PHX_gloss', 'PHX_nose', 'PHX_ala', 'PHX_ear', 'PHX_brow',
            'PHX_lip', 'PHX_mouth', 'PHX_lash', 'PHX_teeth', 'PHX_lid',
            'PHX_nostril')


def _seg_dist(p, a, b):
    ab = b - a
    L2 = ab.length_squared
    t = 0.0 if L2 == 0.0 else max(0.0, min(1.0, (p - a).dot(ab) / L2))
    return (p - (a + ab * t)).length


def _weights(p, cands, power=3.0, keep=2, floor=0.02):
    ds = sorted(((_seg_dist(p, *SEG[n]), n) for n in cands))[:keep]
    ws = [(n, 1.0 / ((d + 1e-4) ** power)) for d, n in ds]
    tot = sum(w for _n, w in ws)
    return [(n, w / tot) for n, w in ws if w / tot >= floor]


def make_rig():
    old = bpy.data.objects.get(RIG_NAME)
    if old:
        bpy.data.objects.remove(old, do_unlink=True)
    for a in list(bpy.data.armatures):
        if a.name == RIG_NAME:
            bpy.data.armatures.remove(a)

    ad = bpy.data.armatures.new(RIG_NAME)
    arm = bpy.data.objects.new(RIG_NAME, ad)
    bpy.context.scene.collection.objects.link(arm)
    bpy.context.view_layer.objects.active = arm
    arm.select_set(True)
    # MCP 注入上下文里没有 active object，mode_set.poll 直接失败；
    # 显式给 window/active_object 才能进 EDIT（edit_bones 只能在该模式写）。
    win = bpy.context.window_manager.windows[0]
    with bpy.context.temp_override(window=win, active_object=arm, object=arm,
                                   selected_objects=[arm],
                                   selected_editable_objects=[arm]):
        bpy.ops.object.mode_set(mode='EDIT')
        _fill_bones(ad)
        bpy.ops.object.mode_set(mode='OBJECT')
    for pb in arm.pose.bones:
        pb.rotation_mode = 'XYZ'
    return arm


def _fill_bones(ad):
    for name, h, t, par in BONES:
        eb = ad.edit_bones.new(name)
        eb.head = Vector(h)
        eb.tail = Vector(t)
        eb.roll = 0.0
    for name, _h, _t, par in BONES:
        if par:
            ad.edit_bones[name].parent = ad.edit_bones[par]
            ad.edit_bones[name].use_connect = False



def _resolve(name):
    """返回 (候选骨 或 None, 刚性骨 或 None)。"""
    if name in CAND:
        return CAND[name], None
    for pre, bone in RIGID_PRE:
        if name.startswith(pre):
            return None, bone
    if name.startswith('PHX_finger'):
        side = 'hand.R' if '-1' in name else 'hand.L'
        return None, side
    if name.startswith(HEAD_PRE):
        return None, 'head'
    return None, None


FACE_DETAIL = ('PHX_eye', 'PHX_iris', 'PHX_pupil', 'PHX_gloss', 'PHX_brow',
               'PHX_lash', 'PHX_lip', 'PHX_mouth', 'PHX_teeth', 'PHX_ala',
               'PHX_nostril', 'PHX_lid', 'PHX_ear')


def _meshify():
    """嘴/睫毛在 phx_build 里是 CURVE，而绑定只认 MESH——不转就完全没绑，
    头一转它们留在原地：剪影里是一对眼睛和一张嘴飞在脸外。"""
    curves = [o for o in bpy.data.objects if o.type == 'CURVE']
    for ob in curves:
        win = bpy.context.window_manager.windows[0]
        with bpy.context.temp_override(window=win, active_object=ob, object=ob,
                                       selected_objects=[ob],
                                       selected_editable_objects=[ob]):
            bpy.ops.object.convert(target='MESH')
    if curves:
        print('MESHIFY', [o.name for o in curves])


def hide_face_details():
    """剪影戏不露脸。眼白/高光/嘴唇在逆光里是几个亮点，头会读成戴口罩的人；
    只留头壳 + 头发 + 鼻 + 耳的轮廓。"""
    n = 0
    for ob in bpy.data.objects:
        if ob.name.startswith(FACE_DETAIL):
            ob.hide_render = True
            n += 1
    print('FACE_HIDDEN', n)
    return n


def bind(arm):
    _meshify()
    bound, skipped = [], []
    for ob in list(bpy.data.objects):
        if ob.type != 'MESH':
            continue
        cands, rigid = _resolve(ob.name)
        if not cands and not rigid:
            skipped.append(ob.name)
            continue

        ob.vertex_groups.clear()
        mw = ob.matrix_world
        groups = {}

        def vg(n):
            if n not in groups:
                groups[n] = ob.vertex_groups.new(name=n)
            return groups[n]

        if rigid:
            g = vg(rigid)
            g.add([v.index for v in ob.data.vertices], 1.0, 'REPLACE')
        else:
            for v in ob.data.vertices:
                for n, w in _weights(mw @ v.co, cands):
                    vg(n).add([v.index], w, 'REPLACE')

        for m in list(ob.modifiers):
            if m.type == 'ARMATURE':
                ob.modifiers.remove(m)
        md = ob.modifiers.new('PHX_arm', 'ARMATURE')
        md.object = arm
        ob.parent = arm
        ob.matrix_parent_inverse = arm.matrix_world.inverted()
        bound.append(ob.name)

    print('BOUND', len(bound), 'SKIPPED', skipped)
    return bound, skipped


def rig_all():
    _meshify()
    arm = make_rig()
    bind(arm)
    print('RIG_OK', len(BONES))
    return arm


def pose(mapping, clear=True):
    """mapping: {骨名: (rx, ry, rz) 弧度} 或 {骨名: ((rx,ry,rz), (dx,dy,dz))}。"""
    arm = bpy.data.objects[RIG_NAME]
    for pb in arm.pose.bones:
        if clear:
            pb.rotation_euler = (0.0, 0.0, 0.0)
            pb.location = (0.0, 0.0, 0.0)
    for name, val in mapping.items():
        pb = arm.pose.bones.get(name)
        if pb is None:
            print('POSE_MISS', name)
            continue
        if len(val) == 2 and hasattr(val[0], '__len__'):
            pb.rotation_euler = val[0]
            pb.location = val[1]
        else:
            pb.rotation_euler = val
    bpy.context.view_layer.update()


if __name__ == '__main__':
    rig_all()
