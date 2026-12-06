"""验证 Mixamo 同构骨架的动作复用：把 Xbot 的动作片段套到 Michelle 身上。

两个 glb 都是 mixamorig: 标准骨架，骨骼名一致，rest 朝向一致，
所以 action 里的 fcurve（data_path 是 pose.bones["mixamorig:XXX"]）
直接赋给另一个 armature 就能驱动，不需要重定向计算。

用法：
  blender.exe -b -P tools\\motion\\mixamo_retarget.py -- walk 30 60
  参数：动作名 起始帧 结束帧（可选，默认整个动作）
"""
import sys

import bpy
from mathutils import Vector

ART = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
ACT = ART[0] if ART else 'walk'
ASSETS = r'D:\AI\dabai\data\motion_assets'
OUT = r'D:\AI\dabai\data\motion_out'

SCN = bpy.context.scene
for ob in list(bpy.data.objects):
    bpy.data.objects.remove(ob, do_unlink=True)

# Xbot 先导，拿动作库
bpy.ops.import_scene.gltf(filepath=ASSETS + r'\Xbot.glb')
donor_arm = next(o for o in bpy.data.objects if o.type == 'ARMATURE')
donor_actions = [a.name for a in bpy.data.actions]
print('DONOR_ACTIONS', donor_actions)
donor_bones = {b.name for b in donor_arm.data.bones}

# 把 Xbot 挪远并藏起来，只借它的 action
donor_arm.location.x = 40.0
for o in bpy.data.objects:
    if o is not donor_arm:
        o.location.x += 40.0
        o.hide_render = True

# Michelle
for a in list(bpy.data.actions):
    a.use_fake_user = True
bpy.ops.import_scene.gltf(filepath=ASSETS + r'\Michelle.glb')
mic = next(o for o in bpy.data.objects
           if o.type == 'ARMATURE' and o is not donor_arm)
mic_meshes = [o for o in bpy.data.objects
              if o.type == 'MESH' and any(
                  mo.type == 'ARMATURE' and mo.object == mic
                  for mo in o.modifiers)]
mic_bones = {b.name for b in mic.data.bones}
print('MIC_BONES', len(mic_bones), 'DONOR_BONES', len(donor_bones))
print('MISSING_ON_MIC', sorted(donor_bones - mic_bones))

act = bpy.data.actions.get(ACT)
if act is None:
    print('NO_ACTION', ACT, 'have', [a.name for a in bpy.data.actions])
    raise SystemExit(1)
print('ACTION', act.name, 'range', [round(v, 1) for v in act.frame_range],
      'fcurves', len(act.fcurves))

mic.animation_data_clear()
mic.animation_data_create()
mic.animation_data.use_nla = False
clean = act.copy()
clean.name = 'PHX_' + ACT
mic.animation_data.action = clean
# Blender 4.4+ 的 action 带 slot，光赋 action 不绑 slot 就不会生效
slot_msg = 'none'
try:
    slots = list(clean.slots)
    pick = next((s for s in slots if s.target_id_type == 'OBJECT'),
                slots[0] if slots else None)
    if pick is not None:
        mic.animation_data.action_slot = pick
        slot_msg = pick.identifier
    print('SLOTS', [(s.identifier, s.target_id_type) for s in slots])
except Exception as e:
    slot_msg = 'err:%s' % e
print('SLOT_BOUND', slot_msg, 'nla', len(mic.animation_data.nla_tracks))
# fcurve 里引用的骨骼名如果有 Michelle 没有的，补一层校验
bad = set()
for fc in act.fcurves:
    if '"' in fc.data_path:
        bn = fc.data_path.split('"')[1]
        if bn not in mic_bones:
            bad.add(bn)
print('FCURVE_BONES_NOT_IN_MIC', sorted(bad)[:12], 'n=%d' % len(bad))

# 渲染准备
world = SCN.world or bpy.data.worlds.new('W')
SCN.world = world
world.use_nodes = True
bg = world.node_tree.nodes['Background']
bg.inputs[0].default_value = (0.05, 0.055, 0.068, 1.0)
bg.inputs[1].default_value = 1.0


def area(name, loc, target, energy, size, color=(1, 1, 1)):
    ld = bpy.data.lights.new(name, 'AREA')
    ld.energy = energy
    ld.size = size
    ld.color = color
    ob = bpy.data.objects.new(name, ld)
    SCN.collection.objects.link(ob)
    ob.location = Vector(loc)
    ob.rotation_euler = (Vector(target) - ob.location).to_track_quat(
        '-Z', 'Y').to_euler()
    return ob


area('key', (-1.7, -2.0, 2.2), (0, 0, 0.95), 420, 1.7, (1.0, 0.96, 0.90))
area('fill', (2.0, -1.6, 1.2), (0, 0, 0.95), 140, 2.4, (0.86, 0.92, 1.0))
area('rim', (0.7, 2.2, 2.4), (0, 0, 1.2), 340, 1.5, (0.92, 0.96, 1.0))

bpy.ops.mesh.primitive_plane_add(size=16, location=(0, 0, 0))
gm = bpy.data.materials.new('ground')
gm.use_nodes = True
gbsdf = next(n for n in gm.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
gbsdf.inputs['Base Color'].default_value = (0.15, 0.155, 0.165, 1)
gbsdf.inputs['Roughness'].default_value = 0.45
bpy.context.object.data.materials.append(gm)

cd = bpy.data.cameras.new('C')
cd.lens = 50
cd.sensor_fit = 'VERTICAL'
cd.sensor_height = 24.0
cam = bpy.data.objects.new('C', cd)
SCN.collection.objects.link(cam)
SCN.camera = cam

SCN.render.engine = 'BLENDER_EEVEE_NEXT'
SCN.eevee.taa_render_samples = 32
SCN.render.resolution_x = 540
SCN.render.resolution_y = 810
SCN.render.image_settings.file_format = 'PNG'
SCN.view_settings.view_transform = 'Filmic'
SCN.view_settings.look = 'Medium High Contrast'


def posed_bbox(objs_):
    dg = bpy.context.evaluated_depsgraph_get()
    a = Vector((1e9, 1e9, 1e9))
    b = Vector((-1e9, -1e9, -1e9))
    for ob in objs_:
        ev = ob.evaluated_get(dg)
        mw = ev.matrix_world
        me = ev.to_mesh()
        for v in me.vertices:
            w = mw @ v.co
            a = Vector((min(a[i], w[i]) for i in range(3)))
            b = Vector((max(b[i], w[i]) for i in range(3)))
        ev.to_mesh_clear()
    return a, b


f0, f1 = int(act.frame_range[0]), int(act.frame_range[1])
picks = [f0 + int((f1 - f0) * t) for t in (0.0, 0.25, 0.5, 0.75, 0.95)]
for i, f in enumerate(picks):
    SCN.frame_set(f)
    bpy.context.view_layer.update()
    lo, hi = posed_bbox(mic_meshes)
    h = max(hi.z - lo.z, 0.5)
    cx, cy = (lo.x + hi.x) / 2, (lo.y + hi.y) / 2
    d = h * 1.15 * 50 / 24.0
    cam.location = (cx + 0.9, cy - d, lo.z + h * 0.55)
    cam.rotation_euler = (Vector((cx, cy, lo.z + h * 0.52)) - cam.location
                          ).to_track_quat('-Z', 'Y').to_euler()
    SCN.render.filepath = OUT + r'\%s_%s_f%03d.png' % ('rt', ACT, f)
    bpy.ops.render.render(write_still=True)
    print('RT_SHOT', ACT, f, 'h=%.2f' % h,
          'bbox', [round(v, 2) for v in lo], [round(v, 2) for v in hi])

print('RETARGET_OK', ACT)
