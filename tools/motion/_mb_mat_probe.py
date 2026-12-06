"""探针：列出所有材质 + 眼球材质的节点结构，为卡通眼做材质改造做准备。"""
import bpy

body = next(o for o in bpy.data.objects if o.type == "MESH" and o.name.startswith("m_as"))
print("[MATS]", [(i, m.name) for i, m in enumerate(body.data.materials)])
for m in bpy.data.materials:
    if not m.use_nodes:
        continue
    if any(k in m.name.lower() for k in ("eye", "iris", "cornea", "sclera", "pupil")):
        print(f"[EYEMAT] {m.name}  nodes={[n.type for n in m.node_tree.nodes]}")
        b = next((n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if b:
            for k in ("Base Color", "Roughness", "Metallic", "Alpha", "Transmission Weight",
                      "IOR", "Specular IOR Level", "Coat Weight", "Emission Strength"):
                if k in b.inputs:
                    s = b.inputs[k]
                    print(f"[EYEMAT]   {k}: {s.default_value if not s.is_linked else 'LINKED <- ' + s.links[0].from_node.name}")
        for n in m.node_tree.nodes:
            if n.type == "TEX_IMAGE" and n.image:
                print(f"[EYEMAT]   tex {n.name} -> {n.image.name} {tuple(n.image.size)}")
hair = bpy.data.materials.get("hair")
if hair:
    b = next((n for n in hair.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    print("[HAIRMAT]", hair.name, "base=", tuple(round(x, 4) for x in b.inputs["Base Color"].default_value),
          "rough=", round(b.inputs["Roughness"].default_value, 3),
          "spec=", round(b.inputs["Specular IOR Level"].default_value, 3) if "Specular IOR Level" in b.inputs else "n/a")
o = bpy.data.objects.get("hair_cap")
if o:
    me = o.data
    print(f"[HAIR] verts={len(me.vertices)} polys={len(me.polygons)} mods={[m.type for m in o.modifiers]}")
    print(f"[HAIR] bbox z={min(v.co.z for v in me.vertices):.3f}..{max(v.co.z for v in me.vertices):.3f} "
          f"y={min(v.co.y for v in me.vertices):.3f}..{max(v.co.y for v in me.vertices):.3f} "
          f"x={min(v.co.x for v in me.vertices):.3f}..{max(v.co.x for v in me.vertices):.3f}")
print("[DONE]")
