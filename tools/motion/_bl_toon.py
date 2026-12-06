"""3D 卡通角色：NPR toon 着色 + 反向外壳描边（Blender 4.5 / EEVEE Next）。

用法：
    blender -b -P tools/motion/_bl_toon.py -- --out <dir> [--frames N] [--still 1]

设计取舍：
- 不用 Freestyle：EEVEE 下逐帧重算轮廓，一帧能吃掉 2s，一分钟片子直接翻倍。
  改用 inverted-hull（Solidify 反向外壳 + 背面剔除），几何级描边，帧率成本几乎为零。
- 角色不用蒙皮：分段刚性件挂在 empty 层级上做 FK。卡通玩偶的关节本来就不该软，
  而且省掉 armature 权重这一整层不确定性，改姿势 = 改 empty 旋转。
"""
import bpy
import bmesh
import math
import sys
import time
from pathlib import Path
from mathutils import Vector, Euler


# ---------------------------------------------------------------- 参数

def argval(name, default):
    argv = sys.argv
    if "--" in argv:
        argv = argv[argv.index("--") + 1:]
    if name in argv:
        i = argv.index(name)
        if i + 1 < len(argv):
            return argv[i + 1]
    return default


def parse_args():
    return {
        "out": Path(argval("--out", "data/motion_out/toon")).resolve(),
        "frames": int(argval("--frames", 0)),
        "still": int(argval("--still", 0)),
        "res": argval("--res", "1280x720"),
        "samples": int(argval("--samples", 32)),
        "fps": int(argval("--fps", 24)),
        "line": float(argval("--line", 1.0)),  # 描边粗细倍率
        "preview": argval("--preview", "0") == "1",
    }


def log(msg):
    print(f"[toon] {msg}", flush=True)


# ---------------------------------------------------------------- 场景

def reset_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_EEVEE_NEXT"
    scene.render.film_transparent = False
    scene.view_settings.view_transform = "Standard"  # 卡通色阶不能被 AgX 压扁
    scene.view_settings.look = "None"
    return scene


# ---------------------------------------------------------------- 材质

def _nodes(mat):
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    return nt


def toon_material(name, base, shade, light_dir, steps=3):
    """三色阶卡通材质：法线·光向 → ColorRamp(常数插值) → Emission。

    不用 Shader to RGB：它的输出带着引擎光照量纲（环境光+所有灯叠在一起），
    换一盏灯强度就全部跳档到最高级，色阶会整片坟平。法线点积只看几何朝向，
    光变多变少都不改变分档位置，这是 NPR 着色唯一稳的驱动源。
    """
    mat = bpy.data.materials.new(name)
    nt = _nodes(mat)
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    emit = nt.nodes.new("ShaderNodeEmission")
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    geo = nt.nodes.new("ShaderNodeNewGeometry")
    dot = nt.nodes.new("ShaderNodeVectorMath")
    dot.operation = "DOT_PRODUCT"
    dot.inputs[1].default_value = tuple(light_dir)
    mr = nt.nodes.new("ShaderNodeMapRange")
    mr.clamp = True
    mr.inputs["From Min"].default_value = -0.15
    mr.inputs["From Max"].default_value = 0.95
    mr.inputs["To Min"].default_value = 0.0
    mr.inputs["To Max"].default_value = 1.0

    ramp.color_ramp.interpolation = "CONSTANT"
    els = ramp.color_ramp.elements
    # 三档：暗部 / 中间调 / 亮部。阈值故意压在 0.18/0.55，让阴影块面积够大。
    els[0].position = 0.0
    els[0].color = (*shade, 1)
    els[1].position = 0.18
    els[1].color = (*base, 1)
    e2 = els.new(0.55)
    e2.color = (*_lighten(base, 0.12), 1)
    if steps >= 4:
        e3 = els.new(0.85)
        e3.color = (*_lighten(base, 0.24), 1)

    nt.links.new(geo.outputs["Normal"], dot.inputs[0])
    nt.links.new(dot.outputs["Value"], mr.inputs["Value"])
    nt.links.new(mr.outputs["Result"], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], emit.inputs["Color"])
    nt.links.new(emit.outputs["Emission"], out.inputs["Surface"])
    return mat


def _lighten(c, amt):
    return tuple(min(1.0, v + amt) for v in c)


def flat_material(name, color, emission=1.0):
    mat = bpy.data.materials.new(name)
    nt = _nodes(mat)
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    emit = nt.nodes.new("ShaderNodeEmission")
    emit.inputs["Color"].default_value = (*color, 1)
    emit.inputs["Strength"].default_value = emission
    nt.links.new(emit.outputs["Emission"], out.inputs["Surface"])
    return mat


def outline_material():
    """纯黑 + 背面剔除：只有外壳的背面朝向相机时才可见，正面被本体挡掉。"""
    mat = flat_material("outline", (0.02, 0.015, 0.02), 1.0)
    mat.use_backface_culling = True
    return mat


# ---------------------------------------------------------------- 几何

def add_sphere(name, loc, radius, mat=None, seg=32, ring=16, subsurf=0, scale=None):
    bpy.ops.mesh.primitive_uv_sphere_add(
        segments=seg, ring_count=ring, radius=radius, location=loc)
    ob = bpy.context.object
    ob.name = name
    ob.data.materials.clear()
    if mat:
        ob.data.materials.append(mat)
    if scale:
        ob.scale = scale
    bpy.ops.object.shade_smooth()
    if subsurf:
        m = ob.modifiers.new("sub", "SUBSURF")
        m.levels = subsurf
        m.render_levels = subsurf
    return ob


def add_capsule(name, p0, p1, radius, mat=None, seg=20):
    """两点之间的胶囊：建球再拉长，靠 look-at 旋转对齐。卡通四肢/手指用它。"""
    p0, p1 = Vector(p0), Vector(p1)
    d = p1 - p0
    length = d.length
    mid = (p0 + p1) / 2
    bpy.ops.mesh.primitive_uv_sphere_add(segments=seg, ring_count=seg // 2,
                                         radius=radius, location=mid)
    ob = bpy.context.object
    ob.name = name
    ob.scale = (1, 1, length / (2 * radius) + 0.35)
    ob.rotation_euler = d.to_track_quat("Z", "Y").to_euler()
    ob.data.materials.clear()
    if mat:
        ob.data.materials.append(mat)
    bpy.ops.object.shade_smooth()
    return ob


def add_box(name, loc, size, mat=None, rot=(0, 0, 0), bevel=0.0):
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=loc, rotation=rot)
    ob = bpy.context.object
    ob.name = name
    ob.scale = size
    ob.data.materials.clear()
    if mat:
        ob.data.materials.append(mat)
    if bevel > 0:
        m = ob.modifiers.new("bev", "BEVEL")
        m.width = bevel
        m.segments = 3
        m.limit_method = "ANGLE"
    return ob


def add_outline(ob, thickness, mat_outline):
    """Inverted hull 描边：Solidify 往外推一层壳并翻转法线，黑色材质只露背面。"""
    if mat_outline.name not in [m.name for m in ob.data.materials if m]:
        ob.data.materials.append(mat_outline)
        idx = len(ob.data.materials) - 1
    else:
        idx = [m.name for m in ob.data.materials].index(mat_outline.name)
    m = ob.modifiers.new("outline", "SOLIDIFY")
    m.thickness = thickness
    m.offset = 1.0
    m.use_flip_normals = True
    m.use_rim = False
    m.material_offset = idx
    m.material_offset_rim = idx
    # 描边壳必须在 subsurf 之后算，否则细分会把棱线磨圆、线宽忽粗忽细
    return m


def apply_outlines(objs, thickness, mat_outline):
    for ob in objs:
        add_outline(ob, thickness, mat_outline)


# ---------------------------------------------------------------- 角色

SKIN = (0.93, 0.73, 0.57)
SKIN_SH = (0.66, 0.45, 0.37)
SHIRT = (0.23, 0.34, 0.62)
SHIRT_SH = (0.11, 0.16, 0.36)
PANTS = (0.19, 0.22, 0.28)
PANTS_SH = (0.09, 0.10, 0.15)
HAIR = (0.14, 0.11, 0.13)
HAIR_SH = (0.06, 0.05, 0.06)
SHOE = (0.85, 0.35, 0.28)
SHOE_SH = (0.52, 0.16, 0.14)


def empty(name, loc, parent=None):
    ob = bpy.data.objects.new(name, None)
    ob.empty_display_size = 0.12
    ob.location = loc
    bpy.context.collection.objects.link(ob)
    if parent:
        ob.parent = parent
    return ob


def build_character(light_dir, base=(0, 0, 0), scale=1.0):
    """大头小身子的卡通角色。返回枢轴 dict，动画只碰 empty 的旋转/位移。

    同级零件的 location 都是相对父 empty 的局部坐标。head_pivot 已在 z=1.40，
    头/发/眼/嘴必须减去这 1.40，否则世界坐标叠上去会飞到天上。
    """
    mats = {
        "skin": toon_material("m_skin", SKIN, SKIN_SH, light_dir),
        "shirt": toon_material("m_shirt", SHIRT, SHIRT_SH, light_dir),
        "pants": toon_material("m_pants", PANTS, PANTS_SH, light_dir),
        "hair": toon_material("m_hair", HAIR, HAIR_SH, light_dir),
        "shoe": toon_material("m_shoe", SHOE, SHOE_SH, light_dir),
        "white": flat_material("m_white", (0.97, 0.97, 0.96), 1.0),
        "pupil": flat_material("m_pupil", (0.05, 0.04, 0.06), 1.0),
        "mouth": flat_material("m_mouth", (0.42, 0.12, 0.14), 1.0),
        "blush": flat_material("m_blush", (0.94, 0.50, 0.46), 0.92),
    }

    bx, by, bz = base
    root = empty("root", (bx, by, bz))

    parts = []
    # 躯干：一个上宽下窄的胶囊 + 衣服
    torso = add_capsule("torso", (0, 0, 0.78), (0, 0, 1.28), 0.205,
                        mats["shirt"], seg=24)
    torso.parent = root
    parts.append(torso)

    # 脖子
    neck = add_sphere("neck", (0, 0, 1.36), 0.075, mats["skin"])
    neck.parent = root
    parts.append(neck)

    # 头：髋 0.9 高、头半径 0.34 —— 卡通比例，头占身高近 1/3
    head_pivot = empty("head_pivot", (0, 0, 1.40), root)
    head = add_sphere("head", (0, 0, 0.30), 0.30, mats["skin"], subsurf=1)
    head.parent = head_pivot
    parts.append(head)

    # 头发：后脑 + 头顶的整块发团。中心往后上方偏，前缘停在 -0.23，
    # 比脸面（-0.30）靠后，于是额头自然被降下来的发际线盖成斜刘海
    hair = add_sphere("hair", (0, 0.10, 0.44), 0.305, mats["hair"],
                      scale=(1.0, 1.0, 0.92), subsurf=1)
    hair.parent = head_pivot
    parts.append(hair)

    # 眼睛：白眼球 + 瞳孔 + 高光点。黑豆眼没有高光就失去焦点，整张脸会读成面具
    eyes = []
    for side, sx in (("L", -0.115), ("R", 0.115)):
        e = add_sphere(f"eye_{side}", (sx, -0.258, 0.275), 0.080,
                       mats["white"], seg=24, ring=12)
        e.scale = (1.0, 0.62, 1.0)
        e.parent = head_pivot
        p = add_sphere(f"pupil_{side}", (sx, -0.300, 0.272), 0.042,
                       mats["pupil"], seg=20, ring=10)
        p.scale = (1.0, 0.5, 1.0)
        p.parent = head_pivot
        hx = sx + (-0.012 if side == "L" else 0.012)
        hl = add_sphere(f"eyehl_{side}", (hx, -0.320, 0.288), 0.012,
                        mats["white"], seg=12, ring=8)
        hl.parent = head_pivot
        parts += [e, p, hl]
        eyes.append((e, p))

    # 眉毛：决定表情的那一笔。只有眼球没有眉，脸永远是一副呆相；
    # 但写长了就成了两把刷子，长宽比控制在 3:1 以内才像孩子的眉
    for side, sx in (("L", -0.115), ("R", 0.115)):
        b = add_sphere(f"brow_{side}", (sx, -0.270, 0.366), 0.036,
                       mats["hair"], scale=(1.30, 0.30, 0.26))
        b.parent = head_pivot
        parts.append(b)

    # 腮红：贴着脸球浅嵌，卡通脸的活气全靠这点暖色
    for side, sx in (("L", -0.185), ("R", 0.185)):
        bl = add_sphere(f"cheek_{side}", (sx, -0.212, 0.215), 0.055,
                        mats["blush"], scale=(1.0, 0.35, 0.70))
        bl.parent = head_pivot
        parts.append(bl)

    # 鼻子：一颗小尖球。没有鼻子的卡通脸会很平，加上就有立体感
    nose = add_sphere("nose", (0, -0.293, 0.212), 0.035, mats["skin"],
                      scale=(1.0, 0.9, 0.85))
    nose.parent = head_pivot
    parts.append(nose)

    # 嘴：压扁的球当笑口
    mouth = add_sphere("mouth", (0, -0.276, 0.15), 0.042, mats["mouth"],
                       seg=24, ring=12)
    mouth.scale = (1.6, 0.55, 0.85)
    mouth.parent = head_pivot
    parts.append(mouth)

    # 手臂：肩枢轴 → 上臂 → 手。左右各一。
    arms = {}
    # 肩宽必须大于躯干半径(0.205)+上臂半径(0.076)，否则整条手臂埋在衣服里
    for side, sx in (("L", -0.238), ("R", 0.238)):
        sh = empty(f"shoulder_{side}", (sx, 0, 1.22), root)
        sh.rotation_mode = "XYZ"
        up = add_capsule(f"uparm_{side}", (0, 0, 0.04), (0, 0, -0.31), 0.076,
                         mats["shirt"], seg=20)
        up.parent = sh
        hand = add_sphere(f"hand_{side}", (0, 0, -0.37), 0.068, mats["skin"])
        hand.parent = sh
        parts += [up, hand]
        arms[side] = sh

    # 腿：髋枢轴 → 大腿 → 鞋
    legs = {}
    for side, sx in (("L", -0.115), ("R", 0.115)):
        hip = empty(f"hip_{side}", (sx, 0, 0.78), root)
        hip.rotation_mode = "XYZ"
        th = add_capsule(f"thigh_{side}", (0, 0, 0), (0, 0, -0.55), 0.086,
                         mats["pants"], seg=20)
        th.parent = hip
        shoe = add_capsule(f"shoe_{side}", (0, -0.17, -0.635),
                           (0, 0.03, -0.635), 0.098, mats["shoe"])
        shoe.scale = (1.0, 1.0, 0.72)
        shoe.parent = hip
        parts += [th, shoe]
        legs[side] = hip

    return {
        "root": root, "head_pivot": head_pivot, "torso": torso,
        "arms": arms, "legs": legs, "eyes": eyes, "mouth": mouth,
        "parts": parts, "mats": mats,
    }


# ---------------------------------------------------------------- 场景

def build_stage(light_dir):
    """一块圆台 + 几个漂浮几何，给镜头一点纵深和前景遮挡。"""
    mat_floor = toon_material("m_floor", (0.62, 0.74, 0.72),
                              (0.40, 0.52, 0.55), light_dir)
    mat_prop = toon_material("m_prop", (0.90, 0.66, 0.42),
                             (0.62, 0.40, 0.26), light_dir)
    mat_bg = toon_material("m_bg", (0.42, 0.56, 0.70),
                           (0.30, 0.42, 0.56), light_dir)

    bpy.ops.mesh.primitive_cylinder_add(vertices=64, radius=3.2, depth=0.34,
                                        location=(0, 0, -0.17))
    floor = bpy.context.object
    floor.name = "floor"
    floor.data.materials.clear()
    floor.data.materials.append(mat_floor)
    bpy.ops.object.shade_smooth()

    props = []
    for i, (x, y, r) in enumerate(((-3.1, 2.3, 0.30),
                                   (2.5, 1.6, 0.22),
                                   (2.0, -1.9, 0.16))):
        b = add_sphere(f"prop_{i}", (x, y, r), r, mat_prop, subsurf=1)
        props.append(b)

    # 背景大球当远景，压住地平线不让画面空
    bg = add_sphere("bg_ball", (0, 9.5, 1.2), 4.6, mat_bg, seg=48, ring=24)
    bg.scale = (1.0, 1.0, 0.55)
    return {"floor": floor, "props": props, "bg": bg}


def build_lights():
    """卡通光照只要一个硬主光定色阶边界，再挂一点环境补光防止暗部全黑。"""
    key = bpy.data.lights.new("key", "SUN")
    key.energy = 1.55
    key.angle = math.radians(3.0)
    ob = bpy.data.objects.new("key", key)
    ob.rotation_euler = Euler((math.radians(58), 0, math.radians(38)), "XYZ")
    bpy.context.collection.objects.link(ob)

    fill = bpy.data.lights.new("fill", "SUN")
    fill.energy = 0.32
    fill.angle = math.radians(30)
    ob2 = bpy.data.objects.new("fill", fill)
    ob2.rotation_euler = Euler((math.radians(64), 0, math.radians(-140)), "XYZ")
    bpy.context.collection.objects.link(ob2)

    world = bpy.data.worlds.new("w")
    world.use_nodes = True
    nt = world.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputWorld")
    bg = nt.nodes.new("ShaderNodeBackground")
    nt.links.new(bg.outputs["Background"], out.inputs["Surface"])
    bg.inputs["Color"].default_value = (0.55, 0.68, 0.78, 1)
    bg.inputs["Strength"].default_value = 0.28
    bpy.context.scene.world = world
    # 光来向（从物体指向光源）：Sun 沿自身 -Z 发射，取 +Z 轴就是逆着光的来向。
    # headless 下 matrix_world 不会自动刷新，必须先 update，否则读到单位矩阵。
    bpy.context.view_layer.update()
    light_dir = (ob.matrix_world.to_3x3() @ Vector((0, 0, 1))).normalized()
    log(f"主光方向 {tuple(round(v, 3) for v in light_dir)}")
    return light_dir


def build_camera():
    cam_data = bpy.data.cameras.new("cam")
    cam_data.lens = 40
    cam = bpy.data.objects.new("cam", cam_data)
    cam.location = (1.85, -4.70, 1.58)
    bpy.context.collection.objects.link(cam)
    aim(cam, (0, 0, 1.14))
    bpy.context.scene.camera = cam
    return cam


def aim(obj, target):
    d = Vector(target) - obj.location
    obj.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()


def setup_render(scene, args):
    w, h = (int(x) for x in args["res"].lower().split("x"))
    scene.render.resolution_x = w
    scene.render.resolution_y = h
    scene.render.resolution_percentage = 100
    scene.render.fps = args["fps"]
    scene.render.image_settings.file_format = "JPEG"
    scene.render.image_settings.quality = 95
    scene.eevee.taa_render_samples = args["samples"]
    try:
        scene.eevee.use_raytracing = False  # 卡通不需要光线追踪，开了纯拖时间
    except Exception:  # noqa: BLE001 - 版本差异
        pass
    out = args["out"]
    out.mkdir(parents=True, exist_ok=True)
    scene.render.filepath = str(out / "f")


# ---------------------------------------------------------------- 动画

def key(ob, frame, loc=None, rot=None):
    if loc is not None:
        ob.location = loc
        ob.keyframe_insert("location", frame=frame)
    if rot is not None:
        ob.rotation_euler = Euler([math.radians(a) for a in rot], "XYZ")
        ob.keyframe_insert("rotation_euler", frame=frame)


def animate_hello(ch):
    """5 秒表演：静立 → 蓄力 → 跳起 → 落地 → 挥手。

    帧率 24：0-24 立，24-40 下蹲，40-56 腾空，56-70 落地缓震，70-120 挥手。
    """
    root = ch["root"]
    head = ch["head_pivot"]
    armL, armR = ch["arms"]["L"], ch["arms"]["R"]
    legL, legR = ch["legs"]["L"], ch["legs"]["R"]

    # 帧 0 就得给手臂关键帧：否则 1~33 帧是默认零旋转，手臂会垂在躯干里
    key(armL, 0, rot=(0, 0, 9))
    key(armR, 0, rot=(0, 0, -9))

    # 呼吸：躯干极轻微的上下浮动，静止段不僵
    for f, z in ((0, 0.0), (12, 0.012), (24, 0.0)):
        key(root, f, loc=(0, 0, z))

    # 蓄力下蹲
    key(root, 34, loc=(0, 0, -0.16))
    key(legL, 34, rot=(28, 0, 0))
    key(legR, 34, rot=(28, 0, 0))
    key(armL, 34, rot=(-42, 0, 14))
    key(armR, 34, rot=(-42, 0, -14))
    key(head, 34, rot=(9, 0, 0))

    # 腾空。跳跃高度受取景限制：root 抬 0.34 已到画面上沿，再高就切头
    key(root, 50, loc=(0, 0, 0.34))
    key(legL, 50, rot=(-16, 0, 0))
    key(legR, 50, rot=(-8, 0, 0))
    # z 角必须够大：手在 x=0.238、头半径 0.30，不向外抡开就会插进脸里
    key(armL, 50, rot=(142, 0, 52))
    key(armR, 50, rot=(142, 0, -52))
    key(head, 50, rot=(-7, 0, 0))

    # 落地缓震
    key(root, 64, loc=(0, 0, -0.09))
    key(legL, 64, rot=(20, 0, 0))
    key(legR, 64, rot=(20, 0, 0))
    key(armL, 64, rot=(-20, 0, 16))
    key(armR, 64, rot=(-20, 0, -16))

    # 站定 + 挥手（只有右臂动，左臂垂着）
    key(root, 76, loc=(0, 0, 0.0))
    key(legL, 76, rot=(0, 0, 0))
    key(legR, 76, rot=(0, 0, 0))
    key(armL, 76, rot=(0, 0, 8))
    key(head, 76, rot=(0, 0, 0))

    key(armR, 76, rot=(0, 0, -10))
    key(armR, 88, rot=(150, 0, -54))
    for i, f in enumerate(range(92, 121, 8)):
        key(armR, f, rot=(150, 0, -54 if i % 2 == 0 else -78))
    # 头跟着手臂轻点，表情才不木
    key(head, 88, rot=(0, 0, -6))
    key(head, 104, rot=(0, 0, 5))
    key(head, 120, rot=(0, 0, 0))


# ---------------------------------------------------------------- 主流程

def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass

    args = parse_args()
    t0 = time.time()
    scene = reset_scene()
    setup_render(scene, args)

    mat_out = outline_material()
    light_dir = build_lights()
    ch = build_character(light_dir)
    stage = build_stage(light_dir)
    cam = build_camera()

    # 描边只给角色和道具：地台加黑边会把画面切成两块，破坏构图
    apply_outlines(ch["parts"], 0.011 * args["line"], mat_out)
    apply_outlines(stage["props"], 0.009 * args["line"], mat_out)

    animate_hello(ch)
    log(f"场景搭建完成 {time.time() - t0:.1f}s，材质槽核对："
        f"head={len(ch['parts'][0].data.materials)}")

    # 循环动画的插值改 BEZIER 之外的手感：用 AUTO_CLAMPED 防止过冲
    for ob in bpy.data.objects:
        if ob.animation_data and ob.animation_data.action:
            for fc in ob.animation_data.action.fcurves:
                for kp in fc.keyframe_points:
                    kp.interpolation = "BEZIER"
                    kp.handle_left_type = "AUTO_CLAMPED"
                    kp.handle_right_type = "AUTO_CLAMPED"

    scene.frame_start = 1
    scene.frame_end = 120

    frames = []
    if args["still"]:
        frames = [args["still"]]
    elif args["frames"]:
        frames = list(range(1, args["frames"] + 1))
    else:
        frames = [1]

    for i, f in enumerate(frames):
        scene.frame_set(f)
        target = args["out"] / f"f{f:05d}.jpg"
        scene.render.filepath = str(target)
        bpy.ops.render.render(write_still=True)
        if i == 0:
            log(f"首帧 {time.time() - t0:.1f}s")
        elif (i + 1) % 24 == 0:
            per = (time.time() - t0) / (i + 1)
            log(f"{i + 1}/{len(frames)} 帧  {per:.2f}s/帧")

    total = time.time() - t0
    log(f"DONE frames={len(frames)} total={total:.1f}s "
        f"per_frame={total / len(frames):.2f}s out={args['out']}")


if __name__ == "__main__":
    main()
