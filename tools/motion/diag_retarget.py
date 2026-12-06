"""量 donor 与 target 在同一帧的手臂骨实际 basis，判断旋转到底有没进 target。

状态：把 Xbot 的 walk 赋给 Michelle 后，腿在动、手臂却停在 T-pose。
这里逐通道对比，定位是 fcurve 缺失、slot 串位，还是 bone 名字对不上。
"""
import sys

import bpy

ASSETS = r'D:\AI\dabai\data\motion_assets'
WATCH = ['mixamorig:LeftArm', 'mixamorig:LeftForeArm', 'mixamorig:LeftHand',
         'mixamorig:LeftUpLeg', 'mixamorig:LeftLeg', 'mixamorig:Hips']

bpy.ops.wm.read_homefile(use_empty=False)
for ob in list(bpy.data.objects):
    bpy.data.objects.remove(ob, do_unlink=True)

bpy.ops.import_scene.gltf(filepath=ASSETS + r'\Xbot.glb')
donor = next(o for o in bpy.data.objects if o.type == 'ARMATURE')
for a in list(bpy.data.actions):
    a.use_fake_user = True
dact = bpy.data.actions['walk']
donor.animation_data_create()
donor.animation_data.action = dact
if hasattr(donor.animation_data, 'action_slot') and list(dact.slots):
    donor.animation_data.action_slot = list(dact.slots)[0]

donor.location.x = 40
for o in bpy.data.objects:
    if o is not donor and o.parent is None:
        o.location.x += 40

mic = None
bpy.ops.import_scene.gltf(filepath=ASSETS + r'\Michelle.glb')
mic = next(o for o in bpy.data.objects
           if o.type == 'ARMATURE' and o is not donor)
mic.animation_data_clear()
mic.animation_data_create()
clean = dact.copy()
mic.animation_data.action = clean
if hasattr(mic.animation_data, 'action_slot') and list(clean.slots):
    mic.animation_data.action_slot = list(clean.slots)[0]

SCN = bpy.context.scene
F = 11
SCN.frame_set(F)
bpy.context.view_layer.update()

print('=== fcurve bounds for LeftArm on ACT ===')
for fc in dact.fcurves:
    if 'LeftArm"' in fc.data_path and 'rotation' in fc.data_path:
        print('  ', fc.data_path, 'idx', fc.array_index,
              'value@%d=%.4f' % (F, fc.evaluate(F)))

print('=== pose basis ===')
for n in WATCH:
    db = donor.pose.bones.get(n)
    mb = mic.pose.bones.get(n)
    dq = db.matrix_basis.to_quaternion() if db else None
    mq = mb.matrix_basis.to_quaternion() if mb else None
    print('  ', n.ljust(24),
          'donor', [round(v, 3) for v in dq] if dq else None,
          'mic', [round(v, 3) for v in mq] if mq else None)

print('=== mic pose bone constraints / drivers ===')
for n in WATCH:
    mb = mic.pose.bones.get(n)
    if mb and len(mb.constraints):
        print('  CONSTRAINTS', n, [c.type for c in mb.constraints])
print('=== target action fcurve count ===',
      len(clean.fcurves), 'slots',
      [(s.identifier, s.target_id_type) for s in clean.slots])
print('DIAG2_OK')
