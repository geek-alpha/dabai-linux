"""量 walk / run 动作的真实步幅：找到脚落地相位的世界坐标，换算每帧位移。

判据：落地相位 = 该脚 toe 世界 z 最低的那几帧；左右脚各自落地时刻的
y 坐标差 = 一个步幅；步幅 / 半周期帧数 = 每帧该走多远，否则脚底打滑。

用法：blender.exe -b -P tools\\motion\\_mb_walkmeasure.py
"""
import bpy
from mathutils import Vector

ASSETS = r'D:\AI\dabai\data\motion_assets'

bpy.ops.import_scene.gltf(filepath=ASSETS + r'\Xbot.glb')
arm = next(o for o in bpy.data.objects if o.type == 'ARMATURE' and o.parent is None)
SCN = bpy.context.scene

names = [pb.name for pb in arm.pose.bones]
print('BONES', [n for n in names if 'Foot' in n or 'Toe' in n])


def track(bone_name, act_name, f0, f1):
    act = bpy.data.actions.get(act_name)
    arm.animation_data_create()
    arm.animation_data.use_nla = False
    arm.animation_data.action = act
    if hasattr(arm.animation_data, 'action_slot'):
        sl = list(act.slots)
        if sl:
            arm.animation_data.action_slot = sl[0]
    out = []
    for f in range(f0, f1 + 1):
        SCN.frame_set(f)
        bpy.context.view_layer.update()
        pb = arm.pose.bones.get(bone_name)
        w = (arm.matrix_world @ pb.matrix).translation
        out.append((f, w.x, w.y, w.z))
    return out


TOE = ('mixamorig:LeftToeBase', 'mixamorig:RightToeBase',
       'mixamorig:LeftFoot', 'mixamorig:RightFoot')

for act_name, f0, f1 in (('walk', 0, 23), ('run', 0, 12), ('idle', 0, 47)):
    print('=== ACTION', act_name, f0, f1)
    hips = track('mixamorig:Hips', act_name, f0, f1)
    print('HIPS_XY', ['%.3f,%.3f' % (r[1], r[2]) for r in hips])
    print('HIPS_SPAN x=%.3f y=%.3f z=%.3f' % (
        max(r[1] for r in hips) - min(r[1] for r in hips),
        max(r[2] for r in hips) - min(r[2] for r in hips),
        max(r[3] for r in hips) - min(r[3] for r in hips)))
    for bn in TOE:
        if bn not in names:
            continue
        rows = track(bn, act_name, f0, f1)
        zmin = min(r[3] for r in rows)
        planted = [r for r in rows if r[3] <= zmin + 0.012]
        print('TOE', bn, 'zmin=%.4f' % zmin,
              'planted_frames', [r[0] for r in planted],
              'y_at_plant', ['%.4f' % r[2] for r in planted])
