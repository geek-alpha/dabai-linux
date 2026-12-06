#!/usr/bin/env python3
"""Blender headless 冒烟：建最小场景，按指定引擎渲一帧，打印耗时。

用法：
  blender -b -P tools/motion/_bl_smoke.py -- --engine eevee --out a.png
  blender -b -P tools/motion/_bl_smoke.py -- --engine cycles --out b.png --samples 64
"""
import sys
import time

import bpy


def argval(name, default=None):
    argv = sys.argv
    if "--" in argv:
        argv = argv[argv.index("--") + 1:]
    else:
        argv = []
    if name in argv:
        i = argv.index(name)
        if i + 1 < len(argv):
            return argv[i + 1]
    return default


def clear():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def principled(mat):
    for n in mat.node_tree.nodes:
        if n.type == "BSDF_PRINCIPLED":
            return n
    raise RuntimeError("材质里没有 Principled BSDF 节点")


def build():
    scene = bpy.context.scene
    scene.render.resolution_x = 1920
    scene.render.resolution_y = 1080
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"

    bpy.ops.mesh.primitive_uv_sphere_add(radius=1.0, location=(0, 0, 1.0))
    ball = bpy.context.active_object
    ball.name = "SmokeBall"
    bpy.ops.object.shade_smooth()
    mat = bpy.data.materials.new("BallMat")
    mat.use_nodes = True
    bsdf = principled(mat)
    bsdf.inputs["Base Color"].default_value = (0.05, 0.35, 0.85, 1.0)
    bsdf.inputs["Roughness"].default_value = 0.25
    ball.data.materials.append(mat)

    bpy.ops.mesh.primitive_plane_add(size=20, location=(0, 0, 0))
    floor = bpy.context.active_object
    fmat = bpy.data.materials.new("FloorMat")
    fmat.use_nodes = True
    principled(fmat).inputs["Roughness"].default_value = 0.5
    floor.data.materials.append(fmat)

    bpy.ops.object.light_add(type="AREA", location=(4, -4, 6))
    key = bpy.context.active_object
    key.data.energy = 1500
    key.data.size = 5
    bpy.ops.object.light_add(type="AREA", location=(-5, -2, 3))
    fill = bpy.context.active_object
    fill.data.energy = 400
    fill.data.size = 6

    bpy.ops.object.camera_add(location=(6, -7, 4))
    cam = bpy.context.active_object
    cam.rotation_euler = (1.15, 0, 0.72)
    scene.camera = cam

    world = bpy.data.worlds.new("W")
    world.use_nodes = True
    bg = next(n for n in world.node_tree.nodes if n.type == "BACKGROUND")
    bg.inputs[0].default_value = (0.02, 0.02, 0.03, 1)
    scene.world = world


def setup_engine(engine, samples):
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_EEVEE_NEXT" if engine == "eevee" else "CYCLES"
    if engine == "eevee":
        scene.eevee.taa_render_samples = int(samples)
        for attr, val in (("use_raytracing", True), ("use_shadows", True)):
            if hasattr(scene.eevee, attr):
                setattr(scene.eevee, attr, val)
        return
    prefs = bpy.context.preferences.addons["cycles"].preferences
    prefs.compute_device_type = "OPTIX"
    prefs.refresh_devices()
    devs = [d.name for d in prefs.devices if d.type != "CPU"]
    for d in prefs.devices:
        d.use = d.type != "CPU"
    scene.cycles.device = "GPU"
    scene.cycles.samples = int(samples)
    scene.cycles.use_denoising = True
    print(f"[smoke] gpu devices = {devs}")


def main():
    engine = argval("--engine", "eevee")
    out = argval("--out", "smoke.png")
    samples = argval("--samples", "32")

    clear()
    build()
    setup_engine(engine, samples)
    bpy.context.scene.render.filepath = out

    frames = int(argval("--frames", "1"))
    ball = bpy.data.objects["SmokeBall"]
    t0 = time.perf_counter()
    if frames > 1:
        for i in range(frames):
            ball.location.z = 1.0 + 0.5 * (i / max(1, frames - 1))
            bpy.context.scene.frame_set(i + 1)
            bpy.context.scene.render.filepath = out.replace(".png", f"_{i:04d}.png")
            bpy.ops.render.render(write_still=True)
        dt = time.perf_counter() - t0
        print(f"[smoke] engine={engine} samples={samples} frames={frames} "
              f"total={dt:.2f}s per_frame={dt / frames:.3f}s out={out}")
        return

    bpy.ops.render.render(write_still=True)
    dt = time.perf_counter() - t0
    print(f"[smoke] engine={engine} samples={samples} frame_time={dt:.3f}s out={out}")


main()
