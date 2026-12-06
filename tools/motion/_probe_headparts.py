#!/usr/bin/env python3
"""探头部件：谁在跟着 head 骨走、谁没跟。

剪影里眼睛/嘴唇飞出头轮廓，只有两种可能：顶点组没绑到 head，或者它们
根本不是 head 骨的子件。别猜，把每个件的 parent / 顶点组 / 世界位置打出来。

跑法：blender.exe -b -P tools/motion/_probe_headparts.py
"""
import sys

import bpy

sys.path.insert(0, r'D:\AI\dabai\tools\motion')

import phx_build            # noqa: E402
import phx_rig              # noqa: E402

for ob in list(bpy.data.objects):
    bpy.data.objects.remove(ob, do_unlink=True)
phx_build.build_all(head_only=False)
arm = phx_rig.rig_all()

for ob in sorted([o for o in bpy.data.objects
                   if o.type not in ('ARMATURE', 'LIGHT', 'CAMERA')],
                  key=lambda o: o.name):
    gs = [g.name for g in ob.vertex_groups]
    mods = ['%s->%s' % (m.type, getattr(m, 'object', None) and m.object.name)
            for m in ob.modifiers]
    print('PART %-16s %-6s parent=%-10s vg=%s mods=%s loc=(%.3f,%.3f,%.3f)'
          % (ob.name, ob.type, ob.parent.name if ob.parent else '-', gs, mods,
             ob.matrix_world.translation.x, ob.matrix_world.translation.y,
             ob.matrix_world.translation.z))
print('ARMATURE %s bones=%d' % (arm.name, len(arm.data.bones)))
print('PROBE_HEAD_OK')
