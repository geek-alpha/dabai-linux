"""Mixamo 65 骨动捕 → PHX 19 骨：FK 重定向。

为什么自己算而不用 Copy Rotation 约束：Michelle/Xbot 是 mixamorig: 骨架，PHX 是自建的
19 骨，骨名、rest 朝向、身高比例全不一样。约束会把 twist 原样搬过来，手臂拧成麻花。
这里只搬「相对 rest 的旋转增量」，用 rest 朝向差算出对齐矩阵 A 把增量换到目标空间，
再沿骨链递推目标世界矩阵反解 matrix_basis——纯数学，不碰场景 update，
2016 帧也跑得动（每帧一次 frame_set + 19 次赋值）。

位置只跟 hips 走：源骨架是 cm 级（rest hips z≈100 且对象 scale=0.01），
位移必须过 matrix_world 换算成米，再按 A 转到目标空间，否则人会原地抖。

用法（诊断模式，打映射 + 打印主要骨角度）：
    blender.exe -b -P tools\\motion\\phx_retarget.py
"""
import math

import bpy
from mathutils import Vector

MAPPING = {
    'hips': 'mixamorig:Hips',
    'spine': 'mixamorig:Spine',
    'chest': 'mixamorig:Spine2',
    'neck': 'mixamorig:Neck',
    'head': 'mixamorig:Head',
}
for _s, _p in (('L', 'Left'), ('R', 'Right')):
    MAPPING.update({
        'shoulder.' + _s: 'mixamorig:%sShoulder' % _p,
        'upperarm.' + _s: 'mixamorig:%sArm' % _p,
        'forearm.' + _s: 'mixamorig:%sForeArm' % _p,
        'hand.' + _s: 'mixamorig:%sHand' % _p,
        'thigh.' + _s: 'mixamorig:%sUpLeg' % _p,
        'shin.' + _s: 'mixamorig:%sLeg' % _p,
        'foot.' + _s: 'mixamorig:%sFoot' % _p,
    })


def _chain_order(bones):
    """父先子后。Blender 的 data.bones 顺序不保证这点，递推时父级必须先算出来。"""
    depth = {}

    def d(b):
        if b.name not in depth:
            depth[b.name] = 0 if b.parent is None else d(b.parent) + 1
        return depth[b.name]

    return sorted(bones, key=d)


class Retarget:
    """src 的 pose 每帧搬给 dst。dst 的骨必须与 phx_rig.BONES 同名。"""

    def __init__(self, dst, src):
        self.dst, self.src = dst, src
        self.rel = {}
        self.rows = []
        self.align = {}
        ordered = _chain_order(list(dst.data.bones))
        for bone in ordered:
            par = bone.parent.name if bone.parent else None
            self.rel[bone.name] = None
            self.rows.append((bone.name, MAPPING.get(bone.name), par))
        for name, _sm, par in self.rows:
            if par:
                self.rel[name] = (dst.data.bones[par].matrix_local.inverted()
                                  @ dst.data.bones[name].matrix_local)

        miss = []
        for name, sm, _par in self.rows:
            sb = src.data.bones.get(sm) if sm else None
            if sb is None:
                miss.append(name)
                continue
            rs = sb.matrix_local.to_quaternion()
            rt = dst.data.bones[name].matrix_local.to_quaternion()
            self.align[name] = (sm, rt @ rs.inverted(), rt, rs.inverted(), sb)
        self.craft = {}
        print('RETARGET_MAP %d MISS %s' % (len(self.align), miss))

    def _rest_base(self, name):
        return self.dst.data.bones[name].matrix_local.copy()

    def apply(self, src_frame, hip_offset=None):
        """把 src 在 src_frame 的姿势写到 dst。hip_offset 是目标空间里的额外位移（米）。

        src_frame 允许是小数（源动作变速播放要插值）：frame_set 只接受 int，
        小数部分走 subframe，否则 1.6 倍速的 walk 会跳帧发抖。
        """
        whole = math.floor(src_frame)
        bpy.context.scene.frame_set(int(whole), subframe=float(src_frame) - whole)
        bpy.context.view_layer.update()
        s2w = self.src.matrix_world.to_3x3()

        world = {}
        for name, _sm, par in self.rows:
            base = (world[par] @ self.rel[name]) if par else self._rest_base(name)
            if name not in self.align:
                world[name] = base
                continue
            sm, A, Rt, Rsi, sb = self.align[name]
            pb = self.src.pose.bones.get(sm)
            if pb is None:
                world[name] = base
                continue
            Rc = A @ (pb.matrix.to_quaternion() @ Rsi) @ A.inverted() @ Rt
            M = Rc.to_matrix().to_4x4()
            M.translation = base.translation
            world[name] = M

        if 'hips' in self.align:
            _sm, A, _Rt, _Rsi, sb = self.align['hips']
            pb = self.src.pose.bones['mixamorig:Hips']
            d = A @ (s2w @ (pb.matrix.translation - sb.matrix_local.translation))
            world['hips'].translation = self._rest_base('hips').translation + d
        if hip_offset:
            world['hips'].translation += hip_offset

        for name, _sm, par in self.rows:
            base = (world[par] @ self.rel[name]) if par else self._rest_base(name)
            self.dst.pose.bones[name].matrix_basis = base.inverted() @ world[name]

        # 造型修正：头骨缩小换头身比。4.7 头身在剪影里读成小孩子，
        # 缩小 head 骨会把所有头部件（刚性绑在 head 上的 30 多个件）一起缩，
        # 不用去动建模参数的 755 行。
        for name, (s, off) in self.craft.items():
            pb = self.dst.pose.bones[name]
            pb.scale = (s, s, s)
            pb.location = pb.location + Vector(off)
        bpy.context.view_layer.update()

    def debug(self, names=('hips', 'chest', 'upperarm.L')):
        out = {}
        for n in names:
            if n not in self.align:
                continue
            sm, A, Rt, Rsi, sb = self.align[n]
            pb = self.src.pose.bones[sm]
            d = pb.matrix.to_quaternion() @ Rsi
            out[n] = 'delta=%.1f align=%.1f' % (
                math.degrees(d.angle), math.degrees(A.angle))
        return out


def angles(arm, names=None):
    """把当前 pose 的骨转成角度，诊断用。"""
    out = {}
    for pb in arm.pose.bones:
        if names and pb.name not in names:
            continue
        out[pb.name] = tuple(round(math.degrees(v), 1)
                             for v in pb.rotation_quaternion.to_euler())
    return out


if __name__ == '__main__':
    import sys
    sys.path.insert(0, r'D:\AI\dabai\tools\motion')
    import phx_build
    import phx_rig

    for ob in list(bpy.data.objects):
        bpy.data.objects.remove(ob, do_unlink=True)
    phx_build.build_all()
    arm = phx_rig.rig_all()

    before = set(bpy.data.objects)
    before_ac = set(bpy.data.actions)
    bpy.ops.import_scene.gltf(filepath=r'D:\AI\dabai\data\motion_assets\Xbot.glb')
    new = [o for o in bpy.data.objects if o not in before]
    src = next(o for o in new if o.type == 'ARMATURE' and o.parent is None)
    for a in [a for a in bpy.data.actions if a not in before_ac]:
        a.name = 'X_' + a.name
        a.use_fake_user = True
    for o in new:
        if o is not src:
            o.hide_render = True
            o.location.x += 60.0

    act = bpy.data.actions.get('X_idle') or next(
        a for a in bpy.data.actions if a.name.startswith('X_'))
    ad = src.animation_data or src.animation_data_create()
    ad.use_nla = False
    ad.action = act
    if hasattr(ad, 'action_slot') and list(act.slots):
        ad.action_slot = list(act.slots)[0]

    rt = Retarget(arm, src)
    for pb in arm.pose.bones:
        pb.rotation_mode = 'QUATERNION'
    f0 = int(round(act.frame_range[0]))
    rt.apply(f0 + 10)
    print('DBG', rt.debug())
    print('POSE_ANGLES', angles(arm, ['hips', 'chest', 'upperarm.L', 'forearm.L',
                                      'thigh.L', 'shin.L']))
    print('ACT %s range=%s' % (act.name, tuple(act.frame_range)))
    print('RETARGET_SELFTEST_OK')
