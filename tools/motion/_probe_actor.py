#!/usr/bin/env python3
"""探针：自建角色到底在场景里的哪儿、多大。别靠看图猜像素。

跑法：blender.exe -b -P tools/motion/_probe_actor.py
"""
import sys

import bpy
from mathutils import Vector

sys.path.insert(0, r'D:\AI\dabai\tools\motion')

import phx_build            # noqa: E402
import phx_rig              # noqa: E402
import phx_stage            # noqa: E402

phx_build.build_all(head_only=False)
for ob in [o for o in bpy.data.objects if o.type in ('LIGHT', 'CAMERA')]:
    bpy.data.objects.remove(ob, do_unlink=True)
phx_rig.rig_all()
phx_stage.build_stage()
bpy.context.view_layer.update()
dg = bpy.context.evaluated_depsgraph_get()

print('--- 每个 PHX 网格的世界 z 范围 ---')
lo_all, hi_all = 1e9, -1e9
for ob in sorted([o for o in bpy.data.objects if o.type == 'MESH'], key=lambda o: o.name):
    ev = ob.evaluated_get(dg)
    ws = [ev.matrix_world @ Vector(c) for c in ev.bound_box]
    zs = [v.z for v in ws]
    lo_all, hi_all = min(lo_all, min(zs)), max(hi_all, max(zs))
    print('%-16s z %.3f .. %.3f   verts %d' % (ob.name, min(zs), max(zs),
                                               len(ob.data.vertices)))
print('ACTOR_Z %.3f .. %.3f' % (lo_all, hi_all))

print('--- 舞台关键高度 ---')
for name in ('ST_stagefloor', 'ST_stagelip', 'ST_seats', 'ST_lamp'):
    ob = bpy.data.objects.get(name)
    if ob is None:
        print(name, 'MISSING')
        continue
    ws = [ob.matrix_world @ Vector(c) for c in ob.bound_box]
    print('%-14s y %.2f..%.2f  z %.3f..%.3f' % (
        name, min(v.y for v in ws), max(v.y for v in ws),
        min(v.z for v in ws), max(v.z for v in ws)))
print('PROBE_OK')
