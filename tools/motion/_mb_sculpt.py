"""卡通化造型雕刻：头身比 7.7 → 5.1，脖子加粗，实测五官锚点导出 json。

用法：blender -b data/motion_assets/mb_male_dress.blend -P tools/motion/_mb_sculpt.py
"""
import json

import bpy
from mathutils import Vector

ROOT = r"D:\AI\dabai"
BLEND_OUT = ROOT + r"\data\motion_assets\mb_male_cartoon.blend"
ANCHOR = ROOT + r"\data\motion_assets\mb_anchors.json"

S_HEAD = 1.62                        # 头放大倍率
PIVOT = Vector((0.0, -0.044, 1.598))  # 颈顶（head 骨骼根），放大轴心
NECK_S = 1.20                        # 脖子加粗倍率

body = next(o for o in bpy.data.objects if o.type == "MESH" and o.name.startswith("m_as"))
mw = body.matrix_world
mwi = mw.inverted()
me = body.data
GI_HEAD = body.vertex_groups["head"].index
GI_NECK = body.vertex_groups["neck"].index


def wof(v, gi):
    for ge in v.groups:
        if ge.group == gi:
            return ge.weight
    return 0.0


def smoothstep(t):
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def measure(tag):
    """实测头部锚点：头顶/下巴/头高/半宽/眼中心/额头前缘/鼻尖。"""
    hv = [v.index for v in me.vertices if wof(v, GI_HEAD) > 0.5]
    w = [mw @ me.vertices[i].co for i in hv]
    top, bot = max(p.z for p in w), min(p.z for p in w)
    h = top - bot
    band = [p for p in w if top - 0.60 * h <= p.z <= top - 0.20 * h]
    hw = max(abs(p.x) for p in band)
    band2 = [p for p in w if top - 0.60 * h <= p.z <= top - 0.35 * h]
    yfront = min(p.y for p in band2)

    EYE_IDX = {2, 3, 4, 5}
    ev = {v for p in me.polygons if p.material_index in EYE_IDX for v in p.vertices}
    ec = {}
    for tagx, sl in (("L", [i for i in ev if (mw @ me.vertices[i].co).x > 0]),
                     ("R", [i for i in ev if (mw @ me.vertices[i].co).x <= 0])):
        if not sl:
            continue
        c = Vector((0, 0, 0))
        for i in sl:
            c += mw @ me.vertices[i].co
        ec[tagx] = c / len(sl)
    eye = (ec["L"] + ec["R"]) / 2 if len(ec) == 2 else Vector((0, 0, 0))
    er = (max((mw @ me.vertices[i].co).x for i in ev)
          - min((mw @ me.vertices[i].co).x for i in ev)) / 2 / 2

    hv_all = [i for i in hv if 1.55 < (mw @ me.vertices[i].co).z < 1.70] if tag == "old" else hv
    tip_i = min(hv_all, key=lambda i: (mw @ me.vertices[i].co).y)
    tip = mw @ me.vertices[tip_i].co

    d = dict(top=round(top, 5), bot=round(bot, 5), h=round(h, 5), halfw=round(hw, 5),
             yfront=round(yfront, 5), eye=[round(x, 5) for x in eye],
             eye_r=round(er, 5), nose=[round(x, 5) for x in tip],
             head_verts=len(hv))
    print(f"[MEAS:{tag}]", d)
    return d


old = measure("old")

# ---- 1. 头放大（按 head 权重平滑过渡，脖子处渐变不断裂）----
n = 0
for v in me.vertices:
    wh = wof(v, GI_HEAD)
    if wh <= 0.001:
        continue
    s = 1.0 + (S_HEAD - 1.0) * smoothstep(wh)
    v.co = mwi @ (PIVOT + (mw @ v.co - PIVOT) * s)
    n += 1
print(f"[HEADSCALE] S={S_HEAD} moved={n}")

# ---- 2. 脖子加粗（头变大后不显细，靠头端加粗更多）----
necks = 0
for v in me.vertices:
    wn = wof(v, GI_NECK)
    if wn <= 0.02:
        continue
    p = mw @ v.co
    t = smoothstep((p.z - 1.430) / 0.170)
    s = 1.0 + (NECK_S - 1.0) * t * min(1.0, wn * 1.6)
    p.x *= s
    p.y = 0.008 + (p.y - 0.008) * s
    v.co = mwi @ p
    necks += 1
print(f"[NECK] x{ NECK_S } loose={necks}")

new = measure("new")

# 帽子/相机系数：从旧锚点反推原设计的相对比例，再套到新头上
A = dict(
    old=old, new=new,
    hat=dict(
        z_ratio=round((1.706 - old["top"]) / old["h"], 5),      # 帽口相对头顶
        rx_ratio=round(0.106 / old["halfw"], 5),                 # 帽冠 X 半径 / 头半宽
        ry_ratio=round(0.116 / old["yfront"] * old["yfront"] / old["halfw"], 5),
        rz_ratio=round(0.086 / old["h"], 5),
    ),
)
A["hat"]["ry_ratio"] = round(0.116 / old["halfw"], 5)
print("[ANCHOR]", json.dumps(A, ensure_ascii=False))
with open(ANCHOR, "w", encoding="utf-8") as f:
    json.dump(A, f, ensure_ascii=False, indent=2)

bpy.ops.wm.save_as_mainfile(filepath=BLEND_OUT)
print("[SAVE]", BLEND_OUT)
print("[DONE]")
