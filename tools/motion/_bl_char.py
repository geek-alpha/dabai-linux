"""程序化角色生成器 v3：Skin modifier 体型 + 变形球头 + 分段手指。

设计原则（第一性原理）：
  · 人体不是「球和胶囊的集合」，是连续曲面。Skin modifier 从骨架生成矩形截面
    再配 Subdivision，才会出现肩→肘→腕的体积过渡。上一版胶囊拼接的失败根因
    就在这——胶囊端点永远是两个球的相切，没有过渡。
  · 头必须单独做。观众唯一会盯的地方就是脸，球+贴图骗不过去：得把眉弓、鼻梁、
    下颌角、颧骨这些结构真的挤出来。
  · 头身比是「像不像人」的第一参数。7.5 头身是成人，8 头身是模特，5.5 头身是
    幼童。之前设的 4.5，难怪像三岁。

用法：
  blender -b -P tools/motion/_bl_char.py -- --out data/motion_out/char --samples 48
"""
import bpy
import bmesh
import math
import os
import sys
from mathutils import Vector, Euler


# ---------------------------------------------------------------- 基础工具

def argp():
    import argparse
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    p = argparse.ArgumentParser()
    p.add_argument("--out", default="data/motion_out/char")
    p.add_argument("--samples", type=int, default=48)
    p.add_argument("--pct", type=int, default=100)
    p.add_argument("--who", default="all")
    a = p.parse_args(argv)
    # Blender -b -P 时 cwd 不一定是项目根，相对路径会写飞——一律鋤成绝对路径
    a.out = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", a.out))
    return a


def clear_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def link(obj):
    bpy.context.scene.collection.objects.link(obj)
    return obj


def set_in(node, name, val):
    """Blender 4.x Principled 插口名改过，安全写入。"""
    if name in node.inputs:
        node.inputs[name].default_value = val
        return True
    return False


def principled(m):
    """节点名会随语言/版本变（中文版叫「原理化 BSDF」），只能按 type 找。"""
    for n in m.node_tree.nodes:
        if n.type == "BSDF_PRINCIPLED":
            return n
    n = m.node_tree.nodes.new("ShaderNodeBsdfPrincipled")
    out = next(x for x in m.node_tree.nodes if x.type == "OUTPUT_MATERIAL")
    m.node_tree.links.new(n.outputs[0], out.inputs[0])
    return n


def mat_skin(name, rgb, rough=0.42, sss=0.14, r=0.36):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    b = principled(m)
    set_in(b, "Base Color", (*rgb, 1))
    set_in(b, "Roughness", rough)
    set_in(b, "Subsurface Weight", sss)
    if "Subsurface Radius" in b.inputs:
        b.inputs["Subsurface Radius"].default_value = (r, r * 0.42, r * 0.24)
    set_in(b, "Subsurface Scale", 0.035)
    set_in(b, "Specular IOR Level", 0.42)
    return m


def mat_eye(name, rgb):
    """眼球必须把镜面反射高点：深色 + 低粗糙度在强主光下会反射环境，渲出来是发白反光，
    远看就是白丁眼。把 Specular 压下去，角膜高光交给 Coat。"""
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    b = principled(m)
    set_in(b, "Base Color", (*rgb, 1))
    set_in(b, "Roughness", 0.38)
    set_in(b, "Specular IOR Level", 0.02)
    set_in(b, "Metallic", 0.0)
    set_in(b, "Coat Weight", 0.30)
    set_in(b, "Coat Roughness", 0.06)
    return m


def mat_solid(name, rgb, rough=0.6, metal=0.0):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    b = principled(m)
    set_in(b, "Base Color", (*rgb, 1))
    set_in(b, "Roughness", rough)
    set_in(b, "Metallic", metal)
# 人体测量学比例：全部以「占身高的比例」表达，换角色/换身高自动缩放。
# 这组数字是这版和上一版的根本差别——上一版拍脑袋写米数，比例一歪就没人形。
FRAC_ADULT = dict(neck=0.155, shoulder=0.182, chest=0.265, waist=0.395,
                  crotch=0.515, hip=0.525, knee=0.715, ankle=0.958,
                  elbow=0.373, wrist=0.485)
FRAC_CHILD = dict(neck=0.192, shoulder=0.218, chest=0.300, waist=0.428,
                  crotch=0.556, hip=0.566, knee=0.745, ankle=0.962,
                  elbow=0.398, wrist=0.512)

PROFILES = {
    # 老人邮差：含胸、肩窄、有肚腩。6.5 头身——7.9 是真人比例，风格化必须放头
    "chen": dict(
        H=1.70, head_n=6.5, age=0.85, hairline=0.30,
        iris=(0.13, 0.075, 0.045),
        bulk=1.00, belly=1.10, arm_bulk=1.00, leg_bulk=1.00,
        shoulder_w=0.106, hunch=0.045,
        skin=(0.70, 0.50, 0.40), hair=(0.48, 0.46, 0.44),
        shirt=(0.20, 0.26, 0.34), pants=(0.20, 0.19, 0.18), shoe=(0.10, 0.09, 0.08),
    ),
    # 小女孩：5.2 头身、腿短、四肢细
    "xiaoman": dict(
        H=1.02, head_n=5.2, age=0.0, hairline=0.26,
        iris=(0.15, 0.095, 0.055),
        bulk=0.96, belly=1.0, arm_bulk=0.92, leg_bulk=0.94,
        shoulder_w=0.098, hunch=0.0,
        skin=(0.88, 0.68, 0.57), hair=(0.14, 0.10, 0.09),
        shirt=(0.72, 0.24, 0.24), pants=(0.26, 0.30, 0.44), shoe=(0.16, 0.13, 0.12),
    ),
    # 年轻女性
    "woman": dict(
        H=1.66, head_n=7.0, age=0.25, hairline=0.24,
        iris=(0.14, 0.085, 0.050),
        bulk=0.88, belly=0.90, arm_bulk=0.88, leg_bulk=0.90,
        shoulder_w=0.096, hunch=0.008,
        skin=(0.84, 0.64, 0.54), hair=(0.20, 0.14, 0.11),
        shirt=(0.62, 0.58, 0.50), pants=(0.16, 0.18, 0.22), shoe=(0.10, 0.09, 0.08),
    ),
}


def body_graph(P):
    """返回 (名字→(位置, 半径), 连接表)。半径可为标量或 (rx, ry)。"""
    H, n = P["H"], P["head_n"]
    hh = H / n
    b = P["bulk"]
    hu = P["hunch"]
    sw = P["shoulder_w"]
    F = FRAC_CHILD if n < 6.6 else FRAC_ADULT
    V, E = {}, []

    def z(f):
        return H * (1.0 - f)

    def R(base, feat=1.0):
        """半宽 = 身高比例 × 角色粗细。subsurf 会收缩约 8%，这里统一补回。"""
        return base * H * b * feat * 1.08

    def add(name, x, y, zz, r):
        V[name] = ((x, y, zz), r)

    def chain(*names):
        for a, b2 in zip(names, names[1:]):
            E.append((a, b2))

    # 中轴：骨盆 → 腰 → 胸 → 颈 → 下颚
    add("pelvis", 0, 0, z(F["crotch"] + 0.012), (R(0.092), R(0.076)))
    add("waist", 0, -hu * 0.3, z(F["waist"]), (R(0.076, P["belly"]), R(0.066, P["belly"])))
    add("chest", 0, -hu, z(F["chest"]), (R(0.098), R(0.074)))
    add("neck0", 0, -hu * 1.05, z(F["neck"]), (R(0.030), R(0.028)))
    add("jaw", 0, -hu * 1.15, z(1.0 / n * 0.98), (R(0.031), R(0.030)))
    chain("pelvis", "waist", "chest", "neck0", "jaw")

    for sgn, s in ((1, "L"), (-1, "R")):
        # 肩带 + 臂：锁骨 → 肩 → 肘 → 腕
        add(f"clav_{s}", sgn * sw * H * 0.44, -hu, z(F["shoulder"] + 0.012),
            (R(0.032), R(0.030)))
        add(f"shoulder_{s}", sgn * sw * H, -hu * 0.8, z(F["shoulder"]),
            (R(0.027, P["arm_bulk"]), R(0.026, P["arm_bulk"])))
        add(f"elbow_{s}", sgn * sw * H * 1.14, -hu * 0.2, z(F["elbow"]),
            (R(0.023, P["arm_bulk"]), R(0.023, P["arm_bulk"])))
        add(f"wrist_{s}", sgn * sw * H * 1.26, hu * 0.5, z(F["wrist"]),
            (R(0.016, P["arm_bulk"]), R(0.013, P["arm_bulk"])))
        chain("chest", f"clav_{s}", f"shoulder_{s}", f"elbow_{s}", f"wrist_{s}")

        # 腿：髋 → 膝 → 踝（脚由鞋承担，skin 只到踝）
        add(f"hip_{s}", sgn * 0.070 * H, 0, z(F["hip"]),
            (R(0.050, P["leg_bulk"]), R(0.048, P["leg_bulk"])))
        add(f"knee_{s}", sgn * 0.066 * H, 0.006, z(F["knee"]),
            (R(0.033, P["leg_bulk"]), R(0.033, P["leg_bulk"])))
        add(f"ankle_{s}", sgn * 0.060 * H, -0.006, z(F["ankle"]),
            (R(0.022, P["leg_bulk"]), R(0.022, P["leg_bulk"])))
        chain("pelvis", f"hip_{s}", f"knee_{s}", f"ankle_{s}")

    return V, E



def build_body(P, name, mat):
    V, E = body_graph(P)
    keys = list(V.keys())
    idx = {k: i for i, k in enumerate(keys)}
    verts = [V[k][0] for k in keys]
    edges = [(idx[a], idx[b]) for a, b in E]

    me = bpy.data.meshes.new(f"{name}_body")
    me.from_pydata(verts, edges, [])
    me.update()
    ob = link(bpy.data.objects.new(f"{name}_body", me))

    sk = ob.modifiers.new("skin", "SKIN")
    sk.use_smooth_shade = True
    sk.branch_smoothing = 0.62          # 关节过渡，这个值决定「香肠感」轻重
    sk.use_x_symmetry = False
    data = me.skin_vertices[0].data
    for k, i in idx.items():
        r = V[k][1]
        rx, ry = (r, r) if isinstance(r, (int, float)) else r
        data[i].radius = (rx, ry)

    # root 必须在骨架起点，否则 skin 会从随意端点长出怪截面
    data[idx["pelvis"]].use_root = True

    sub = ob.modifiers.new("sub", "SUBSURF")
    sub.levels = 2
    sub.render_levels = 3
    apply_mods(ob)                     # 烘成真实网格，才能按位置给面分材质
    return ob, idx, P


def apply_mods(ob):
    bpy.context.view_layer.objects.active = ob
    for o in bpy.context.selected_objects:
        o.select_set(False)
    ob.select_set(True)
    for m in list(ob.modifiers):
        bpy.ops.object.modifier_apply(modifier=m.name)


def paint_body(ob, P, mats):
    """按位置给身体网格分材质：皮肤 / 衬衫 / 裤子。

    不套第二层几何的原因：skin 的截面永远是方的，半径一大衣服就变成硬盒子（实测
    上衣和裤子直接成了两块方砖）。同网格分材质零穿插、完全贴合，布料那十几毫米
    的厚度在画面里本来也看不见。
    """
    me = ob.data
    me.materials.clear()
    for m in mats:
        me.materials.append(m)
    F = FRAC_CHILD if P["head_n"] < 6.6 else FRAC_ADULT
    H = P["H"]
    z_neck = H * (1 - F["neck"])
    z_hem = H * (1 - F["crotch"] - 0.035)
    for poly in me.polygons:
        c = poly.center
        arm = abs(c.x) > 0.088 * H
        if c.z > z_neck - 0.010 * H:
            poly.material_index = 0
        elif arm or c.z > z_hem:
            poly.material_index = 1
        else:
            poly.material_index = 2


# ---------------------------------------------------------------- 头部

def build_head(P, name, mat, loc=(0, 0, 0)):
    """UV 球 → 逐顶点雕塑：下颌收窄、眉弓前突、鼻梁拉出、后脑压扁。"""
    hh = P["H"] / P["head_n"]            # 头高（米）
    r = hh * 0.5
    me = bpy.data.meshes.new(f"{name}_head")
    bm = bmesh.new()
    bmesh.ops.create_uvsphere(bm, u_segments=48, v_segments=32, radius=r)
    ag = P["age"]

    for v in bm.verts:
        p = v.co.copy()
        u = p / r                        # 归一化 [-1,1]
        # 下颌：下半部收窄，且后方内收（给脖子让位）、下巴尖前送
        if u.z < -0.1:
            t = min(1.0, (-u.z - 0.1) / 0.9)
            p.x *= 1.0 - 0.24 * t ** 1.25
            if u.y < -0.1:
                p.y *= 1.0 - 0.50 * t ** 1.4
            else:
                p.y *= 1.0 - 0.16 * t ** 2.0
            p.y += r * 0.06 * t ** 2.2
        # 眉弓：前上方微凸
        brow = math.exp(-((u.z - 0.28) ** 2) / 0.012) * max(0.0, u.y) ** 0.5
        p.y += r * 0.070 * brow
        # 眼窝：眉弓下方两侧内凹
        soc = math.exp(-((u.z - 0.10) ** 2) / 0.010) * math.exp(-((abs(u.x) - 0.34) ** 2) / 0.030)
        p.y -= r * 0.070 * soc
        # 鼻梁：从眉间到鼻头一条脊
        bridge = math.exp(-(u.x ** 2) / 0.006) * math.exp(-((u.z + 0.02) ** 2) / 0.085) * max(0.0, u.y + 0.2)
        p.y += r * 0.150 * bridge
        # 鼻头：范围小、更前突
        tip = math.exp(-(u.x ** 2) / 0.010) * math.exp(-((u.z + 0.17) ** 2) / 0.010) * max(0.0, u.y + 0.1)
        p.y += r * 0.200 * tip
        # 鼻孔：鼻头两侧下方内收
        nostril = math.exp(-((abs(u.x) - 0.095) ** 2) / 0.004) * math.exp(-((u.z + 0.23) ** 2) / 0.005)
        p.y -= r * 0.080 * nostril
        # 唇缝 / 下唇沟 / 下巴前凸
        lip = math.exp(-((u.z + 0.40) ** 2) / 0.0035) * math.exp(-(u.x ** 2) / 0.10)
        p.y -= r * 0.048 * lip
        sulc = math.exp(-((u.z + 0.50) ** 2) / 0.005) * math.exp(-(u.x ** 2) / 0.13)
        p.y -= r * 0.032 * sulc
        chin2 = math.exp(-((u.z + 0.60) ** 2) / 0.020) * math.exp(-(u.x ** 2) / 0.16)
        p.y += r * 0.075 * chin2
        # 颧骨
        cheek = math.exp(-((abs(u.x) - 0.55) ** 2) / 0.05) * math.exp(-((u.z + 0.05) ** 2) / 0.06)
        p.x += math.copysign(r * 0.035 * cheek, u.x)
        # 后脑压扁、顶部略平、脸横向收窄（正人头宽约等于头高 0.72，不窄就是个蛋）
        if u.y < 0:
            p.y *= 0.88
        p.x *= 0.80
        if u.z > 0.6:
            p.z -= r * 0.12 * (u.z - 0.6)
        # 老人：太阳穴凹陷
        if ag > 0.5:
            holl = math.exp(-((abs(u.x) - 0.62) ** 2) / 0.03) * math.exp(-((u.z - 0.36) ** 2) / 0.03)
            p.x -= math.copysign(r * 0.012 * ag * holl, u.x)
        v.co = p

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(me)
    bm.free()
    ob = link(bpy.data.objects.new(f"{name}_head", me))
    ob.location = loc
    sub = ob.modifiers.new("sub", "SUBSURF")
    sub.levels = 1
    sub.render_levels = 2
    for poly in me.polygons:
        poly.use_smooth = True
    ob.data.materials.append(mat)
    return ob


def mat_eyeball(name, iris_rgb, pupil_rgb=(0.012, 0.011, 0.011)):
    """巩膜/虹膜/瞳孔用解析遮罩分界，不用 material_index 按面分区。

    按面判断边界的结果是阶梯状方块——44 段球在特写里就是一层马赛克。
    Generated 坐标 + 半径阈值是解析的，边缘永远是圆的。
    """
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    b = principled(m)
    set_in(b, "Roughness", 0.12)
    set_in(b, "Specular IOR Level", 0.12)
    set_in(b, "Coat Weight", 1.0)
    set_in(b, "Coat Roughness", 0.015)

    tc = nt.nodes.new("ShaderNodeTexCoord")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(tc.outputs["Generated"], sep.inputs[0])

    def mth(op, a=None, bb=None, val=None):
        n = nt.nodes.new("ShaderNodeMath")
        n.operation = op
        if a is not None:
            nt.links.new(a, n.inputs[0])
        if bb is not None:
            nt.links.new(bb, n.inputs[1])
        if val is not None:
            n.inputs[1].default_value = val
        return n.outputs[0]

    dx = mth("SUBTRACT", sep.outputs[0], val=0.5)
    dz = mth("SUBTRACT", sep.outputs[2], val=0.5)
    rr = mth("SQRT", mth("ADD", mth("MULTIPLY", dx, dx), mth("MULTIPLY", dz, dz)))
    # Generated 是 0..1 包围盒，dx 最大 0.5；x2 后赤道处 =1，正好等于 sinθ
    x2 = mth("MULTIPLY", rr, val=2.0)

    ramp = nt.nodes.new("ShaderNodeValToRGB")
    cr = ramp.color_ramp
    cr.interpolation = "CONSTANT"
    cr.elements[0].position = 0.0
    cr.elements[0].color = (*pupil_rgb, 1)
    cr.elements[1].position = 0.29
    cr.elements[1].color = (*iris_rgb, 1)
    e2 = cr.elements.new(0.53)
    e2.color = (0.86, 0.82, 0.78, 1)
    nt.links.new(x2, ramp.inputs[0])
    nt.links.new(ramp.outputs[0], b.inputs["Base Color"])
    return m


def build_eye_pair(P, name, head_loc, head_h, m_eye, m_lid):
    """巩膜/虹膜/瞳孔走解析遮罩材质，外面加一片弧形上眼睑。

    眼神来自上睑压住虹膜上缘那一丁点。整圈球壳做眼睑会变成潜水护目镜。
    """
    if f"{name}_glint" not in bpy.data.materials:
        g = bpy.data.materials.new(f"{name}_glint")
        g.use_nodes = True
        gb = principled(g)
        set_in(gb, "Base Color", (1, 1, 1, 1))
        set_in(gb, "Emission Color", (1, 1, 1, 1))
        set_in(gb, "Emission Strength", 1.4)
    m_hl = bpy.data.materials[f"{name}_glint"]

    out = []
    rh = head_h * 0.5
    r = head_h * 0.134                          # Pixar 风格的眼睛明显大于真人比例
    sx, sz = 0.190, 0.030
    for sgn in (1, -1):
        side = "L" if sgn > 0 else "R"
        xo, zo = sgn * head_h * sx, head_h * sz
        inner = max(0.0, rh * rh - xo * xo - zo * zo)
        cy = head_loc[1] + math.sqrt(inner) - r * 0.95
        c = (head_loc[0] + xo, cy, head_loc[2] + zo)

        bpy.ops.mesh.primitive_uv_sphere_add(radius=r, segments=64, ring_count=44, location=c)
        e = bpy.context.object
        e.name = f"{name}_eye_{side}"
        e.data.materials.append(m_eye)
        for poly in e.data.polygons:
            poly.use_smooth = True
        out.append(e)

        # 上眼睑：贴着眼球的半球盖，下缘是中间低、两端高的弧——那就是眼裂的形状。
        rl = r * 1.045
        bm2 = bmesh.new()
        bmesh.ops.create_uvsphere(bm2, u_segments=48, v_segments=36, radius=rl)
        kill = []
        for v in bm2.verts:
            ux = v.co.x / rl
            if abs(ux) > 0.90:
                kill.append(v)
                continue
            if v.co.z < (-0.05 + 0.60 * ux * ux) * rl:
                kill.append(v)
        if kill:
            bmesh.ops.delete(bm2, geom=kill, context="VERTS")
        bmesh.ops.recalc_face_normals(bm2, faces=bm2.faces)
        me2 = bpy.data.meshes.new(f"{name}_lid_{side}")
        bm2.to_mesh(me2)
        bm2.free()
        lid = link(bpy.data.objects.new(f"{name}_lid_{side}", me2))
        lid.data.materials.append(m_lid)
        for poly in lid.data.polygons:
            poly.use_smooth = True
        lid.location = c
        so = lid.modifiers.new("sol", "SOLIDIFY")
        so.thickness = head_h * 0.008
        so.offset = 1.0
        su = lid.modifiers.new("sub", "SUBSURF")
        su.levels = 2
        out.append(lid)

        # 眼神光：Pixar 也会画上去的那一点，落在角膜前上方、略偏内
        bpy.ops.mesh.primitive_uv_sphere_add(radius=r * 0.17, segments=16, ring_count=12,
                                            location=(c[0] - sgn * r * 0.24,
                                                      cy + r * 0.80,
                                                      c[2] + r * 0.36))
        hl = bpy.context.object
        hl.name = f"{name}_hl_{side}"
        hl.scale = (1.0, 0.40, 0.80)
        hl.data.materials.append(m_hl)
        for poly in hl.data.polygons:
            poly.use_smooth = True
        out.append(hl)
    return out


def face_point(head_loc, head_h, ux, uz, inset=0.0):
    """把 (x,z) 偏移映射到头球表面，返回能贴在脸上的坐标。"""
    rh = head_h * 0.5
    x = ux * rh * 0.90
    z = uz * rh
    inner = max(0.0, rh * rh - x * x - z * z)
    return (head_loc[0] + x, head_loc[1] + math.sqrt(inner) - inset, head_loc[2] + z)


def build_brow(P, name, sgn, head_loc, head_h, mat):
    """眉毛沿弧线排 5 段渐小的扁球。单个椭圆贴在脸上是创可贴，不是眉毛。"""
    hh = head_h
    out = []
    for i, (t, rr) in enumerate(((0.02, 0.78), (0.24, 1.00), (0.46, 0.95),
                                 (0.68, 0.80), (0.88, 0.58))):
        ux = 0.17 + 0.50 * t
        uz = 0.380 + 0.032 * math.sin(t * math.pi) - 0.055 * t
        bpy.ops.mesh.primitive_uv_sphere_add(radius=hh * 0.048 * rr, segments=16,
                                            ring_count=10,
                                            location=face_point(head_loc, hh, sgn * ux, uz,
                                                                inset=hh * 0.010))
        b = bpy.context.object
        b.name = f"{name}_brow_{'L' if sgn > 0 else 'R'}{i}"
        b.scale = (1.55, 0.60, 0.55)
        b.rotation_euler = Euler((0, 0, math.radians(sgn * (-12 + 22 * t))))
        b.data.materials.append(mat)
        for poly in b.data.polygons:
            poly.use_smooth = True
        out.append(b)
    return out


def build_mouth(P, name, head_loc, head_h, lip_m, seam_m):
    """上唇、下唇、唇珠、唇缝四件。一个压扁球做出来的只是一块贴在脸上的红椭圆。"""
    hh = head_h
    out = []

    def blob(tag, ux, uz, sx, sy, sz, mat, inset=0.026):
        bpy.ops.mesh.primitive_uv_sphere_add(radius=hh * 0.098, segments=24,
                                            ring_count=16,
                                            location=face_point(head_loc, hh, ux, uz,
                                                                inset=hh * inset))
        o = bpy.context.object
        o.name = f"{name}_mouth_{tag}"
        o.scale = (sx, sy, sz)
        o.data.materials.append(mat)
        for poly in o.data.polygons:
            poly.use_smooth = True
        out.append(o)
        return o

    blob("lo", 0.0, -0.335, 1.55, 0.46, 0.34, lip_m)
    blob("up", 0.0, -0.283, 1.50, 0.40, 0.26, lip_m)
    blob("cupid", 0.0, -0.272, 0.48, 0.34, 0.20, lip_m, inset=0.030)
    blob("seam", 0.0, -0.309, 1.58, 0.26, 0.10, seam_m, inset=0.022)
    return out


def build_ear(P, name, sgn, head_loc, head_h, mat):
    hh = head_h
    bpy.ops.mesh.primitive_uv_sphere_add(
        radius=hh * 0.115, segments=20, ring_count=14,
        location=(head_loc[0] + sgn * hh * 0.435, head_loc[1] - hh * 0.03, head_loc[2] - hh * 0.03))
    e = bpy.context.object
    e.name = f"{name}_ear_{'L' if sgn > 0 else 'R'}"
    e.scale = (0.32, 0.70, 1.15)
    e.rotation_euler = Euler((0, 0, math.radians(sgn * 8)))
    e.data.materials.append(mat)
    for poly in e.data.polygons:
        poly.use_smooth = True
    return e


def build_hair(P, name, head_loc, head_h, mat):
    """发帽：比头球大 5.5% 的球壳，按发际线把脸和脖子那一片剪掉。

    光头 + 五官 = 永久的人体模型。头发是「像个角色」的最后一块拼图。
    """
    hh = head_h
    R = hh * 0.5 * 1.035
    hl = P.get("hairline", 0.10)
    age = P["age"]
    me = bpy.data.meshes.new(f"{name}_hair")
    bm = bmesh.new()
    bmesh.ops.create_uvsphere(bm, u_segments=48, v_segments=32, radius=R)
    kill = []
    for v in bm.verts:
        u = v.co / R
        if u.y > 0.10 and u.z < hl:
            kill.append(v)
        elif u.z < -0.55:
            kill.append(v)
        elif abs(u.x) > 0.72 and u.y > -0.25 and u.z < hl + 0.22 * age:
            kill.append(v)
    if kill:
        bmesh.ops.delete(bm, geom=kill, context="VERTS")
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(me)
    bm.free()
    ob = link(bpy.data.objects.new(f"{name}_hair", me))
    ob.location = head_loc
    ob.data.materials.append(mat)
    for poly in ob.data.polygons:
        poly.use_smooth = True
    so = ob.modifiers.new("sol", "SOLIDIFY")
    so.thickness = hh * 0.009
    so.offset = 1.0
    su = ob.modifiers.new("sub", "SUBSURF")
    su.levels = 1
    return ob


# ---------------------------------------------------------------- 手

def build_hand(P, name, sgn, wrist_world, mat):
    """手掌 + 五指。长度按「手长 = 身高 10.5%」推，上一版拍成 0.29m 直接垂到膝盖。"""
    H = P["H"]
    L = 0.105 * H                      # 腕 → 指尖
    pw = 0.024 * H                     # 掌宽半径
    pt = 0.0115 * H                    # 掌厚半径
    fr = 0.0072 * H                    # 手指半径
    palm_len = 0.062 * H
    verts, edges, radii = [], [], []

    def add(p, r):
        verts.append(p)
        radii.append(r)
        return len(verts) - 1

    pz = -palm_len
    h0 = add((0, 0, 0), (pw * 0.80, pt * 0.85))
    h1 = add((0, 0.002 * H, pz * 0.45), (pw, pt))
    h2 = add((0, 0.002 * H, pz), (pw * 0.96, pt * 0.92))
    edges += [(h0, h1), (h1, h2)]

    # 中指最长，食指/无名指略短，小指最短且靠后
    for fname, fx, flen, rr in (("index", 0.58, 0.92, 1.00),
                                ("middle", 0.19, 1.00, 1.04),
                                ("ring", -0.20, 0.94, 0.98),
                                ("pinky", -0.58, 0.80, 0.84)):
        fl = (L - palm_len) * flen
        px = fx * pw * 1.35
        seg = [add((px, 0.002 * H, pz - fl * 0.05), (fr * rr, fr * rr)),
               add((px * 1.05, 0.004 * H, pz - fl * 0.45), (fr * rr * 0.95, fr * rr * 0.95)),
               add((px * 1.08, 0.006 * H, pz - fl * 0.78), (fr * rr * 0.85, fr * rr * 0.85)),
               add((px * 1.10, 0.008 * H, pz - fl), (fr * rr * 0.62, fr * rr * 0.62))]
        edges.append((h2, seg[0]))
        edges += list(zip(seg, seg[1:]))

    # 拇指：从掌根向前外侧展开，与掌面成角
    t0 = add((-pw * 1.05, -pt * 0.30, pz * 0.28), (fr * 1.30, fr * 1.30))
    t1 = add((-pw * 1.62, -pt * 0.75, pz * 0.72), (fr * 1.10, fr * 1.10))
    t2 = add((-pw * 1.92, -pt * 0.95, pz * 1.05), (fr * 0.82, fr * 0.82))
    edges += [(h1, t0), (t0, t1), (t1, t2)]

    me = bpy.data.meshes.new(f"{name}_hand")
    me.from_pydata(verts, edges, [])
    me.update()
    ob = link(bpy.data.objects.new(f"{name}_hand", me))
    sk = ob.modifiers.new("skin", "SKIN")
    sk.use_smooth_shade = True
    sk.branch_smoothing = 0.15
    d = me.skin_vertices[0].data
    for i, r in enumerate(radii):
        rx, ry = (r, r) if isinstance(r, (int, float)) else r
        d[i].radius = (rx, ry)
    d[h0].use_root = True
    sub = ob.modifiers.new("sub", "SUBSURF")
    sub.levels = 2
    sub.render_levels = 2
    ob.data.materials.append(mat)
    ob.location = wrist_world
    if sgn < 0:
        ob.scale.x = -1
    return ob


def build_shell(P, name, keep, inflate, mat, branch=0.42):
    """衣服：复用身体骨架的一子集，半径整体放大，得到贴体的布料壳。

    比另建一套骨骼更可靠——衣服和身体共用骨架，就永远不会错位。
    """
    V, E = body_graph(P)
    keep = set(keep)
    keys = [k for k in V if k in keep]
    idx = {k: i for i, k in enumerate(keys)}
    verts, radii = [], []
    for k in keys:
        p, r = V[k]
        rx, ry = (r, r) if isinstance(r, (int, float)) else r
        verts.append(p)
        radii.append((rx * inflate, ry * inflate))
    edges = [(idx[a], idx[b]) for a, b in E if a in keep and b in keep]
    if not edges:
        raise ValueError(f"{name}: 衣服骨架为空，keep 集合与 body_graph 不匹配")

    me = bpy.data.meshes.new(f"{name}_sh")
    me.from_pydata(verts, edges, [])
    me.update()
    ob = link(bpy.data.objects.new(f"{name}_sh", me))
    sk = ob.modifiers.new("skin", "SKIN")
    sk.use_smooth_shade = True
    sk.branch_smoothing = branch
    d = me.skin_vertices[0].data
    for i, (rx, ry) in enumerate(radii):
        d[i].radius = (rx, ry)
    d[0].use_root = True
    sub = ob.modifiers.new("sub", "SUBSURF")
    sub.levels = 2
    sub.render_levels = 3
    ob.data.materials.append(mat)
    return ob


def build_shoe(P, name, sgn, ankle, mat):
    """鞋：手挖 8 顶点再 bevel+subsurf。skin 做出来的脚永远像铲子。"""
    H = P["H"]
    L = 0.155 * H          # 鞋长
    W = 0.052 * H
    Hh = 0.044 * H
    verts, faces = [], []
    for iz, zz in ((0, 0.0), (1, Hh)):
        # 后跟宽 0.90、鞋头宽 0.86；鞋头高度只有后跟的 62%
        for ix, xx in ((0, -1), (1, 1)):
            for iy, yy in ((0, 0), (1, 1)):
                wx = 0.90 if yy == 0 else 0.86
                hi = 1.0 if yy == 0 else 0.62
                verts.append((xx * W * wx,
                              (yy * 2 - 1) * L * 0.5 + (0.0 if yy == 0 else 0.012 * H),
                              zz * hi))
    # 顶点顺序：z 层 → x 侧 → y 端
    for base in (0, 4):
        faces.append([base, base + 1, base + 3, base + 2])
    for a in range(4):
        b = (a + 1) % 4
        faces.append([a, b, b + 4, a + 4])
    me = bpy.data.meshes.new(f"{name}_shoe")
    me.from_pydata(verts, [], faces)
    me.update()
    bm = bmesh.new()
    bm.from_mesh(me)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(me)
    bm.free()
    ob = link(bpy.data.objects.new(f"{name}_shoe", me))
    bv = ob.modifiers.new("bev", "BEVEL")
    bv.width = 0.012 * H
    bv.segments = 3
    bv.limit_method = "ANGLE"
    sub = ob.modifiers.new("sub", "SUBSURF")
    sub.levels = 2
    sub.render_levels = 3
    for poly in me.polygons:
        poly.use_smooth = True
    ob.data.materials.append(mat)
    ob.location = (ankle[0], ankle[1] + 0.026 * H, 0)
    if sgn < 0:
        ob.scale.x = -1
    return ob


# ---------------------------------------------------------------- 组装

def build_character(key, base=(0, 0, 0)):
    P = dict(PROFILES[key])
    H, hh = P["H"], P["H"] / P["head_n"]
    skin_m = mat_skin(f"{key}_skin", P["skin"])
    body, idx, _ = build_body(P, key, skin_m)

    head_z = H - hh * 0.52
    head_y = -P["hunch"] * 1.2
    head_pos = (0, head_y, head_z)
    head = build_head(P, key, skin_m, loc=head_pos)
    eyes = build_eye_pair(P, key, head_pos, hh,
                          mat_eyeball(f"{key}_eyeball", P.get("iris", (0.14, 0.09, 0.05))),
                          skin_m)

    # 衣服不另建几何：同网格按位置分材质
    sh_m = mat_skin(f"{key}_shirt", P["shirt"], rough=0.80, sss=0.0)
    pa_m = mat_skin(f"{key}_pants", P["pants"], rough=0.84, sss=0.0)
    so_m = mat_solid(f"{key}_shoe", P["shoe"], 0.55)
    paint_body(body, P, [skin_m, sh_m, pa_m])

    V, _ = body_graph(P)
    hands, shoes = [], []
    for sgn, s in ((1, "L"), (-1, "R")):
        hands.append(build_hand(P, f"{key}_{s}", sgn, V[f"wrist_{s}"][0], skin_m))
        shoes.append(build_shoe(P, f"{key}_{s}", sgn, V[f"ankle_{s}"][0], so_m))
    ears = [build_ear(P, key, sgn, head_pos, hh, skin_m) for sgn in (1, -1)]
    hair_m = mat_skin(f"{key}_hair", P["hair"], rough=0.62, sss=0.0)
    hair = build_hair(P, key, head_pos, hh, hair_m)
    lip_rgb = tuple(min(1.0, c * (1.18 if i == 0 else 0.72)) for i, c in enumerate(P["skin"]))
    lip_m = mat_skin(f"{key}_lip", lip_rgb, rough=0.28, sss=0.14)
    seam_m = mat_solid(f"{key}_lipd", tuple(c * 0.45 for c in lip_rgb), 0.45)
    brows = []
    for sgn in (1, -1):
        brows += build_brow(P, key, sgn, head_pos, hh, hair_m)
    mouth = build_mouth(P, key, head_pos, hh, lip_m, seam_m)

    root = link(bpy.data.objects.new(f"{key}_root", None))
    root.location = base
    parts = [body, head, hair] + eyes + ears + brows + mouth + hands + shoes
    for ob in parts:
        ob.parent = root
    return {"root": root, "head": head, "P": P, "parts": parts,
            "head_pos": (base[0], head_y, base[2] + head_z), "hh": hh}


# ---------------------------------------------------------------- 场景与渲染

def setup_render(out, samples=48, pct=100, res=(900, 1500)):
    sc = bpy.context.scene
    sc.render.engine = "BLENDER_EEVEE_NEXT"
    sc.eevee.taa_render_samples = samples
    sc.render.resolution_x, sc.render.resolution_y = res
    sc.render.resolution_percentage = pct
    sc.render.image_settings.file_format = "JPEG"
    sc.render.image_settings.quality = 94
    sc.view_settings.view_transform = "AgX"
    sc.view_settings.look = "AgX - Medium High Contrast"
    os.makedirs(out, exist_ok=True)
    return sc


def setup_studio(bg=(0.30, 0.32, 0.36)):
    """三点光 + 中灰背景，专为看结构：主光偏左上、补光弱、边缘光把轮廓剥出来。"""
    w = bpy.data.worlds.new("W")
    w.use_nodes = True
    nodes = [n for n in w.node_tree.nodes if n.type == "BACKGROUND"] or list(w.node_tree.nodes)
    nodes[0].inputs[0].default_value = (*bg, 1)
    nodes[0].inputs[1].default_value = 0.35
    bpy.context.scene.world = w

    def rig(name, loc, rot, energy, size, color):
        ld = bpy.data.lights.new(name, "AREA")
        ld.energy = energy
        ld.color = color
        ld.size = size
        lo = link(bpy.data.objects.new(name, ld))
        lo.location = loc
        lo.rotation_euler = Euler(rot)
        return lo

    rig("key", (-1.9, -2.3, 2.5), (math.radians(58), 0, math.radians(-38)),
        230, 1.5, (1.0, 0.95, 0.88))
    rig("fill", (2.5, -2.0, 1.5), (math.radians(74), 0, math.radians(48)),
        55, 2.0, (0.78, 0.86, 1.0))
    rig("rim", (1.3, 2.7, 2.2), (math.radians(118), 0, math.radians(160)),
        150, 1.0, (0.72, 0.84, 1.0))


def add_floor():
    bpy.ops.mesh.primitive_plane_add(size=24, location=(0, 0, 0))
    f = bpy.context.object
    f.name = "floor"
    f.data.materials.append(mat_solid("floor_m", (0.24, 0.25, 0.27), 0.55))


def cam_ortho(loc, look_at, ortho_scale):
    cd = bpy.data.cameras.new("cam")
    cd.type = "ORTHO"
    cd.ortho_scale = ortho_scale
    co = link(bpy.data.objects.new("cam", cd))
    co.location = loc
    d = Vector(look_at) - Vector(loc)
    co.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()
    bpy.context.scene.camera = co
    return co


def cam_persp(loc, look_at, lens=85.0):
    cd = bpy.data.cameras.new("cam")
    cd.lens = lens
    co = link(bpy.data.objects.new("cam", cd))
    co.location = loc
    d = Vector(look_at) - Vector(loc)
    co.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()
    bpy.context.scene.camera = co
    return co


def render_to(path):
    bpy.context.scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    print(f"[char] wrote {path}")


def main():
    a = argp()
    clear_scene()
    setup_studio()
    add_floor()
    setup_render(a.out, a.samples, a.pct)

    keys = ["chen", "xiaoman", "woman"] if a.who == "all" else a.who.split(",")
    gaps = {"chen": -0.72, "xiaoman": 0.10, "woman": 0.80}
    roles = {}
    for k in keys:
        roles[k] = build_character(k, base=(gaps.get(k, 0), 0, 0))

    # 1) 全身正交视图（鼻子朝 +y，所以正面机位在 +y 侧）
    cam_ortho((0, 6, 0.78), (0, 0, 0.78), 3.0)
    render_to(os.path.join(a.out, "full_front.jpg"))

    cam_ortho((6, 0, 0.78), (0, 0, 0.78), 3.0)
    render_to(os.path.join(a.out, "full_side.jpg"))

    # 2) 老人头部特写——85mm 中长焦减透视变形，机位在脸前
    hx, hy, hz = roles["chen"]["head_pos"]
    hh = roles["chen"]["hh"]
    cam_persp((hx + hh * 0.30, hy + hh * 3.4, hz + hh * 0.10), (hx, hy, hz - hh * 0.02), lens=85)
    render_to(os.path.join(a.out, "face_chen.jpg"))

    # 3) 半身（看肩胸过渡 + 手）
    cam_persp((hx + hh * 1.2, hy + hh * 7.5, hz + hh * 0.30), (hx, hy, hz - hh * 1.6), lens=70)
    render_to(os.path.join(a.out, "bust_chen.jpg"))

    print("[char] DONE")
    for m in bpy.data.materials:
        bs = [n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED"]
        if bs:
            c = bs[0].inputs["Base Color"].default_value
            print(f"[mat] {m.name}: rgb=({c[0]:.3f},{c[1]:.3f},{c[2]:.3f})")


if __name__ == "__main__":
    main()
