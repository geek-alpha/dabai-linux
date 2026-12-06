"""程序化建手：掌块 + 四指 + 拇指插接成一个 mesh，带指甲。

尺寸按成年真人（手长 18.5cm 口径）取，这是这版唯一可信的依据：
  腕宽 5.6cm → 掌最宽 8.8cm；腕到指根 9.8cm；中指 8.6cm、食指 8.0、
  无名指 8.1、小指 6.4。上一版掌 13cm 手指 6cm，比例倒挂，
  渲染出来就是一块肥皂——不怪材质不怪光，是指骨长度错了。

指缝：中心距 2.1cm、指半径 0.88cm → 缝 3.4mm，掌底再留 V 形收口，
否则正视图里四指糊成一整片板。

张开角：真人放松坐姿五指是扇形散开的，不是并拢的直板。每指沿自身
x 方向随 t 线性外偏，小指偏最多。

试过 metaball 隐式曲面：融合半径必须大于可见半径，指距 2cm 时相邻
元素半径和已超间距，五指直接糊成连指手套。放弃。
"""
import math

import bmesh
import bpy
from mathutils import Vector

PALM = [  # (dz 相对腕, dy, cx 侧移, 半宽, 半厚)
    (0.036, 0.004, 0.000, 0.0100, 0.0056),
    (0.031, 0.004, 0.000, 0.0190, 0.0110),
    (0.020, 0.004, 0.001, 0.0280, 0.0142),
    (0.000, 0.004, 0.002, 0.0315, 0.0140),
    (-0.018, 0.002, 0.003, 0.0360, 0.0133),
    (-0.036, 0.000, 0.004, 0.0405, 0.0123),
    (-0.052, -0.003, 0.004, 0.0435, 0.0116),
    (-0.064, -0.005, 0.004, 0.0445, 0.0109),
    (-0.076, -0.006, 0.003, 0.0440, 0.0105),
    (-0.084, -0.006, 0.002, 0.0432, 0.0102),
    (-0.091, -0.006, 0.001, 0.0412, 0.0098),
    (-0.097, -0.006, 0.000, 0.0372, 0.0090),
    (-0.102, -0.006, 0.000, 0.0300, 0.0078),
    (-0.106, -0.006, 0.000, 0.0200, 0.0060),
]

# (x 偏移, 长度, 起始半径, 指根高度补偿)；x 从小到大 = 小指 → 食指（拇指在 +x 侧）
FING = [
    (-0.0345, 0.072, 0.0078, 0.008),
    (-0.0115, 0.086, 0.0088, 0.003),
    (0.0115, 0.091, 0.0090, 0.000),
    (0.0345, 0.085, 0.0086, 0.002),
]
SPREAD = [-0.05, -0.015, 0.015, 0.045]   # 每指外偏角：小指外张大，中指几乎直
KNUCKLE = (1.05, 1.02, 0.97, 1.04, 0.94, 0.87, 0.76, 0.58)   # 指根球必须比该处半厚(1.05cm)小，否则从掌面顶出方块
BEND = 0.034                          # 往前弯会让掌背朝里、指甲看不见；向 +y 才是放松下垂的自然姿势

THUMB = [  # (dx, dy, dz 相对腕, 半径)
    (0.030, -0.008, -0.028, 0.0128),
    (0.040, -0.022, -0.040, 0.0112),
    (0.047, -0.038, -0.051, 0.0096),
    (0.051, -0.053, -0.059, 0.0082),
    (0.053, -0.064, -0.065, 0.0052),
]


def _frame(t, up):
    t = t.normalized()
    if abs(t.dot(up)) > 0.95:
        up = Vector((0, 0, 1)) if abs(t.z) < 0.9 else Vector((1, 0, 0))
    u = t.cross(up).normalized()
    return u, u.cross(t).normalized()


def _geo(pts, radii, seg=28, up=(0.0, 1.0, 0.0), caps=(True, True), power=2.0):
    """沿折线扫掠椭圆截面。radii 每项是 (rx, ry) 或标量。

    power>2 走超椭圆：掌半宽是半厚的四倍，纯椭圆时两侧收成刀刃棱，
    体素网格化后会在掌侧留下四个凸角；power≈2.8 才能得到圆钝的掌侧。
    """
    pts = [Vector(p) for p in pts]
    rs = [(r, r) if isinstance(r, (int, float)) else r for r in radii]
    upv = Vector(up)
    verts = []
    e = 2.0 / power
    for i, c in enumerate(pts):
        if i == 0:
            t = pts[1] - pts[0]
        elif i == len(pts) - 1:
            t = pts[-1] - pts[-2]
        else:
            t = pts[i + 1] - pts[i - 1]
        u, v = _frame(t, upv)
        rx, ry = rs[i]
        for k in range(seg):
            a = 2 * math.pi * k / seg
            ca, sa = math.cos(a), math.sin(a)
            if power == 2.0:
                verts.append(c + u * (rx * ca) + v * (ry * sa))
            else:
                cx = math.copysign(abs(ca) ** e, ca)
                cy = math.copysign(abs(sa) ** e, sa)
                verts.append(c + u * (rx * cx) + v * (ry * cy))
    n = len(pts)
    faces = []
    for i in range(n - 1):
        for k in range(seg):
            k2 = (k + 1) % seg
            faces.append((i * seg + k, i * seg + k2, (i + 1) * seg + k2, (i + 1) * seg + k))
    if caps[0]:
        faces.append(tuple(range(seg - 1, -1, -1)))
    if caps[1]:
        faces.append(tuple((n - 1) * seg + k for k in range(seg)))
    return verts, faces


def _nail_mat():
    m = bpy.data.materials.get('PHX_nail')
    if m is None:
        m = bpy.data.materials.new('PHX_nail')
    m.use_nodes = True
    for nd in m.node_tree.nodes:
        if nd.type == 'BSDF_PRINCIPLED':
            nd.inputs['Base Color'].default_value = (0.80, 0.58, 0.52, 1.0)
            nd.inputs['Roughness'].default_value = 0.20
    return m


def _bake(ob):
    """把修改器固化进 mesh。无头环境里 bpy.ops.object.modifier_apply 会 poll() 失败，走 depsgraph。"""
    dg = bpy.context.evaluated_depsgraph_get()
    me = bpy.data.meshes.new_from_object(
        ob.evaluated_get(dg), preserve_all_data_layers=True, depsgraph=dg)
    ob.modifiers.clear()
    old = ob.data
    ob.data = me
    if old.users == 0:
        bpy.data.meshes.remove(old)
    return ob


def _melt(ob, voxel=0.0009, iters=4):
    """体素重网格化 + 平滑，把掌块与五指泥成一整张连续曲面。

    布尔并集后接缝仍是特征硬边（subsurf 改不了），SSS 皮肤下就是一圈硬棱。
    voxel 必须小于指缝一半（缝 4.6mm → 0.9mm）否则手指会被粘成一排。
    smooth 超过 4 次指节特征就被磨平，手变胖手套。
    """
    rm = ob.modifiers.new('rm', 'REMESH')
    rm.mode = 'VOXEL'
    rm.voxel_size = voxel
    rm.use_smooth_shade = True
    _bake(ob)
    sm = ob.modifiers.new('sm', 'SMOOTH')
    sm.factor = 0.5
    sm.iterations = iters
    _bake(ob)
    return ob


def build_hand(sgn, material, wrist=(0.158, 0.004, 0.842), name=None):
    s = sgn
    W = Vector(wrist)
    V, F, MI = [], [], []

    def add(vs, fs, mi=0):
        off = len(V)
        V.extend(vs)
        F.extend([tuple(i + off for i in f) for f in fs])
        MI.extend([mi] * len(fs))

    nail = _nail_mat()

    ppts = [W + Vector((s * cx, dy, dz)) for dz, dy, cx, _, _ in PALM]
    add(*_geo(ppts, [(w, t) for _, _, _, w, t in PALM], seg=48, power=2.9))

    tips = []
    for (dx, ln, r, lift), sp in zip(FING, SPREAD):
        root = W.z - 0.076 + lift   # 指根深入到掌内部，融合后掌底才是波浪形而不会平地长出钉子
        pts, rs = [], []
        pts.append((W.x + s * dx, W.y - 0.006, root + 0.008))
        rs.append(r * KNUCKLE[0])
        for j in range(8):
            t = j / 7.0
            # 外偏角让五指呈扇形；弧度小，直接用 x 线性偏移，不引旋转矩阵
            pts.append((W.x + s * (dx + sp * ln * t * 0.85),
                        W.y - 0.006 + BEND * t * t,
                        root - ln * t))
            rs.append(r * KNUCKLE[j])
        tipx = W.x + s * (dx + sp * ln * 0.85)
        pts.append((tipx, W.y - 0.006 + BEND, root - ln - 0.003))
        rs.append(r * 0.56)
        add(*_geo(pts, rs, seg=24))
        tips.append((tipx, W.y - 0.006 + BEND, root - ln, r))

    tpts = [W + Vector((s * dx, dy, dz)) for dx, dy, dz, _ in THUMB]
    add(*_geo(tpts, [r for *_, r in THUMB], seg=24))

    # 指甲单独成对象：体素重网格会把 2mm 厚的甲片磨没，只能融合后另贴
    N, NF = [], []
    for x, y, z, r in tips:
        ys = y - r * 0.52
        vs, fs = _geo([(x, ys + 0.0010, z + 0.0095), (x, ys - 0.0006, z + 0.0022)],
                      [(r * 0.56, 0.0016), (r * 0.44, 0.0016)], seg=18, caps=(True, True))
        off = len(N)
        N.extend(vs)
        NF.extend([tuple(i + off for i in f) for f in fs])
    tx, ty, tz, tr = THUMB[-1]
    vs, fs = _geo([(W.x + s * (tx + 0.001), W.y + ty + tr * 0.5, W.z + tz + 0.011),
                   (W.x + s * (tx - 0.002), W.y + ty + tr * 0.3, W.z + tz + 0.001)],
                  [(0.0040, 0.0018), (0.0032, 0.0018)], seg=16)
    off = len(N)
    N.extend(vs)
    NF.extend([tuple(i + off for i in f) for f in fs])

    me = bpy.data.meshes.new(name or ('PHX_palm%d' % s))
    me.from_pydata(V, [], F)
    me.validate()
    ob = bpy.data.objects.new(name or ('PHX_palm%d' % s), me)
    bpy.context.scene.collection.objects.link(ob)
    _melt(ob)

    # 融合后再把指甲拼回去：此时主体已是单一材质槽的连续曲面
    bm = bmesh.new()
    bm.from_mesh(ob.data)
    nv = [bm.verts.new(p) for p in N]
    bm.verts.index_update()
    for f in NF:
        try:
            face = bm.faces.new([nv[i] for i in f])
            face.material_index = 1
            face.smooth = True
        except ValueError:
            pass
    bm.to_mesh(ob.data)
    bm.free()
    ob.data.materials.clear()
    ob.data.materials.append(material)
    ob.data.materials.append(nail)
    for p in ob.data.polygons:
        p.use_smooth = True
    return ob
