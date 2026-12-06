"""诊断头发壳和头的相对位置：头顶那圈壳到底在头皮外面还是里面。"""
import sys

import bpy

sys.path.insert(0, r'D:\AI\dabai\tools\motion')
import phx_build as B

B.build_all(head_only=True)
h = bpy.data.objects['PHX_head']
hr = bpy.data.objects['PHX_hair']


def top(o):
    return max((v.co for v in o.data.vertices), key=lambda c: c.z)


print('HEAD_TOP', tuple(round(c, 4) for c in top(h)))
print('HAIR_TOP', tuple(round(c, 4) for c in top(hr)))
print('N', len(hr.data.vertices), len(h.data.vertices))

# 关键：量修改器求值后的网格。基础网格只是数据，subsurf/solidify 才是渲染的东西
dg = bpy.context.evaluated_depsgraph_get()
for tag, o in (('EVAL_HEAD', h), ('EVAL_HAIR', hr)):
    ev = o.evaluated_get(dg)
    me = ev.to_mesh()
    ring = [v.co for v in me.vertices if abs(v.co.x) < 0.02 and abs(v.co.y) < 0.02 and v.co.z > 1.55]
    zs = sorted(c.z for c in ring)
    print(tag, 'n=%d' % len(ring),
          'z=%.4f..%.4f' % (zs[0], zs[-1]) if zs else 'empty')
    ev.to_mesh_clear()

# 头顶轴心附近的壳顶点 vs 头顶点，看壳是在外还是在内
for tag, o in (('head', h), ('hair', hr)):
    ring = [v.co for v in o.data.vertices
            if abs(v.co.x) < 0.012 and abs(v.co.y) < 0.012 and v.co.z > 1.55]
    zs = sorted(c.z for c in ring)
    print(tag.upper(), 'n=%d' % len(ring),
          'z=%.4f..%.4f' % (zs[0], zs[-1]) if zs else 'empty')
print('DIAG_HAIR_OK')

# 染色对照：头发盖到哪，一眼看清楚。渲染图存 phx_hair_red.png
for m in hr.data.materials:
    b = B._bsdf(m)
    b.inputs['Base Color'].default_value = (0.9, 0.05, 0.05, 1.0)
    b.inputs['Roughness'].default_value = 0.5
for m in h.data.materials:
    b = B._bsdf(m)
    b.inputs['Base Color'].default_value = (0.85, 0.85, 0.85, 1.0)

cam = B.setup_render()
cam.data.lens = 85
B.SCN.render.resolution_x = 800
B.SCN.render.resolution_y = 1000
B.look_at(cam, (0.0, -1.15, 1.48), (0.0, 0.0, 1.44))
cam.data.dof.use_dof = False
B.SCN.render.filepath = r'D:\AI\dabai\data\motion_out\phx_hair_red.png'
bpy.ops.render.render(write_still=True)
print('SHOT phx_hair_red.png')

# 后脑对照：头发壳在后面到底是在头外还是头里
dg = bpy.context.evaluated_depsgraph_get()
for tag, o in (('BACK_HEAD', h), ('BACK_HAIR', hr)):
    ev = o.evaluated_get(dg)
    me = ev.to_mesh()
    sel = [v.co for v in me.vertices if v.co.y > 0.05 and 1.42 < v.co.z < 1.55]
    print(tag, 'n=%d' % len(sel),
          'maxY=%.4f' % max(c.y for c in sel) if sel else 'empty')
    ev.to_mesh_clear()

# 侧视染色：确认后脑有没有壳面
B.look_at(cam, (1.10, -0.05, 1.45), (0.0, -0.05, 1.44))
B.SCN.render.filepath = r'D:\AI\dabai\data\motion_out\phx_hair_red_side.png'
bpy.ops.render.render(write_still=True)
print('SHOT phx_hair_red_side.png')

# 只留头发：头藏起来，看壳自己的覆盖面
h.hide_render = True
for o in bpy.data.objects:
    if o.name.startswith('PHX_') and o is not hr:
        o.hide_render = True
B.SCN.render.filepath = r'D:\AI\dabai\data\motion_out\phx_hair_only.png'
bpy.ops.render.render(write_still=True)
print('SHOT phx_hair_only.png')
