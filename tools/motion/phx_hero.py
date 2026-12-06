#!/usr/bin/env python3
"""电影级基准帧：同一个 last.blend，换成路径追踪管线渲一帧，用来判断
「画面不像电影级」到底是光的锅还是造型的锅。

变量只改渲染：Cycles + OptiX 去噪 + 1080p + 8 次反弹 + AgX。
模型、灯位、机位全部不动——所以和 EEVEE 那版是单变量对照。

用法：
    blender.exe -b data\\motion_out\\last.blend -P tools\\motion\\phx_hero.py -- 636 s05
"""
import sys
import time

import bpy

RAW = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
FRAME = int(RAW[0]) if RAW else 636
NAME = RAW[1] if len(RAW) > 1 else 'hero'
SAMPLES = int(RAW[2]) if len(RAW) > 2 else 128
OUT = r'D:\AI\dabai\data\motion_out\hero\%s_cyc.png' % NAME

SCN = bpy.context.scene


def main():
    r = SCN.render
    r.engine = 'CYCLES'
    prefs = bpy.context.preferences.addons['cycles'].preferences
    try:
        prefs.compute_device_type = 'OPTIX'
        prefs.get_devices()
        for d in prefs.devices:
            d.use = d.type != 'CPU'
    except Exception as e:  # noqa: BLE001
        print('OPTIX_FAIL', e)
    SCN.cycles.device = 'GPU'
    SCN.cycles.samples = SAMPLES
    SCN.cycles.use_denoising = True
    try:
        SCN.cycles.denoiser = 'OPTIX'
    except TypeError as e:
        print('DENOISER_FAIL', e)
    SCN.cycles.max_bounces = 8
    SCN.cycles.diffuse_bounces = 4
    SCN.cycles.glossy_bounces = 4
    SCN.cycles.transmission_bounces = 8
    SCN.cycles.volume_bounces = 2

    r.resolution_x, r.resolution_y = 1920, 1080
    r.resolution_percentage = 100
    r.image_settings.file_format = 'PNG'
    SCN.view_settings.view_transform = 'AgX'
    SCN.view_settings.look = 'AgX - Medium High Contrast'

    import os
    os.makedirs(r'D:\AI\dabai\data\motion_out\hero', exist_ok=True)
    SCN.frame_set(FRAME)
    r.filepath = OUT
    t = time.time()
    bpy.ops.render.render(write_still=True)
    print('HERO %s frame=%d samples=%d %.1fs' % (NAME, FRAME, SAMPLES, time.time() - t))


main()
