"""PHX 骨骼动画：走路循环 / 站立 / 转身 / 招手 / 下蹲。

轴向（侧视实测标定，别再猜）：
  thigh   负=前迈、正=后摆
  shin    正=屈膝（小腿向后收）
  foot    正=脚尖下压（踮脚）、负=脚尖上翘
  upperarm 负=前抬、正=后摆
hips 骨局部 y = 世界 z，所以髋部上下起伏写 location=(0, dz, 0)。

走路周期 24 帧 = 8 姿势 × 3 帧（4 姿势迈一步、镜像再来一遍），
24fps 下约 2 步/秒，接近真人步频。
"""
import bpy

ARM = 'PHX_rig'
FPS = 24

# ---- 走路：四个相位，phase4-7 是 0-3 的左右镜像 ----
P0 = {   # contact：左腿前伸落地、右腿在后蹬直
    'thigh.L': (-0.40, 0, 0), 'shin.L': (0.08, 0, 0), 'foot.L': (-0.10, 0, 0),
    'thigh.R': (0.34, 0, 0), 'shin.R': (0.28, 0, 0), 'foot.R': (0.30, 0, 0),
    'upperarm.L': (0.32, 0, 0), 'forearm.L': (0.18, 0, 0),
    'upperarm.R': (-0.34, 0, 0), 'forearm.R': (0.40, 0, 0),
    'hips': (0, 0, 0.06), 'chest': (0, 0, -0.09), 'head': (0, 0, 0.03),
    'HIPS_LOC': (0.0, -0.012, 0.0),
}
P1 = {   # down：重心落到左腿，膝微屈，身体最低
    'thigh.L': (-0.18, 0, 0), 'shin.L': (0.28, 0, 0), 'foot.L': (0.02, 0, 0),
    'thigh.R': (0.44, 0, 0), 'shin.R': (0.52, 0, 0), 'foot.R': (0.36, 0, 0),
    'upperarm.L': (0.22, 0, 0), 'forearm.L': (0.14, 0, 0),
    'upperarm.R': (-0.24, 0, 0), 'forearm.R': (0.34, 0, 0),
    'hips': (0, 0, 0.04), 'chest': (0, 0, -0.06), 'head': (0, 0, 0.02),
    'HIPS_LOC': (0.0, -0.032, 0.0),
}
P2 = {   # pass：右腿抬起过中线，身体最高
    'thigh.L': (0.06, 0, 0), 'shin.L': (0.06, 0, 0), 'foot.L': (0.10, 0, 0),
    'thigh.R': (-0.06, 0, 0), 'shin.R': (0.82, 0, 0), 'foot.R': (-0.15, 0, 0),
    'upperarm.L': (0.04, 0, 0), 'forearm.L': (0.10, 0, 0),
    'upperarm.R': (-0.05, 0, 0), 'forearm.R': (0.22, 0, 0),
    'hips': (0, 0, 0.0), 'chest': (0, 0, 0.0), 'head': (0, 0, 0.0),
    'HIPS_LOC': (0.0, 0.002, 0.0),
}
P3 = {   # up：左腿蹬地、脚尖下压
    'thigh.L': (0.26, 0, 0), 'shin.L': (0.10, 0, 0), 'foot.L': (0.26, 0, 0),
    'thigh.R': (-0.34, 0, 0), 'shin.R': (0.46, 0, 0), 'foot.R': (-0.22, 0, 0),
    'upperarm.L': (-0.16, 0, 0), 'forearm.L': (0.12, 0, 0),
    'upperarm.R': (0.16, 0, 0), 'forearm.R': (0.28, 0, 0),
    'hips': (0, 0, -0.03), 'chest': (0, 0, 0.04), 'head': (0, 0, -0.01),
    'HIPS_LOC': (0.0, -0.008, 0.0),
}
WALK = [P0, P1, P2, P3]

SHOES = ['PHX_shoe1', 'PHX_shoe-1']

# 角色朝 -Y 前进；hips 骨局部 z 轴 = 世界 -Y，所以 location.z 就是前向位移
_TRAVEL = 0.0


def set_travel(d):
    global _TRAVEL
    _TRAVEL = d


def _lowest():
    """当前姿势下两只鞋的世界最低点。"""
    dg = bpy.context.evaluated_depsgraph_get()
    lo = 1e9
    for n in SHOES:
        ob = bpy.data.objects.get(n)
        if ob is None:
            continue
        ev = ob.evaluated_get(dg)
        me = ev.to_mesh()
        mw = ev.matrix_world
        for v in me.vertices:
            z = (mw @ v.co).z
            if z < lo:
                lo = z
        ev.to_mesh_clear()
    return lo


def apply_pose(mapping):
    arm = _arm()
    for pb in arm.pose.bones:
        pb.rotation_euler = (0.0, 0.0, 0.0)
        pb.location = (0.0, 0.0, 0.0)
    for name, val in mapping.items():
        if name == 'HIPS_LOC':
            continue
        pb = arm.pose.bones.get(name)
        if pb is not None:
            pb.rotation_euler = val
    if 'HIPS_LOC' in mapping:
        arm.pose.bones['hips'].location = mapping['HIPS_LOC']
    bpy.context.view_layer.update()


def autoground(phases, target=0.0):
    """按支撑脚最低点反推髋高，让脚真正踩在地面上。

    没有 IK，脚的高度只能由髋部平移兜住；走路时总有一只脚着地，所以
    "最低脚点=地面"这个约束是成立的，得到的髋部起伏就是真实重心轨迹。
    """
    out = []
    for p in phases:
        apply_pose(p)
        lo = _lowest()
        q = dict(p)
        loc = list(q.get('HIPS_LOC', (0.0, 0.0, 0.0)))
        loc[1] += (target - lo)
        q['HIPS_LOC'] = tuple(loc)
        out.append(q)
    return out


def grounded_walk():
    """走路的四相位 + 镜像，全部贴地后返回 8 个相位（顺序同 walk()）。"""
    return autoground(WALK + [_mirror(p) for p in WALK])


def _mirror(p):
    out = {}
    for k, v in p.items():
        if k == 'HIPS_LOC':
            out[k] = (-v[0], v[1], v[2])
            continue
        nk = k[:-2] + '.R' if k.endswith('.L') else (k[:-2] + '.L' if k.endswith('.R') else k)
        out[nk] = (v[0], -v[1], -v[2])
    return out


def _arm():
    ob = bpy.data.objects.get(ARM)
    if ob is None:
        raise RuntimeError('没有 %s，先跑 phx_rig.rig_all()' % ARM)
    return ob


def clear():
    arm = _arm()
    arm.animation_data_clear()
    for a in list(bpy.data.actions):
        bpy.data.actions.remove(a)
    for pb in arm.pose.bones:
        pb.rotation_mode = 'XYZ'
        pb.rotation_euler = (0.0, 0.0, 0.0)
        pb.location = (0.0, 0.0, 0.0)


def key(frame, mapping, bone='*'):
    """写整副骨架的关键帧。全骨都写：漏写的骨会在插值时停在上一姿势，比多写更容易出事。"""
    arm = _arm()
    for pb in arm.pose.bones:
        pb.rotation_euler = (0.0, 0.0, 0.0)
        pb.location = (0.0, 0.0, 0.0)
    for name, val in mapping.items():
        if name == 'HIPS_LOC':
            continue
        pb = arm.pose.bones.get(name)
        if pb is None:
            print('KEY_MISS', name)
            continue
        pb.rotation_euler = val
    loc = mapping.get('HIPS_LOC', (0.0, 0.0, 0.0))
    arm.pose.bones['hips'].location = (loc[0], loc[1], loc[2] + _TRAVEL)
    for pb in arm.pose.bones:
        pb.keyframe_insert('rotation_euler', frame=frame)
        pb.keyframe_insert('location', frame=frame)


def walk(f0=1, cycles=1, step=3, speed=0.0):
    """返回结束帧。周期 8*step 帧。相位先贴地再写关键帧。

    speed = 每帧前进米数。支撑腿从 -0.40 摆到 +0.34 rad，脚相对髋后移
    约 0.725*(sin0.40+sin0.34)=0.52m，半周期 12 帧走完 → 匹配速度 0.043m/帧，
    24 帧一个周期共 1.04m。给这个值脚才不滑。
    """
    seq = grounded_walk()
    f = f0
    for _c in range(cycles):
        for p in seq:
            set_travel(speed * (f - f0))
            key(f, p)
            f += step
    # 收尾回到起始相位，避免循环接缝跳一下
    set_travel(speed * (f - f0))
    key(f, seq[0])
    return f


def stand(f0=1):
    key(f0, {})


def wave(f0, n=24, side='L', amp=1.0):
    """挥手：抬到侧上方来回摆 n 帧。"""
    up = {
        'upperarm.%s' % side: (-1.55 * amp, 0.0, 0.42 * amp),
        'forearm.%s' % side: (-0.55 * amp, 0.0, 0.0),
        'hand.%s' % side: (0.0, 0.25 * amp, 0.0),
        'chest': (0, 0, 0.05 if side == 'L' else -0.05),
    }
    key(f0, {})
    key(f0 + 6, up)
    for i in range(4):
        a = 0.30 if i % 2 == 0 else -0.10
        w = dict(up)
        w['forearm.%s' % side] = (-0.55 * amp, 0.0, a)
        w['hand.%s' % side] = (0.0, (0.25 + a) * amp, 0.0)
        key(f0 + 10 + i * 6, w)
    key(f0 + n + 8, up)
    key(f0 + n + 16, {})
    return f0 + n + 16


def turn(f0, n=16, deg=1.1):
    """原地转身：髋带脊柱转，头提前一点到位。"""
    key(f0, {})
    key(f0 + n // 2, {'hips': (0, 0, deg * 0.45), 'chest': (0, 0, deg * 0.35),
                      'head': (0, 0, deg * 0.30),
                      'upperarm.L': (0, 0, 0.12), 'upperarm.R': (0, 0, -0.12)})
    key(f0 + n, {'hips': (0, 0, deg), 'chest': (0, 0, deg * 0.55),
                 'head': (0, 0, deg * 0.35)})
    return f0 + n


def crouch(f0, n=20, depth=-0.20):
    key(f0, {})
    key(f0 + n // 2, {'HIPS_LOC': (0.0, depth, 0.0),
                      'thigh.L': (-1.05, 0, 0), 'shin.L': (1.75, 0, 0),
                      'thigh.R': (-1.05, 0, 0), 'shin.R': (1.75, 0, 0),
                      'foot.L': (-0.45, 0, 0), 'foot.R': (-0.45, 0, 0),
                      'chest': (0.28, 0, 0), 'head': (-0.18, 0, 0),
                      'upperarm.L': (-0.35, 0, 0), 'upperarm.R': (-0.35, 0, 0)})
    key(f0 + n, {'HIPS_LOC': (0.0, 0.0, 0.0)})
    return f0 + n


def nod(f0, n=14):
    key(f0, {})
    key(f0 + n // 2, {'head': (0.32, 0, 0), 'neck': (0.14, 0, 0)})
    key(f0 + n, {})
    return f0 + n
