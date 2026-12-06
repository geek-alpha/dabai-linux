"""探测 MB-Lab 服装 blend 的结构：对象、顶点组、材质、包围盒。"""
import bpy

for o in bpy.data.objects:
    if o.type != "MESH":
        print(f"[O] {o.name:30s} {o.type}")
        continue
    vg = [g.name for g in o.vertex_groups]
    zs = [(o.matrix_world @ v.co).z for v in o.data.vertices]
    print(f"[O] {o.name:30s} MESH v={len(o.data.vertices):6d} vg={len(vg)} "
          f"z={min(zs):.3f}..{max(zs):.3f}")
    print(f"    MAT {[m.name if m else None for m in o.data.materials]}")
    print(f"    VG {vg[:12]}")
    print(f"    MOD {[(m.type, m.name) for m in o.modifiers]}")
    print(f"    PARENT {o.parent.name if o.parent else None}")
print("[ARM]", [(o.name, len(o.data.bones)) for o in bpy.data.objects if o.type == "ARMATURE"])
print("[MATS]", [m.name for m in bpy.data.materials])

# 后缀是 blank 骨架？看 mblab 相关属性
print("[SCN]", [(k, getattr(bpy.context.scene, k)) for k in dir(bpy.context.scene)
                if k.startswith("mblab")][:20])
