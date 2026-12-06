"""PHX 短片 15 秒 / 5 镜 / 24fps = 360 帧。

镜头用 timeline marker 绑相机做硬切，不用关键帧插值——插值会出现镜头
从 A 机位滑到 B 机位的假运镜。

段落表（帧）：
  1-60    镜1 全景建立（站姿）
  61-109  镜2 中景走路（2 个周期 = 48 帧）
  110-178 镜3 近景招手
  179-242 镜4 特写点头
  243-320 镜5 中景下蹲起身
"""
import math

import bpy
from mathutils import Vector

import phx_anim2 as A

SCN = bpy.context.scene
FPS = 24
F_END = 320
SPEED = 0.0433          # 与步幅匹配的前进速度（米/帧），见 phx_anim2.walk 文档
TARGET = (0.0, 0.0, 0.92)


def _cam(name, lens, loc, tgt):
    cd = bpy.data.cameras.get(name) or bpy.data.cameras.new(name)
    cd.type = 'PERSP'
    cd.lens = lens
    cd.sensor_fit = 'VERTICAL'
    cd.sensor_height = 24.0
    ob = bpy.data.objects.get(name)
    if ob is None:
        ob = bpy.data.objects.new(name, cd)
        SCN.collection.objects.link(ob)
    ob.data = cd
    ob.rotation_mode = 'XYZ'
    ob.location = Vector(loc)
    d = Vector(tgt) - ob.location
    ob.rotation_euler = d.to_track_quat('-Z', 'Y').to_euler()
    return ob


# 实测标定：垂直覆盖高度 H = 距离 * sensor_height / lens = 距离 * 24 / lens
# （cd.angle 实测 lens50 → 26.99°，对应 sh=24）。早先用 sensor_width 36
# 算成 0.72 系数，机位全部推近 1.5 倍，头顶全被裁掉。
SENSOR_H = 24.0


def _dist(lens, cover):
    """要让画面竖直覆盖 cover 米，相机该站多远。"""
    return cover * lens / SENSOR_H


def shot_cams():
    walk_end_y = -2.078      # 镜2 走路 2 周期后的站位
    return {
        # 全景：覆盖 1.75m，人占满又不切头
        'A': _cam('PHX_camA', 50, (0.42, -_dist(50, 1.75), 0.92), (0.0, 0.0, 0.86)),
        # 中景：随走近从 2.4m 覆盖收到 1.1m
        'B': _cam('PHX_camB', 58, (0.34, walk_end_y - _dist(58, 1.10), 1.12),
                  (0.0, -1.00, 0.92)),
        # 近景：半身 0.95m
        'C': _cam('PHX_camC', 72, (0.46, walk_end_y - _dist(72, 0.95), 1.24),
                  (0.0, walk_end_y, 1.04)),
        # 特写：脸到发顶 0.55m，看向 1.42 才不切头
        'D': _cam('PHX_camD', 100, (0.22, walk_end_y - _dist(100, 0.55), 1.42),
                  (0.0, walk_end_y, 1.40)),
        # 全景：蹲下时整体矮，覆盖 2.0m 留出地面
        'E': _cam('PHX_camE', 44, (0.45, walk_end_y - _dist(44, 2.00), 1.02),
                  (0.0, walk_end_y, 0.72)),
    }


def markers(cams):
    for m in list(SCN.timeline_markers):
        SCN.timeline_markers.remove(m)
    for f, k in ((1, 'A'), (61, 'B'), (110, 'C'), (179, 'D'), (243, 'E')):
        SCN.timeline_markers.new('cam_' + k, frame=f).camera = cams[k]


def blink(f, hold=1):
    """眨眼：眼睛沿局部 z 压扁 3 帧。"""
    names = ['PHX_eye0', 'PHX_eye1', 'PHX_iris0', 'PHX_iris1',
             'PHX_pupil0', 'PHX_pupil1', 'PHX_gloss0', 'PHX_gloss1']
    for n in names:
        ob = bpy.data.objects.get(n)
        if ob is None:
            continue
        if 'PHX_blink_rest_%s' % n not in SCN:
            SCN['PHX_blink_rest_%s' % n] = tuple(ob.scale)
        s = SCN['PHX_blink_rest_%s' % n]
        for df, k in ((-hold, 1.0), (0, 0.08), (hold, 1.0)):
            ob.scale = (s[0], s[1], s[2] * k)
            ob.keyframe_insert('scale', frame=f + df)
        ob.scale = s


def wave_shot(f0, f1):
    """招手：抬手 8 帧 → 来回摆 4 次 → 放下。"""
    up = {'upperarm.L': (-1.42, 0.0, 0.92), 'forearm.L': (-0.70, 0.0, 0.24),
          'hand.L': (0.0, 0.30, 0.0), 'chest': (0.0, 0.0, 0.05),
          'head': (-0.04, 0.0, 0.14)}
    A.key(f0, {})
    A.key(f0 + 8, up)
    span = f1 - f0 - 20
    for i in range(4):
        a = 0.34 if i % 2 == 0 else -0.12
        w = dict(up)
        w['forearm.L'] = (-0.70, 0.0, a)
        w['hand.L'] = (0.0, 0.30 + a, 0.0)
        A.key(f0 + 12 + i * (span // 4), w)
    A.key(f1 - 10, up)
    A.key(f1, {})


def nod_shot(f0, f1):
    A.key(f0, {})
    A.key(f0 + 8, {'head': (0.30, 0.0, 0.04), 'neck': (0.12, 0.0, 0.0),
                   'chest': (0.02, 0.0, 0.0)})
    A.key(f0 + 20, {'head': (-0.06, 0.0, -0.04), 'neck': (-0.03, 0.0, 0.0)})
    A.key(f0 + 32, {'head': (0.26, 0.0, 0.02), 'neck': (0.10, 0.0, 0.0)})
    A.key(f0 + 44, {})
    A.key(f1, {})


def crouch_shot(f0, f1):
    A.key(f0, {})
    A.key(f0 + 14, {'HIPS_LOC': (0.0, -0.19, 0.0),
                    'thigh.L': (-1.02, 0, 0), 'shin.L': (1.72, 0, 0),
                    'thigh.R': (-1.02, 0, 0), 'shin.R': (1.72, 0, 0),
                    'foot.L': (-0.42, 0, 0), 'foot.R': (-0.42, 0, 0),
                    'chest': (0.26, 0, 0), 'head': (-0.16, 0, 0),
                    'upperarm.L': (-0.78, 0, 0.16), 'upperarm.R': (-0.78, 0, -0.16),
                    'forearm.L': (-0.52, 0, 0), 'forearm.R': (-0.52, 0, 0)})
    A.key(f0 + 30, {'HIPS_LOC': (0.0, -0.20, 0.0),
                    'thigh.L': (-1.05, 0, 0), 'shin.L': (1.75, 0, 0),
                    'thigh.R': (-1.05, 0, 0), 'shin.R': (1.75, 0, 0),
                    'foot.L': (-0.44, 0, 0), 'foot.R': (-0.44, 0, 0),
                    'chest': (0.28, 0, 0), 'head': (-0.18, 0, 0),
                    'upperarm.L': (-0.80, 0, 0.16), 'upperarm.R': (-0.80, 0, -0.16),
                    'forearm.L': (-0.54, 0, 0), 'forearm.R': (-0.54, 0, 0)})
    A.key(f1 - 16, {'HIPS_LOC': (0.0, -0.12, 0.0),
                    'thigh.L': (-0.62, 0, 0), 'shin.L': (1.05, 0, 0),
                    'thigh.R': (-0.62, 0, 0), 'shin.R': (1.05, 0, 0),
                    'chest': (0.14, 0, 0),
                    'upperarm.L': (-0.40, 0, 0.10), 'upperarm.R': (-0.40, 0, -0.10),
                    'forearm.L': (-0.26, 0, 0), 'forearm.R': (-0.26, 0, 0)})
    A.key(f1, {})


def setup_render():
    SCN.render.engine = 'BLENDER_EEVEE_NEXT'
    SCN.eevee.taa_render_samples = 32
    SCN.render.resolution_x = 720
    SCN.render.resolution_y = 1080
    SCN.render.resolution_percentage = 100
    SCN.render.fps = FPS
    SCN.frame_start = 1
    SCN.frame_end = F_END
    SCN.render.use_sequencer = False
    SCN.render.use_compositing = False
    SCN.render.image_settings.file_format = 'FFMPEG'
    SCN.render.ffmpeg.format = 'MPEG4'
    SCN.render.ffmpeg.codec = 'H264'
    SCN.render.ffmpeg.constant_rate_factor = 'HIGH'
    SCN.render.filepath = r'D:\AI\dabai\data\motion_out\phx_short_v1.mp4'


def build():
    A.clear()
    A.set_travel(0.0)
    cams = shot_cams()
    markers(cams)

    # 镜1 站姿 + 呼吸 + 眨眼
    for f in range(1, 61, 8):
        t = (f - 1) / 72.0 * 2 * math.pi
        A.key(f, {'HIPS_LOC': (0.0, 0.004 * math.sin(t), 0.0),
                  'chest': (0.006 * math.sin(t), 0.0, 0.0)})
    A.key(60, {})
    blink(24)
    blink(48)

    # 镜2 走路（2 周期，前移 2.08m）
    end = A.walk(61, cycles=2, step=3, speed=SPEED)
    dist = SPEED * (end - 61)
    print('WALK_END', end, 'DIST', round(dist, 3))
    blink(end + 6)

    # 镜3 招手
    wave_shot(110, 178)
    blink(140)

    # 镜4 点头
    nod_shot(179, 242)
    blink(200)

    # 镜5 下蹲起身
    crouch_shot(243, F_END)

    A.set_travel(dist)
    setup_render()
    SCN.camera = cams['A']
    SCN.frame_set(1)
    print('SHORT_BUILD_OK frames=%d' % F_END)


if __name__ == '__main__':
    build()
