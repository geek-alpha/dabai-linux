"""量两个 Mixamo 骨架的 rest 朝向差，判断重定向该用什么补偿。

手臂外张只有两种成因：
  a) bone roll 不同 —— 局部旋转要共轭补偿；
  b) rest pose 不同（T-pose vs A-pose）—— 要额外补一个静态偏移。
这里直接打印关键骨骼的 armature-space 朝向和 object 变换，不猜。
"""
import math
import sys

import bpy
from mathutils import Vector

ART = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
ASSETS = r'D:\AI\dabai\data\motion_assets'

KEYS = ['mixamorig:Hips', 'mixamorig:Spine', 'mixamorig:Spine2',
        'mixamorig:LeftShoulder', 'mixamorig:LeftArm',
        'mixamorig:LeftForeArm', 'mixamorig:LeftHand',
        'mixamorig:LeftUpLeg', 'mixamorig:LeftLeg', 'mixamorig:LeftFoot',
        'mixamorig:Head']

for ob in list(bpy.data.objects):
    bpy.data.objects.remove(ob, do_unlink=True)


def load(path, tag):
    bpy.ops.import_scene.gltf(filepath=path)
    arm = next(o for o in bpy.data.objects
               if o.type == 'ARMATURE' and o.parent is None)
    print('---', tag, 'object loc', [round(v, 3) for v in arm.location],
          'rot', [round(math.degrees(v), 2) for v in arm.rotation_euler],
          'scale', [round(v, 4) for v in arm.scale])
    mw = arm.matrix_world
    print('    matrix_world quat',
          [round(v, 4) for v in mw.to_quaternion()])
    out = {}
    for k in KEYS:
        b = arm.data.bones.get(k)
        if b is None:
            print('    MISS', k)
            continue
        m = b.matrix_local
        # 骨的指向 = 局部 +Y；打印它在 armature 空间的方向
        ydir = (m.to_3x3() @ Vector((0, 1, 0))).normalized()
        wdir = (mw.to_3x3() @ ydir).normalized()
        out[k] = ydir
        print('    ', k.ljust(26),
              'rest_dir', [round(v, 3) for v in ydir],
              'world', [round(v, 3) for v in wdir])
    return arm, out


xa, xd = load(ASSETS + r'\Xbot.glb', 'XBOT')
ma, md = load(ASSETS + r'\Michelle.glb', 'MICHELLE')

print('=== REST DIR DELTA (michelle vs xbot, armature space) ===')
for k in KEYS:
    if k in xd and k in md:
        a, b = xd[k], md[k]
        dot = max(-1.0, min(1.0, a.dot(b)))
        ang = math.degrees(math.acos(dot))
        print('   ', k.ljust(26), 'angle_between=%.2f deg' % ang)
print('DIAG_OK')
