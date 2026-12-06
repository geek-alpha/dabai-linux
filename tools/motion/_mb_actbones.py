"""查每个 Mixamo 动作实际驱动了哪些骨骼：手指骨有没有动画。

判据：action 的 fcurve data_path 里出现的 pose.bones["..."] 名字集合。
手指完全不出现在集合里 = 动画期间手指保持 rest T-pose 张开。

用法：blender.exe -b -P tools\\motion\\_mb_actbones.py
"""
import bpy

ASSETS = r'D:\AI\dabai\data\motion_assets'

for glb in ('Xbot.glb', 'Soldier.glb', 'StandHumanoid01.glb', 'PM_Robot.glb',
            'RobotExpressive.glb', 'Michelle.glb'):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=ASSETS + '\\' + glb)
    arms = [o for o in bpy.data.objects if o.type == 'ARMATURE']
    if not arms:
        print('=== %s NO_ARMATURE' % glb)
        continue
    arm = arms[0]
    bones = [pb.name for pb in arm.pose.bones]
    fingers = [b for b in bones if any(
        k in b for k in ('HandIndex', 'HandMiddle', 'HandRing', 'HandPinky',
                         'HandThumb'))]
    print('=== %s bones=%d finger_bones=%d' % (glb, len(bones), len(fingers)))
    print('FINGER_NAMES', fingers[:8])
    for act in bpy.data.actions:
        names = set()
        for fc in act.fcurves:
            dp = fc.data_path
            if dp.startswith('pose.bones["'):
                names.add(dp.split('"')[1])
        fing = [n for n in names if any(
            k in n for k in ('HandIndex', 'HandMiddle', 'HandRing',
                             'HandPinky', 'HandThumb'))]
        fr = act.frame_range
        print('ACT %-14s curves=%4d bones=%3d finger=%2d frames=%.0f..%.0f'
              % (act.name, len(act.fcurves), len(names), len(fing),
                 fr[0], fr[1]))
