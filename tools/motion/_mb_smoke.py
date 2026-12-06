"""MB-Lab 冒烟测试：确认能生成人体，并打印可用的模板/属性。"""
import sys

import addon_utils
import bpy

sys.path.insert(0, r"D:\blender\4.5\scripts\addons")
addon_utils.enable("MB_Lab", default_set=False, persistent=True)

scn = bpy.context.scene
props = scn.bl_rna.properties
for pn in ("mblab_template_name", "mblab_random_engine"):
    if pn in props:
        print(f"[P] {pn}", [i.identifier for i in props[pn].enum_items])

scn.mblab_character_name = "mb_test"
try:
    print("[R]", bpy.ops.mbast.character_generator())
except Exception as exc:
    print("[ERR]", type(exc).__name__, exc)

for o in bpy.data.objects:
    n = len(o.data.vertices) if hasattr(o.data, "vertices") else 0
    print(f"[O] {o.name} {o.type} v={n}")

bpy.ops.wm.save_as_mainfile(filepath=r"D:\AI\dabai\data\motion_assets\mb_test.blend")
print("[S] saved")
