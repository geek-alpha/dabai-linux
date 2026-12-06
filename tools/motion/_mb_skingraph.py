"""打印皮肤材质节点图，决定怎么换 shader。"""
import bpy

for name in ("MBLab_skin3", "tactical_top"):
    m = bpy.data.materials.get(name)
    if not m:
        print("[MISS]", name)
        continue
    nt = m.node_tree
    print(f"[{name}] nodes={len(nt.nodes)}")
    for n in nt.nodes:
        extra = ""
        if n.type == "TEX_IMAGE" and n.image:
            extra = f" img={n.image.name} {n.image.size[0]}x{n.image.size[1]}"
        print(f"   {n.type:22s} {n.name:28s}{extra}")
    out = next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL"), None)
    if out and out.inputs["Surface"].is_linked:
        src = out.inputs["Surface"].links[0].from_node
        print(f"   SURFACE <- {src.type} {src.name}")
        for inp in src.inputs:
            if inp.is_linked:
                f = inp.links[0].from_node
                print(f"      {inp.name:22s} <- {f.type} {f.name}")
