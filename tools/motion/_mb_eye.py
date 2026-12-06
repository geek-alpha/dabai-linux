"""诊断 MB-Lab 眼球材质：为什么渲出来是荧光青。"""
import sys

import addon_utils
import bpy

sys.path.insert(0, r"D:\blender\4.5\scripts\addons")
MB = addon_utils.enable("MB_Lab", default_set=False, persistent=True)
scn = bpy.context.scene
for _o in list(bpy.data.objects):
    if _o.name in ("Cube", "Light", "Camera"):
        bpy.data.objects.remove(_o, do_unlink=True)
scn.mblab_use_cycles = False
scn.mblab_use_eevee = False
scn.mblab_use_lamps = False
scn.mblab_character_name = "m_as01"
MB.algorithms.remove_censors = lambda: None
MB.start_lab_session()

for want in ("MBlab_human_eyes", "MBLab_Iris_V4", "MBlab_cornea", "MBlab_pupil"):
    m = bpy.data.materials.get(want)
    if not m:
        print(f"[MISS] {want}")
        continue
    print(f"[M] {want} nodes={len(m.node_tree.nodes)}")
    for n in m.node_tree.nodes:
        if n.type == "BSDF_PRINCIPLED":
            for k in ("Base Color", "Emission Color", "Emission Strength",
                      "Alpha", "Roughness", "Metallic", "Transmission Weight"):
                if k in n.inputs:
                    v = n.inputs[k].default_value
                    try:
                        v = tuple(round(float(x), 3) for x in v)
                    except TypeError:
                        v = round(float(v), 3)
                    print(f"    {k} = {v} linked={n.inputs[k].is_linked}")
        elif n.type in ("TEX_IMAGE", "RGB", "VALTORGB"):
            print(f"    node {n.type} {getattr(n, 'name', '')}")
