"""用现成 glb 角色（RobotExpressive）渲测试镜头，验证资产质量与动画驱动。

用法:
  blender -b -P tools/motion/_bl_robot.py -- --act 0 --frames 1-120
  blender -b -P tools/motion/_bl_robot.py -- --act 0 --stills 1,40,80
"""
import bpy
import sys
import os
import argparse
import math
from mathutils import Vector

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ASSET = os.path.join(ROOT, "data", "motion_assets", "RobotExpressive.glb")


def parse():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    p = argparse.ArgumentParser()
    p.add_argument("--act", default="0")
    p.add_argument("--frames", default="")
    p.add_argument("--stills", default="")
    p.add_argument("--samples", type=int, default=32)
    p.add_argument("--pct", type=int, default=100)
    p.add_argument("--out", default="data/motion_out/robot")
    return p.parse_args(argv)


def principled(mat):
    return next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)


def mat_new(name, color, rough=0.5, metal=0.0):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    b = principled(m)
    b.inputs["Base Color"].default_value = (*color, 1)
    b.inputs["Roughness"].default_value = rough
    b.inputs["Metallic"].default_value = metal
    return m


def setup_world(sc):
    w = bpy.data.worlds.new("W")
    w.use_nodes = True
    nt = w.node_tree
    bg = next((n for n in nt.nodes if n.type == "BACKGROUND"), None)
    if bg is None:
        bg = nt.nodes.new("ShaderNodeBackground")
        out = next((n for n in nt.nodes if n.type == "OUTPUT_WORLD"), None) or nt.nodes.new("ShaderNodeOutputWorld")
        nt.links.new(bg.outputs[0], out.inputs[0])
    bg.inputs[0].default_value = (0.055, 0.062, 0.085, 1)
    bg.inputs[1].default_value = 1.0
    sc.world = w


def setup_render(sc, args):
    sc.render.engine = "BLENDER_EEVEE_NEXT"
    sc.eevee.taa_render_samples = args.samples
    try:
        sc.eevee.use_raytracing = True
    except Exception:
        pass
    sc.render.resolution_x = 1920
    sc.render.resolution_y = 1080
    sc.render.resolution_percentage = args.pct
    sc.render.fps = 24
    sc.view_settings.view_transform = "AgX"
    sc.render.image_settings.file_format = "JPEG"
    sc.render.image_settings.quality = 92


def build_street():
    """湿石板路 + 路缘 + 一盏路灯。全部低面数，靠材质和光说话。"""
    bpy.ops.mesh.primitive_plane_add(size=60, location=(0, 0, 0))
    road = bpy.context.object
    road.name = "road"
    road.data.materials.append(mat_new("road", (0.045, 0.048, 0.055), rough=0.16, metal=0.0))
    # 砖缝：用细分平面太贵，改成几条横线凹槽的错觉——直接叠一层细长条
    for i in range(-8, 9):
        bpy.ops.mesh.primitive_cube_add(size=1, location=(0, i * 1.1, 0.005))
        c = bpy.context.object
        c.scale = (18, 0.022, 0.003)
        c.data.materials.append(mat_new(f"seam{i}", (0.032, 0.034, 0.042), rough=0.42))
    # 路缘墙
    bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 7.5, 0.22))
    k = bpy.context.object
    k.scale = (18, 0.35, 0.22)
    k.data.materials.append(mat_new("kerb", (0.09, 0.088, 0.085), rough=0.75))
    return road


def build_lamp(loc=(-4.6, 2.4, 0)):
    """路灯：杆 + 灯头 + 实际发光的点光源 + 地面光斑由点光本身产生。"""
    x, y, z = loc
    bpy.ops.mesh.primitive_cylinder_add(radius=0.055, depth=4.2, location=(x, y, z + 2.1))
    pole = bpy.context.object
    pole.data.materials.append(mat_new("pole", (0.08, 0.085, 0.09), rough=0.35, metal=0.85))
    bpy.ops.mesh.primitive_cube_add(size=1, location=(x, y - 0.28, z + 4.2))
    head = bpy.context.object
    head.scale = (0.16, 0.42, 0.1)
    head.data.materials.append(mat_new("head", (0.1, 0.1, 0.11), rough=0.3, metal=0.8))
    # 灯泡
    bpy.ops.mesh.primitive_uv_sphere_add(radius=0.11, location=(x, y - 0.3, z + 4.08))
    bulb = bpy.context.object
    bm = bpy.data.materials.new("bulb")
    bm.use_nodes = True
    nb = bm.node_tree.nodes
    for n in list(nb):
        if n.type != "OUTPUT_MATERIAL":
            nb.remove(n)
    out = next(n for n in nb if n.type == "OUTPUT_MATERIAL")
    em = nb.new("ShaderNodeEmission")
    em.inputs[0].default_value = (1.0, 0.78, 0.45, 1)
    em.inputs[1].default_value = 22.0
    bm.node_tree.links.new(em.outputs[0], out.inputs[0])
    bulb.data.materials.append(bm)
    # 实际照明
    ld = bpy.data.lights.new("streetlight", "POINT")
    ld.energy = 650
    ld.color = (1.0, 0.80, 0.52)
    ld.shadow_soft_size = 0.35
    lo = bpy.data.objects.new("streetlight", ld)
    lo.location = (x, y - 0.3, z + 3.95)
    bpy.context.collection.objects.link(lo)
    return lo


def build_rain(count=1100, radius=8.0):
    """雨：用一个 instanced 细长立方体阵列，配合 EEVEE 会出运动感；静态帧靠拉长条。"""
    bpy.ops.mesh.primitive_cube_add(size=1)
    proto = bpy.context.object
    proto.scale = (0.004, 0.004, 0.11)
    proto.data.materials.append(mat_new("rain", (0.62, 0.68, 0.8), rough=0.1))
    import random
    random.seed(7)
    for i in range(count):
        o = proto.copy()
        a = random.uniform(0, math.tau)
        r = radius * math.sqrt(random.uniform(0, 1))
        o.location = (math.cos(a) * r, math.sin(a) * r * 0.85 + 1.0, random.uniform(0.1, 5.2))
        o.rotation_euler = (math.radians(6), math.radians(2), random.uniform(0, 3))
        bpy.context.collection.objects.link(o)
    proto.hide_render = True
    proto.hide_viewport = True


def build_rim():
    """靠背景的一盏硬边缘光，把角色轮廓从暗背景里剔出来。"""
    ld = bpy.data.lights.new("rim", "AREA")
    ld.energy = 420
    ld.size = 0.9
    ld.color = (0.62, 0.76, 1.0)
    lo = bpy.data.objects.new("rim", ld)
    lo.location = (-3.4, 3.4, 2.3)
    lo.rotation_euler = (Vector((-2.2, 1.6, 0.6)) - Vector(lo.location)).to_track_quat("-Z", "Y").to_euler()
    bpy.context.collection.objects.link(lo)
    return lo


def import_robot():
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=ASSET)
    new = [o for o in bpy.data.objects if o not in before]
    arm = next((o for o in new if o.type == "ARMATURE"), None)
    if arm is None:
        raise RuntimeError("没找到骨骼")
    return new, arm


def pick_action(arm, want):
    acts = [a for a in bpy.data.actions if a.name.startswith(want)]
    if not acts:
        return None
    acts.sort(key=lambda a: len(a.name))
    return acts[0]


def set_action(arm, action, loop=True):
    if arm.animation_data is None:
        arm.animation_data_create()
    ad = arm.animation_data
    # glTF 导入会自建 14 条 NLA 轨道，它们会盖住主动作——必须清掉
    for t in list(ad.nla_tracks):
        ad.nla_tracks.remove(t)
    ad.action = action
    try:
        slots = action.slots
        if slots:
            ad.action_slot = slots[0]
    except Exception:
        pass
    if loop:
        for fc in action.fcurves:
            if not any(m.type == "CYCLES" for m in fc.modifiers):
                fc.modifiers.new("CYCLES")
    return action.frame_range


def main():
    args = parse()
    out = args.out if os.path.isabs(args.out) else os.path.join(ROOT, args.out)
    os.makedirs(out, exist_ok=True)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene
    setup_world(sc)
    setup_render(sc, args)
    build_street()
    build_lamp()
    build_rain()
    build_rim()
    new, arm = import_robot()

    # 机器人放到路上，朝镜头右侧走
    root = next((o for o in new if o.parent is None), arm)
    lo = Vector((1e9,) * 3)
    hi = Vector((-1e9,) * 3)
    for o in new:
        if o.type == "MESH":
            for c in o.bound_box:
                w = o.matrix_world @ Vector(c)
                lo = Vector((min(lo[i], w[i]) for i in range(3)))
                hi = Vector((max(hi[i], w[i]) for i in range(3)))
    print(f"[robot] bbox size={[round(v,3) for v in (hi-lo)]} zmin={round(lo.z,3)}")
    s = 1.05 / max((hi - lo).z, 0.001)  # 缩到约 1.05m 高的小机器人
    for o in new:
        if o.parent is None:
            o.scale = (s, s, s)
    bpy.context.view_layer.update()
    for o in new:
        if o.parent is None:
            o.location = (-2.6, 1.6, 0.0 - lo.z * s)

    walk = pick_action(arm, "Walk") or pick_action(arm, "Walking")
    idle = pick_action(arm, "Idle")
    print(f"[robot] actions={[a.name for a in bpy.data.actions]}")
    fr = set_action(arm, walk) if walk else (1, 1)
    print(f"[robot] walk={walk.name if walk else None} range={fr}")

    if args.stills:
        frames = [int(x) for x in args.stills.split(",")]
    else:
        a, b = (int(x) for x in args.frames.split("-"))
        frames = list(range(a, b + 1))
    sc.frame_start, sc.frame_end = frames[0], frames[-1]

    # 相机：低机位 35mm，轻微仰角，景深压在机器人上
    cam_d = bpy.data.cameras.new("cam")
    cam_d.lens = 42
    cam_d.dof.use_dof = True
    cam_d.dof.aperture_fstop = 2.0
    cam = bpy.data.objects.new("cam", cam_d)
    bpy.context.collection.objects.link(cam)
    cam.location = (0.15, -1.95, 0.52)
    focus = bpy.data.objects.new("focus", None)
    bpy.context.collection.objects.link(focus)
    focus.location = (-2.0, 1.6, 0.55)
    cam_d.dof.focus_object = focus
    cam.rotation_euler = (Vector((-2.0, 1.6, 0.58)) - Vector(cam.location)).to_track_quat("-Z", "Y").to_euler()
    sc.camera = cam

    t0 = __import__("time").time()
    for i, f in enumerate(frames):
        sc.frame_set(f)
        sc.render.filepath = os.path.join(out, f"f{f:05d}.jpg")
        bpy.ops.render.render(write_still=True)
        if i % 10 == 0:
            print(f"[robot] {i+1}/{len(frames)} frame={f} {__import__('time').time()-t0:.1f}s")
    print(f"[robot] DONE {len(frames)} frames in {__import__('time').time()-t0:.1f}s -> {out}")


main()
