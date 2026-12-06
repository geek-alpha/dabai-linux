"""Cycles vs EEVEE-Next 成本基线：SSS 皮肤 + GI + 体积雾 + 景深，1440x1080。

跑：blender -b -P tools/motion/_bench_cycles.py
"""
import math
import os
import time

import bpy


def log(msg):
    print(f"BENCH {msg}", flush=True)


def principled(mat):
    mat.use_nodes = True
    for n in mat.node_tree.nodes:
        if n.type == "BSDF_PRINCIPLED":
            return n
    return None


def build_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene

    bpy.ops.mesh.primitive_plane_add(size=30, location=(0, 0, -1))
    floor = bpy.context.object
    m = bpy.data.materials.new("floor")
    b = principled(m)
    b.inputs["Base Color"].default_value = (0.35, 0.32, 0.30, 1)
    b.inputs["Roughness"].default_value = 0.55
    floor.data.materials.append(m)

    bpy.ops.mesh.primitive_uv_sphere_add(radius=0.9, location=(0, 0, 0.3),
                                        segments=64, ring_count=32)
    bpy.ops.object.shade_smooth()
    sph = bpy.context.object
    sm = bpy.data.materials.new("skin")
    sb = principled(sm)
    sb.inputs["Base Color"].default_value = (0.85, 0.62, 0.50, 1)
    sb.inputs["Roughness"].default_value = 0.42
    # 4.x 的 SSS 输入名做过重命名，逐个试
    for name, val in (("Subsurface Weight", 0.35), ("Subsurface", 0.35)):
        if name in sb.inputs:
            sb.inputs[name].default_value = val
            break
    if "Subsurface Radius" in sb.inputs:
        sb.inputs["Subsurface Radius"].default_value = (1.0, 0.35, 0.2)
    sph.data.materials.append(sm)

    bpy.ops.object.light_add(type="AREA", location=(3.5, -3.0, 4.5))
    kl = bpy.context.object
    kl.data.energy = 1200
    kl.data.size = 2.0
    kl.rotation_euler = (math.radians(40), 0, math.radians(50))

    bpy.ops.object.camera_add(location=(0, -6.5, 1.4),
                              rotation=(math.radians(80), 0, 0))
    cam = bpy.context.object
    cam.data.lens = 50
    cam.data.dof.use_dof = True
    cam.data.dof.aperture_fstop = 1.4
    cam.data.dof.focus_distance = 6.5
    sc.camera = cam

    world = bpy.data.worlds.new("w")
    world.use_nodes = True
    bg = next((n for n in world.node_tree.nodes if n.type == "BACKGROUND"), None)
    if bg is not None:
        bg.inputs["Color"].default_value = (0.4, 0.5, 0.6, 1)
        bg.inputs["Strength"].default_value = 0.6
    sc.world = world

    sc.render.resolution_x = 1440
    sc.render.resolution_y = 1080
    sc.render.resolution_percentage = 100
    sc.render.image_settings.file_format = "PNG"
    return sc


def bench_cycles(sc):
    sc.render.engine = "CYCLES"
    prefs = bpy.context.preferences.addons["cycles"].preferences
    try:
        prefs.compute_device_type = "OPTIX"
        prefs.get_devices()
        for d in prefs.devices:
            d.use = True
        log(f"optix devices={[d.name for d in prefs.devices if d.use]}")
    except Exception as e:  # noqa: BLE001
        log(f"optix 设置失败 {e}")
    sc.cycles.device = "GPU"
    sc.cycles.use_denoising = True
    try:
        sc.cycles.denoiser = "OPTIX"
    except Exception as e:  # noqa: BLE001
        log(f"denoiser {e}")
    sc.cycles.max_bounces = 6
    sc.cycles.diffuse_bounces = 3
    sc.cycles.glossy_bounces = 3

    for samples in (32, 64, 128):
        sc.cycles.samples = samples
        sc.render.filepath = f"D:/AI/dabai/data/motion_out/bench/cyc_s{samples}.png"
        t = time.time()
        bpy.ops.render.render(write_still=True)
        log(f"CYCLES samples={samples} {time.time() - t:.2f}s")


def bench_eevee(sc):
    sc.render.engine = "BLENDER_EEVEE_NEXT"
    sc.eevee.taa_render_samples = 64
    for attr, val in (("use_raytracing", True), ("use_shadows", True),
                      ("use_volumetric_shadows", True)):
        try:
            setattr(sc.eevee, attr, val)
        except Exception as e:  # noqa: BLE001
            log(f"eevee {attr} {e}")
    sc.render.filepath = "D:/AI/dabai/data/motion_out/bench/eevee_rt.png"
    t = time.time()
    bpy.ops.render.render(write_still=True)
    log(f"EEVEE_NEXT+RT samples=64 {time.time() - t:.2f}s")

    sc.eevee.taa_render_samples = 16
    sc.render.filepath = "D:/AI/dabai/data/motion_out/bench/eevee_rt16.png"
    t = time.time()
    bpy.ops.render.render(write_still=True)
    log(f"EEVEE_NEXT+RT samples=16 {time.time() - t:.2f}s")


def main():
    os.makedirs("D:/AI/dabai/data/motion_out/bench", exist_ok=True)
    sc = build_scene()
    bench_eevee(sc)
    bench_eevee(sc)  # 第二遍才是稳定值
    bench_cycles(sc)
    sc.cycles.samples = 64
    sc.render.filepath = "D:/AI/dabai/data/motion_out/bench/cyc_warm2.png"
    t = time.time()
    bpy.ops.render.render(write_still=True)
    log(f"CYCLES samples=64 二遍 {time.time() - t:.2f}s")


if __name__ == "__main__":
    main()
