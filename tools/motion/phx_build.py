"""从零程序化建皮克斯风男角色（v2：卡通比例 4.7 头身）。由 Blender MCP 执行。"""
import math

import bmesh
import bpy
from mathutils import Vector

SCN = bpy.context.scene


def _handmod():
    """phx_build 被 MCP 以 exec 方式执行时没有 __file__，模块目录不在 sys.path，只能按绝对路径加载。"""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        'phx_hand', r'D:\AI\dabai\tools\motion\phx_hand.py')
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m

# ---------- 基础工具 ----------


def link(ob):
    for c in list(ob.users_collection):
        c.objects.unlink(ob)
    SCN.collection.objects.link(ob)
    return ob


def ss(e0, e1, x):
    t = max(0.0, min(1.0, (x - e0) / (e1 - e0)))
    return t * t * (3 - 2 * t)


def wipe():
    for n in [o.name for o in bpy.data.objects if o.name.startswith('PHX_')]:
        bpy.data.objects.remove(bpy.data.objects[n], do_unlink=True)


def _bsdf(m):
    if m.node_tree is None:
        m.use_nodes = True
    for nd in m.node_tree.nodes:
        if nd.type == 'BSDF_PRINCIPLED':
            return nd
    m.node_tree.nodes.clear()
    out = m.node_tree.nodes.new('ShaderNodeOutputMaterial')
    nd = m.node_tree.nodes.new('ShaderNodeBsdfPrincipled')
    m.node_tree.links.new(nd.outputs[0], out.inputs['Surface'])
    return nd


def mat(name, color, rough=0.45, **extra):
    m = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    m.use_nodes = True
    b = _bsdf(m)
    b.inputs['Base Color'].default_value = (*color, 1)
    b.inputs['Roughness'].default_value = rough
    for k, v in extra.items():
        if k in b.inputs:
            b.inputs[k].default_value = v
    m.diffuse_color = (*color, 1)
    return m


def sphere_mesh(bm, u=32, v=24, r=1.0):
    try:
        bmesh.ops.create_uvsphere(bm, u_segments=u, v_segments=v, radius=r)
    except TypeError:
        bmesh.ops.create_uvsphere(bm, u_segments=u, v_segments=v, diameter=r * 2)


def sph(name, loc, semi, material, rot=(0, 0, 0), sub=2, segs=(32, 24)):
    if isinstance(semi, (int, float)):
        semi = (semi, semi, semi)
    bm = bmesh.new()
    sphere_mesh(bm, segs[0], segs[1])
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    o = link(bpy.data.objects.new(name, me))
    o.location = loc
    o.scale = semi
    o.rotation_euler = rot
    if material:
        me.materials.append(material)
    for p in me.polygons:
        p.use_smooth = True
    if sub:
        s = o.modifiers.new('sub', 'SUBSURF')
        s.levels = sub
        s.render_levels = sub
    return o


def tube(name, pts, radii, material, seg=12):
    cu = bpy.data.curves.new(name, 'CURVE')
    cu.dimensions = '3D'
    cu.bevel_depth = max(radii)
    cu.bevel_resolution = 4
    cu.use_fill_caps = True
    sp = cu.splines.new('BEZIER')
    sp.bezier_points.add(len(pts) - 1)
    for bp, p, r in zip(sp.bezier_points, pts, radii):
        bp.co = Vector(p)
        bp.radius = r / max(radii)
        bp.handle_left_type = bp.handle_right_type = 'AUTO'
    o = link(bpy.data.objects.new(name, cu))
    cu.materials.append(material)
    return o


def loft(name, rings, material, sub=2, n=24):
    """rings: [(z, cx, cy, rx, ry), ...] 自下而上；端面封口。"""
    bm = bmesh.new()
    layers = []
    for (z, cx, cy, rx, ry) in rings:
        layers.append([bm.verts.new((cx + math.cos(2 * math.pi * i / n) * rx,
                                     cy + math.sin(2 * math.pi * i / n) * ry, z)) for i in range(n)])
    for k in range(len(layers) - 1):
        a, b = layers[k], layers[k + 1]
        for i in range(n):
            j = (i + 1) % n
            bm.faces.new((a[i], a[j], b[j], b[i]))
    bm.faces.new(list(reversed(layers[0])))
    bm.faces.new(layers[-1])
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    o = link(bpy.data.objects.new(name, me))
    me.materials.append(material)
    for p in me.polygons:
        p.use_smooth = True
    if sub:
        s = o.modifiers.new('sub', 'SUBSURF')
        s.levels = sub
        s.render_levels = sub
    return o


# ---------- 比例（总高 1.61m，头高 0.34m = 4.7 头身） ----------
HX, HY, HZ, CZ = 0.148, 0.142, 0.170, 1.440
EX, EY, EZ, ER = 0.062, -0.086, 1.452, 0.040
CHIN = CZ - HZ


def prof(z):
    R = math.sqrt(max(0.0, 1.0 - z * z))
    if z < 0:
        R = min(R, 1.0 - 0.72 * ((-z) ** 2.2))
    return R


NAS_Z0, NAS_Z1 = 1.4760, 1.3838   # 鼻根 / 鼻尖的世界 z


def nose_disp(nx, nz):
    """鼻部沿 -Y 的前凸量（米），0 = 不在鼻区。

    鼻子必须和脸是同一块曲面：贴球那版鼻梁是一道悬空竖棱，侧面能看出
    接缝。所以在 head_ring 里做高度场，鼻根处平滑归零。
    负值留给鼻孔——鼻孔是凹进去的，坑底由 build_head 补暗面。
    """
    if nz < 1.3510 or nz > NAS_Z0:
        return 0.0
    ax = abs(nx)
    t = ss(NAS_Z0, NAS_Z1, nz)                  # 0=鼻根 1=鼻尖
    # 鼻梁：眉心那道细脊。鼻根处要给 -0.0035 的凹陷，否则额头直接斜进
    # 鼻尖，侧脸成希腊直鼻，没有鼻额角的转折
    wb = 0.0064 + 0.0042 * t
    hb = -0.0035 + 0.0300 * t ** 1.7
    dy = hb * (1.0 - ss(wb * 0.45, wb, ax))
    # 鼻头：卡通片的圆鼻头，正面是个圆球不是尖角
    et = (ax / 0.0172) ** 2 + ((nz - NAS_Z1) / 0.0160) ** 2
    tip = 0.0360 * max(0.0, 1.0 - et) ** 1.30
    if tip > dy:
        dy = tip
    # 鼻翼：两侧鼓包，靠下面的鼻翼沟跟鼻头分开
    ea = ((ax - 0.0196) / 0.0120) ** 2 + ((nz - 1.3725) / 0.0115) ** 2
    ala = 0.0232 * max(0.0, 1.0 - ea) ** 1.25
    if ala > dy:
        dy = ala
    # 鼻翼沟：不压这道，鼻头和鼻翼会糊成一块圆饼
    dy -= (0.0068 * math.exp(-((ax - 0.0112) / 0.0036) ** 2)
           * ss(1.3560, 1.3620, nz) * (1.0 - ss(1.3790, 1.3880, nz)))
    # 鼻孔：凹进鼻底，正面只该看到两个小暗点，不能是个黑洞
    dy -= (0.0076 * math.exp(-((ax - 0.0106) / 0.0046) ** 2)
           * ss(1.3510, 1.3570, nz) * (1.0 - ss(1.3620, 1.3675, nz)))
    return max(-0.0090, dy)


def head_ring(x, y, z, pad=0.0):
    rh = math.hypot(x, y)
    if rh < 1e-9:
        nx = ny = 0.0
    else:
        R = prof(z)
        nx = (x / rh) * R * HX
        ny = (y / rh) * R * HY
    if pad:
        nx *= 1.0 + pad
        ny *= 1.0 + pad
    nz = z * HZ + CZ
    axe = abs(nx)
    if y < 0:
        # 眉弓：眼上方横向隆起，给眼球一个真正压着的额
        b = (1.0 - ss(0.058, 0.098, axe)) * ss(1.476, 1.502, nz) * (1.0 - ss(1.526, 1.550, nz))
        # 颧骨：眼外下方撑起脸颊，侧面才不是一颗蛋
        ck = (ss(0.058, 0.090, axe) * (1.0 - ss(0.104, 0.134, axe))
              * ss(1.370, 1.398, nz) * (1.0 - ss(1.426, 1.450, nz)))
        ny -= 0.011 * b + 0.009 * ck + nose_disp(nx, nz)
    # 下颌收窄：脸下半段往里收，才有下巴和腮线
    nx *= 1.0 - 0.055 * ss(1.360, 1.290, nz)
    return nx, ny, nz


# ---------- 耳廓 ----------
# 耳朵不是贴在脸侧的椭圆片：它是一块有独立形状和厚度的甲片，外缘卷起
# (helix)、内圈一道隆起(antihelix)、中间是凹的耳甲(concha)、下方是软耳垂。
# 贴片那版侧面看是一片纸，剪影就没有起伏。
EAR_Y0, EAR_Z0 = 0.012, 1.442
EAR_RY, EAR_RZ = 0.0175, 0.0320


def _ear_rim(ang):
    """外缘轮廓：上宽下窄的水滴形。cp>0 朝前(脸在 -y)，sp>0 朝上。"""
    cp, sp = math.cos(ang), math.sin(ang)
    narrow = 1.0 - 0.20 * max(0.0, -sp) ** 1.3
    return (EAR_Y0 - cp * EAR_RY * narrow,
            EAR_Z0 + sp * EAR_RZ * (1.0 if sp >= 0 else 0.90))


def _ear_pt(r, ang):
    yr, zr = _ear_rim(ang)
    return EAR_Y0 + r * (yr - EAR_Y0), EAR_Z0 + r * (zr - EAR_Z0)


def _ear_head_x(z):
    """头侧面在 z 处的 x（略减 2mm 当嵌入量）。耳朵的坐标必须相对它算。"""
    return prof((z - CZ) / HZ) * HX - 0.0020


def _ear_xf(r, ang):
    """前表面 x。耳廓是离头面 7~12mm 的一块薄板，不是凸出的台子：
    整个台子高就变成圆盒盖，靠耳轮卷边和耳舟沟才能读出层次。"""
    y, z = _ear_pt(r, ang)
    cp, sp = math.cos(ang), math.sin(ang)
    front = max(0.0, cp)
    back = max(0.0, -cp)
    lobe = max(0.0, -sp) ** 1.2
    d = 0.0070 + 0.0022 * (z - EAR_Z0) / EAR_RZ        # 上端略向外张
    d += 0.0048 * math.exp(-((r - 0.80) / 0.14) ** 2) * (1.0 - 0.70 * lobe)   # 耳轮卷边
    d -= 0.0042 * math.exp(-((r - 0.64) / 0.10) ** 2) * back                  # 耳舟沟
    d += 0.0030 * math.exp(-((r - 0.50) / 0.13) ** 2) * (1.0 - 0.85 * lobe)   # 对耳轮
    d -= 0.0058 * math.exp(-((r - 0.26) / 0.22) ** 2) * (0.35 + 0.65 * front) * (1.0 - 0.60 * lobe)
    d += 0.0032 * math.exp(-((r - 0.70) / 0.09) ** 2) * front ** 4            # 耳屏
    return _ear_head_x(z) + d


def head_extra(x, y, z, nx, ny, nz):
    """head_ring 之外的整头形状修正：下巴前凸 / 顴颊肉 / 后颅。

    头发壳必须用同一套：只走 head_ring 的壳比头小一圈（后颅就差 12mm），
    整片后脑埋在头里，渲出来是秃的。
    """
    front = max(0.0, -y)
    ny -= 0.018 * front * ss(-0.45, -0.95, z) * (1.0 - 0.30 * abs(x))
    ny -= 0.010 * front * math.exp(-((z + 0.18) / 0.34) ** 2)
    ny += 0.012 * max(0.0, y) * ss(0.0, 0.75, z)
    return nx, ny, nz


def build_ear(name, sign, skin):
    """一个有厚度的耳廓甲片：前后两层 + 外缘缝合，边缘薄、肉质处厚。"""
    rings, segs = 13, 48
    bm = bmesh.new()
    x_c = _ear_xf(0.0, 0.0)
    fc = bm.verts.new((sign * x_c, EAR_Y0, EAR_Z0))
    bc = bm.verts.new((sign * (x_c - 0.0050), EAR_Y0, EAR_Z0))
    F = [[None] * segs for _ in range(rings + 1)]
    K = [[None] * segs for _ in range(rings + 1)]
    for i in range(1, rings + 1):
        r = (i / rings) ** 1.35      # 外缘密度高，卷边的弧度才立得住
        for j in range(segs):
            ang = 2 * math.pi * j / segs
            y, z = _ear_pt(r, ang)
            xf = _ear_xf(r, ang)
            th = 0.0015 + 0.0035 * (1.0 - r)
            F[i][j] = bm.verts.new((sign * xf, y, z))
            K[i][j] = bm.verts.new((sign * (xf - th), y, z))
    for j in range(segs):
        k = (j + 1) % segs
        bm.faces.new((fc, F[1][j], F[1][k]))
        bm.faces.new((bc, K[1][k], K[1][j]))
    for i in range(1, rings):
        for j in range(segs):
            k = (j + 1) % segs
            bm.faces.new((F[i][j], F[i + 1][j], F[i + 1][k], F[i][k]))
            bm.faces.new((K[i][j], K[i][k], K[i + 1][k], K[i + 1][j]))
    for j in range(segs):
        k = (j + 1) % segs
        bm.faces.new((F[rings][j], F[rings][k], K[rings][k], K[rings][j]))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    o = link(bpy.data.objects.new(name, me))
    me.materials.append(skin)
    for p in me.polygons:
        p.use_smooth = True
    s = o.modifiers.new('sub', 'SUBSURF')
    s.levels = 2
    s.render_levels = 2
    return o


def build_head(skin, sclera, iris, pupil, gloss, lips, brow, hair):
    bm = bmesh.new()
    # 192x128：鼻梁只有 2cm 宽，128 段的经度间距 7.3mm 会被 subsurf 糊平
    sphere_mesh(bm, 192, 128)
    for v in bm.verts:
        x, y, z = v.co
        nx, ny, nz = head_ring(x, y, z)
        nx, ny, nz = head_extra(x, y, z, nx, ny, nz)
        front = max(0.0, -y)
        if y < 0:
            for s in (1, -1):
                vx = abs(nx - s * EX)
                dz = nz - EZ
                kx = (1.0 - ss(ER * 0.95, ER * 1.45, vx)) * (1.0 - ss(ER * 0.95, ER * 1.40, abs(dz)))
                if kx > 0.0:
                    # 只留眼窝凹陷：鼓包那版留着会跟真实眼睑几何叠在一起，崘下压出两道硬棱
                    e = (vx / (ER * 0.94)) ** 2 + (dz / (ER * 0.56)) ** 2
                    ny += 0.034 * (1.0 - ss(0.35, 1.55, e)) * kx
        v.co = Vector((nx, ny, nz))
    me = bpy.data.meshes.new('PHX_head')
    bm.to_mesh(me)
    bm.free()
    head = link(bpy.data.objects.new('PHX_head', me))
    me.materials.append(skin)
    m = head.modifiers.new('sub', 'SUBSURF')
    m.levels = 2
    m.render_levels = 3
    for p in me.polygons:
        p.use_smooth = True

    # 视轴：两眼所有贴面件都沿"球心→同一注视点"排，否则透视下两只眼各看各的
    gaze = Vector((0.0, -6.0, EZ))
    for i, s in enumerate((1, -1)):
        ex = s * EX
        c = Vector((ex, EY, EZ))
        sph('PHX_eye%d' % i, c, ER, sclera)
        d = (gaze - c).normalized()
        rot = d.to_track_quat('-Y', 'Z').to_euler()
        right = d.cross(Vector((0, 0, 1))).normalized()
        up2 = right.cross(d).normalized()
        for nm, depth, semi, mt in (
                ('iris', 0.870, (0.0208, 0.0062, 0.0208), iris),
                ('pupil', 0.948, (0.0094, 0.0050, 0.0094), pupil)):
            sph('PHX_%s%d' % (nm, i), c + d * (ER * depth), semi, mt, rot)
        # 高光偏左上：偏正中就成了玻璃珠，偏出去才有"有源光"的感觉
        hp = (d * 0.94 + right * (0.20 * s) + up2 * 0.30).normalized()
        sph('PHX_gloss%d' % i, c + hp * ER * 0.985, 0.0046, gloss)
        lid('PHX_lidU%d' % i, (ex, EY, EZ), ER, 0.40, -0.08, skin, band=1.55, thick=0.0078)
        lid('PHX_lidD%d' % i, (ex, EY, EZ), ER, -0.46, -0.08, skin, down=True, band=0.55, thick=0.0060)
        lash('PHX_lash%d' % i, (ex, EY, EZ), ER, 0.50, pupil, rad=0.0027)
        lash('PHX_lashL%d' % i, (ex, EY, EZ), ER, -0.46, pupil, rad=0.0016)


    # 鼻孔：腔体已经在 head_ring 里凹好，这里只塞两块暗面当洞底。
    # 球必须整个埋在坑里——上一版凸出脸面 5mm，正面就是两个黑点。
    for s in (1, -1):
        sph('PHX_nostril%d' % s, (s * 0.0106, -0.1345, 1.3595),
            (0.0032, 0.0022, 0.0028), pupil)
    build_ear('PHX_earL', 1.0, skin)
    build_ear('PHX_earR', -1.0, skin)
    sph('PHX_browL', (0.061, -0.1408, 1.5030), (0.036, 0.0115, 0.0092), brow, (0.0, 0.10, -0.20))
    sph('PHX_browR', (-0.061, -0.1408, 1.5030), (0.036, 0.0115, 0.0092), brow, (0.0, -0.10, 0.20))

    # 上唇：峰在上、嘴角向下垂；下唇：比上唇略厚，正中微凹
    tube('PHX_lipU', [(-0.0340, -0.1120, 1.3655), (0.0, -0.1280, 1.3688), (0.0340, -0.1120, 1.3655)],
         (0.0042, 0.0082, 0.0042), lips)
    tube('PHX_lipD', [(-0.0295, -0.1135, 1.3500), (0.0, -0.1288, 1.3468), (0.0295, -0.1135, 1.3500)],
         (0.0058, 0.0112, 0.0058), lips)
    cu = bpy.data.curves.new('PHX_mouth', 'CURVE')
    cu.dimensions = '3D'
    cu.bevel_depth = 0.0020
    cu.bevel_resolution = 3
    sp = cu.splines.new('BEZIER')
    sp.bezier_points.add(2)
    for bp, p in zip(sp.bezier_points, [(-0.0320, -0.1140, 1.3595), (0.0, -0.1300, 1.3600), (0.0320, -0.1140, 1.3595)]):
        bp.co = Vector(p)
        bp.handle_left_type = bp.handle_right_type = 'AUTO'
    link(bpy.data.objects.new('PHX_mouth', cu)).data.materials.append(lips)

    build_hair(hair)
    return head


def _lv(u, thr):
    """睑缘高度：thr 是眼裂中心处的 z（单位=眼球半径），往两头按椭圆收成尖眼角。"""
    t = min(1.0, abs(u))
    return thr * math.sqrt(max(0.0, 1.0 - t * t))


def lid(name, center, r, thr, ymax, skin, down=False, thick=0.0058, band=1.0):
    """眼睑：球壳裁出杏仁形睑缘。直线裁出来是"戴着眼罩"，椭圆裁才像眼睛。

    band 是睑缘往外延伸多少（单位=眼球半径）。不封顶的话下睑会变成扣在
    脸上的整个碗，壳沿在映颊上压出两道硬边。
    """
    bm = bmesh.new()
    r2 = r * 1.035
    sphere_mesh(bm, 56, 36, r2)
    kill = []
    for f in bm.faces:
        c = f.calc_center_median()
        edge = _lv(c.x / r2, thr) * r2
        keep = c.y < ymax * r2
        if down:
            keep = keep and (edge > c.z > edge - band * r2)
        else:
            keep = keep and (edge < c.z < edge + band * r2)
        if not keep:
            kill.append(f)
    bmesh.ops.delete(bm, geom=kill, context='FACES')
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    o = link(bpy.data.objects.new(name, me))
    o.location = center
    me.materials.append(skin)
    for p in me.polygons:
        p.use_smooth = True
    so = o.modifiers.new('sol', 'SOLIDIFY')
    so.thickness = thick
    so.offset = -1.0
    s2 = o.modifiers.new('sub', 'SUBSURF')
    s2.levels = 2
    s2.render_levels = 2
    return o


def lash(name, center, r, thr, material, rad=0.0017):
    """睫线：沿睑缘一根细管。没有这条线，眼皮边缘就是一块塑料片的断口。"""
    r2 = r * 1.035
    pts, radii = [], []
    n = 22
    for i in range(n + 1):
        u = -1.0 + 2.0 * i / n
        x = u * 0.80 * r2
        z = _lv(u, thr) * r2
        y = -math.sqrt(max(0.0, r2 * r2 - x * x - z * z)) * 0.995
        pts.append(Vector((center[0] + x, center[1] + y, center[2] + z)))
        # 两头收细，中间最粗，才像一丛毛而不是一圈铁丝
        radii.append(rad * (0.35 + 0.65 * math.sqrt(max(0.0, 1.0 - u * u))))
    rmax = max(radii)
    cu = bpy.data.curves.new(name, 'CURVE')
    cu.dimensions = '3D'
    cu.bevel_depth = rmax
    cu.bevel_resolution = 3
    cu.use_fill_caps = True
    sp = cu.splines.new('POLY')
    sp.points.add(len(pts) - 1)
    for p, co, rr in zip(sp.points, pts, radii):
        p.co = (co.x, co.y, co.z, 1.0)
        p.radius = rr / rmax
    o = link(bpy.data.objects.new(name, cu))
    cu.materials.append(material)
    return o


def build_hair(hair_mat):
    """头皮壳。旧版把发际线以下的顶点直接抬到发际线上（结果是一道 10mm
    厚崖边）；只把 pad 调小同样不行——壳会铺满脸。发际线以下必须给负 pad
    埋进头里，靠头的表面遮挡，壳的边界才是干净的发际线。"""
    bm = bmesh.new()
    sphere_mesh(bm, 128, 88)
    for v in bm.verts:
        x, y, z = v.co
        nx0, ny0, nz0 = head_ring(x, y, z, pad=0.0)
        nx0, ny0, nz0 = head_extra(x, y, z, nx0, ny0, nz0)
        zl = (nz0 - CZ) / HZ
        front = max(0.0, -y)
        # 发际线：额头高(front≈0.95 → 0.76)，后脑低到耳朵高度
        # (front=0 → 0.02)。后脑也要 0.40 时，耳朵上方 7cm 才开始长头发；
        # 即使改成 0.15，壳在耳朵那一圈仍是负 pad，侧影一片秃。
        hairline = 0.02 + 0.78 * (front ** 1.2)
        hairline += 0.030 * math.sin(nx0 * 62.0) * front
        hairline += 0.012 * math.sin(nx0 * 137.0 + 0.9)
        # 负段必须很深：只缩 7%（~10mm）时，脸前那块壳还在眼球前表面
        # (-0.126) 前面，会把红色头皮透进眼睛里。缩到 25% 才埋在鼻尖/嘴唇/
        # 眼球之后。
        pad = -0.250 + 0.280 * ss(hairline - 0.010, hairline + 0.025, zl)
        nx, ny, nz = nx0, ny0, nz0
        # 三个分量一起按 pad 外摊。head_ring 的 pad 只缩 x/y，头顶（x/y≈0）
        # 完全不受影响，壳跟头皮重合 z-fighting，渲染出来顶部是皮肤。
        nx *= 1.0 + pad
        ny *= 1.0 + pad
        nz = CZ + (nz - CZ) * (1.0 + pad)
        if zl >= hairline:
            # 竖向大缕：x 方向变化快、z 方向变化慢。发缕才是往下流的，不是斜条纹
            big = math.sin(nx * 41.0) * 0.62 + math.sin(nx * 17.0 + nz * 13.0 + 1.1) * 0.38
            fine = math.sin(nx * 150.0 + nz * 90.0) * 0.16
            w1 = (big + fine) * ss(hairline, hairline + 0.06, zl)
            nx += w1 * 0.0140
            # z 只准向上：w1 负半周会把壳往下压 6mm，而 pad 只顶起 5mm，
            # 负峰直接穿进头皮，头顶就露出一片皮肤色和几个黑点。
            nz += max(0.0, w1) * 0.0052
            ny += w1 * 0.0096
        v.co = Vector((nx, ny, nz))
    me = bpy.data.meshes.new('PHX_hair')
    bm.to_mesh(me)
    bm.free()
    o = link(bpy.data.objects.new('PHX_hair', me))
    me.materials.append(hair_mat)
    for p in me.polygons:
        p.use_smooth = True
    s = o.modifiers.new('sol', 'SOLIDIFY')
    s.thickness = 0.0035
    s.offset = 1.0
    s2 = o.modifiers.new('sub', 'SUBSURF')
    s2.levels = 2
    s2.render_levels = 2
    return o


def _meshobj(o):
    """把带修改器的对象固化成纯 mesh，用 depsgraph 求值而不走 bpy.ops。

    bpy.ops.object.modifier_apply 在无头 MCP 环境里 poll() 失败（context 不对），
    静默不应用，布尔会整个白做；new_from_object 不依赖 context。
    """
    dg = bpy.context.evaluated_depsgraph_get()
    ev = o.evaluated_get(dg)
    me = bpy.data.meshes.new_from_object(
        ev, preserve_all_data_layers=True, depsgraph=dg)
    if o.type == 'MESH':
        o.modifiers.clear()
        old = o.data
        o.data = me
        if old.users == 0:
            bpy.data.meshes.remove(old)
        return o
    new = link(bpy.data.objects.new(o.name, me))
    new.matrix_world = o.matrix_world
    bpy.data.objects.remove(o, do_unlink=True)
    return new


def fuse(base, parts, name):
    """把手部零件布料并成单一块。

    皮肤是 SSS 材质，埋在掌体内部的手指/拇指会在次表面散射里透出暗斑，
    所以不能靠叠零件拼手，必须先合一个封闭表面。
    """
    base = _meshobj(base)
    keep = []
    for p in parts:
        p = _meshobj(p)
        md = base.modifiers.new('bu', 'BOOLEAN')
        md.operation = 'UNION'
        md.object = p
        md.solver = 'EXACT'
        keep.append(p)
    base = _meshobj(base)
    for p in keep:
        bpy.data.objects.remove(p, do_unlink=True)
    base.name = name
    base.data.name = name
    # 布尔并集后局部面法线会与整体不一致，SSS 材质下表现为一块硬边暗斑
    bm = bmesh.new()
    bm.from_mesh(base.data)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(base.data)
    bm.free()
    base.data.update()
    for f in base.data.polygons:
        f.use_smooth = True
    # 布尔接缝是硬边，直接平滑着色会跳变；细分一层把接缝磨成曲面
    sd = base.modifiers.new('sub', 'SUBSURF')
    sd.levels = 1
    sd.render_levels = 2
    return base


def loft_y(name, rings, material, sub=2, n=32, floor=None):
    """沿 -Y 放样椭圆截面。loft 只能沿 z 堆环，脚/鞋是水平形体，得单独一条。
    rings: [(y, cx, cz, rx, rz), ...] 由后(跟)往前(尖)；floor 给值则把底面压平到该 z。"""
    bm = bmesh.new()
    layers = []
    for (y, cx, cz, rx, rz) in rings:
        layer = []
        for i in range(n):
            a = 2 * math.pi * i / n
            z = cz + math.sin(a) * rz
            if floor is not None and z < floor:
                z = floor
            layer.append(bm.verts.new((cx + math.cos(a) * rx, y, z)))
        layers.append(layer)
    for k in range(len(layers) - 1):
        a, b = layers[k], layers[k + 1]
        for i in range(n):
            j = (i + 1) % n
            bm.faces.new((a[i], a[j], b[j], b[i]))
    bm.faces.new(list(reversed(layers[0])))
    bm.faces.new(layers[-1])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    o = link(bpy.data.objects.new(name, me))
    me.materials.append(material)
    for p in me.polygons:
        p.use_smooth = True
    if sub:
        m = o.modifiers.new('sub', 'SUBSURF')
        m.levels = sub
        m.render_levels = sub
    return o


def build_shoe(s, material):
    """一只鞋：后跟→踝下→足弓→前掌→鞋头，底面压平成鞋底。
    椭球当鞋时脚踝下是一颗悬空的球，观众第一眼就出戏；脚必须有长度和脚背弧。"""
    c = s * 0.062
    loft_y('PHX_shoe%d' % s, [
        (0.064, c, 0.034, 0.026, 0.034),
        (0.042, c, 0.046, 0.036, 0.046),
        (0.010, c, 0.052, 0.041, 0.052),
        (-0.020, c, 0.046, 0.043, 0.046),
        (-0.060, c, 0.034, 0.045, 0.034),
        (-0.100, c, 0.026, 0.044, 0.026),
        (-0.132, c * 0.95, 0.022, 0.038, 0.022),
        (-0.152, c * 0.88, 0.020, 0.024, 0.019),
    ], material, sub=2, floor=0.004)


def build_body(skin, shirt, pants, shoe):
    loft('PHX_torso', [
        (0.760, 0.0, 0.0, 0.118, 0.088),
        (0.800, 0.0, 0.0, 0.122, 0.090),
        (0.870, 0.0, 0.0, 0.116, 0.086),
        (0.940, 0.0, 0.0, 0.110, 0.082),
        (1.010, 0.0, 0.0, 0.116, 0.086),
        (1.080, 0.0, 0.0, 0.128, 0.092),
        (1.140, 0.0, 0.0, 0.134, 0.094),
        (1.180, 0.0, 0.0, 0.126, 0.088),
        (1.210, 0.0, 0.0, 0.100, 0.074),
        (1.230, 0.0, 0.0, 0.074, 0.060),
    ], shirt, sub=2)

    loft('PHX_neck', [
        (1.185, 0.0, 0.012, 0.064, 0.060),
        (1.240, 0.0, 0.012, 0.060, 0.057),
        (1.290, 0.0, 0.008, 0.057, 0.054),
    ], skin, sub=2)

    # 衣领
    loft('PHX_collar', [
        (1.196, 0.0, 0.004, 0.090, 0.078),
        (1.224, 0.0, 0.004, 0.082, 0.070),
    ], shirt, sub=2)

    for s in (1, -1):
        # 手臂：loft 沿 z 逐层，肩宽→腕窄
        loft('PHX_arm%d' % s, [
            (0.838, s * 0.158, 0.004, 0.034, 0.033),
            (0.900, s * 0.156, 0.010, 0.038, 0.037),
            (0.990, s * 0.150, 0.012, 0.044, 0.043),
            (1.075, s * 0.140, 0.006, 0.051, 0.049),
            (1.140, s * 0.126, 0.0, 0.058, 0.056),
            (1.178, s * 0.110, -0.002, 0.060, 0.058),
        ], shirt, sub=2)
        # 袖口
        loft('PHX_cuff%d' % s, [
            (0.824, s * 0.158, 0.004, 0.036, 0.035),
            (0.848, s * 0.158, 0.004, 0.037, 0.036),
        ], shirt, sub=2)
        # 手：单块 mesh（掌块+四指+拇指+指甲全在一个对象里）。v2 的掌末端收成尖锥、
        # 手指从旁边擦过，一抬手就像零件在空中散开；单对象刚体变换不可能再散。
        # 腕位置必须显式传 s，默认值只有 +0.158：不传时左右手全叠在右同侧。
        _handmod().build_hand(s, skin, wrist=(s * 0.158, 0.004, 0.842))

    for s in (1, -1):
        loft('PHX_leg%d' % s, [
            (0.062, s * 0.060, -0.006, 0.038, 0.040),
            (0.130, s * 0.060, -0.002, 0.040, 0.042),
            (0.260, s * 0.060, 0.002, 0.044, 0.046),
            (0.400, s * 0.062, 0.006, 0.051, 0.053),
            (0.560, s * 0.066, 0.008, 0.059, 0.061),
            (0.700, s * 0.066, 0.004, 0.069, 0.071),
            (0.800, s * 0.062, 0.0, 0.079, 0.081),
        ], pants, sub=2)
        build_shoe(s, shoe)



def setup_lights():
    for n in ('key', 'fill', 'rim'):
        o = bpy.data.objects.get(n)
        if o:
            bpy.data.objects.remove(o, do_unlink=True)
    for n in ('PHX_key', 'PHX_fill', 'PHX_rim', 'PHX_bounce'):
        o = bpy.data.objects.get(n)
        if o:
            bpy.data.objects.remove(o, do_unlink=True)

    def area(name, loc, target, size, energy, color):
        ld = bpy.data.lights.new(name, 'AREA')
        ld.shape = 'SQUARE'
        ld.size = size
        ld.energy = energy
        ld.color = color
        o = bpy.data.objects.new(name, ld)
        SCN.collection.objects.link(o)
        look_at(o, loc, target)
        return o

    area('PHX_key', (-1.30, -1.55, 2.05), (0, 0, 1.42), 1.6, 95, (1.0, 0.94, 0.86))
    area('PHX_fill', (1.75, -1.35, 1.30), (0, 0, 1.15), 2.2, 30, (0.80, 0.88, 1.0))
    area('PHX_rim', (0.70, 1.85, 1.95), (0, 0, 1.45), 1.3, 110, (0.88, 0.94, 1.0))
    area('PHX_bounce', (0.0, -1.10, 0.28), (0, 0, 0.75), 1.4, 16, (1.0, 0.88, 0.78))

    world = SCN.world or bpy.data.worlds.new('PHX_World')
    SCN.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get('Background')
    if bg:
        bg.inputs[0].default_value = (0.042, 0.050, 0.064, 1.0)
        bg.inputs[1].default_value = 1.0


def setup_render():
    # headless（blender -b）启动的是空场景，没有美术摆好的相机；脚本要能独立跑就得自己建
    cam = bpy.data.objects.get('facecam')
    if cam is None or cam.type != 'CAMERA':
        cam = bpy.data.objects.get('PHX_cam_full') or bpy.data.objects.get('Camera')
        if cam is not None and cam.type == 'CAMERA':
            cam.name = 'facecam'
        else:
            cam = link(bpy.data.objects.new('facecam', bpy.data.cameras.new('facecam')))
    SCN.camera = cam
    cam.data.lens = 72
    SCN.render.engine = 'BLENDER_EEVEE_NEXT'
    SCN.render.resolution_x = 720
    SCN.render.resolution_y = 1180
    return cam


def look_at(cam, loc, target):
    cam.location = Vector(loc)
    d = Vector(target) - cam.location
    cam.rotation_euler = d.to_track_quat('-Z', 'Y').to_euler()


def build_all(head_only=False):
    wipe()
    skin = mat('PHX_skin', (0.60, 0.36, 0.28), 0.42,
               **{'Subsurface Weight': 0.42, 'Subsurface Radius': (1.0, 0.32, 0.18),
                  'Specular IOR Level': 0.42})
    sclera = mat('PHX_sclera', (0.86, 0.85, 0.84), 0.18)
    iris = mat('PHX_iris', (0.075, 0.150, 0.190), 0.16)
    pupil = mat('PHX_pupil', (0.012, 0.012, 0.016), 0.14)
    gloss = mat('PHX_gloss', (1, 1, 1), 0.03, **{'Emission Strength': 0.9})
    lips = mat('PHX_lips', (0.58, 0.22, 0.20), 0.30,
               **{'Subsurface Weight': 0.30, 'Subsurface Radius': (1.0, 0.30, 0.20)})
    brow = mat('PHX_brow', (0.055, 0.035, 0.024), 0.55)
    hair = mat('PHX_hair', (0.045, 0.028, 0.019), 0.32, **{'Sheen Weight': 0.35})
    shirt = mat('PHX_shirt', (0.085, 0.125, 0.195), 0.74,
                **{'Sheen Weight': 0.30, 'Sheen Roughness': 0.45})
    pants = mat('PHX_pants', (0.055, 0.058, 0.070), 0.78, **{'Sheen Weight': 0.22})
    shoe = mat('PHX_shoe', (0.030, 0.024, 0.020), 0.42,
               **{'Coat Weight': 0.30, 'Coat Roughness': 0.25})

    build_head(skin, sclera, iris, pupil, gloss, lips, brow, hair)
    if not head_only:
        build_body(skin, shirt, pants, shoe)
    cam = setup_render()
    setup_lights()
    look_at(cam, (0.62, -3.10, 1.05), (0.0, 0.0, 0.84))
    return cam


def cam_portrait():
    cam = bpy.data.objects['facecam']
    SCN.camera = cam
    cam.data.lens = 105
    SCN.render.resolution_x = 820
    SCN.render.resolution_y = 1040
    look_at(cam, (0.72, -1.32, 1.50), (0.0, 0.0, 1.43))
    cam.data.dof.use_dof = True
    cam.data.dof.focus_object = bpy.data.objects.get('PHX_head')
    cam.data.dof.aperture_fstop = 2.0


def cam_face():
    cam = bpy.data.objects['facecam']
    SCN.camera = cam
    cam.data.lens = 85
    SCN.render.resolution_x = 800
    SCN.render.resolution_y = 1000
    look_at(cam, (0.0, -1.15, 1.48), (0.0, 0.0, 1.44))
    cam.data.dof.use_dof = True
    cam.data.dof.focus_object = bpy.data.objects.get('PHX_head')
    cam.data.dof.aperture_fstop = 2.4


if __name__ == '__main__':
    build_all(head_only=False)
    print('PHX_BUILD_OK', len([o for o in bpy.data.objects if o.name.startswith('PHX_')]))
