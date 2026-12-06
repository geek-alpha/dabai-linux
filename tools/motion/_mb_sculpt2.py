"""卡通造型雕刻 2：头形圆化（宽/高≈1）、大开睑、缩鼻、缩嘴、婴儿肥。

输入 mb_male_cartoon.blend（头已放大 1.6），输出 mb_toon2.blend 并更新 mb_anchors.json。
用法：blender -b data/motion_assets/mb_male_cartoon.blend -P tools/motion/_mb_sculpt2.py
"""
import json

import bpy
from mathutils import Vector

ROOT = r"D:\AI\dabai"
OUT_BLEND = ROOT + r"\data\motion_assets\mb_toon2.blend"
ANCHOR = ROOT + r"\data\motion_assets\mb_anchors.json"

SX, SY, SZ = 1.18, 1.03, 0.94      # 头加宽 / 加深 / 压扁 → 圆头
ER_SCALE = 1.10                     # 球面必须与眼睑齐平，再大就穿出变成乒乓球
EYE_FWD = -0.008                    # 负数=后移；放大多少就要后移多少
LID_K = 0.10                        # 眼睑微开
NOSE_SHRINK = 0.46                  # 鼻区收缩比例
NOSE_R = (0.062, 0.068, 0.058)      # 鼻区椭球半径
MOUTH_X = 0.90                      # 嘴横向收窄

body = next(o for o in bpy.data.objects if o.type == "MESH" and o.name.startswith("m_as"))
mw = body.matrix_world
mwi = mw.inverted()
me = body.data
GI_HEAD = body.vertex_groups["head"].index
EYE_IDX = {2, 3, 4, 5}


def wof(v, gi):
    for ge in v.groups:
        if ge.group == gi:
            return ge.weight
    return 0.0


def ss(t):
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def snap(tag=""):
    hv = [v.index for v in me.vertices if wof(v, GI_HEAD) > 0.5]
    w = [mw @ me.vertices[i].co for i in hv]
    top, bot = max(p.z for p in w), min(p.z for p in w)
    h = top - bot
    band = [p for p in w if bot + 0.35 * h < p.z < bot + 0.80 * h]
    hw = max(abs(p.x) for p in band)
    d = dict(top=round(top, 5), bot=round(bot, 5), h=round(h, 5),
             ycen=round((min(p.y for p in w) + max(p.y for p in w)) / 2, 5),
             ymin=round(min(p.y for p in w), 5), ymax=round(max(p.y for p in w), 5),
             halfw=round(hw, 5), ratio=round(2 * hw / h, 4))
    print(f"[MEAS{tag}]", d)
    return d


HEAD_LIFT = 0.055                   # 头放大后直接坐在肩上，上移露出脖子

body_lift = 0
for v in me.vertices:
    wh = wof(v, GI_HEAD)
    if wh <= 0.001:
        continue
    p = mw @ v.co
    p.z += HEAD_LIFT * ss(min(1.0, wh * 1.4))
    v.co = mwi @ p
    body_lift += 1
print(f"[LIFT] {HEAD_LIFT} moved={body_lift}")

b0 = snap(":before")
ev = {v for p in me.polygons if p.material_index in EYE_IDX for v in p.vertices}

ec, er = {}, {}
for tag, sel in (("L", [i for i in ev if (mw @ me.vertices[i].co).x > 0]),
                 ("R", [i for i in ev if (mw @ me.vertices[i].co).x <= 0])):
    c = Vector((0, 0, 0))
    for i in sel:
        c += mw @ me.vertices[i].co
    c /= len(sel)
    ec[tag] = c
    er[tag] = max(((mw @ me.vertices[i].co) - c).length for i in sel)
print("[EYE]", {k: tuple(round(x, 4) for x in v) for k, v in ec.items()},
      {k: round(v, 4) for k, v in er.items()})

ZREF = b0["bot"] + b0["h"] * 0.55
YC = b0["ycen"]


def remap(p):
    """头形圆化映射；z 缩放按头顶权重衰减，下巴不动以免脖子断裂。"""
    t = (p.z - b0["bot"]) / b0["h"]
    fz = 1.0 + (SZ - 1.0) * ss(t)
    return Vector((p.x * SX, YC + (p.y - YC) * SY, ZREF + (p.z - ZREF) * fz))


# ---- 1. 整体重映射（眼球单独处理，别被压成椭球）----
n = 0
for v in me.vertices:
    if v.index in ev:
        continue
    wh = wof(v, GI_HEAD)
    if wh <= 0.001:
        continue
    f = ss(wh)
    p = mw @ v.co
    q = remap(p)
    v.co = mwi @ (p + (q - p) * f)
    n += 1
print(f"[REMAP] SX={SX} SY={SY} SZ={SZ} moved={n}")

# ---- 2. 眼球跟着移位并均匀放大，保持正圆 ----
newC = {}
for tag, C in ec.items():
    q = remap(C)
    newC[tag] = q
    for i in [i for i in ev if (("L" if (mw @ me.vertices[i].co).x > 0 else "R") == tag)]:
        v = me.vertices[i]
        p = mw @ v.co
        v.co = mwi @ (q + (p - C) * ER_SCALE + Vector((0, -EYE_FWD, 0)))
    print(f"[EYE:{tag}] c {tuple(round(x, 4) for x in C)} -> {tuple(round(x, 4) for x in q)} r={er[tag]:.4f}")

# ---- 3. 大开睑：眼睑皮肤沿垂直视线方向向外扩，露出更多眼白 ----
opened = 0
for v in me.vertices:
    if v.index in ev:
        continue
    if wof(v, GI_HEAD) <= 0.2:
        continue
    p = mw @ v.co
    for tag, C in newC.items():
        r = p - C
        rl = r.length
        R = er[tag] * ER_SCALE
        if rl < 0.80 * R or rl > 2.10 * R or r.y > 0.85 * R:
            continue
        rv = Vector((r.x, 0.0, r.z))
        if rv.length < 0.25 * R:
            continue          # 眼球正前方（眼裂开口本身），跳过
        k = pow(2.718281828, -((rl - R) / (0.55 * R)) ** 2)
        p = p + rv.normalized() * (LID_K * R * k)
        opened += 1
    v.co = mwi @ p
print(f"[LID] opened={opened}")

# ---- 4. 婴儿肥：颊部球状鼓出 ----
b1 = snap(":mid")
chk = 0
for v in me.vertices:
    if v.index in ev or wof(v, GI_HEAD) <= 0.2:
        continue
    p = mw @ v.co
    for cx in (0.098, -0.098):
        d = Vector((p.x - cx, (p.y + 0.205) * 0.75, p.z - (b1["bot"] + 0.28 * b1["h"]))).length / 0.098
        if d >= 1.0:
            continue
        k = (1.0 - d * d) ** 2
        p.x += (1 if p.x > 0 else -1) * 0.016 * k
        p.y -= 0.008 * k
        chk += 1
    v.co = mwi @ p
print(f"[CHEEK] touches={chk}")

# ---- 5. 鼻子收缩：向鼻根后方收（以鼻尖为中心收不动鼻尖，只会収尖）----
nose_i = min((i for i in range(len(me.vertices)) if wof(me.vertices[i], GI_HEAD) > 0.5),
             key=lambda i: (mw @ me.vertices[i].co).y)
N = mw @ me.vertices[nose_i].co
NC = N + Vector((0.0, NOSE_R[1] * 0.55, 0.0))     # 收缩中心：鼻根后方
print("[NOSE] tip", tuple(round(x, 4) for x in N))
ns = 0
for v in me.vertices:
    if v.index in ev or wof(v, GI_HEAD) <= 0.2:
        continue
    p = mw @ v.co
    d = Vector(((p.x - N.x) / NOSE_R[0], (p.y - N.y) / NOSE_R[1], (p.z - N.z) / NOSE_R[2])).length
    if d >= 1.0:
        continue
    k = (1.0 - d * d) ** 2
    p = NC + (p - NC) * (1.0 - NOSE_SHRINK * k)
    v.co = mwi @ p
    ns += 1
print(f"[NOSE] shrunk={ns}")

# ---- 6. 嘴横向收窄 ----
b2 = snap(":pre-mouth")
zi = b2["bot"] + 0.19 * b2["h"]
mo = 0
for v in me.vertices:
    if v.index in ev or wof(v, GI_HEAD) <= 0.2:
        continue
    p = mw @ v.co
    dz = abs(p.z - zi)
    if dz > 0.026 or abs(p.x) > 0.105 or p.y > b2["ymin"] + 0.10:
        continue
    k = (1.0 - (dz / 0.026) ** 2) ** 2 * ss((0.105 - abs(p.x)) / 0.045)
    p.x *= 1.0 - (1.0 - MOUTH_X) * k
    v.co = mwi @ p
    mo += 1
print(f"[MOUTH] narrowed={mo}")

# ---- 7. 收尾：重新实测并写锚点 ----
b2 = snap(":after")
hv = [v.index for v in me.vertices if wof(v, GI_HEAD) > 0.5]
w = [mw @ me.vertices[i].co for i in hv]
nose_i = min(hv, key=lambda i: (mw @ me.vertices[i].co).y)
tip = mw @ me.vertices[nose_i].co

A = json.load(open(ANCHOR, encoding="utf-8"))
A["toon"] = dict(b2)
A["toon"]["nose"] = [round(x, 5) for x in tip]
A["toon"]["eye"] = [[round(x, 5) for x in c] for c in newC.values()]
A["toon"]["eye_r"] = round(er["L"] * ER_SCALE, 5)
A["toon"]["eye_fwd"] = EYE_FWD
with open(ANCHOR, "w", encoding="utf-8") as f:
    json.dump(A, f, ensure_ascii=False, indent=2)
print("[ANCHOR:toon]", json.dumps(A["toon"], ensure_ascii=False))

bpy.ops.wm.save_as_mainfile(filepath=OUT_BLEND)
print("[SAVE]", OUT_BLEND)
print("[DONE]")
