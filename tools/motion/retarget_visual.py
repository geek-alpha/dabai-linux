"""视觉重定向：把 Mixamo 动作从 donor 骨架搬到 Michelle，保留各自比例。

不能直接复制 quaternion——两个 rig 的 bone roll 不同，局部旋转照抄会让
手臂外张成僵尸。这里逐骨取 donor 在 armature 空间的朝向，位置则用
target 自己的 FK 链算（骨长不同，位置不能借）。

用法：
  blender.exe -b -P tools\\motion\\retarget_visual.py -- walk
  blender.exe -b -P tools\\motion\\retarget_visual.py -- walk 1 0 3
    参数：动作名 [帧步长] [只渲不存] [渲染张数]
"""
import sys

import bpy
from mathutils import Matrix, Vector

ART = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
ACT_NAME = ART[0] if ART else 'walk'
STEP = int(ART[1]) if len(ART) > 1 else 1
ASSETS = r'D:\AI\dabai\data\motion_assets'
OUT = r'D:\AI\dabai\data\motion_out'
TAG = 'rtv_%s' % ACT_NAME

SCN = bpy.context.scene
for ob in list(bpy.data.objects):
    bpy.data.objects.remove(ob, do_unlink=True)


def import_glb(path):
    bpy.ops.import_scene.gltf(filepath=path)
    arm = next(o for o in bpy.data.objects
               if o.type == 'ARMATURE' and o.parent is None)
    meshes = [o for o in bpy.data.objects
              if o.type == 'MESH' and any(
                  mo.type == 'ARMATURE' and mo.object == arm
                  for mo in o.modifiers)]
    # glb 常附参考球/包围球，不挂在骨架上就删掉，否则会渲进画面
    for o in [x for x in bpy.data.objects if x.type == 'MESH']:
        if o not in meshes:
            bpy.data.objects.remove(o, do_unlink=True)
    return arm, meshes


donor, _dm = import_glb(ASSETS + r'\Xbot.glb')
donor.name = 'DONOR'
for o in bpy.data.objects:
    if o is donor or o.parent is donor:
        o.location.x += 40.0
        if o.type == 'MESH':
            o.hide_render = True

for a in list(bpy.data.actions):
    a.use_fake_user = True

mic, mic_meshes = import_glb(ASSETS + r'\Michelle.glb')
mic.name = 'MICHELLE'

dact = bpy.data.actions.get(ACT_NAME)
if dact is None:
    print('NO_ACTION', ACT_NAME, [a.name for a in bpy.data.actions])
    raise SystemExit(1)
donor.animation_data_create()
donor.animation_data.use_nla = False
donor.animation_data.action = dact
if hasattr(donor.animation_data, 'action_slot'):
    sl = list(dact.slots)
    if sl:
        donor.animation_data.action_slot = sl[0]

f0, f1 = int(dact.frame_range[0]), int(dact.frame_range[1])
print('DONOR_ACTION', dact.name, f0, f1, 'fcurves', len(dact.fcurves))

# ---- target 骨架的静态数据 ----
tbones = mic.data.bones
rest = {b.name: b.matrix_local.copy() for b in tbones}
parent = {b.name: (b.parent.name if b.parent else None) for b in tbones}

order = []


def walk(b, d):
    order.append((d, b.name))
    for c in b.children:
        walk(c, d + 1)


for b in tbones:
    if b.parent is None:
        walk(b, 0)
order.sort()
ORDER = [n for _d, n in order]
print('BONES_ORDERED', len(ORDER))

donor_names = {b.name for b in donor.data.bones}
missing = [n for n in ORDER if n not in donor_names]
print('MISSING_IN_DONOR', missing)

# ---- 逐帧重定向 ----
mic.animation_data_create()
mic.animation_data.use_nla = False
for tr in list(mic.animation_data.nla_tracks):
    tr.mute = True
new_act = bpy.data.actions.new('RT_' + ACT_NAME)
mic.animation_data.action = new_act
if hasattr(mic.animation_data, 'action_slot'):
    try:
        mic.animation_data.action_slot = new_act.slots.new('OBJECT', 'RT')
    except Exception:
        pass

for pb in mic.pose.bones:
    pb.rotation_mode = 'QUATERNION'

I4 = Matrix.Identity(4)
# 两个 armature 的 object 变换（旋转/缩放）不同，朝向必须先换到世界再进 target 空间
mic_wq_inv = mic.matrix_world.to_quaternion().inverted()
frames = list(range(f0, f1 + 1, STEP))
for f in frames:
    SCN.frame_set(f)
    bpy.context.view_layer.update()
    donor_q = {}
    for name in ORDER:
        dpb = donor.pose.bones.get(name)
        if dpb is None:
            donor_q[name] = None
        else:
            wq = (donor.matrix_world @ dpb.matrix).to_quaternion()
            donor_q[name] = mic_wq_inv @ wq

    pose_final = {}
    for name in ORDER:
        p = parent[name]
        pf = pose_final[p] if p else I4
        base = (pf @ rest[p].inverted() @ rest[name]) if p else rest[name].copy()
        dq = donor_q.get(name)
        if dq is None:
            desired = base
        else:
            desired = dq.to_matrix().to_4x4()
            desired.translation = base.translation
        pose_final[name] = desired
        mic.pose.bones[name].matrix_basis = base.inverted() @ desired
        mic.pose.bones[name].keyframe_insert('rotation_quaternion', frame=f)

print('BAKED', len(frames), 'frames')

# ---- 渲染验证 ----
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


NPICK = int(ART[2]) if len(ART) > 2 else 5
ts = [i / float(max(NPICK - 1, 1)) * 0.9 for i in range(NPICK)]
for f in [frames[0] + int((frames[-1] - frames[0]) * t) for t in ts]:
    SCN.frame_set(f)
    bpy.context.view_layer.update()
    lo, hi = posed_bbox(mic_meshes)
    h = max(hi.z - lo.z, 0.5)
    cx, cy = (lo.x + hi.x) / 2, (lo.y + hi.y) / 2
    d = h * 1.15 * 50 / 24.0
    cam.location = (cx + 0.55, cy - d, lo.z + h * 0.55)
    cam.rotation_euler = (Vector((cx, cy, lo.z + h * 0.52)) - cam.location
                          ).to_track_quat('-Z', 'Y').to_euler()
    SCN.render.filepath = OUT + r'\%s_f%03d.png' % (TAG, f)
    bpy.ops.render.render(write_still=True)
    print('RTV_SHOT', f, 'h=%.2f' % h, 'y=%.2f' % cy)

print('RETARGET_VISUAL_OK', ACT_NAME, len(frames))
