#!/usr/bin/env python3
"""GENESIS 开场镜头：程序化行星 + 星环 + 恒星光，EEVEE 逐帧渲 JPEG 序列。

用法：
  blender -b -P tools/motion/_bl_genesis.py -- --out data/motion_out/genesis/ --frames 72

设计约束（都是踩过的坑）：
- 系统是中文界面，bpy 里 nodes["Principled BSDF"] / nodes["Background"] 会 KeyError，
  所以材质一律按 node.type 查找，对象名一律自己设。
- EEVEE 首帧要付 20s 级初始化（GPU context + shader 编译），所以必须一次进程渲完整段，
  不能一帧一进程。
- EEVEE 的 PNG 存盘比渲染本身还贵（0.47s vs 0.48s），序列直接出 JPEG。
"""
import math
import random
import sys
import time

import numpy as np

import bmesh
import bpy
from mathutils import Vector

FPS = 24


def argval(name, default=None):
    argv = sys.argv
    argv = argv[argv.index("--") + 1:] if "--" in argv else []
    return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else default


def node_by_type(tree, ntype):
    for n in tree.nodes:
        if n.type == ntype:
            return n
    return None


def new_material(name):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    tree = mat.node_tree
    tree.nodes.clear()
    out = tree.nodes.new("ShaderNodeOutputMaterial")
    bsdf = tree.nodes.new("ShaderNodeBsdfPrincipled")
    tree.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    return mat, tree, bsdf, out


def add_noise(tree, scale, detail=8.0, roughness=0.55):
    n = tree.nodes.new("ShaderNodeTexNoise")
    n.inputs["Scale"].default_value = scale
    n.inputs["Detail"].default_value = detail
    n.inputs["Roughness"].default_value = roughness
    return n


def add_ramp(tree, stops):
    """stops: [(pos, (r,g,b,a)), ...]"""
    r = tree.nodes.new("ShaderNodeValToRGB")
    els = r.color_ramp.elements
    while len(els) > 1:
        els.remove(els[-1])
    els[0].position, els[0].color = stops[0]
    for pos, col in stops[1:]:
        e = els.new(pos)
        e.color = col
    return r


def obj_coords(tree, obj):
    tc = tree.nodes.new("ShaderNodeTexCoord")
    tc.object = obj
    return tc


def build_planet(radius=2.0):
    bpy.ops.mesh.primitive_uv_sphere_add(radius=radius, segments=128, ring_count=64, location=(0, 0, 0))
    planet = bpy.context.active_object
    planet.name = "Planet"
    bpy.ops.object.shade_smooth()

    # 地形起伏：Displace + Clouds。EEVEE 不做真实位移到着色，所以用 modifier 改几何。
    tex = bpy.data.textures.new("PlanetDisp", type="CLOUDS")
    tex.noise_scale = 0.45
    tex.noise_depth = 6
    disp = planet.modifiers.new("Disp", "DISPLACE")
    disp.texture = tex
    disp.strength = 0.09
    disp.mid_level = 0.5

    mat, tree, bsdf, out = new_material("PlanetMat")
    bsdf.inputs["Roughness"].default_value = 0.82
    bsdf.inputs["Metallic"].default_value = 0.0

    coord = obj_coords(tree, planet)
    n1 = add_noise(tree, 6.2, 12.0, 0.68)
    tree.links.new(coord.outputs["Object"], n1.inputs["Vector"])
    ramp = add_ramp(tree, [
        (0.30, (0.009, 0.013, 0.026, 1.0)),
        (0.52, (0.030, 0.048, 0.078, 1.0)),
        (0.68, (0.075, 0.068, 0.060, 1.0)),
        (0.86, (0.185, 0.175, 0.160, 1.0)),
    ])
    tree.links.new(n1.outputs["Fac"], ramp.inputs["Fac"])
    tree.links.new(ramp.outputs["Color"], bsdf.inputs["Base Color"])

    # 细节凹凸：高频噪声压成法线扰动，让受光面不是塑料球
    n2 = add_noise(tree, 26.0, 6.0, 0.7)
    tree.links.new(coord.outputs["Object"], n2.inputs["Vector"])
    bump = tree.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.16
    bump.inputs["Distance"].default_value = 0.04
    tree.links.new(n2.outputs["Fac"], bump.inputs["Height"])
    tree.links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])

    # 大气边缘：Fresnel 加法线偏移的淡蓝壳层，行星在逆光时勾出细亮边
    fres = tree.nodes.new("ShaderNodeLayerWeight")
    fres.inputs["Blend"].default_value = 0.35
    rim = tree.nodes.new("ShaderNodeMixShader")
    rim_emit = tree.nodes.new("ShaderNodeEmission")
    rim_emit.inputs["Color"].default_value = (0.30, 0.55, 1.0, 1.0)
    rim_emit.inputs["Strength"].default_value = 0.22
    # LayerWeight.Facing 是「正对相机 = 1、边缘 = 0」，接上去会把整个正面点亮。
    # 要的是边缘发光的薄大气层，只能用 Fresnel（边缘趋近 1）。
    tree.links.new(fres.outputs["Fresnel"], rim.inputs["Fac"])
    tree.links.new(bsdf.outputs["BSDF"], rim.inputs[1])
    tree.links.new(rim_emit.outputs["Emission"], rim.inputs[2])
    tree.links.new(rim.outputs["Shader"], out.inputs["Surface"])
    planet.data.materials.append(mat)
    return planet


ICO_V = np.array([
    [-1, 1.618033988749895, 0], [1, 1.618033988749895, 0],
    [-1, -1.618033988749895, 0], [1, -1.618033988749895, 0],
    [0, -1, 1.618033988749895], [0, 1, 1.618033988749895],
    [0, -1, -1.618033988749895], [0, 1, -1.618033988749895],
    [1.618033988749895, 0, -1], [1.618033988749895, 0, 1],
    [-1.618033988749895, 0, -1], [-1.618033988749895, 0, 1],
], dtype=np.float64)
ICO_V /= np.linalg.norm(ICO_V[0])
ICO_F = np.array([
    [0, 11, 5], [0, 5, 1], [0, 1, 7], [0, 7, 10], [0, 10, 11],
    [1, 5, 9], [5, 11, 4], [11, 10, 2], [10, 7, 6], [7, 1, 8],
    [3, 9, 4], [3, 4, 2], [3, 2, 6], [3, 6, 8], [3, 8, 9],
    [4, 9, 5], [2, 4, 11], [6, 2, 10], [8, 6, 7], [9, 8, 1],
], dtype=np.int64)


def build_rings(inner=2.30, outer=5.40, count=18000):
    """星环 = 真实颗粒盘，不用 alpha 贴图。

    EEVEE Next 的半透在「大面积同平面几何」上会成块（DITHERED 也不行，
    排序问题），而且贴图环永远是画上去的。改用密度分布造卡西尼缝，
    颗粒之间自然漏出星空，物理上也是对的。
    """
    mesh = bpy.data.meshes.new("RingMesh")
    obj = bpy.data.objects.new("Rings", mesh)
    bpy.context.collection.objects.link(obj)

    # (中心, 宽度, 振幅)：峰是环带，峰间低谷就是环缝
    bands = [(0.02, 0.030, 1.00), (0.10, 0.050, 0.35), (0.18, 0.060, 0.90),
             (0.33, 0.050, 0.22), (0.42, 0.070, 0.95), (0.62, 0.050, 0.45),
             (0.75, 0.040, 0.85), (0.92, 0.050, 0.40)]

    def density(t):
        v = np.zeros_like(t)
        for mu, sigma, amp in bands:
            v += amp * np.exp(-0.5 * ((t - mu) / sigma) ** 2)
        return np.minimum(1.0, v)

    # 拒绝采样全向量化：以前用 bmesh.ops.create_icosphere 循环 2.6 万次，
    # 单次开销全部叠在 Python 层，900s 都还没开始渲染。
    rng = np.random.default_rng(31415)
    kept = []
    need = count
    while need > 0:
        cand = rng.random(need * 4)
        cand = cand[rng.random(cand.size) <= density(cand)]
        if cand.size:
            kept.append(cand[:need])
            need -= kept[-1].size
    t = np.concatenate(kept)[:count]

    r = inner + (outer - inner) * t
    ang = rng.uniform(0.0, 2 * math.pi, count)
    z = rng.normal(0.0, 0.013 * (1.15 - t))
    size = rng.uniform(0.0040, 0.0085, count) * (1.0 - 0.45 * t)

    pos = np.stack([np.cos(ang) * r, np.sin(ang) * r, z], axis=1)
    verts = (ICO_V[None, :, :] * size[:, None, None] + pos[:, None, :]).reshape(-1, 3)
    faces = (ICO_F[None, :, :] + (np.arange(count) * 12)[:, None, None]).reshape(-1, 3)
    mesh.from_pydata(verts.tolist(), [], faces.tolist())
    mesh.update()

    mat, tree, bsdf, out = new_material("RingMat")
    bsdf.inputs["Roughness"].default_value = 0.90
    bsdf.inputs["Metallic"].default_value = 0.05

    coord = obj_coords(tree, obj)
    length = tree.nodes.new("ShaderNodeVectorMath")
    length.operation = "LENGTH"
    tree.links.new(coord.outputs["Object"], length.inputs[0])
    radial = tree.nodes.new("ShaderNodeMapRange")
    radial.inputs[1].default_value = inner
    radial.inputs[2].default_value = outer
    radial.inputs[3].default_value = 0.0
    radial.inputs[4].default_value = 1.0
    tree.links.new(length.outputs["Value"], radial.inputs[0])

    band = add_ramp(tree, [
        (0.00, (0.150, 0.140, 0.125, 1.0)),
        (0.18, (0.245, 0.225, 0.190, 1.0)),
        (0.42, (0.170, 0.160, 0.145, 1.0)),
        (0.66, (0.215, 0.196, 0.168, 1.0)),
        (1.00, (0.120, 0.112, 0.104, 1.0)),
    ])
    tree.links.new(radial.outputs["Result"], band.inputs["Fac"])
    tree.links.new(band.outputs["Color"], bsdf.inputs["Base Color"])

    # 单颗粒内部的明暗变化：没有这层，环会像一堆规则小球
    n = add_noise(tree, 210.0, 3.0, 0.7)
    tree.links.new(coord.outputs["Object"], n.inputs["Vector"])
    bump = tree.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.5
    bump.inputs["Distance"].default_value = 0.01
    tree.links.new(n.outputs["Fac"], bump.inputs["Height"])
    tree.links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])

    print(f"[rings] particles={count} verts={len(mesh.vertices)} polys={len(mesh.polygons)}",
          flush=True)
    obj.data.materials.append(mat)
    return obj


def build_star(loc=(-40.0, -26.0, 27.0), radius=2.4, sun_energy=2.2, fill_energy=260.0):
    bpy.ops.mesh.primitive_uv_sphere_add(radius=radius, segments=48, ring_count=24, location=loc)
    star = bpy.context.active_object
    star.name = "Star"
    bpy.ops.object.shade_smooth()

    mat, tree, bsdf, out = new_material("StarMat")
    tree.nodes.remove(bsdf)
    emit = tree.nodes.new("ShaderNodeEmission")
    emit.inputs["Color"].default_value = (1.0, 0.94, 0.82, 1.0)
    emit.inputs["Strength"].default_value = 260.0
    tree.links.new(emit.outputs["Emission"], out.inputs["Surface"])
    star.data.materials.append(mat)

    # 恒星本体放在画面外，主光方向另外定：太阳挨着相机左侧前上方，
    # 行星才是 3/4 亮面。光从物体背面来就只剩剪影。
    sun = bpy.data.objects.new("SunLight", bpy.data.lights.new("SunLight", "SUN"))
    bpy.context.collection.objects.link(sun)
    sun.data.energy = sun_energy
    sun.data.color = (1.0, 0.95, 0.86)
    sun.data.angle = math.radians(2.2)
    d = Vector((0, 0, 0)) - Vector((-27.0, -3.0, 10.0))
    sun.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()

    # 极弱的补光，只为了让夜面不是纯黑（真实感靠这点环境反射）
    bpy.ops.object.light_add(type="AREA", location=(14, 16, -6))
    fill = bpy.context.active_object
    fill.name = "FillLight"
    fill.data.energy = fill_energy
    fill.data.size = 22
    fill.data.color = (0.35, 0.48, 0.95)
    d = Vector((0, 0, 0)) - Vector(fill.location)
    fill.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()
    return star


def build_sky(distance=520.0, count=2600):
    """天球：一圈细小球体当星点。用 point 分布而非贴图，才能被辉光吃出真实散景。"""
    mesh = bpy.data.meshes.new("SkyMesh")
    obj = bpy.data.objects.new("Sky", mesh)
    bpy.context.collection.objects.link(obj)
    bm = bmesh.new()
    rnd = random.Random(20771226)
    for _ in range(count):
        u = rnd.uniform(-1, 1)
        theta = rnd.uniform(0, 2 * math.pi)
        r = math.sqrt(max(0.0, 1 - u * u))
        p = Vector((r * math.cos(theta), r * math.sin(theta), u)) * distance
        size = rnd.uniform(0.22, 1.0)
        created = bmesh.ops.create_icosphere(bm, subdivisions=1, radius=size)
        for v in created["verts"]:
            v.co += p
    bm.to_mesh(mesh)
    bm.free()

    mat, tree, bsdf, out = new_material("SkyMat")
    tree.nodes.remove(bsdf)
    emit = tree.nodes.new("ShaderNodeEmission")
    emit.inputs["Color"].default_value = (0.92, 0.95, 1.0, 1.0)
    emit.inputs["Strength"].default_value = 2.2
    tree.links.new(emit.outputs["Emission"], out.inputs["Surface"])
    obj.data.materials.append(mat)
    return obj


def build_camera():
    cam_data = bpy.data.cameras.new("Cam")
    cam_data.lens = 58.0
    cam_data.sensor_width = 36.0
    cam = bpy.data.objects.new("Cam", cam_data)
    bpy.context.collection.objects.link(cam)
    bpy.context.scene.camera = cam
    cam_data.dof.use_dof = True
    cam_data.dof.aperture_fstop = 4.0
    cam_data.dof.focus_distance = 10.0
    return cam


def aim(obj, target):
    d = Vector(target) - obj.location
    obj.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()


def setup_compositor(scene):
    scene.use_nodes = True
    tree = scene.node_tree
    tree.nodes.clear()
    rl = tree.nodes.new("CompositorNodeRLayers")
    glare = tree.nodes.new("CompositorNodeGlare")
    glare.glare_type = "FOG_GLOW"
    glare.quality = "HIGH"
    glare.threshold = 1.05
    glare.size = 8
    mix = tree.nodes.new("CompositorNodeMixRGB")
    mix.blend_type = "ADD"
    mix.inputs[0].default_value = 0.42
    comp = tree.nodes.new("CompositorNodeComposite")
    tree.links.new(rl.outputs["Image"], glare.inputs["Image"])
    tree.links.new(rl.outputs["Image"], mix.inputs[1])
    tree.links.new(glare.outputs["Image"], mix.inputs[2])
    tree.links.new(mix.outputs[0], comp.inputs["Image"])


def setup_render(scene, res, samples, out_dir):
    scene.render.engine = "BLENDER_EEVEE_NEXT"
    scene.render.resolution_x, scene.render.resolution_y = res
    scene.render.resolution_percentage = 100
    scene.render.fps = FPS
    scene.render.image_settings.file_format = "JPEG"
    scene.render.image_settings.quality = 95
    scene.render.filepath = str(out_dir)
    scene.eevee.taa_render_samples = samples
    for attr in ("use_raytracing", "use_shadows", "use_bloom"):
        if hasattr(scene.eevee, attr):
            try:
                setattr(scene.eevee, attr, True)
            except Exception:  # noqa: BLE001
                pass
    scene.view_settings.view_transform = "AgX"
    scene.view_settings.look = "AgX - Medium High Contrast"
    scene.view_settings.exposure = 0.0
    world = bpy.data.worlds.new("Space")
    world.use_nodes = True
    bg = next(n for n in world.node_tree.nodes if n.type == "BACKGROUND")
    bg.inputs[0].default_value = (0.0015, 0.0018, 0.0035, 1.0)
    bg.inputs[1].default_value = 1.0
    scene.world = world


def ease_in_out(t):
    return t * t * (3 - 2 * t)


def place_camera(cam, t):
    """t 在 0..1 之间：从远景俯拍推近到贴环掠视角，一路带轻微抬头。"""
    e = ease_in_out(t)
    cam.location = Vector((0.35 - 0.35 * e, -14.6 + 3.5 * e, 2.55 - 1.05 * e))
    aim(cam, (0.0, 0.0, 0.10 + 0.10 * e))


def main():
    out_dir = argval("--out", "data/motion_out/genesis")
    frames = int(argval("--frames", "72"))
    res = argval("--res", "1920x1080")
    samples = int(argval("--samples", "48"))
    still = argval("--still") is not None

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    w, h = (int(x) for x in res.lower().split("x"))

    planet = build_planet()
    rings = build_rings()
    build_star(sun_energy=float(argval("--sun", "2.2")),
               fill_energy=float(argval("--fill", "260")))
    build_sky()
    cam = build_camera()
    setup_compositor(scene)
    setup_render(scene, (w, h), samples, out_dir)

    from pathlib import Path
    Path(out_dir).mkdir(parents=True, exist_ok=True)

    total = 1 if still else frames
    t0 = time.perf_counter()
    for i in range(total):
        t = i / max(1, total - 1)
        place_camera(cam, t)
        planet.rotation_euler = (0.0, 0.0, 1.6 * t)
        rings.rotation_euler = (0.0, 0.0, 0.35 * t)
        bpy.context.view_layer.update()
        scene.render.filepath = str(Path(out_dir) / f"f{i:05d}.jpg")
        bpy.ops.render.render(write_still=True)
        if i == 0 or (i + 1) % 12 == 0 or i == total - 1:
            el = time.perf_counter() - t0
            print(f"[genesis] {i + 1}/{total} frames  elapsed={el:.1f}s  "
                  f"per_frame={el / (i + 1):.2f}s", flush=True)

    el = time.perf_counter() - t0
    print(f"[genesis] DONE frames={total} total={el:.1f}s per_frame={el / total:.3f}s out={out_dir}")


main()
