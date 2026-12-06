"""《最后一舞》的剧场：程序化舞台几何 + 灯光分层 + 机位 + 渲染设置。

从 _diag_stage.py 抽出来的。抽的理由不是"整洁"，是演员要换：舞台不该知道台上站的是
谁。之前舞台代码写死在诊断脚本里，Michelle 演不了就整份作废——那是把场景和演员绑死了。

坐标系（沿用 phx_film.py）：角色脚底在 z=0，面朝 -Y。观众席铺在 -Y 一侧，后墙在 +Y。
观众席地面比台面低 0.95m——低机位仰拍才有"台上"的压迫感。
"""
import math

import bmesh
import bpy
from mathutils import Vector

SCN = bpy.context.scene

AUD_Z = -0.95          # 观众席地面
AUD_FRONT = -6.2       # 第一排。台唇到首排留出乐池宽度，真实剧场是这样的，
                       # 而且椅子贴得太近时，仰拍会看到一排排方块顶面，穿帮
AUD_ROWS = 12
ROW_PITCH = 0.86
SEATS = 16
SEAT_PITCH = 0.56


def _link(ob):
    SCN.collection.objects.link(ob)
    return ob


def _box(bm, cx, cy, cz, sx, sy, sz):
    """往同一个 bmesh 里丢一个轴对齐方块，中心 + 尺寸。"""
    verts = []
    for dz in (-0.5, 0.5):
        for dy in (-0.5, 0.5):
            for dx in (-0.5, 0.5):
                verts.append(bm.verts.new((cx + dx * sx, cy + dy * sy, cz + dz * sz)))
    idx = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1),
           (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    for f in idx:
        try:
            bm.faces.new([verts[i] for i in f])
        except ValueError:
            pass


def _mesh_from(name, fill, mat):
    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    fill(bm)
    bm.to_mesh(me)
    bm.free()
    ob = _link(bpy.data.objects.new(name, me))
    ob.data.materials.append(mat)
    return ob


def _mat(name, color, rough=0.6, metal=0.0):
    m = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    m.use_nodes = True
    # 节点名会随界面语言变，按类型取，别按名字
    bsdf = next(n for n in m.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
    bsdf.inputs['Base Color'].default_value = (*color, 1.0)
    bsdf.inputs['Roughness'].default_value = rough
    bsdf.inputs['Metallic'].default_value = metal
    return m


def wipe_stage():
    """只清舞台自己的东西，不碰角色（PHX_*）——换演员时舞台该留着。"""
    for ob in [o for o in bpy.data.objects if o.name.startswith('ST_')]:
        bpy.data.objects.remove(ob, do_unlink=True)


def build_stage():
    wipe_stage()

    m_seat = _mat('ST_seat', (0.030, 0.018, 0.016), 0.75)
    m_floor = _mat('ST_floor', (0.020, 0.016, 0.014), 0.9)
    m_stage = _mat('ST_stage', (0.030, 0.021, 0.016), 0.82)
    m_wall = _mat('ST_wall', (0.014, 0.013, 0.013), 0.95)
    m_curtain = _mat('ST_curtain', (0.075, 0.010, 0.012), 0.85)

    # ---- 观众席：一排排空椅子，是本片最重要的道具 ----
    def fill_seats(bm):
        for r in range(AUD_ROWS):
            y = AUD_FRONT - r * ROW_PITCH
            for s in range(SEATS):
                x = (s - (SEATS - 1) / 2.0) * SEAT_PITCH
                _box(bm, x, y, AUD_Z + 0.44, SEAT_PITCH * 0.82, 0.46, 0.10)      # 座面
                _box(bm, x, y - 0.21, AUD_Z + 0.72, SEAT_PITCH * 0.82, 0.07, 0.52)  # 靠背

    _mesh_from('ST_seats', fill_seats, m_seat)
    _mesh_from('ST_audfloor', lambda bm: _box(
        bm, 0, AUD_FRONT - (AUD_ROWS - 1) * ROW_PITCH / 2 - 1.2, AUD_Z - 0.02,
        5.4, AUD_ROWS * ROW_PITCH + 3.0, 0.04), m_floor)

    # 台面 + 台唇：台比观众席高 0.95，边沿要看得见，不然像飘在空中
    _mesh_from('ST_stagefloor', lambda bm: _box(
        bm, 0, 0.6, -0.06, 5.0, 4.0, 0.12), m_stage)
    _mesh_from('ST_stagelip', lambda bm: _box(
        bm, 0, AUD_FRONT + 0.55, AUD_Z / 2, 5.0, 0.22, -AUD_Z), m_stage)

    _mesh_from('ST_backwall', lambda bm: _box(
        bm, 0, 4.2, 1.6, 12.0, 0.15, 4.4), m_wall)
    for sx in (-1, 1):
        _mesh_from('ST_curtain_%d' % sx, lambda bm, sx=sx: _box(
            bm, sx * 2.85, 1.9, 1.5, 0.30, 3.6, 4.2), m_curtain)

    # 顶光灯具本体（看得见的那盏灯）
    _mesh_from('ST_lamp', lambda bm: _box(bm, 0, 0.9, 5.1, 0.5, 0.5, 0.28), m_wall)

    # ---- 体积雾：没有它就没有"光柱"，空场也不显大 ----
    fog = _mesh_from('ST_fog',
                     lambda bm: _box(bm, 0, -4.0, 1.8, 13.0, 24.0, 6.4),
                     _mat('ST_fog_mat', (0.5, 0.5, 0.5), 1.0))
    nt = fog.data.materials[0].node_tree
    vol = nt.nodes.new('ShaderNodeVolumePrincipled')
    vol.inputs['Density'].default_value = 0.022
    vol.inputs['Color'].default_value = (0.9, 0.92, 1.0, 1.0)
    outn = next(n for n in nt.nodes if n.type == 'OUTPUT_MATERIAL')
    nt.links.new(vol.outputs['Volume'], outn.inputs['Volume'])
    fog.visible_shadow = False

    return setup_lights()


def add_spot(name, loc, target, energy, angle=24.0, blend=0.35, color=(1, 1, 1)):
    old = bpy.data.objects.get(name)
    if old:
        bpy.data.objects.remove(old, do_unlink=True)
    ld = bpy.data.lights.get(name) or bpy.data.lights.new(name, 'SPOT')
    ld.energy = energy
    ld.spot_size = math.radians(angle)
    ld.spot_blend = blend
    ld.color = color
    ld.shadow_soft_size = 0.10
    ob = _link(bpy.data.objects.new(name, ld))
    ob.location = Vector(loc)
    d = Vector(target) - ob.location
    ob.rotation_euler = d.to_track_quat('-Z', 'Y').to_euler()
    return ob


def setup_lights():
    lights = {}
    # 顶光：主光源。blend 从 0.25 提到 0.55——0.25 时地面那个光斑是个硬白圆，
    # 像贴了张纸，真实顶灯是边缘化开的。
    lights['key'] = add_spot('ST_L_key', (0.0, 0.9, 5.0), (0.0, 0.0, 0.9), 4200,
                             angle=26, blend=0.55)
    # 漏光：真实剧场里观众席是被舞台漏出来的光照亮的。没有这盏，观众席全黑，
    # 「一排排空椅子」这个全片最重要的意象就看不见了。
    lights['spill'] = add_spot('ST_L_spill', (0.0, 2.1, 4.6), (0.0, -9.0, -0.3), 780,
                               angle=48, blend=0.9, color=(0.60, 0.70, 1.0))
    lights['spill'].data.use_shadow = False
    # 正后方逆光：把人压成剪影。这是绕开「脸还不会演」的办法——观众看见轮廓
    # 和动作，看不见塑料质感。
    lights['rim'] = add_spot('ST_L_rim', (0.0, 3.9, 2.3), (0.0, -0.6, 1.05), 1600,
                             angle=34, blend=0.5, color=(1.0, 0.90, 0.78))
    # 主光已经给了一个影子，逆光再投一个就成双影了，穿帮。
    lights['rim'].data.use_shadow = False
    # 侧逆光：勾一条肩线，不然剪影是块平黑。
    lights['rim2'] = add_spot('ST_L_rim2', (-3.4, 2.2, 2.8), (0.0, 0.0, 1.1), 700,
                              angle=26, blend=0.6, color=(0.92, 0.94, 1.0))

    world = bpy.data.worlds.get('World') or bpy.data.worlds.new('World')
    SCN.world = world
    world.use_nodes = True
    world.node_tree.nodes['Background'].inputs['Color'].default_value = (0.004, 0.005, 0.008, 1)
    world.node_tree.nodes['Background'].inputs['Strength'].default_value = 1.0
    return lights


def setup_render():
    try:
        SCN.render.engine = 'BLENDER_EEVEE_NEXT'
    except TypeError:
        SCN.render.engine = 'BLENDER_EEVEE'
    ev = SCN.eevee
    for attr, val in (('taa_render_samples', 64), ('use_raytracing', True),
                      ('volumetric_tile_size', '4'), ('volumetric_samples', 128),
                      ('volumetric_start', 0.4), ('volumetric_end', 22.0)):
        if hasattr(ev, attr):
            try:
                setattr(ev, attr, val)
            except Exception:
                pass
    SCN.render.resolution_x = 1280
    SCN.render.resolution_y = 720
    SCN.render.film_transparent = False
    SCN.view_settings.view_transform = 'AgX'
    SCN.view_settings.look = 'AgX - Medium High Contrast'


def shot(name, loc, target, out_dir, lens=40, fstop=None, focus=None):
    cd = bpy.data.cameras.get('stag_cam') or bpy.data.cameras.new('stag_cam')
    cam = bpy.data.objects.get('stag_cam')
    if cam is None:
        cam = _link(bpy.data.objects.new('stag_cam', cd))
    cam.data = cd
    cam.data.lens = lens
    cam.data.sensor_fit = 'HORIZONTAL'
    cam.data.sensor_width = 36.0
    cam.data.clip_start = 0.05
    SCN.camera = cam
    cam.location = Vector(loc)
    d = Vector(target) - cam.location
    cam.rotation_euler = d.to_track_quat('-Z', 'Y').to_euler()
    cam.data.dof.use_dof = fstop is not None
    if fstop is not None:
        cam.data.dof.focus_object = None
        cam.data.dof.focus_distance = (Vector(focus) - cam.location).length
        cam.data.dof.aperture_fstop = fstop
    SCN.render.filepath = out_dir + '\\' + name
    bpy.ops.render.render(write_still=True)
    print('SHOT', name)


# 五个关键构图（与 _diag_stage.py 一致）。s6/s5 不走正面：正面就是那张塑料脸。
SHOTS = [
    ('s1', (3.1, -14.6, 3.9), (0.0, 0.4, 1.15), 35, None, None),
    ('s2', (0.0, -5.5, 0.12), (0.0, 0.2, 1.05), 32, None, None),
    ('s4', (0.0, -4.6, 1.05), (0.0, 0.2, 0.98), 45, None, None),
    ('s6', (1.05, -2.35, 1.62), (0.0, 0.15, 1.40), 85, 2.0, (0.0, 0.15, 1.42)),
    ('s5', (-1.55, -2.55, 1.85), (0.10, 0.05, 1.15), 65, 2.4, (0.10, 0.05, 1.20)),
]


def shoot_all(prefix, out_dir):
    for tag, loc, tgt, lens, fstop, focus in SHOTS:
        shot('%s_%s.png' % (prefix, tag), loc, tgt, out_dir, lens=lens,
             fstop=fstop, focus=focus)
