"""《回信》The Reply —— 双角色 · PBR 光照 · 多机位 · 一分钟短片。

用法：
    blender -b -P tools/motion/_bl_reply.py -- --out <dir> --act 2 --frames 288

设计取舍（与上一版 _bl_toon.py 的差别，都是被"不够质感"逼出来的）：
- 材质从 Emission 换成 Principled BSDF。Emission 不吃光，画面天然平；
  PBR 让窗光、台灯、环境光各自落在材质上，同一块木头才会出现明暗层次。
- 引擎仍走 EEVEE Next，但打开 use_raytracing + AO + 软阴影：
  Cycles 在 1080p/64spp 是 8.6s/帧，一分钟 3.5 小时；EEVEE+RT 是 1.0s/帧，
  而这一步里 90% 的"高级感"来自光照层次和景深，不来自路径追踪的精度。
- 镜头按真实电影语言切，不做一镜到底：一镜到底省事，但一分钟一镜等于没有剪辑节奏。
"""
import bpy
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
        "out": Path(argval("--out", "data/motion_out/reply")).resolve(),
        "act": int(argval("--act", 0)),          # 0=全部
        "frames": int(argval("--frames", 0)),
        "still": int(argval("--still", 0)),      # 只渲这一帧（调试）
        "res": argval("--res", "1920x1080"),
        "samples": int(argval("--samples", 64)),
        "fps": int(argval("--fps", 24)),
    }


def log(msg):
    print(f"[reply] {msg}", flush=True)


# ---------------------------------------------------------------- 场景底色

def reset_scene(args):
    """AgX + EEVEE Next 光线追踪。AgX 压高光保肤色，电影感的另一半靠它。"""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene
    sc.render.engine = "BLENDER_EEVEE_NEXT"
    w, h = (int(v) for v in args["res"].split("x"))
    sc.render.resolution_x = w
    sc.render.resolution_y = h
    sc.render.resolution_percentage = 100
    sc.render.fps = args["fps"]
    sc.render.film_transparent = False
    sc.render.image_settings.file_format = "JPEG"
    sc.render.image_settings.quality = 92

    sc.view_settings.view_transform = "AgX"
    sc.view_settings.look = "AgX - Medium High Contrast"
    sc.view_settings.exposure = 0.0

    ee = sc.eevee
    ee.taa_render_samples = args["samples"]
    for attr, val in (("use_raytracing", True),
                      ("use_shadows", True),
                      ("use_shadow_jitter_viewport", True),
                      ("use_volumetric_shadows", True),
                      ("volumetric_start", 0.1),
                      ("volumetric_end", 30.0),
                      ("use_bloom", True),
                      ("bloom_intensity", 0.03),
                      ("use_gtao", True),
                      ("gtao_distance", 1.2)):
        try:
            setattr(ee, attr, val)
        except Exception:  # noqa: BLE001 - 版本差异，缺属性就跳过
            pass
    return sc


def log_scene(msg):
    log(msg)


# ---------------------------------------------------------------- 材质库

def _new_mat(name):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    return mat, nt, bsdf


def pbr(name, color, rough=0.55, metal=0.0, spec=0.5, sss=0.0, sss_radius=(1.0, 0.35, 0.2),
        coat=0.0, sheen=0.0, emit=None, emit_strength=0.0, bump=0.0, bump_scale=90.0):
    """一块标准 PBR 材质。bump>0 时叠一层程序化噪声当表面微起伏。

    微起伏是廉价质感的最大来源：完全光滑的木头/布料看起来像塑料，
    而真实的漫反射表面在掠射角上一定有细小颗粒。
    """
    mat, nt, bsdf = _new_mat(name)
    bsdf.inputs["Base Color"].default_value = (*color, 1)
    bsdf.inputs["Roughness"].default_value = rough
    bsdf.inputs["Metallic"].default_value = metal
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = spec
    elif "Specular" in bsdf.inputs:
        bsdf.inputs["Specular"].default_value = spec
    if sss > 0:
        for key in ("Subsurface Weight", "Subsurface"):
            if key in bsdf.inputs:
                bsdf.inputs[key].default_value = sss
                break
        if "Subsurface Radius" in bsdf.inputs:
            bsdf.inputs["Subsurface Radius"].default_value = sss_radius
        if "Subsurface Scale" in bsdf.inputs:
            bsdf.inputs["Subsurface Scale"].default_value = 0.06
    if coat > 0 and "Coat Weight" in bsdf.inputs:
        bsdf.inputs["Coat Weight"].default_value = coat
    if sheen > 0 and "Sheen Weight" in bsdf.inputs:
        bsdf.inputs["Sheen Weight"].default_value = sheen
    if emit is not None and "Emission Color" in bsdf.inputs:
        bsdf.inputs["Emission Color"].default_value = (*emit, 1)
        bsdf.inputs["Emission Strength"].default_value = emit_strength

    if bump > 0:
        noise = nt.nodes.new("ShaderNodeTexNoise")
        noise.inputs["Scale"].default_value = bump_scale
        noise.inputs["Detail"].default_value = 6.0
        noise.inputs["Roughness"].default_value = 0.6
        bmp = nt.nodes.new("ShaderNodeBump")
        bmp.inputs["Strength"].default_value = bump
        bmp.inputs["Distance"].default_value = 0.004
        nt.links.new(noise.outputs["Fac"], bmp.inputs["Height"])
        nt.links.new(bmp.outputs["Normal"], bsdf.inputs["Normal"])
    return mat


def skin_mat(name, base):
    """皮肤：次表面散射 + 极低粗糙度 + 微弱血色调。

    SSS 是"CBC 级动画脸"和"塑料娃娃脸"的分界线——光穿透皮肤边缘再散出，
    耳朵、鼻尖、脸颊会透一点红，这层透光是纯漫反射给不出来的。
    """
    mat, nt, bsdf = _new_mat(name)
    bsdf.inputs["Base Color"].default_value = (*base, 1)
    bsdf.inputs["Roughness"].default_value = 0.42
    for key in ("Subsurface Weight", "Subsurface"):
        if key in bsdf.inputs:
            bsdf.inputs[key].default_value = 0.18
            break
    if "Subsurface Radius" in bsdf.inputs:
        bsdf.inputs["Subsurface Radius"].default_value = (1.0, 0.42, 0.28)
    if "Subsurface Scale" in bsdf.inputs:
        bsdf.inputs["Subsurface Scale"].default_value = 0.035
    if "Coat Weight" in bsdf.inputs:
        bsdf.inputs["Coat Weight"].default_value = 0.06
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 0.35
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 220.0
    noise.inputs["Detail"].default_value = 4.0
    bmp = nt.nodes.new("ShaderNodeBump")
    bmp.inputs["Strength"].default_value = 0.06
    bmp.inputs["Distance"].default_value = 0.002
    nt.links.new(noise.outputs["Fac"], bmp.inputs["Height"])
    nt.links.new(bmp.outputs["Normal"], bsdf.inputs["Normal"])
    return mat


def fabric_mat(name, color, rough=0.86):
    """布料：Sheen 权重拉高，掠射角出一圈柔软的边缘光，这是毛衣/制服的关键。"""
    return pbr(name, color, rough=rough, spec=0.22, sheen=0.65, bump=0.28, bump_scale=320.0)


def hair_mat(name, color, rough=0.30):
    return pbr(name, color, rough=rough, spec=0.6, coat=0.25, bump=0.45, bump_scale=180.0)


def wood_mat(name, color=(0.36, 0.22, 0.13), rough=0.42):
    """木头：沿一个轴拉长的波浪纹理线程，比纯噪声更像木纹。"""
    mat, nt, bsdf = _new_mat(name)
    bsdf.inputs["Base Color"].default_value = (*color, 1)
    bsdf.inputs["Roughness"].default_value = rough
    coord = nt.nodes.new("ShaderNodeTexCoord")
    mapping = nt.nodes.new("ShaderNodeMapping")
    mapping.inputs["Scale"].default_value = (14.0, 1.2, 1.2)
    wave = nt.nodes.new("ShaderNodeTexWave")
    wave.wave_type = "BANDS"
    wave.inputs["Scale"].default_value = 1.6
    wave.inputs["Distortion"].default_value = 3.5
    wave.inputs["Detail"].default_value = 3.0
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].color = (color[0] * 0.55, color[1] * 0.55, color[2] * 0.55, 1)
    ramp.color_ramp.elements[1].color = (*color, 1)
    bmp = nt.nodes.new("ShaderNodeBump")
    bmp.inputs["Strength"].default_value = 0.22
    bmp.inputs["Distance"].default_value = 0.003
    nt.links.new(coord.outputs["Object"], mapping.inputs["Vector"])
    nt.links.new(mapping.outputs["Vector"], wave.inputs["Vector"])
    nt.links.new(wave.outputs["Fac"], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], bsdf.inputs["Base Color"])
    nt.links.new(wave.outputs["Fac"], bmp.inputs["Height"])
    nt.links.new(bmp.outputs["Normal"], bsdf.inputs["Normal"])
    return mat


def glass_mat(name, rough=0.05):
    """玻璃窗：透射 + 轻薄。EEVEE Next 靠屏幕空间折射，厚玻璃会穿帮，所以做薄片。"""
    mat, nt, bsdf = _new_mat(name)
    bsdf.inputs["Base Color"].default_value = (0.9, 0.94, 0.96, 1)
    bsdf.inputs["Roughness"].default_value = rough
    bsdf.inputs["IOR"].default_value = 1.45
    for key in ("Transmission Weight", "Transmission"):
        if key in bsdf.inputs:
            bsdf.inputs[key].default_value = 1.0
            break
    mat.use_backface_culling = False
    try:
        mat.blend_method = "BLEND"
    except Exception:  # noqa: BLE001 - 4.2+ 已废弃
        pass
    return mat


def emit_mat(name, color, strength):
    mat, nt, bsdf = _new_mat(name)
    bsdf.inputs["Base Color"].default_value = (*color, 1)
    bsdf.inputs["Emission Color"].default_value = (*color, 1)
    bsdf.inputs["Emission Strength"].default_value = strength
    return mat


# ---------------------------------------------------------------- 几何

def shade_smooth(ob):
    for p in ob.data.polygons:
        p.use_smooth = True


def uv_sphere(name, loc, radius, mat=None, seg=48, ring=24, scale=None, subsurf=0):
    bpy.ops.mesh.primitive_uv_sphere_add(segments=seg, ring_count=ring,
                                         radius=radius, location=loc)
    ob = bpy.context.object
    ob.name = name
    ob.data.materials.clear()
    if mat:
        ob.data.materials.append(mat)
    if scale:
        ob.scale = scale
    shade_smooth(ob)
    if subsurf:
        m = ob.modifiers.new("sub", "SUBSURF")
        m.levels = subsurf
        m.render_levels = subsurf
    return ob


def capsule(name, p0, p1, radius, mat=None, seg=28):
    p0, p1 = Vector(p0), Vector(p1)
    d = p1 - p0
    if d.length < 1e-6:
        return uv_sphere(name, p0, radius, mat)
    mid = (p0 + p1) / 2
    bpy.ops.mesh.primitive_uv_sphere_add(segments=seg, ring_count=max(8, seg // 2),
                                         radius=radius, location=mid)
    ob = bpy.context.object
    ob.name = name
    ob.scale = (1, 1, d.length / (2 * radius) + 0.35)
    ob.rotation_euler = d.to_track_quat("Z", "Y").to_euler()
    ob.data.materials.clear()
    if mat:
        ob.data.materials.append(mat)
    shade_smooth(ob)
    return ob


def box(name, loc, size, mat=None, rot=(0, 0, 0), bevel=0.0):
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
        m.segments = 4
        m.limit_method = "ANGLE"
        m.harden_normals = True
    return ob


def cylinder(name, loc, radius, depth, mat=None, verts=48, rot=(0, 0, 0), bevel=0.0):
    bpy.ops.mesh.primitive_cylinder_add(vertices=verts, radius=radius, depth=depth,
                                        location=loc, rotation=rot)
    ob = bpy.context.object
    ob.name = name
    ob.data.materials.clear()
    if mat:
        ob.data.materials.append(mat)
    shade_smooth(ob)
    if bevel > 0:
        m = ob.modifiers.new("bev", "BEVEL")
        m.width = bevel
        m.segments = 3
    return ob


def empty(name, loc, parent=None, rot_mode="XYZ"):
    ob = bpy.data.objects.new(name, None)
    ob.empty_display_size = 0.1
    ob.location = loc
    ob.rotation_mode = rot_mode
    bpy.context.collection.objects.link(ob)
    if parent:
        ob.parent = parent
    return ob


# ---------------------------------------------------------------- 角色

# 角色可调参数：这是"一个生成器出所有人物"的接口。
# 上一版把陈叔和小满写成两套硬编码，改一个人就得复制一整段；
# 现在差值全在这里，build_person 只认这张表。
PROFILES = {
    "chen": dict(   # 陈叔：60+，微驼，旧绿制服，圆眼镜
        height=1.62, head_scale=0.94, girth=1.06,
        skin=(0.87, 0.66, 0.50), hair=(0.66, 0.66, 0.64),
        coat=(0.20, 0.28, 0.22), pants=(0.14, 0.16, 0.18),
        shoe=(0.10, 0.09, 0.09), hunch=8.0, glasses=True, age_lines=True,
    ),
    "xiaoman": dict(  # 小满 7 岁：头身比 1:4.2，红围巾
        height=1.10, head_scale=1.32, girth=0.92,
        skin=(0.94, 0.76, 0.65), hair=(0.13, 0.10, 0.10),
        coat=(0.72, 0.26, 0.24), pants=(0.24, 0.26, 0.36),
        shoe=(0.30, 0.22, 0.18), hunch=0.0, glasses=False, age_lines=False,
        scarf=True,
    ),
    "grow": dict(   # 成年小满：同一张脸长大后，同一件红外套
        height=1.66, head_scale=0.95, girth=0.98,
        skin=(0.90, 0.71, 0.60), hair=(0.12, 0.09, 0.09),
        coat=(0.66, 0.24, 0.23), pants=(0.16, 0.18, 0.24),
        shoe=(0.12, 0.10, 0.09), hunch=0.0, glasses=False, age_lines=False,
        scarf=True,
    ),
}


def build_person(key, base=(0, 0, 0), light_dir=(0, -1, 0)):
    """参数化人物。返回枢轴 dict，动画只碰 empty 的旋转/位移，不动网格顶点。

    身高是唯一的主尺度：所有零件的绝对位置都由 h 乘出来，
    否则改身高会得到"腿短了但头还在原高度"的胎儿比例。
    """
    p = PROFILES[key]
    h = p["height"]
    hs = p["head_scale"]
    g = p["girth"]
    bx, by, bz = base

    m_skin = skin_mat(f"{key}_skin", p["skin"])
    m_coat = fabric_mat(f"{key}_coat", p["coat"])
    m_pants = fabric_mat(f"{key}_pants", p["pants"], rough=0.78)
    m_hair = hair_mat(f"{key}_hair", p["hair"])
    m_shoe = pbr(f"{key}_shoe", p["shoe"], rough=0.32, spec=0.7, coat=0.35)
    m_white = pbr(f"{key}_white", (0.95, 0.95, 0.93), rough=0.34)
    m_dark = pbr(f"{key}_dark", (0.045, 0.04, 0.05), rough=0.22, spec=0.8)
    m_lip = pbr(f"{key}_lip", (0.52, 0.22, 0.22), rough=0.38, sss=0.2)
    m_blush = pbr(f"{key}_blush", (0.92, 0.52, 0.48), rough=0.55)

    root = empty(f"{key}_root", (bx, by, bz))

    # --- 比例锚点。头部半径决定一切，其余按 h 归一。
    hip_z = h * 0.48
    chest_z = h * 0.66
    head_r = h * 0.115 * hs
    head_z = h - head_r * 0.86
    torso_r = h * 0.075 * g

    # 脊枢轴：弯腰要绕髀转上半身，直接转 root 会把脚连同一起转起来。
    # 躯干/领/头/肩全挂这里，坐标改成相对 hip_z 的局部值。
    spine = empty(f"{key}_spine", (0, 0, hip_z), root)

    parts = []
    # 躯干：两段胶囊拼出水滴形，下窄上宽，比单个圆柱有腰
    torso = capsule(f"{key}_torso", (0, 0, 0), (0, 0, chest_z + h * 0.03 - hip_z),
                    torso_r, m_coat)
    torso.scale = (1.0, 0.82, 1.0)
    torso.parent = spine
    parts.append(torso)

    # 驼背：整个胸段向前倾一点，老人立刻有年纪
    if p["hunch"] > 0:
        spine.rotation_euler = Euler((math.radians(p["hunch"]), 0, 0), "XYZ")

    # 衣领：一圈细环，没有领子的制服像睡衣
    collar = cylinder(f"{key}_collar", (0, 0, chest_z + h * 0.055 - hip_z), torso_r * 1.02,
                      h * 0.022, m_coat, bevel=0.004)
    collar.parent = spine
    parts.append(collar)

    # --- 头
    head_pivot = empty(f"{key}_head", (0, 0, head_z - hip_z), spine)
    if p["hunch"] > 0:
        head_pivot.location = (0, -torso_r * 0.45, head_z - h * 0.005 - hip_z)

    skull = uv_sphere(f"{key}_skull", (0, 0, 0), head_r, m_skin,
                      seg=48, ring=24, scale=(0.96, 1.0, 0.96))
    skull.parent = head_pivot
    parts.append(skull)

    # 头发：一颗压扁的球，靠中心后移把前缘停在额头上。
    # 本来该用“外壳球挖洞”，但布尔在这里静默失效（cutter 一旦不在 depsgraph 就白算），
    # 改成纯几何：球心向 +Y 偏移 0.25R，前缘就退到 -0.87R，正好让出 0.09R 的脸。
    # 结果比布尔稳定，而且侧脸多出一道发际线，卡通造型反而更干净。
    hair_cap = uv_sphere(f"{key}_hair_cap", (0, head_r * 0.25, head_r * 0.22),
                         head_r * 1.06, m_hair, seg=40, ring=22,
                         scale=(1.02, 1.06, 0.86))
    hair_cap.parent = head_pivot
    parts.append(hair_cap)

    # 刘海：额前三片压扁的球，剪影上出头发的体积
    for i, (sx, sy, sz, sc) in enumerate((
            (0.0, -head_r * 0.78, head_r * 0.52, 1.5),
            (-head_r * 0.52, -head_r * 0.62, head_r * 0.40, 1.1),
            (head_r * 0.52, -head_r * 0.62, head_r * 0.40, 1.1))):
        b = uv_sphere(f"{key}_bang{i}", (sx, sy, sz), head_r * 0.30, m_hair,
                      seg=24, ring=12, scale=(sc, 0.55, 0.5))
        b.parent = head_pivot
        parts.append(b)

    # --- 眼。陷进头面而不是浮在表面：眼球前缘只比头面高出 0.015R。
    # 上一版凸出 0.115R，两只眼球像粘在脸上的高尔夫球，这是“不像人”的头号原因。
    eyes = []
    eye_dx = head_r * 0.40
    eye_z = head_r * 0.02
    eye_y = -head_r * 0.82
    for side, sgn in (("L", -1), ("R", 1)):
        e = uv_sphere(f"{key}_eye_{side}", (sgn * eye_dx, eye_y, eye_z),
                      head_r * 0.185, m_white, seg=28, ring=14,
                      scale=(1.0, 0.72, 1.05))
        e.parent = head_pivot
        pupil = uv_sphere(f"{key}_pupil_{side}",
                          (sgn * eye_dx, eye_y - head_r * 0.085, eye_z),
                          head_r * 0.115, m_dark, seg=24, ring=12,
                          scale=(1.0, 0.62, 1.0))
        pupil.parent = head_pivot
        hl = uv_sphere(f"{key}_hl_{side}",
                       (sgn * eye_dx - head_r * 0.045, eye_y - head_r * 0.135,
                        eye_z + head_r * 0.080),
                       head_r * 0.040, m_white, seg=12, ring=8)
        hl.parent = head_pivot
        parts += [e, pupil, hl]
        eyes.append((e, pupil))

    # 上下眼睑：盖住眼球 1/5。没有眼睑的眼睛永远是一副惊恐相，
    # 而“眼神”这东西全在眼睑盖多少上。
    for side, sgn in (("L", -1), ("R", 1)):
        lid_u = uv_sphere(f"{key}_lid_u_{side}",
                          (sgn * eye_dx, eye_y - head_r * 0.02,
                           eye_z + head_r * 0.16),
                          head_r * 0.225, m_skin, seg=24, ring=12,
                          scale=(1.08, 0.86, 0.46))
        lid_u.parent = head_pivot
        lid_l = uv_sphere(f"{key}_lid_l_{side}",
                          (sgn * eye_dx, eye_y - head_r * 0.02,
                           eye_z - head_r * 0.145),
                          head_r * 0.215, m_skin, seg=24, ring=12,
                          scale=(1.05, 0.86, 0.44))
        lid_l.parent = head_pivot
        parts += [lid_u, lid_l]

    # --- 眉：老人眉往下压（慈），小孩眉往上抬（好奇）
    brow_z = head_r * 0.52 if not p["age_lines"] else head_r * 0.46
    brow_tilt = 4.0 if not p["age_lines"] else -6.0
    for side, sgn in (("L", -1), ("R", 1)):
        b = uv_sphere(f"{key}_brow_{side}", (sgn * eye_dx, eye_y - head_r * 0.04, brow_z),
                      head_r * 0.11, m_hair, seg=20, ring=10, scale=(1.5, 0.34, 0.30))
        b.rotation_euler = Euler((0, math.radians(brow_tilt * sgn), 0), "XYZ")
        b.parent = head_pivot
        parts.append(b)

    # --- 腮红 / 鼻 / 嘴
    for side, sgn in (("L", -1), ("R", 1)):
        bl = uv_sphere(f"{key}_cheek_{side}",
                       (sgn * head_r * 0.60, -head_r * 0.90, -head_r * 0.30),
                       head_r * 0.15, m_blush, seg=20, ring=10,
                       scale=(1.0, 0.34, 0.70))
        bl.parent = head_pivot
        parts.append(bl)

    nose = uv_sphere(f"{key}_nose", (0, -head_r * 0.95, -head_r * 0.16),
                     head_r * 0.115, m_skin, seg=24, ring=12, scale=(1.0, 0.95, 0.85))
    nose.parent = head_pivot
    parts.append(nose)

    mouth = uv_sphere(f"{key}_mouth", (0, -head_r * 0.88, -head_r * 0.52),
                      head_r * 0.115, m_lip, seg=24, ring=12, scale=(1.7, 0.42, 0.7))
    mouth.parent = head_pivot
    parts.append(mouth)

    # --- 鼻梁上的圆眼镜（陈叔的标志物）
    if p["glasses"]:
        m_rim = pbr(f"{key}_rim", (0.55, 0.44, 0.28), rough=0.28, metal=0.9)
        m_lens = glass_mat(f"{key}_lens")
        for side, sgn in (("L", -1), ("R", 1)):
            rim = bpy.ops.mesh.primitive_torus_add(
                major_radius=head_r * 0.26, minor_radius=head_r * 0.026,
                location=(sgn * eye_dx, eye_y - head_r * 0.13, eye_z),
                rotation=(math.radians(90), 0, 0))
            ob = bpy.context.object
            ob.name = f"{key}_rim_{side}"
            ob.data.materials.clear()
            ob.data.materials.append(m_rim)
            shade_smooth(ob)
            ob.parent = head_pivot
            lens = cylinder(f"{key}_lens_{side}",
                            (sgn * eye_dx, eye_y - head_r * 0.13, eye_z),
                            head_r * 0.25, head_r * 0.008, m_lens,
                            rot=(math.radians(90), 0, 0))
            lens.parent = head_pivot
            parts += [ob, lens]

    # --- 手臂
    arms = {}
    shoulder_dx = h * 0.077 * g + torso_r * 0.55
    upper_len = h * 0.175
    fore_len = h * 0.165
    for side, sgn in (("L", -1), ("R", 1)):
        sh = empty(f"{key}_shoulder_{side}",
                   (sgn * shoulder_dx, 0, chest_z + h * 0.045 - hip_z), spine)
        upper = capsule(f"{key}_uparm_{side}", (0, 0, -h * 0.012), (0, 0, -upper_len),
                        h * 0.032 * g, m_coat)
        upper.parent = sh
        elbow = empty(f"{key}_elbow_{side}", (0, 0, -upper_len), sh)
        fore = capsule(f"{key}_forearm_{side}", (0, 0, 0), (0, 0, -fore_len),
                       h * 0.026 * g, m_coat)
        fore.parent = elbow
        hand = uv_sphere(f"{key}_hand_{side}", (0, 0, -fore_len - h * 0.022),
                         h * 0.030 * g, m_skin, seg=24, ring=12,
                         scale=(0.85, 1.05, 1.15))
        hand.parent = elbow
        parts += [upper, fore, hand]
        arms[side] = {"shoulder": sh, "elbow": elbow, "hand": hand}

    # --- 腿
    legs = {}
    hip_dx = h * 0.045 * g
    thigh_len = h * 0.235
    shin_len = h * 0.215
    for side, sgn in (("L", -1), ("R", 1)):
        hip = empty(f"{key}_hip_{side}", (sgn * hip_dx, 0, hip_z), root)
        thigh = capsule(f"{key}_thigh_{side}", (0, 0, 0), (0, 0, -thigh_len),
                        h * 0.040 * g, m_pants)
        thigh.parent = hip
        knee = empty(f"{key}_knee_{side}", (0, 0, -thigh_len), hip)
        shin = capsule(f"{key}_shin_{side}", (0, 0, 0), (0, 0, -shin_len),
                       h * 0.033 * g, m_pants)
        shin.parent = knee
        shoe = uv_sphere(f"{key}_shoe_{side}",
                         (0, -h * 0.022, -shin_len - h * 0.014),
                         h * 0.042, m_shoe, seg=26, ring=14,
                         scale=(0.82, 1.85, 0.62))
        shoe.parent = knee
        parts += [thigh, shin, shoe]
        legs[side] = {"hip": hip, "knee": knee, "shoe": shoe}

    # --- 围巾（小满 / 成年小满）
    if p.get("scarf"):
        m_scarf = fabric_mat(f"{key}_scarf", (0.78, 0.30, 0.26), rough=0.9)
        ring = bpy.ops.mesh.primitive_torus_add(
            major_radius=head_r * 0.52, minor_radius=head_r * 0.13,
            location=(0, -head_r * 0.05, chest_z + h * 0.03 - head_z),
            rotation=(math.radians(84), 0, 0))
        ob = bpy.context.object
        ob.name = f"{key}_scarf"
        ob.data.materials.clear()
        ob.data.materials.append(m_scarf)
        shade_smooth(ob)
        ob.parent = head_pivot
        parts.append(ob)

    return {
        "key": key, "root": root, "spine": spine, "head": head_pivot, "torso": torso,
        "arms": arms, "legs": legs, "eyes": eyes, "mouth": mouth,
        "parts": parts, "h": h, "head_r": head_r,
        "chest_z": chest_z, "hip_z": hip_z,
    }


# ---------------------------------------------------------------- 邮局场景

def build_postoffice():
    """一间乡镇邮局内景。所有道具都服务于"手在做事"——分信格、邮戳、信封堆、
    台灯、老钟。空房间拍不出故事，道具才是表演的对手。"""
    mats = {
        "floor": wood_mat("po_floor", (0.28, 0.17, 0.10), rough=0.38),
        "wall": pbr("po_wall", (0.52, 0.47, 0.40), rough=0.86, bump=0.22, bump_scale=140),
        "ceiling": pbr("po_ceil", (0.44, 0.41, 0.36), rough=0.9),
        "counter": wood_mat("po_counter", (0.30, 0.18, 0.11), rough=0.30),
        "counter_top": wood_mat("po_top", (0.24, 0.14, 0.09), rough=0.22),
        "metal": pbr("po_metal", (0.42, 0.36, 0.28), rough=0.26, metal=0.95),
        "paper": pbr("po_paper", (0.90, 0.87, 0.78), rough=0.78, bump=0.12, bump_scale=400),
        "paper_old": pbr("po_paper_old", (0.82, 0.75, 0.60), rough=0.82, bump=0.2,
                         bump_scale=380),
        "grid": wood_mat("po_grid", (0.22, 0.13, 0.08), rough=0.55),
        "glass": glass_mat("po_glass"),
        "brass": pbr("po_brass", (0.62, 0.47, 0.20), rough=0.18, metal=1.0),
        "lamp_glass": emit_mat("po_lamp", (1.0, 0.80, 0.52), 14.0),
    }

    R = {}

    # 地面：木地板靠一层细长条盒子暗示拼缝，比贴图便宜且不怕放大
    floor = box("po_floor", (0, 1.0, -0.06), (9.0, 9.0, 0.12), mats["floor"])
    R["floor"] = floor

    # 后墙 / 侧墙 / 天花板
    R["wall_back"] = box("po_wall_back", (0, 4.2, 1.9), (9.0, 0.18, 4.0), mats["wall"])
    R["wall_left"] = box("po_wall_left", (-4.3, 0.6, 1.9), (0.18, 7.4, 4.0), mats["wall"])
    R["wall_right"] = box("po_wall_right", (4.3, 0.6, 1.9), (0.18, 7.4, 4.0), mats["wall"])
    R["ceiling"] = box("po_ceiling", (0, 0.6, 3.85), (9.0, 7.4, 0.16), mats["ceiling"])

    # 窗：左墙开洞做成窗框 + 玻璃。黄昏光从这进来，是整个片子的主光源方位
    win_x = -4.2
    R["win_frame"] = []
    for i, (y, z, sy, sz) in enumerate((
            (0.6, 3.05, 2.6, 0.10), (0.6, 1.62, 2.6, 0.10),
            (-0.62, 2.33, 0.10, 1.5), (1.82, 2.33, 0.10, 1.5))):
        f = box(f"po_winframe{i}", (win_x, y, z), (0.14, sy, sz), mats["counter"])
        R["win_frame"].append(f)
    R["win_glass"] = box("po_win_glass", (win_x, 0.6, 2.33), (0.02, 2.44, 1.43),
                         mats["glass"])

    # 柜台平行于后墙，沿 X 展开：y<0.37 是顾客侧，y>1.11 是邮差侧。
    # 宽度只能取 0.6m：邮差手臂 0.55m，柜台再宽他就构不到信，戏直接堵死。
    # 台面 1.0m 高，小满（1.10m）必须踮脚，这个高度差本身就是戏。
    R["counter"] = box("po_counter", (0, 0.76, 0.50), (4.6, 0.60, 1.0),
                       mats["counter"], bevel=0.012)
    R["counter_top"] = box("po_top", (0, 0.74, 1.018), (4.72, 0.74, 0.06),
                           mats["counter_top"], bevel=0.014)

    # 柜台上的黄铜栏杆（老邮局都有这条戳手的杆）
    R["rail"] = cylinder("po_rail", (0, 0.38, 1.19), 0.022, 4.5, mats["brass"],
                         rot=(0, math.radians(90), 0))

    # 分信格：柜台后一整面木格架。这是邮局的视觉符号，也给出景深层次
    # 分信格整面贴在后墙上（y=4.2），沿 X 展开 9 列 6 行。
    # 它是邮局的视觉符号，也是全片唯一的叙事锚点：最后一格写着「天上」。
    grid_y = 3.98
    R["grid"] = []
    cols, rows = 9, 6
    cell_w, cell_h = 0.28, 0.30
    gx0, gz0 = -(cols - 1) * cell_w / 2, 1.42
    for i in range(cols):
        for j in range(rows):
            x = gx0 + i * cell_w
            z = gz0 + j * cell_h
            back = box(f"po_cell{i}_{j}", (x, grid_y + 0.10, z),
                       (cell_w * 0.90, 0.03, cell_h * 0.88), mats["grid"])
            R["grid"].append(back)
            if (i * 7 + j * 3) % 5 < 2:  # 部分格子里塞几封信，避免整齐得像样板间
                for k in range(3):
                    e = box(f"po_let{i}_{j}_{k}",
                            (x + k * 0.006, grid_y + 0.045 - k * 0.008,
                             z - cell_h * 0.26 + k * 0.018),
                            (cell_w * 0.70, 0.008, cell_h * 0.28), mats["paper_old"],
                            rot=(math.radians(3), 0, math.radians(k * 4 - 4)))
                    R["grid"].append(e)
    # 格子外框：竖板 + 横板，一次成型整面架子
    for i in range(cols + 1):
        box(f"po_gv{i}", (gx0 + (i - 0.5) * cell_w, grid_y, gz0 + cell_h * (rows - 1) / 2),
            (0.03, 0.16, cell_h * rows + 0.06), mats["counter"])
    for j in range(rows + 1):
        box(f"po_gh{j}", (0, grid_y, gz0 + (j - 0.5) * cell_h),
            (cell_w * cols + 0.06, 0.16, 0.03), mats["counter"])

    # 台灯：柜台右端一盏绿罩灯。它给近景补一层暖光，也是"加班到深夜"的符号
    LAMP = (1.78, 1.02)
    lamp_base = cylinder("po_lamp_base", (*LAMP, 1.10), 0.10, 0.03, mats["brass"])
    lamp_pole = cylinder("po_lamp_pole", (*LAMP, 1.30), 0.018, 0.40, mats["brass"])
    lamp_shade = uv_sphere("po_lamp_shade", (*LAMP, 1.52), 0.26, mats["brass"],
                           seg=32, ring=16, scale=(1.0, 1.0, 0.55))
    # 灯罩下沿削平，敞口才漏光
    cut = uv_sphere("po_lamp_cut", (*LAMP, 1.38), 0.24, None, seg=24, ring=12)
    cut.hide_render = True
    bmod = lamp_shade.modifiers.new("cut", "BOOLEAN")
    bmod.operation = "DIFFERENCE"
    bmod.object = cut
    bulb = uv_sphere("po_bulb", (*LAMP, 1.44), 0.07, mats["lamp_glass"],
                     seg=16, ring=10)
    R["lamp"] = (lamp_base, lamp_pole, lamp_shade, bulb)

    # 邮戳：一个铜柄 + 一个刻面圆盘。全片最后一下"盖章"就靠它
    stamp_handle = cylinder("po_stamp_h", (0.72, 0.88, 1.13), 0.032, 0.16,
                            mats["counter"], bevel=0.008)
    stamp_head = cylinder("po_stamp_head", (0.72, 0.88, 1.055), 0.055, 0.03,
                          mats["brass"], bevel=0.004)
    R["stamp"] = (stamp_handle, stamp_head)

    # 台上散落的信：几张薄板随机旋转，制造"有人在做事"的痕迹
    R["papers"] = []
    for i, (x, y, rz) in enumerate(((-0.55, 0.78, 14), (-0.66, 0.92, -8),
                                    (-0.42, 1.00, 26), (-0.60, 0.86, -18))):
        pp = box(f"po_paper{i}", (x, y, 1.052), (0.24, 0.16, 0.003), mats["paper"],
                 rot=(0, 0, math.radians(rz)))
        R["papers"].append(pp)

    # 老钟：墙上一个圆盘，指针永远停在某个时刻，全片不解释
    CX, CZ = 1.95, 2.62
    clock_face = cylinder("po_clock", (CX, 3.98, CZ), 0.28, 0.03,
                          mats["paper"], rot=(math.radians(90), 0, 0))
    clock_rim = cylinder("po_clock_rim", (CX, 4.01, CZ), 0.295, 0.02,
                         mats["brass"], rot=(math.radians(90), 0, 0))
    hand1 = box("po_hand_h", (CX, 3.94, CZ + 0.07), (0.012, 0.004, 0.19), mats["brass"])
    hand2 = box("po_hand_m", (CX + 0.07, 3.94, CZ), (0.15, 0.004, 0.010), mats["brass"])
    R["clock"] = (clock_face, clock_rim, hand1, hand2)

    # 浮尘：一堆极小发光点，配合体积雾才会在光柱里看见空气在动
    m_dust = emit_mat("po_dust", (1.0, 0.92, 0.78), 3.0)
    R["dust"] = []
    import random as _rnd
    _rnd.seed(7)
    for i in range(70):
        x = _rnd.uniform(-3.8, 3.8)
        y = _rnd.uniform(-1.8, 3.4)
        z = _rnd.uniform(0.4, 3.4)
        d = uv_sphere(f"po_dust{i}", (x, y, z), _rnd.uniform(0.004, 0.010),
                      m_dust, seg=8, ring=6)
        R["dust"].append(d)

    R["mats"] = mats
    return R


def add_volumetric():
    """体积雾：让窗光变成可见的光柱。这是"电影感"最便宜的一招。"""
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0.8, 1.9))
    ob = bpy.context.object
    ob.name = "po_vol"
    ob.scale = (8.8, 7.2, 3.8)
    mat = bpy.data.materials.new("po_vol_mat")
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    vol = nt.nodes.new("ShaderNodeVolumePrincipled")
    vol.inputs["Density"].default_value = 0.012
    vol.inputs["Color"].default_value = (0.85, 0.86, 0.92, 1)
    vol.inputs["Anisotropy"].default_value = 0.35
    nt.links.new(vol.outputs["Volume"], out.inputs["Volume"])
    ob.data.materials.append(mat)
    return ob


# ---------------------------------------------------------------- 灯光

def _sun(name, rot, energy, color, angle_deg=3.0):
    light = bpy.data.lights.new(name, "SUN")
    light.energy = energy
    light.color = color
    light.angle = math.radians(angle_deg)
    ob = bpy.data.objects.new(name, light)
    ob.rotation_euler = Euler([math.radians(a) for a in rot], "XYZ")
    bpy.context.collection.objects.link(ob)
    return ob


def _area(name, loc, size, energy, color, rot=(0, 0, 0)):
    light = bpy.data.lights.new(name, "AREA")
    light.energy = energy
    light.color = color
    light.size = size
    light.shape = "RECTANGLE"
    ob = bpy.data.objects.new(name, light)
    ob.location = loc
    ob.rotation_euler = Euler([math.radians(a) for a in rot], "XYZ")
    bpy.context.collection.objects.link(ob)
    return ob


def _point(name, loc, energy, color, radius=0.05):
    light = bpy.data.lights.new(name, "POINT")
    light.energy = energy
    light.color = color
    light.shadow_soft_size = radius
    ob = bpy.data.objects.new(name, light)
    ob.location = loc
    bpy.context.collection.objects.link(ob)
    return ob


def build_lights(mode="dusk"):
    """三套光，共用同一个方位逻辑：窗在 -X 侧，主光都从那边斜进来。

    光比是质感的核心。上一版只有 0.28 强度的环境光 + 一个硬太阳，
    所有材质都用点数色阶，等于把光比整个丢掉了。
    """
    L = {}
    world = bpy.data.worlds.new("w")
    world.use_nodes = True
    nt = world.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputWorld")
    bg = nt.nodes.new("ShaderNodeBackground")
    nt.links.new(bg.outputs["Background"], out.inputs["Surface"])
    bpy.context.scene.world = world

    if mode == "dusk":
        # 黄昏：窗光低角度、暖橙，室内只靠反照，暗部留细节
        L["key"] = _area("key_win", (-4.05, 0.6, 2.33), 2.4, 900.0, (1.0, 0.72, 0.44),
                         rot=(0, 90, 0))
        L["fill"] = _area("fill", (2.9, -1.6, 2.4), 3.0, 70.0, (0.72, 0.80, 0.95),
                          rot=(62, 0, 38))
        # 柜台前一盏暖反照。少它的话，背对窗站的人整个脸是环境光的灰蓝色，
        # 肤色一旦发灰，再贵的材质也救不回来。
        L["bounce"] = _point("bounce_front", (0.55, 0.05, 1.80), 45.0,
                             (1.0, 0.80, 0.58), 0.35)
        bg.inputs["Color"].default_value = (0.24, 0.29, 0.40, 1)
        bg.inputs["Strength"].default_value = 0.38
    elif mode == "night":
        # 夜：唯一光源是台灯 + 一点点窗外冷蓝
        L["key"] = _point("lamp", (1.85, 1.62, 1.42), 26.0, (1.0, 0.76, 0.46), 0.06)
        L["fill"] = _area("win_cold", (-4.05, 0.6, 2.33), 2.0, 12.0, (0.45, 0.60, 0.95),
                          rot=(0, 90, 0))
        bg.inputs["Color"].default_value = (0.05, 0.08, 0.16, 1)
        bg.inputs["Strength"].default_value = 0.32
    else:  # dawn 清晨
        L["key"] = _area("key_dawn", (-4.05, 0.6, 2.33), 2.6, 620.0, (0.98, 0.94, 0.86),
                         rot=(0, 90, 0))
        L["fill"] = _area("fill", (2.9, -1.4, 2.6), 3.0, 110.0, (0.80, 0.86, 1.0),
                          rot=(58, 0, 32))
        bg.inputs["Color"].default_value = (0.58, 0.68, 0.84, 1)
        bg.inputs["Strength"].default_value = 0.75
    return L


# ---------------------------------------------------------------- 相机

def make_cam(name, loc, target, lens=50.0, fstop=2.2, focus=None):
    """真实相机参数：焦距 + 光圈。景深是"高端感"的一半——
    平面的、全画面都清晰的画面天然像游戏截图，不像电影。"""
    cam_data = bpy.data.cameras.new(name)
    cam_data.lens = lens
    cam_data.sensor_width = 36.0
    ob = bpy.data.objects.new(name, cam_data)
    ob.location = loc
    bpy.context.collection.objects.link(ob)

    d = Vector(target) - Vector(loc)
    ob.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()
    _dof(cam_data, fstop)
    set_focus(ob, focus if focus is not None else Vector(loc).lerp(Vector(target), 0.62))
    return ob


def _dof(cam_data, fstop):
    cam_data.dof.use_dof = True
    cam_data.dof.aperture_fstop = fstop
    cam_data.dof.aperture_blades = 7
    cam_data.dof.aperture_rotation = math.radians(12)
    try:
        cam_data.dof.focus_object = None
    except Exception:  # noqa: BLE001
        pass


def set_focus(cam_ob, point):
    """按世界坐标点算焦点距离（米）。距离必须由相机位置现算，硬编码会在换机位时全虚。"""
    cam_ob.data.dof.focus_distance = (Vector(point) - cam_ob.location).length


# ---------------------------------------------------------------- 动画

def key(ob, frame, loc=None, rot=None, scale=None):
    if loc is not None:
        ob.location = loc
        ob.keyframe_insert("location", frame=frame)
    if rot is not None:
        ob.rotation_euler = Euler([math.radians(a) for a in rot], "XYZ")
        ob.keyframe_insert("rotation_euler", frame=frame)
    if scale is not None:
        ob.scale = scale
        ob.keyframe_insert("scale", frame=frame)


def ease(ob):
    """所有曲线切成缓入缓出。线性插值的手会像机械臂，这是卡通片的头号杀手。"""
    ad = ob.animation_data
    if not ad or not ad.action:
        return
    for fc in ad.action.fcurves:
        for kp in fc.keyframe_points:
            kp.interpolation = "BEZIER"
            kp.handle_left_type = "AUTO_CLAMPED"
            kp.handle_right_type = "AUTO_CLAMPED"
        fc.update()


def idle_breath(person, f0, f1, amp=0.010):
    """呼吸：躯干极轻微起伏。静止段完全不动的角色看起来像定格动画忘了拍。"""
    root = person["root"]
    base_z = person["hip_z"] * 0
    n = max(1, int((f1 - f0) / 24))
    for i in range(n + 1):
        f = f0 + (f1 - f0) * i / n
        # 每 2.5 秒一个呼吸周期
        z = abs(math.sin(i * math.pi / 2.5)) * amp
        key(root, f, loc=(root.location.x, root.location.y, base_z + z))


def walk_to(person, f_start, f_end, x_from, x_to, y_from=None, y_to=None, steps=2):
    """走位：位移用一两段插值，脚部交替抬落。脚印不做 IK，只做重心起伏和摆腿，
    远景中景里够用；特写写脚的地方一律切镜避掉。"""
    root = person["root"]
    y_from = root.location.y if y_from is None else y_from
    y_to = y_from if y_to is None else y_to
    legL, legR = person["legs"]["L"], person["legs"]["R"]
    armL, armR = person["arms"]["L"], person["arms"]["R"]

    key(root, f_start, loc=(x_from, y_from, 0.0))
    key(root, f_end, loc=(x_to, y_to, 0.0))
    n = max(2, int((f_end - f_start) / 6))
    for i in range(n + 1):
        f = f_start + (f_end - f_start) * i / n
        x = x_from + (x_to - x_from) * i / n
        y = y_from + (y_to - y_from) * i / n
        ph = math.sin(i * math.pi / 2.0)
        key(root, f, loc=(x, y, abs(ph) * 0.022))
        key(legL["hip"], f, rot=(28 * ph, 0, 0))
        key(legR["hip"], f, rot=(-28 * ph, 0, 0))
        key(legL["knee"], f, rot=(-max(0.0, -18 * ph), 0, 0))
        key(legR["knee"], f, rot=(-max(0.0, 18 * ph), 0, 0))
        key(armL["shoulder"], f, rot=(-18 * ph, 0, 9))
        key(armR["shoulder"], f, rot=(18 * ph, 0, -9))


def turn_to(person, f_start, f_end, yaw_from, yaw_to):
    key(person["root"], f_start, rot=(0, 0, yaw_from))
    key(person["root"], f_end, rot=(0, 0, yaw_to))


def look_at(person, f_start, f_end, pitch, yaw=0.0):
    key(person["head"], f_start, rot=(0, 0, yaw))
    key(person["head"], f_end, rot=(pitch, 0, yaw))


def raise_hand(person, side, f_start, f_end, shoulder=(0, 0, 0), elbow=(0, 0, 0)):
    a = person["arms"][side]
    key(a["shoulder"], f_start, rot=(0, 0, 0))
    key(a["shoulder"], f_end, rot=shoulder)
    key(a["elbow"], f_start, rot=(0, 0, 0))
    key(a["elbow"], f_end, rot=elbow)


def blink(person, frames):
    """眨眼：把眼球在 Z 上压扁。一次 3 帧，快合慢开，太慢就成犯困。"""
    for f in frames:
        for e, p in person["eyes"]:
            key(e, f, scale=(1.0, 0.72, 1.05))
            key(e, f + 1, scale=(1.0, 0.72, 0.12))
            key(e, f + 3, scale=(1.0, 0.72, 1.05))


# ---------------------------------------------------------------- 道具：信

def make_letter(name, mat, size=(0.15, 0.10), loc=(0, 0.35, 0.95)):
    """一封信：压扁的薄板 + 红色蜡印。它是全片的核心道具，必须有实体，
    只靠旁白说"她寄信"是骗不过眼睛的。"""
    body = box(name, loc, (size[0], 0.004, size[1] * 2), mat, bevel=0.002)
    return body


# ---------------------------------------------------------------- 幕 2：寄信

ACT2_FRAMES = 288  # 12 秒


def act2(params=None):
    """幕2：小满踮脚把信推上柜台，陈叔低头看那封信。

    调度逻辑：这一场戏的信息量全在"高度差"和"她够不着"上。
    所以镜头必须永远是低机位（孩子视角）或俯视（大人视角），
    不给平视——平视会把 1.10m 和 1.62m 的差距抹平。
    """
    po = build_postoffice()
    add_volumetric()
    build_lights("dusk")

    chen = build_person("chen", base=(0, 1.35, 0))
    man = build_person("xiaoman", base=(0, 0.15, 0))
    key(man["root"], 0, rot=(0, 0, 125))  # 斜对柜台：正对柜台就必然背对镜头

    letter = make_letter("letter", po["mats"]["paper"], loc=(0, 0.33, 0.94))

    # ---- 相机：三个机位，靠 marker 切换
    # 两个机位必须在柜台同一侧才不被柜体挡；小满机位压到台面以下（孩子视角）。
    cam_a = make_cam("camA", (1.55, -0.85, 0.72), (0.0, 0.30, 0.86), lens=45, fstop=2.2)
    set_focus(cam_a, (0, 0.15, 0.96))
    cam_b = make_cam("camB", (0.95, -1.15, 1.35), (0.0, 1.30, 1.30), lens=85, fstop=1.8)
    set_focus(cam_b, (0, 1.35, 1.44))
    cam_c = make_cam("camC", (0.38, 0.05, 1.30), (0.0, 0.60, 1.06), lens=95, fstop=2.8)
    set_focus(cam_c, (0, 0.55, 1.06))
    cams = [cam_a, cam_b, cam_c]

    markers = [(1, cam_a), (97, cam_b), (193, cam_c)]
    for f, cam in markers:
        m = bpy.context.scene.timeline_markers.new(cam.name, frame=f)
        m.camera = cam
    bpy.context.scene.camera = cam_a

    # ---- 小满：仰头 → 踮脚举信 → 收手 → 等
    m_root, m_spine, m_head = man["root"], man["spine"], man["head"]
    m_shL, m_shR = man["arms"]["L"]["shoulder"], man["arms"]["R"]["shoulder"]
    m_hipL, m_hipR = man["legs"]["L"]["hip"], man["legs"]["R"]["hip"]
    m_kneeL, m_kneeR = man["legs"]["L"]["knee"], man["legs"]["R"]["knee"]

    # 静止段也要给手臂初始值，否则手臂笔直贴在躯干里
    key(m_shL, 0, rot=(4, 0, 10))
    key(m_shR, 0, rot=(4, 0, -10))

    # 0-48 站着仰头看：她得把脖子仰到能看见柜台后面那张脸
    key(m_head, 0, rot=(-16, 0, 0))
    key(m_head, 48, rot=(-22, 0, 0))

    # 48-108 踮脚 + 双手把信举上柜台
    key(m_root, 48, loc=(0, 0.15, 0.0))
    key(m_root, 96, loc=(0, 0.19, 0.062))     # 踮起来，同时往前贴
    key(m_root, 120, loc=(0, 0.19, 0.055))
    key(m_hipL, 96, rot=(-4, 0, 0))
    key(m_hipR, 96, rot=(-4, 0, 0))
    key(m_kneeL, 96, rot=(3, 0, 0))
    key(m_kneeR, 96, rot=(3, 0, 0))
    key(m_spine, 96, rot=(6, 0, 0))           # 整个人向上够，胸口挺出去

    for sh, sgn in ((m_shL, -1), (m_shR, 1)):
        key(sh, 48, rot=(4, 0, 10 * sgn))
        key(sh, 84, rot=(150, 0, -14 * sgn))
        key(sh, 120, rot=(152, 0, -16 * sgn))

    # 信跟着手走：从胸前升到台面
    key(letter, 0, loc=(0, 0.33, 0.94))
    key(letter, 84, loc=(0, 0.40, 1.00))
    key(letter, 120, loc=(0, 0.55, 1.052), rot=(0, 0, 6))
    key(letter, 288, loc=(0, 0.55, 1.052), rot=(0, 0, 6))

    # 120-156 脚跟落回、手收回，退半步
    key(m_root, 156, loc=(0, 0.13, 0.0))
    key(m_root, 288, loc=(0, 0.13, 0.0))
    key(m_hipL, 156, rot=(0, 0, 0))
    key(m_hipR, 156, rot=(0, 0, 0))
    key(m_kneeL, 156, rot=(0, 0, 0))
    key(m_kneeR, 156, rot=(0, 0, 0))
    key(m_spine, 156, rot=(0, 0, 0))
    key(m_shL, 156, rot=(6, 0, 11))
    key(m_shR, 156, rot=(6, 0, -11))
    key(m_head, 156, rot=(-20, 0, 2))
    key(m_head, 240, rot=(-24, 0, -2))

    blink(man, [30, 196, 262])

    # ---- 陈叔：低头分信 → 抬头 → 俯身看信 → 抬头看她
    c_spine, c_head = chen["spine"], chen["head"]
    c_shL, c_shR = chen["arms"]["L"]["shoulder"], chen["arms"]["R"]["shoulder"]
    c_elL, c_elR = chen["arms"]["L"]["elbow"], chen["arms"]["R"]["elbow"]

    # 底子：老人本来就弓着，spine 再往前压一点才是"在做事"
    key(c_spine, 0, rot=(9, 0, 0))
    key(c_spine, 72, rot=(11, 0, 0))
    # 两只手在台面上理信：小幅度交替，快了像搓手
    for f, a in ((0, 0), (24, 12), (48, -6), (72, 10)):
        key(c_shL, f, rot=(38 + a, 0, 12))
        key(c_shR, f, rot=(34 - a, 0, -12))
        key(c_elL, f, rot=(-58 - a * 0.6, 0, 0))
        key(c_elR, f, rot=(-54 + a * 0.6, 0, 0))

    # 抬头：孩子的手出现在视野边缘
    key(c_head, 72, rot=(16, 0, -8))
    key(c_head, 104, rot=(-4, 0, -10))

    # 俯身看信：spine 压到 30°，肩往前送，手臂几乎水平推出去才能碰到信
    key(c_spine, 150, rot=(30, 0, 0))
    key(c_head, 150, rot=(22, 0, -2))
    key(c_shR, 150, rot=(78, 0, -18))
    key(c_elR, 150, rot=(-12, 0, 0))
    # 手指碰到信，停 18 帧不动——停顿是这个角色全部性格所在
    key(c_shR, 168, rot=(78, 0, -18))
    key(c_head, 186, rot=(26, 0, 0))

    # 抬头看她，肩膀慢慢直起来
    key(c_spine, 238, rot=(12, 0, 0))
    key(c_head, 238, rot=(-2, 0, -10))
    key(c_shR, 238, rot=(20, 0, -14))
    key(c_elR, 238, rot=(-30, 0, 0))
    key(c_head, 288, rot=(-4, 0, -8))

    blink(chen, [40, 120, 226])

    # 统一把关键帧曲线拍成缓入缓出，机械臂感全在这里消掉
    for ob in [man["root"], man["spine"], man["head"], chen["root"],
               chen["spine"], chen["head"], letter] + man["parts"] + chen["parts"]:
        ease(ob)

    return {"po": po, "chen": chen, "man": man, "cams": cams, "letter": letter}


ACTS = {2: (act2, ACT2_FRAMES)}


# ---------------------------------------------------------------- 主流程

def main():
    args = parse_args()
    t0 = time.time()
    scene = reset_scene(args)
    log(f"引擎={scene.render.engine} {args['res']} samples={args['samples']} "
        f"view={scene.view_settings.view_transform}")

    act = args["act"]
    fn, total = ACTS[act]
    fn()
    scene.frame_start = 1
    scene.frame_end = total
    log(f"幕{act} 搭完 {time.time() - t0:.1f}s，共 {total} 帧")

    out = args["out"]
    out.mkdir(parents=True, exist_ok=True)
    scene.render.filepath = str(out / "f")

    if args["still"]:
        frames = [args["still"]]
    elif args["frames"]:
        frames = list(range(1, min(args["frames"], total) + 1))
    else:
        frames = list(range(1, total + 1))

    for i, f in enumerate(frames):
        scene.frame_set(f)
        scene.render.filepath = str(out / f"f{f:05d}.jpg")
        bpy.ops.render.render(write_still=True)
        if i == 0:
            log(f"首帧 {time.time() - t0:.1f}s")
        elif (i + 1) % 12 == 0:
            per = (time.time() - t0) / (i + 1)
            log(f"{i + 1}/{len(frames)} 帧  {per:.2f}s/帧")

    el = time.time() - t0
    log(f"DONE frames={len(frames)} total={el:.1f}s per_frame={el / len(frames):.2f}s "
        f"out={out}")


if __name__ == "__main__":
    main()
