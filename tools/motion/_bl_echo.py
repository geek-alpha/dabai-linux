"""《回声》ECHO —— 60 秒 3D 卡通短片（Blender 4.5 / EEVEE Next）。

一个小孩在空荡的圆台上抛一颗发光的球。每一次抛起，天空就多一颗星。
最后一次他把球抛向最高的地方，球没有落回来——它成了天上的一颗。

主题：每一次被看见的付出都不会消失，它只是去了更远的地方。

用法：
    blender -b -P tools/motion/_bl_echo.py -- --out <dir> --stills 1,300,900
    blender -b -P tools/motion/_bl_echo.py -- --out <dir> --frames 1440 --start 1

设计取舍：
- 复用 _bl_toon 的 NPR 材质工厂、inverted-hull 描边、程序化角色，本文件只放剧本演出层。
- 一镜到底，不切镜。相机的推近、仰起、拉远承担全部叙事；切镜会打断呼吸。
- 天空色随剧情单调变暗，是全场唯一的情绪曲线，其余元素都为它让路。
"""
import math
import random
import sys
import time
from pathlib import Path

import bpy
from mathutils import Euler, Vector

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _bl_toon as T  # noqa: E402 - 先占位改 sys.path

FPS = 24
TOTAL = 1440

# 手长 / 肩位：必须与 _bl_toon.build_character 里的肩枢轴一致（常为 ±0.238），
# 不一致的话 hand_local 算出的手心会偏离真手 6cm，球看上去浮在手腕外侧
ARM_LEN = 0.37
SHOULDER_X = 0.238
SHOULDER_Z = 1.22


def log(msg):
    print(f"[echo] {msg}", flush=True)


def parse_args():
    return {
        "out": Path(T.argval("--out", "data/motion_out/echo")).resolve(),
        "start": int(T.argval("--start", 1)),
        "frames": int(T.argval("--frames", TOTAL)),
        "stills": T.argval("--stills", ""),
        "res": T.argval("--res", "1280x720"),
        "samples": int(T.argval("--samples", 24)),
        "line": float(T.argval("--line", 1.0)),
        "fps": FPS,
    }


# ---------------------------------------------------------------- 世界

def sky_bg_node():
    for n in bpy.context.scene.world.node_tree.nodes:
        if n.type == "BACKGROUND":
            return n
    return None


def key_sky(f, color, strength):
    """只改天空自发光的色和强度，不碰灯：灯一动，角色的色阶层级就跟着变。"""
    n = sky_bg_node()
    n.inputs["Color"].default_value = (*color, 1)
    n.inputs["Color"].keyframe_insert("default_value", frame=f)
    n.inputs["Strength"].default_value = strength
    n.inputs["Strength"].keyframe_insert("default_value", frame=f)


def build_ground(light_dir):
    """一块圆台。台面比台边亮一档，给地面一个可读的边界。"""
    mat_top = T.toon_material("m_ground", (0.68, 0.77, 0.75),
                              (0.44, 0.55, 0.59), light_dir)
    mat_edge = T.toon_material("m_edge", (0.40, 0.50, 0.56),
                               (0.22, 0.30, 0.38), light_dir)

    bpy.ops.mesh.primitive_cylinder_add(vertices=72, radius=3.4, depth=0.30,
                                        location=(0, 0, -0.15))
    base = bpy.context.object
    base.name = "ground"
    base.data.materials.clear()
    base.data.materials.append(mat_edge)
    bpy.ops.object.shade_smooth()

    bpy.ops.mesh.primitive_cylinder_add(vertices=72, radius=3.36, depth=0.02,
                                        location=(0, 0, 0.011))
    top = bpy.context.object
    top.name = "ground_top"
    top.data.materials.clear()
    top.data.materials.append(mat_top)
    bpy.ops.object.shade_smooth()
    return base, top


def build_ball():
    """球要偏金黄而不是白：emission 强度过 1 会被 Standard 映射剪成纯白，
    和肤色的手球混在一起就看不见了。"""
    mat = T.flat_material("m_ball", (1.0, 0.70, 0.14), 0.92)
    ball = T.add_sphere("ball", (0.18, -0.10, 1.42), 0.095,
                        mat, seg=24, ring=12)
    T.add_outline(ball, 0.006, T.outline_material())
    return ball


def build_contact_shadow():
    """地面是 emission 材质，EEVEE 的阴影对它不生效——没有接触影，角色就像飘在半空。
    卡通片的通用解法是贴一张假影：压扇的暗色圆盘。
    """
    mat = T.flat_material("m_shadow", (0.30, 0.36, 0.46), 0.55)
    bpy.ops.mesh.primitive_cylinder_add(vertices=48, radius=0.44, depth=0.006,
                                        location=(0, 0, 0.026))
    ob = bpy.context.object
    ob.name = "contact_shadow"
    ob.data.materials.clear()
    ob.data.materials.append(mat)
    bpy.ops.object.shade_smooth()
    return ob


def build_stars():
    """天穹散点 + 沿球飞走方向的一条星链。

    位置全部按结尾机位的视锥反推：水平 ±26°、仰角 0~16°。
    早先按「球面均匀撒 80 颗」试过，整幅天只入画 2 颗——撒在视野外的星星等于没撒。
    星链把「球去了哪里」画成一条可读的路径，比零星散点有叙事。
    """
    mat = T.flat_material("m_star", (1.0, 0.95, 0.84), 4.0)
    mat_main = T.flat_material("m_star_main", (1.0, 0.98, 0.92), 9.0)

    # 前四颗是叙事的重量，位置写死在他头顶上方一圈，不交给随机：
    # 第一颗必须落在上抛方向的延长线上，观众才能把「他抛」和「天亮」连成因果。
    # z 不能再压高：中段机位的光轴只比相机低一米，z 过 5 就从画面顶溜出去了
    hero = []
    for i, pos in enumerate(((0.30, 16.0, 4.60), (1.70, 20.0, 5.40),
                             (-1.30, 22.0, 6.20), (0.60, 25.0, 7.00))):
        hero.append(T.add_sphere(f"star_hero{i}", pos, 0.13, mat_main,
                                 seg=12, ring=6))

    rng = random.Random(20261126)
    scatter = []
    mats = (mat,
            T.flat_material("m_star_warm", (1.0, 0.90, 0.74), 3.4),
            T.flat_material("m_star_cool", (0.84, 0.90, 1.0), 3.0))
    # 按「屏幕高度」反推世界坐标，而不是直接撒 z：相机本身就在 5.2m 高，
    # z 封到 9 的话远处星星只能占屏幕中段一条横带，上方大片空。
    # θ(u) = 8.4° - u*28.4°，u=0 是画面顶、u=1 是底，只取地平线以上那一段
    for i in range(160):
        y = rng.uniform(18.0, 40.0)
        dist = y + 15.63                      # 到结尾机位的水平距离
        u = rng.uniform(0.02, 0.46)
        z = max(1.2, 5.2 + dist * math.tan(math.radians(8.4 - u * 28.4)))
        pos = (3.4 + dist * math.tan(math.radians(rng.uniform(-20, 20))), y, z)
        s = T.add_sphere(f"star_{i:02d}", pos, rng.uniform(0.05, 0.30),
                         rng.choice(mats), seg=12, ring=6)
        scatter.append(s)

    # 星链：屏幕上必须是一条斜线。y 变化大、x/z 变化小的摆法投影出来
    # 会堆成一根竖棒，看着像感叹号而不是轨迹
    chain = []
    for i in range(8):
        t = i / 7
        pos = (0.30 - 0.95 * t, 14.0 + 6.0 * t, 4.90 + 3.20 * t)
        s = T.add_sphere(f"chain_{i:02d}", pos, 0.10 + 0.04 * t,
                         mat_main if i < 3 else mat, seg=12, ring=6)
        chain.append(s)

    return {"scatter": hero + scatter, "chain": chain}


def build_camera_rig():
    """相机只打动位置，朝向交给 Track To 约束去解，省得逐帧算欧拉角。"""
    cam_data = bpy.data.cameras.new("cam")
    cam_data.lens = 40
    cam = bpy.data.objects.new("cam", cam_data)
    bpy.context.collection.objects.link(cam)

    look = T.empty("cam_look", (0, 0, 1.14))
    con = cam.constraints.new("TRACK_TO")
    con.target = look
    con.track_axis = "TRACK_NEGATIVE_Z"
    con.up_axis = "UP_Y"
    bpy.context.scene.camera = cam
    return cam, look


# ---------------------------------------------------------------- 手位与抛体

def hand_local(side, rx, rz=0.0):
    """肩枢轴旋转后手心的局部坐标（root 在原点时即世界坐标）。

    欧拉 XYZ 在 Blender 里是 Rz@Ry@Rx，所以先算 Rx 的圆弧再叠 Rz 的内收。
    球的位置必须由它推导，不能手填常量——手臂一改，球就脱手。
    """
    sx = -SHOULDER_X if side == "L" else SHOULDER_X
    rx, rz = math.radians(rx), math.radians(rz)
    y = ARM_LEN * math.sin(rx)
    z = -ARM_LEN * math.cos(rx)
    return Vector((sx - y * math.sin(rz), y * math.cos(rz), SHOULDER_Z + z))


def pose(ch, f, arm_r=None, arm_l=None, leg_r=None, leg_l=None,
         head=None, root_z=None, root_y=None, mouth=None):
    if arm_r is not None:
        T.key(ch["arms"]["R"], f, rot=arm_r)
    if arm_l is not None:
        T.key(ch["arms"]["L"], f, rot=arm_l)
    if leg_r is not None:
        T.key(ch["legs"]["R"], f, rot=leg_r)
    if leg_l is not None:
        T.key(ch["legs"]["L"], f, rot=leg_l)
    if head is not None:
        T.key(ch["head_pivot"], f, rot=head)
    if root_z is not None or root_y is not None:
        base = ch["root"].location
        T.key(ch["root"], f,
              loc=(0.0, base.y if root_y is None else root_y,
                   base.z if root_z is None else root_z))
    if mouth is not None:
        m = ch["mouth"]
        m.scale = (1.6 * mouth, 0.55, 0.85 * mouth)
        m.keyframe_insert("scale", frame=f)


def put_ball(ball, f, side, rx, rz, lift=0.10, root_z=0.0):
    """把球放回手上（lift 是手心到球心的高度差，root_z 是身体升降）。"""
    p = hand_local(side, rx, rz)
    ball.location = (p.x, p.y, p.z + lift + root_z)
    ball.keyframe_insert("location", frame=f)
    return ball.location.copy()


def throw(ball, f0, src, vz, g=9.0, n=None):
    """从 f0 帧起逐帧打抛体关键帧，返回落回出手高度的帧。

    逐帧打点而不是三个关键帧：贝塞尔插值到高点必然过冲，抛物线的顶点会鼓成包。
    n 显式给定时只算前 n 帧（用于「飞出去不回来」的那一抛）。
    """
    if n is None:
        n = int(round(2.0 * vz / g * FPS))
    for i in range(n + 1):
        t = i / FPS
        ball.location = (src[0], src[1], src[2] + vz * t - 0.5 * g * t * t)
        ball.keyframe_insert("location", frame=f0 + i)
    return f0 + n


# ---------------------------------------------------------------- 剧本

def act_open(ch, ball):
    """幕1 孤独 f1-f216：低头看手里的球，抬头望一片空天。"""
    pose(ch, 1, arm_r=(-95, 0, -22), arm_l=(-70, 0, 18),
         leg_r=(0, 0, 0), leg_l=(0, 0, 0), head=(12, 0, 0), root_z=0.0)
    put_ball(ball, 1, "R", -95, -22)
    pose(ch, 62, head=(4, 0, 0), root_z=0.01)          # 呼吸
    put_ball(ball, 190, "R", -95, -22)                  # 手没动，球不能飘
    pose(ch, 104, head=(-30, 0, 0), root_z=0.0)         # 抬头，天空什么都不给
    pose(ch, 166, head=(14, 0, 0))                      # 低头回到球
    pose(ch, 216, arm_r=(-130, 0, -28), arm_l=(-105, 0, 22), root_z=-0.04)
    put_ball(ball, 216, "R", -130, -28, root_z=-0.04)


def act_first(ch, ball):
    """幕2 第一次 f216-f432：轻轻一抛，球划一道小弧，天空没反应。"""
    pose(ch, 246, arm_r=(12, 0, -12), arm_l=(16, 0, 10),
         leg_r=(16, 0, 0), leg_l=(16, 0, 0), head=(10, 0, 0), root_z=-0.10)
    put_ball(ball, 246, "R", 12, -12, root_z=-0.10)

    # 出手手位：手臂必须外张到 ~42°。rx=-135 时手举到 z≈1.48，而头半径 0.30 + 球半径 0.095
    # 意味着球心离头心必须 >0.40，rz 小于 30° 时球的球心只到 0.36——球会直接嵌进脸里
    pose(ch, 264, arm_r=(-135, 0, 42), arm_l=(-125, 0, -34),
         leg_r=(-4, 0, 0), leg_l=(-4, 0, 0), head=(-18, 0, 0), root_z=0.03)
    src = put_ball(ball, 264, "R", -135, 42, root_z=0.03)
    pose(ch, 268, root_z=0.03)
    put_ball(ball, 268, "R", -135, 42, root_z=0.03)
    land = throw(ball, 268, src, 3.6, g=9.0)
    log(f"幕2 出手 f268 -> 回落 f{land}")

    pose(ch, land + 3, arm_r=(-132, 0, 20), root_z=0.0)    # 接住，手随球落
    put_ball(ball, land + 3, "R", -132, 20)
    pose(ch, 320, arm_r=(-120, 0, -25), arm_l=(-100, 0, 20), head=(4, 0, 0))
    put_ball(ball, 320, "R", -120, -25)
    pose(ch, 356, head=(-35, 0, 0), root_z=0.01)          # 抬头
    put_ball(ball, 366, "R", -120, -25)
    pose(ch, 412, head=(6, 0, 0), root_z=0.0)            # 天空没回应，低头


def act_second(ch, ball):
    """幕3 第二次 f432-f672：用力抛高，第一次天上亮了一点。"""
    pose(ch, 460, arm_r=(28, 0, -8), arm_l=(30, 0, 8),
         leg_r=(22, 0, 0), leg_l=(22, 0, 0), head=(14, 0, 0), root_z=-0.16)
    put_ball(ball, 460, "R", 28, -8, root_z=-0.16)

    pose(ch, 482, arm_r=(-138, 0, 44), arm_l=(-128, 0, -36),
         leg_r=(-6, 0, 0), leg_l=(-6, 0, 0), head=(-22, 0, 0), root_z=0.05)
    src = put_ball(ball, 482, "R", -138, 44, root_z=0.05)
    pose(ch, 486, root_z=0.05)
    put_ball(ball, 486, "R", -138, 44, root_z=0.05)
    land = throw(ball, 486, src, 4.8, g=9.0)
    log(f"幕3 出手 f486 -> 回落 f{land}")

    pose(ch, land + 3, arm_r=(-134, 0, 22), root_z=-0.06)   # 接住，沉一下缓冲
    put_ball(ball, land + 3, "R", -134, 22, root_z=-0.06)
    pose(ch, 548, arm_r=(-125, 0, -26), arm_l=(-105, 0, 20), root_z=0.0)
    put_ball(ball, 548, "R", -125, -26)
    pose(ch, 578, head=(-38, 0, 0), mouth=1.25, root_z=0.01)   # 看见了
    pose(ch, 622, arm_r=(-45, 0, -10), arm_l=(-45, 0, 10), mouth=1.3)
    put_ball(ball, 622, "R", -45, -10)
    pose(ch, 672, head=(-24, 0, 0), root_z=0.0)
    put_ball(ball, 672, "R", -45, -10)


def act_third(ch, ball):
    """幕4 第三次 f672-f912：跳起来抛，球飞得比他还高，差点没接住。"""
    pose(ch, 700, arm_r=(34, 0, -6), arm_l=(36, 0, 6),
         leg_r=(26, 0, 0), leg_l=(26, 0, 0), head=(16, 0, 0), root_z=-0.18)
    put_ball(ball, 700, "R", 34, -6, root_z=-0.18)

    pose(ch, 714, arm_r=(-120, 0, -20), head=(-10, 0, 0),
         leg_r=(-8, 0, 0), leg_l=(-8, 0, 0), root_z=0.06)
    pose(ch, 726, arm_r=(-140, 0, 45), arm_l=(-130, 0, -37),
         leg_r=(-14, 0, 0), leg_l=(-14, 0, 0), head=(-25, 0, 0), root_z=0.18)
    src = put_ball(ball, 726, "R", -140, 45, root_z=0.18)
    land = throw(ball, 726, src, 5.4, g=9.0)
    log(f"幕4 出手 f726 -> 回落 f{land}")

    pose(ch, 740, arm_r=(-126, 0, 10), root_z=0.10)        # 空中下落
    pose(ch, 752, arm_r=(-120, 0, 6), root_z=-0.05)        # 落地
    pose(ch, 758, arm_r=(20, 0, -12), leg_r=(24, 0, 0),
         leg_l=(24, 0, 0), root_z=-0.14)                    # 急蹲
    pose(ch, land, arm_r=(-138, 0, 30), leg_r=(-10, 0, 0),
         leg_l=(-10, 0, 0), head=(-30, 0, 0), root_z=0.18)  # 跳起来接
    put_ball(ball, land, "R", -138, 30, root_z=0.18)

    pose(ch, land + 8, arm_r=(-130, 0, 16), root_z=0.16)
    put_ball(ball, land + 8, "R", -130, 16, root_z=0.16)
    pose(ch, land + 16, arm_r=(-118, 0, -6), leg_r=(12, 0, 0),
         leg_l=(12, 0, 0), root_z=-0.08)                    # 落地没站稳
    put_ball(ball, land + 16, "R", -118, -6, root_z=-0.08)
    pose(ch, land + 32, arm_r=(-120, 0, -25), leg_r=(0, 0, 0),
         leg_l=(0, 0, 0), root_z=0.0)
    put_ball(ball, land + 32, "R", -120, -25)

    pose(ch, 830, head=(-36, 0, 0), mouth=1.35)            # 抬头，天上有三颗了
    put_ball(ball, 840, "R", -120, -25)
    pose(ch, 890, arm_r=(-70, 0, -14), head=(-30, 0, 0), mouth=1.2)
    put_ball(ball, 890, "R", -70, -14)


def act_last(ch, ball):
    """幕5 最后一次 f912-f1200：全力抛出去，球没有回来。"""
    pose(ch, 930, arm_r=(-105, 0, -22), arm_l=(-90, 0, 18),
         head=(14, 0, 0), mouth=1.0, root_z=0.0)
    put_ball(ball, 930, "R", -105, -22)
    pose(ch, 968, head=(-12, 0, 0), root_z=0.02)           # 深吸一口气

    pose(ch, 1008, arm_r=(40, 0, -4), arm_l=(42, 0, 4),
         leg_r=(30, 0, 0), leg_l=(30, 0, 0), head=(12, 0, 0), root_z=-0.24)
    put_ball(ball, 1008, "R", 40, -4, root_z=-0.24)

    pose(ch, 1022, arm_r=(-122, 0, -10), head=(-16, 0, 0),
         leg_r=(-6, 0, 0), leg_l=(-6, 0, 0), root_z=0.10)
    pose(ch, 1032, arm_r=(-142, 0, 46), arm_l=(-132, 0, -38),
         leg_r=(-16, 0, 0), leg_l=(-16, 0, 0), head=(-34, 0, 0), root_z=0.30)
    src = put_ball(ball, 1032, "R", -142, 46, root_z=0.30)
    # 只算到顶点：球一旦出画就不再回落，回落后半段会把球拉回地面、毁掉这一抛
    throw(ball, 1032, src, 15.0, g=9.0, n=40)
    log("幕5 出手 f1032 -> 顶点 f1072 不再回落")

    pose(ch, 1048, arm_r=(-128, 0, -6), root_z=0.0)
    pose(ch, 1058, arm_r=(-120, 0, -24), leg_r=(16, 0, 0),
         leg_l=(16, 0, 0), root_z=-0.10)                    # 落地缓冲
    pose(ch, 1072, arm_r=(-80, 0, -16), leg_r=(0, 0, 0),
         leg_l=(0, 0, 0), head=(-42, 0, 0), root_z=0.0)     # 仰望

    ball.location = (src[0], src[1], 14.49)
    ball.keyframe_insert("location", frame=1072)
    for f, s in ((1072, 1.0), (1100, 0.35), (1130, 0.001)):
        ball.scale = (s, s, s)
        ball.keyframe_insert("scale", frame=f)

    pose(ch, 1150, arm_r=(-26, 0, -6), arm_l=(-26, 0, 6), head=(-44, 0, 0))
    pose(ch, 1200, head=(-42, 0, 0), root_z=0.01)


def act_finale(ch):
    """幕6 余韵 f1200-f1440：他很小，星空很大。"""
    pose(ch, 1280, head=(-44, 0, 0), root_z=0.0)
    pose(ch, 1360, head=(-42, 0, 0), root_z=0.008)
    pose(ch, TOTAL, head=(-43, 0, 0), root_z=0.0)


# ---------------------------------------------------------------- 星星 / 天空 / 镜头

def star_on(s, f, dur=8, scale=1.0):
    """星星不用渐变透明度（EEVEE 里逐物体材质改 alpha 很麻烦），直接做尺寸生长。"""
    s.scale = (0.001, 0.001, 0.001)
    s.keyframe_insert("scale", frame=f)
    s.scale = (scale * 0.7,) * 3
    s.keyframe_insert("scale", frame=f + dur // 2)
    s.scale = (scale,) * 3
    s.keyframe_insert("scale", frame=f + dur)


def animate_stars(stars):
    """星星的亮起节奏就是情绪曲线：1 颗 -> 3 颗 -> 满片。

    第一批一定要落到第一、三次抛之后，观众才能把「他抛」和「天亮」连起来。
    """
    sc, ch = stars["scatter"], stars["chain"]
    for s in sc + ch:
        s.scale = (0.001, 0.001, 0.001)
        s.keyframe_insert("scale", frame=1)

    star_on(sc[0], 558, dur=12, scale=2.6)   # 第一颗必须够大，否则观众接不住这个转折
    for i, f in enumerate((812, 820, 828)):
        star_on(sc[1 + i], f, dur=10, scale=1.8)

    # 满天星：每颗错开两三帧，一片一片亮起来比一起亮更像「被点着」。
    # 180 颗必须在 1440 帧内亮完，所以步长得按帧数算，不能拍脑袋给 2 帧
    for i, s in enumerate(sc[4:]):
        star_on(s, 1120 + int(i * 2.0), dur=9, scale=0.85 + 0.45 * ((i * 7) % 5) / 4.0)

    # 星链从下往上依次亮，就是球飞上去的那条路径
    for i, s in enumerate(ch):
        star_on(s, 1136 + i * 3, dur=7, scale=1.0 if i < 3 else 0.85)


def animate_sky():
    """全场唯一的情绪曲线：从白天的亮蓝一路沉到深夜。"""
    for f, color, strength in (
            (1, (0.62, 0.78, 0.92), 0.90),
            (240, (0.58, 0.74, 0.90), 0.88),
            (470, (0.46, 0.62, 0.86), 0.80),
            (700, (0.34, 0.46, 0.76), 0.70),
            (900, (0.20, 0.28, 0.58), 0.58),
            (1140, (0.09, 0.12, 0.34), 0.48),
            (1440, (0.05, 0.06, 0.24), 0.42)):
        key_sky(f, color, strength)


def fade_emission(set_keys):
    """地面、台边、接触影随天空一起压暗。

    这些件走 emission 路线，不读场景灯光——天空沉下去它们还是原亮度，
    夜景里那块白台面比星星还亮，直接把焦点抢走。emission 的代价就是得手动同步。
    """
    for name in ("m_ground", "m_edge", "m_shadow"):
        mat = bpy.data.materials.get(name)
        if mat is None or mat.node_tree is None:
            continue
        nt = mat.node_tree
        ramp = next((n for n in nt.nodes if n.type == "VALTORGB"), None)
        if ramp is not None:
            els = list(ramp.color_ramp.elements)
            orig = [tuple(e.color) for e in els]
            for f, k in set_keys:
                for e, c in zip(els, orig):
                    e.color = (c[0] * k, c[1] * k, c[2] * k, 1.0)
                    e.keyframe_insert("color", frame=f)
            continue
        emit = next((n for n in nt.nodes if n.type == "EMISSION"), None)
        if emit is None:
            continue
        sock = emit.inputs["Color"]
        c0 = tuple(sock.default_value)
        for f, k in set_keys:
            sock.default_value = (c0[0] * k, c0[1] * k, c0[2] * k, 1.0)
            sock.keyframe_insert("default_value", frame=f)


def animate_camera(cam, look):
    """一镜到底：先从远处俯看他的渺小，推近陪他抛，最后拉远让星空占满画面。

    整条轨道的硬约束是「脚和天必须同时在画内」。镜头是向下俯的，
    画面底边不是 target_z 减半高，而是整个视锥斜着切过去——
    早先按平面算，f700/f900 的鞋就被画框切掉了。
    现在每一档都按「脚落在画面底边以上 2°」反推 target：
        t = h - d * tan(atan(h/d) - 12.2°)
    h 是相机高、d 是到中轴的水平距离、t 是 target 高度。
    """
    for f, pos, tgt in (
            (1, (2.8, -11.67, 4.4), (0, 0, 2.74)),
            (216, (2.4, -8.15, 3.2), (0, 0, 1.93)),
            (432, (2.4, -8.67, 3.4), (0, 0, 2.05)),
            (672, (2.7, -10.15, 3.9), (0, 0, 2.39)),
            (912, (3.0, -12.13, 4.4), (0, 0, 2.82)),
            (1200, (3.2, -14.14, 4.9), (0, 0, 3.25)),
            (TOTAL, (3.4, -15.63, 5.2), (0, 0, 3.57))):
        cam.location = pos
        cam.keyframe_insert("location", frame=f)
        look.location = tgt
        look.keyframe_insert("location", frame=f)


def set_interpolation(scene):
    """球走 LINEAR（抛体本身已经是逐帧采样，贝塞尔只会把它拉弯），
    其余走 AUTO_CLAMPED 防止过冲。"""
    for ob in bpy.data.objects:
        ad = ob.animation_data
        if not (ad and ad.action):
            continue
        linear = ob.name == "ball"
        for fc in ad.action.fcurves:
            for kp in fc.keyframe_points:
                if linear:
                    kp.interpolation = "LINEAR"
                else:
                    kp.interpolation = "BEZIER"
                    kp.handle_left_type = "AUTO_CLAMPED"
                    kp.handle_right_type = "AUTO_CLAMPED"

    nt = scene.world.node_tree
    if nt.animation_data and nt.animation_data.action:
        for fc in nt.animation_data.action.fcurves:
            for kp in fc.keyframe_points:
                kp.interpolation = "BEZIER"
                kp.handle_left_type = "AUTO_CLAMPED"
                kp.handle_right_type = "AUTO_CLAMPED"


def render_frames(scene, args, t0):
    scene.frame_start = 1
    scene.frame_end = TOTAL
    out = args["out"]
    out.mkdir(parents=True, exist_ok=True)

    if args["stills"]:
        frames = [int(x) for x in args["stills"].split(",") if x.strip()]
    else:
        start = args["start"]
        frames = list(range(start, min(start + args["frames"], TOTAL + 1)))

    for i, f in enumerate(frames):
        scene.frame_set(f)
        scene.render.filepath = str(out / f"f{f:05d}.jpg")
        bpy.ops.render.render(write_still=True)
        if i == 0:
            log(f"首帧 {time.time() - t0:.1f}s")
        elif (i + 1) % 48 == 0:
            per = (time.time() - t0) / (i + 1)
            log(f"{i + 1}/{len(frames)} 帧  {per:.2f}s/帧")

    total = time.time() - t0
    log(f"DONE frames={len(frames)} total={total:.1f}s "
        f"per_frame={total / len(frames):.2f}s out={out}")


def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - Windows 控制台编码差异
            pass

    args = parse_args()
    t0 = time.time()
    scene = T.reset_scene()
    T.setup_render(scene, args)

    light_dir = T.build_lights()
    ch = T.build_character(light_dir)
    # 肩枢轴必须外移到 躯干半径0.205 + 上臂半径0.076 之外，否则整条手臂埋在衣服里
    for side, sx in (("L", -SHOULDER_X), ("R", SHOULDER_X)):
        ch["arms"][side].location.x = sx
    build_ground(light_dir)
    build_contact_shadow()
    ball = build_ball()
    stars = build_stars()
    cam, look = build_camera_rig()
    T.apply_outlines(ch["parts"], 0.011 * args["line"], T.outline_material())

    act_open(ch, ball)
    act_first(ch, ball)
    act_second(ch, ball)
    act_third(ch, ball)
    act_last(ch, ball)
    act_finale(ch)
    animate_stars(stars)
    animate_sky()
    fade_emission(((1, 1.0), (470, 0.94), (700, 0.80), (900, 0.64),
                   (1140, 0.46), (TOTAL, 0.38)))
    animate_camera(cam, look)
    log(f"剧本排完 {time.time() - t0:.1f}s  星星={len(stars['scatter']) + len(stars['chain'])}")

    set_interpolation(scene)
    render_frames(scene, args, t0)


if __name__ == "__main__":
    main()
