"""探测：Principled 插口真实名字 + 场景世界坐标边界。"""
import bpy

bpy.ops.wm.read_factory_settings(use_empty=True)
m = bpy.data.materials.new("t")
m.use_nodes = True
b = [n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED"][0]
print("[d] material:", m.name, "nodes:", [n.name for n in m.node_tree.nodes])
for i, s in enumerate(b.inputs):
    print(f"[d] in[{i}] name={s.name!r} type={s.type}")

w = bpy.data.worlds.new("W")
w.use_nodes = True
print("[d] world nodes:", [(n.name, n.type) for n in w.node_tree.nodes])
