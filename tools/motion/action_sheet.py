"""把 Xbot 的 7 个动作全搬到 Michelle 上，每个动作抽 3 帧渲成一张联络图。

一次调用看全动作质量，不用逐个猜。
用法：blender.exe -b -P tools\\motion\\action_sheet.py
"""
import sys

import bpy
from mathutils import Vector

ASSETS = r'D:\AI\dabai\data\motion_assets'
OUT = r'D:\AI\dabai\data\motion_out'
ACTS = ['idle', 'walk', 'run', 'agree', 'headShake', 'sad_pose', 'sneak_pose']
NPICK = 3

for ob in list(bpy.data.objects):
    bpy.data.objects.remove(ob, do_unlink=True)

bpy.ops.import_scene.gltf(filepath=ASSETS + r'\Xbot.glb')
donor = next(o for o in bpy.data.objects if o.type == 'ARMATURE')
for o in bpy.data.objects:
    if o.parent is None:
        o.location.x += 60.0
    if o.type == 'MESH':
        o.hide_render = True
for a in list(bpy.data.actions):
    a.use_fake_user = True

bpy.ops.import_scene.gltf(filepath=ASSETS + r'\Michelle.glb')
mic = next(o for o in bpy.data.objects
           if o.type == 'ARMATURE' and o is not donor)
mic_meshes = [o for o in bpy.data.objects
              if o.type == 'MESH' and any(
                  mo.type == 'ARMATURE' and mo.object == mic
                  for mo in o.modifiers)]
for o in [x for x in bpy.data.objects if x.type == 'MESH']:
    if o not in mic_meshes:
        bpy.data.objects.remove(o, do_unlink=True)

mic.animation_data_clear()
mic.animation_data_create()
mic.animation_data.use_nla = False

world = bpy.data.worlds.new('W')
SCN = bpy.context.scene
SCN.world = world
world.use_nodes = True
bg = next(n for n in world.node_tree.nodes if n.type == 'BACKGROUND')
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
SCN.eevee.taa_render_samples = 24
SCN.render.resolution_x = 360
SCN.render.resolution_y = 540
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


for act_name in ACTS:
    act = bpy.data.actions.get(act_name)
    if act is None:
        print('MISS_ACT', act_name)
        continue
    clean = act.copy()
    clean.name = 'SHEET_' + act_name
    mic.animation_data.action = clean
    if hasattr(mic.animation_data, 'action_slot'):
        sl = list(clean.slots)
        if sl:
            mic.animation_data.action_slot = sl[0]
    f0, f1 = int(act.frame_range[0]), int(act.frame_range[1])
    picks = [f0 + int((f1 - f0) * t) for t in
             ([0.1, 0.45, 0.8] if NPICK == 3 else [0.5])]
    for i, f in enumerate(picks):
        SCN.frame_set(f)
        bpy.context.view_layer.update()
        lo, hi = posed_bbox(mic_meshes)
        h = max(hi.z - lo.z, 0.5)
        cx, cy = (lo.x + hi.x) / 2, (lo.y + hi.y) / 2
        d = h * 1.2 * 50 / 24.0
        cam.location = (cx + 0.35, cy - d, lo.z + h * 0.55)
        cam.rotation_euler = (Vector((cx, cy, lo.z + h * 0.52)) - cam.location
                              ).to_track_quat('-Z', 'Y').to_euler()
        SCN.render.filepath = OUT + r'\sheet_%s_%d.png' % (act_name, i)
        bpy.ops.render.render(write_still=True)
    print('SHEET_ACT', act_name, picks, 'h=%.2f' % h)

print('SHEET_OK', len(ACTS))
