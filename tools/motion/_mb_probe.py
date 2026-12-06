"""探测 MB-Lab 生成结果：对象清单、材质、顶点组、uv。"""
import bpy

for o in sorted(bpy.data.objects, key=lambda x: (x.type, x.name)):
    if o.type != "MESH":
        print(f"[O] {o.name:28s} {o.type} mods={[m.type for m in o.modifiers]}")
        continue
    vg = [g.name for g in o.vertex_groups]
    print(f"[O] {o.name:28s} MESH v={len(o.data.vertices):6d} vg={len(vg)} "
          f"uv={[u.name for u in o.data.uv_layers]} mat={[m.name for m in o.data.materials]}")
    if vg:
        print(f"    VG[:24] {vg[:24]}")
print("[ARMATURE]", [o.name for o in bpy.data.objects if o.type == "ARMATURE"])

for a in bpy.data.objects:
    if a.type == "ARMATURE":
        print(f"[BONES] {a.name} n={len(a.data.bones)}",
              [b.name for b in a.data.bones][:40])
