#!/usr/bin/env python3
"""单帧标尺：任意一镜渲一张 Cycles 图，用来验收造型/材质/布光。

只 apply 目标帧的姿势，不烘 2016 帧关键帧——所以一分钟出图，改一次看一次。
bake_pose 那套两遍扫描 + 23 万次 keyframe_insert 是出片才需要的。

用法：
    blender.exe -b -P tools\\motion\\phx_probe_frame.py -- 4 0.5 full_a 128 2.0
参数：镜号(1-11) 镜内进度(0..1) 输出名 采样数 f-stop
"""
import os
import sys

import bpy
from mathutils import Vector

sys.path.insert(0, r'D:\AI\dabai\tools\motion')

try:
    sys.stdout.reconfigure(line_buffering=True)   # 重定向到文件时默认块缓冲，卡在哪一步都看不见
except Exception:
    pass

import phx_lastdance as LD      # noqa: E402
import phx_rig as ID            # noqa: E402

RAW = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
SHOT = int(RAW[0]) if RAW else 5
T = float(RAW[1]) if len(RAW) > 1 else 0.5
NAME = RAW[2] if len(RAW) > 2 else 'probe'
SAMPLES = int(RAW[3]) if len(RAW) > 3 else 128
FSTOP = float(RAW[4]) if len(RAW) > 4 else 2.0
LIGHTMODE = RAW[5] if len(RAW) > 5 else 'stage'
OUT = r'D:\AI\dabai\data\motion_out\hero'

arm, donors, retargets, _lights = LD.setup()

SHOWFACE = 'no' not in RAW
if SHOWFACE:
    n = 0
    for ob in bpy.data.objects:
        if ob.name.startswith(ID.FACE_DETAIL) and ob.hide_render:
            ob.hide_render = False
            n += 1
    print('FACE_SHOWN %d' % n)
print('STEP setup_done objects=%d' % len(bpy.data.objects))

f0, f1, cam_key, dk, act_name, s0, speed, p0, p1 = LD.SHOTS[SHOT - 1]
f = int(round(f0 + (f1 - f0) * T))
donor, acts = donors[dk]
LD.use_action(donor, acts[act_name])
rt = retargets[dk]
rt.craft = LD.CRAFT
src = s0 + (f - f0) * speed

rt.apply(src)
dz = LD.REST_FOOT_Z - LD._foot_low(arm)
t = (f - f0) / max(1, f1 - f0)
off = Vector((p0[0] + (p1[0] - p0[0]) * t,
              p0[1] + (p1[1] - p0[1]) * t, dz))
rt.apply(src, hip_offset=off)
bpy.context.view_layer.update()
print('POSE f=%d dz=%+.3f' % (f, dz))

sc = LD.SCN


def _aim(o, tgt):
    o.rotation_euler = (Vector(tgt) - o.location).to_track_quat('-Z', 'Y').to_euler()


def relight_flat():
    """拆掉舞台聚光，换三点柔光 + 提亮环境：先把造型从黑洞里挖出来看清楚。"""
    for ob in [o for o in bpy.data.objects if o.type == 'LIGHT']:
        bpy.data.objects.remove(ob, do_unlink=True)
    for name, loc, tgt, size, energy in (
            ('flat_key', (-2.2, -3.6, 3.0), (0, 0, 1.05), 3.0, 420),
            ('flat_fill', (2.8, -2.8, 1.7), (0, 0, 0.95), 3.0, 170),
            ('flat_rim', (1.0, 3.2, 2.6), (0, 0, 1.20), 2.0, 260)):
        ld = bpy.data.lights.new(name, 'AREA')
        ld.shape = 'SQUARE'
        ld.size = size
        ld.energy = energy
        o = bpy.data.objects.new(name, ld)
        sc.collection.objects.link(o)
        o.location = loc
        _aim(o, tgt)
    bg = sc.world.node_tree.nodes.get('Background') if sc.world else None
    if bg:
        bg.inputs[0].default_value = (0.30, 0.34, 0.42, 1.0)
        bg.inputs[1].default_value = 0.22


if LIGHTMODE == 'flat':
    relight_flat()
    print('LIGHT flat')
sc.frame_set(f)
CAMMODE = RAW[6] if len(RAW) > 6 else 'shot'
loc, tgt, lens, _fs, _fo = LD.CAMS[cam_key]
if CAMMODE == 'face':
    hb = arm.matrix_world @ arm.pose.bones['head'].head
    tgt = (hb.x, hb.y, hb.z + 0.13)
    loc = (hb.x + 0.20, hb.y - 1.75, hb.z + 0.20)
    lens = 85
cam = LD.make_cam('probe', loc, tgt, lens, FSTOP)
sc.camera = cam

sc.render.engine = 'CYCLES'
prefs = bpy.context.preferences.addons['cycles'].preferences
for dev_type in ('OPTIX', 'CUDA'):
    try:
        prefs.compute_device_type = dev_type
        prefs.get_devices()
        for d in prefs.devices:
            d.use = True
        print('DEV %s' % dev_type, [d.name for d in prefs.devices if d.use])
        break
    except Exception as e:
        print('dev %s fail %s' % (dev_type, e))
sc.cycles.device = 'GPU'
sc.cycles.samples = SAMPLES
sc.cycles.use_adaptive_sampling = True
sc.cycles.use_denoising = True
sc.cycles.max_bounces = 8
sc.cycles.caustics_reflective = False
sc.cycles.caustics_refractive = False
sc.render.resolution_x = 1920
sc.render.resolution_y = 1080
sc.render.film_transparent = False
sc.view_settings.view_transform = 'AgX'
sc.view_settings.look = 'AgX - Medium High Contrast'

os.makedirs(OUT, exist_ok=True)
sc.render.filepath = os.path.join(OUT, NAME + '.png')
bpy.ops.render.render(write_still=True)
print('PROBE_OUT', sc.render.filepath)
