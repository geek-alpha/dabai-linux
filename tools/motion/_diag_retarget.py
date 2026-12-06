#!/usr/bin/env python3
"""验重定向：把 Mixamo 动作搬到 PHX 19 骨骨架上，渲剪影看姿势对不对。

判据不是「有没有动」，是「这个黑影是不是一个正在跳舞的人」：手臂有没有折成
反关节、膝盖有没有反弯、重心有没有站在脚上。数值对不代表姿势对，
must 用眼睛过一遍。

跑法：blender.exe -b -P tools/motion/_diag_retarget.py
"""
import sys

import bpy

sys.path.insert(0, r'D:\AI\dabai\tools\motion')

import phx_build            # noqa: E402
import phx_retarget         # noqa: E402
import phx_rig              # noqa: E402
import phx_stage            # noqa: E402

ASSETS = r'D:\AI\dabai\data\motion_assets'
OUT = r'D:\AI\dabai\data\motion_out'


def strip_set():
    """棚拍灯 + 默认 Cube 全部撤掉，只留角色的 PHX_*。"""
    for ob in [o for o in bpy.data.objects
               if o.type in ('LIGHT', 'CAMERA')
               or (o.type == 'MESH' and not o.name.startswith('PHX_'))]:
        bpy.data.objects.remove(ob, do_unlink=True)


def load_src(path, prefix):
    before = set(bpy.data.objects)
    before_ac = set(bpy.data.actions)
    bpy.ops.import_scene.gltf(filepath=path)
    new = [o for o in bpy.data.objects if o not in before]
    arm = next(o for o in new if o.type == 'ARMATURE' and o.parent is None)
    for a in [a for a in bpy.data.actions if a not in before_ac]:
        a.name = prefix + a.name
        a.use_fake_user = True
    for o in new:
        if o is not arm:
            o.hide_render = True
            o.location.x += 60.0
    arm.location.x += 60.0
    acts = {a.name: a for a in bpy.data.actions if a.name.startswith(prefix)}
    return arm, acts


def use(arm, act):
    ad = arm.animation_data or arm.animation_data_create()
    ad.use_nla = False
    ad.action = act
    if hasattr(ad, 'action_slot') and list(act.slots):
        ad.action_slot = list(act.slots)[0]


def main():
    phx_build.build_all(head_only=False)
    strip_set()
    arm = phx_rig.rig_all()
    phx_rig.hide_face_details()
    for pb in arm.pose.bones:
        pb.rotation_mode = 'QUATERNION'

    src, acts = load_src(ASSETS + r'\Michelle.glb', 'M_')
    print('SRC_ACTS', sorted(acts))
    phx_stage.build_stage()
    phx_stage.setup_render()

    rt = phx_retarget.Retarget(arm, src)
    dance = acts.get('M_SambaDance')
    if dance is None:
        print('MISS_DANCE')
        raise SystemExit(1)
    print('DANCE_RANGE', tuple(dance.frame_range))

    cam = ((0.0, -4.6, 1.05), (0.0, 0.2, 0.98), 45)
    use(src, dance)
    # 头身比 A/B：同一帧同一机位，只变 head 骨缩放
    for tag, craft in (('a_raw', {}),
                       ('b_fix', {'head': (0.78, (0.0, 0.0, -0.018))}),
                       ('c_fix', {'head': (0.70, (0.0, 0.0, -0.026))})):
        rt.craft = craft
        rt.apply(300)
        phx_stage.shot('ret_%s.png' % tag, cam[0], cam[1], OUT, lens=cam[2])
    rt.craft = {'head': (0.74, (0.0, 0.0, -0.022))}
    rt.apply(150)
    phx_stage.shot('ret_d_side.png', cam[0], cam[1], OUT, lens=cam[2])
    print('DIAG_RETARGET_OK')


main()
