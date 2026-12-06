"""把 Mixamo 资产导进来渲四视角：确认脸和手的真实质量，决定要不要换主角。

用法：
  D:\\blender\\blender.exe -b -P tools\\motion\\inspect_asset.py -- <glb路径> <输出前缀>
"""
import math
import sys

import bpy
from mathutils import Vector

ART = [a for a in sys.argv[sys.argv.index('--') + 1:]] if '--' in sys.argv else []
SRC = ART[0] if ART else r'D:\AI\dabai\data\motion_assets\Michelle.glb'
TAG = ART[1] if len(ART) > 1 else 'michelle'
WANT_ACT = ART[2] if len(ART) > 2 else None

SCN = bpy.context.scene

# 清干净再导，避免 homefile 的默认 Cube 混进构图
for ob in list(bpy.data.objects):
    bpy.data.objects.remove(ob, do_unlink=True)
bpy.ops.import_scene.gltf(filepath=SRC)

objs = list(bpy.data.objects)
arm = next((o for o in objs if o.type == 'ARMATURE'), None)
# glb 常带一个参考球；只留挂在骨架上的 mesh，否则构图被撑大
meshes = [o for o in objs if o.type == 'MESH']
bound = [m for m in meshes
         if any(mo.type == 'ARMATURE' and mo.object == arm
                for mo in m.modifiers)]
for o in objs:
    if o not in bound and o is not arm:
        bpy.data.objects.remove(o, do_unlink=True)
meshes = bound
print('IMPORTED', [(o.name, o.type) for o in bpy.data.objects])
if arm:
    print('ARM', arm.name, 'bones', len(arm.data.bones))
for m in meshes:
    print('MESH', m.name, 'verts', len(m.data.vertices),
          'tris', sum(len(p.vertices) - 2 for p in m.data.polygons),
          'dims', [round(v, 3) for v in m.dimensions])
    print('  mats', [s.material.name if s.material else None
                     for s in m.material_slots])

# 有 TPose 就摆 T-pose：默认动画帧会遮住建模本身
# 给了动作名就摆那个动作的中间帧，用来看动捕质量
if arm and arm.animation_data:
    want = WANT_ACT
    if want:
        act = bpy.data.actions.get(want)
        if act:
            arm.animation_data.action = act
            if hasattr(arm.animation_data, 'action_slot'):
                sl = list(act.slots)
                if sl:
                    arm.animation_data.action_slot = sl[0]
            mid = int(sum(act.frame_range) / 2)
            SCN.frame_set(mid)
            print('POSED_ACT', act.name, mid)
    if not (want and bpy.data.actions.get(want)):
        for act in bpy.data.actions:
            if 'TPose' in act.name or 'Tpose' in act.name:
                arm.animation_data.action = act
                if hasattr(arm.animation_data, 'action_slot'):
                    sl = list(act.slots)
                    if sl:
                        arm.animation_data.action_slot = sl[0]
                SCN.frame_set(int(act.frame_range[0]))
                print('POSED', act.name, int(act.frame_range[0]))
                break
        else:
            arm.animation_data.action = None


def posed_bbox(objs_):
    """真实渲染几何的包围盒：读 depsgraph 求值后的顶点。

    bound_box / dimensions 是物体框，不含骨架变形——摆了姿势或骨架
    带位移后，按它取景就会把人拍出画外。
    """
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


lo, hi = posed_bbox(meshes)
print('BBOX lo', [round(v, 3) for v in lo], 'hi', [round(v, 3) for v in hi])
H = hi.z - lo.z
print('HEIGHT %.3f' % H)



world = bpy.data.worlds.new('W') if not SCN.world else SCN.world
SCN.world = world
world.use_nodes = True
bg = world.node_tree.nodes['Background']
bg.inputs[0].default_value = (0.055, 0.062, 0.075, 1.0)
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


cz = lo.z + H * 0.55
area('key', (-1.6, -1.9, cz + 1.1), (0, 0, cz), 320, 1.6, (1.0, 0.96, 0.90))
area('fill', (1.9, -1.5, cz + 0.2), (0, 0, cz), 110, 2.2, (0.86, 0.92, 1.0))
area('rim', (0.6, 2.1, cz + 1.2), (0, 0, cz + 0.25), 260, 1.4, (0.92, 0.96, 1.0))

# 地面
bpy.ops.mesh.primitive_plane_add(size=14, location=(0, 0, lo.z - 0.002))
gm = bpy.data.materials.new('ground')
gm.use_nodes = True
bsdf = next(n for n in gm.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
bsdf.inputs['Base Color'].default_value = (0.16, 0.165, 0.175, 1)
bsdf.inputs['Roughness'].default_value = 0.42
bpy.context.object.data.materials.append(gm)

# ---- 相机 ----
cd = bpy.data.cameras.new('C')
cd.lens = 60
cd.sensor_fit = 'VERTICAL'
cd.sensor_height = 24.0
cam = bpy.data.objects.new('C', cd)
SCN.collection.objects.link(cam)
SCN.camera = cam


def shoot(name, lens, loc, tgt, res=(720, 1080)):
    cd.lens = lens
    cam.location = Vector(loc)
    cam.rotation_euler = (Vector(tgt) - cam.location).to_track_quat(
        '-Z', 'Y').to_euler()
    SCN.render.resolution_x, SCN.render.resolution_y = res
    SCN.render.filepath = r'D:\AI\dabai\data\motion_out\%s_%s.png' % (TAG, name)
    bpy.ops.render.render(write_still=True)
    print('SHOT', name, SCN.render.filepath)


SCN.render.engine = 'BLENDER_EEVEE_NEXT'
SCN.eevee.taa_render_samples = 48
SCN.render.film_transparent = False
SCN.render.image_settings.file_format = 'PNG'
SCN.view_settings.view_transform = 'Filmic'
SCN.view_settings.look = 'Medium High Contrast'


def dist(lens, cover):
    return cover * lens / 24.0


# 按真实几何中心取景，不假设人站在原点
cx = (lo.x + hi.x) / 2.0
cy = (lo.y + hi.y) / 2.0
cz_mid = lo.z + H * 0.52
shoot('front', 50, (cx, cy - dist(50, H * 1.08), cz_mid), (cx, cy, cz_mid))
shoot('side', 50, (cx + dist(50, H * 1.08), cy, cz_mid), (cx, cy, cz_mid))

# 脸特写：头骨骨底往上一拳（约 0.10m）才是脸中心
head = arm.data.bones.get('mixamorig:Head') if arm else None
if head:
    hz = (arm.matrix_world @ head.head_local).z
    print('HEADPOS z=%.3f' % hz)
    shoot('face', 100, (cx, cy - dist(100, 0.40), hz + 0.10),
          (cx, cy, hz + 0.13), res=(900, 900))

# 手特写：左掌骨根部做目标
hand = arm.data.bones.get('mixamorig:LeftHand') if arm else None
if hand:
    hp = arm.matrix_world @ hand.head_local
    print('HANDPOS', [round(v, 3) for v in hp])
    shoot('hand', 100, (hp.x, hp.y - dist(100, 0.32), hp.z),
          tuple(hp), res=(900, 900))


print('INSPECT_OK', TAG)
