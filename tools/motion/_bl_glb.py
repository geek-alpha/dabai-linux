"""glTF 资产体检：导入 glb，报告骨骼/动画/材质，并渲一张对比图。

用法:
  blender -b -P tools/motion/_bl_glb.py -- --files a.glb,b.glb --out data/motion_out/glbcheck
"""
import bpy, sys, os, math, json, argparse
from mathutils import Vector

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def parse():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    p = argparse.ArgumentParser()
    p.add_argument("--files", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--samples", type=int, default=32)
    p.add_argument("--res", default="1600x900")
    return p.parse_args(argv)


def inspect(objs):
    info = {"meshes": 0, "verts": 0, "tris": 0, "armatures": 0, "bones": 0,
            "materials": set(), "actions": [], "shapekeys": 0}
    for o in objs:
        if o.type == "MESH":
            info["meshes"] += 1
            info["verts"] += len(o.data.vertices)
            o.data.calc_loop_triangles()
            info["tris"] += len(o.data.loop_triangles)
            for m in o.data.materials:
                if m:
                    info["materials"].add(m.name)
            if o.data.shape_keys:
                info["shapekeys"] += len(o.data.shape_keys.key_blocks) - 1
        elif o.type == "ARMATURE":
            info["armatures"] += 1
            info["bones"] += len(o.data.bones)
    info["materials"] = sorted(info["materials"])
    return info


def bbox(objs):
    lo = Vector((1e9, 1e9, 1e9))
    hi = Vector((-1e9, -1e9, -1e9))
    for o in objs:
        if o.type != "MESH":
            continue
        for c in o.bound_box:
            w = o.matrix_world @ Vector(c)
            lo = Vector((min(lo[i], w[i]) for i in range(3)))
            hi = Vector((max(hi[i], w[i]) for i in range(3)))
    return lo, hi


def setup_scene(res):
    sc = bpy.context.scene
    sc.render.engine = "BLENDER_EEVEE_NEXT"
    sc.eevee.taa_render_samples = 32
    try:
        sc.eevee.use_raytracing = True
    except Exception:
        pass
    w, h = (int(x) for x in res.split("x"))
    sc.render.resolution_x, sc.render.resolution_y = w, h
    sc.render.film_transparent = False
    sc.view_settings.view_transform = "AgX"
    world = bpy.data.worlds.new("W")
    world.use_nodes = True
    nt = world.node_tree
    bg = next((n for n in nt.nodes if n.type == "BACKGROUND"), None)
    if bg is None:
        bg = nt.nodes.new("ShaderNodeBackground")
        outn = next((n for n in nt.nodes if n.type == "OUTPUT_WORLD"), None) or nt.nodes.new("ShaderNodeOutputWorld")
        nt.links.new(bg.outputs[0], outn.inputs[0])
    bg.inputs[0].default_value = (0.05, 0.055, 0.07, 1)
    bg.inputs[1].default_value = 1.0
    sc.world = world
    # 地面
    bpy.ops.mesh.primitive_plane_add(size=40, location=(0, 0, 0))
    gm = bpy.data.materials.new("ground")
    gm.use_nodes = True
    b = next((n for n in gm.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if b is None:
        b = gm.node_tree.nodes.new("ShaderNodeBsdfPrincipled")
        outn = next((n for n in gm.node_tree.nodes if n.type == "OUTPUT_MATERIAL"), None)
        if outn is None:
            outn = gm.node_tree.nodes.new("ShaderNodeOutputMaterial")
        gm.node_tree.links.new(b.outputs[0], outn.inputs[0])
    b.inputs["Base Color"].default_value = (0.18, 0.18, 0.19, 1)
    b.inputs["Roughness"].default_value = 0.65
    bpy.context.object.data.materials.append(gm)
    # 三点光
    for name, loc, energy, size, color in [
        ("key", (2.6, -3.2, 3.4), 900, 2.2, (1.0, 0.96, 0.9)),
        ("fill", (-3.2, -1.8, 2.0), 320, 3.0, (0.8, 0.86, 1.0)),
        ("rim", (-1.2, 3.4, 3.0), 700, 1.8, (1.0, 0.93, 0.85)),
    ]:
        ld = bpy.data.lights.new(name, "AREA")
        ld.energy = energy
        ld.size = size
        ld.color = color
        lo = bpy.data.objects.new(name, ld)
        lo.location = loc
        d = Vector((0, 0, 1.0)) - Vector(loc)
        lo.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()
        bpy.context.collection.objects.link(lo)


def main():
    a = parse()
    files = [f.strip() for f in a.files.split(",") if f.strip()]
    out = a.out if os.path.isabs(a.out) else os.path.join(ROOT, a.out)
    os.makedirs(out, exist_ok=True)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    setup_scene(a.res)

    report = []
    slot = 0.0
    for path in files:
        if not os.path.isabs(path):
            path = os.path.join(ROOT, path)
        name = os.path.splitext(os.path.basename(path))[0]
        before = set(bpy.data.objects)
        bpy.ops.import_scene.gltf(filepath=path)
        new = [o for o in bpy.data.objects if o not in before]
        info = inspect(new)
        info["file"] = os.path.basename(path)
        info["bytes"] = os.path.getsize(path)
        info["actions"] = sorted(x.name for x in bpy.data.actions)
        lo, hi = bbox(new)
        info["size"] = [round(v, 3) for v in (hi - lo)]
        info["zmin"] = round(lo.z, 3)
        report.append(info)
        # 并排摆开：按宽度均分
        width = max((hi - lo).x, (hi - lo).y, 0.6)
        for o in new:
            if o.parent is None:
                o.location.x += slot
        slot += width * 1.9
        print(f"[glb] {name}: tris={info['tris']} bones={info['bones']} "
              f"mats={len(info['materials'])} actions={info['actions']} size={info['size']}")

    # 相机按全场真实 bbox 自动取景（摆位后 bbox 会变，必须重算）
    allm = [o for o in bpy.data.objects if o.type == "MESH" and o.name != "Plane"]
    lo, hi = bbox(allm)
    cx = (lo.x + hi.x) / 2
    cz = (lo.z + hi.z) / 2
    span = max(hi.x - lo.x, (hi.z - lo.z) * (16 / 9), 1.0)
    cam_d = bpy.data.cameras.new("cam")
    cam_d.lens = 55
    cam = bpy.data.objects.new("cam", cam_d)
    bpy.context.collection.objects.link(cam)
    cam.location = (cx, lo.y - span * 1.05, cz + span * 0.10)
    target = Vector((cx, (lo.y + hi.y) / 2, cz))
    cam.rotation_euler = (target - cam.location).to_track_quat("-Z", "Y").to_euler()
    bpy.context.scene.camera = cam
    bpy.context.scene.render.filepath = os.path.join(out, "glb_compare.png")
    bpy.context.scene.render.image_settings.file_format = "PNG"
    bpy.ops.render.render(write_still=True)
    with open(os.path.join(out, "report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print("[glb] DONE " + os.path.join(out, "glb_compare.png"))


main()
