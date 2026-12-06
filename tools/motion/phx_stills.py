#!/usr/bin/env python3
"""只渲静帧：打开 last.blend（烘焙结果已在里面），每镜中间帧渲一张。

为什么要单独一个脚本：phx_lastdance.py 每次启动都重烘 2016 帧 x2 遍关键帧，
光烘焙就 20 分钟起，改一版就要重等一次。烘焙结果存进 .blend 之后，调构图、
调灯、调造型都只走这个脚本，秒级出图。

用法：
    blender.exe -b data\\motion_out\\last.blend -P tools\\motion\\phx_stills.py
"""
import os

import bpy

OUT = r'D:\AI\dabai\data\motion_out\last'

# 每镜中间帧，与 phx_lastdance.render_stills 取同一帧（shot[0]+(f1-f0)//2）
FRAMES = [(1, 48), (2, 156), (3, 276), (4, 432), (5, 636), (6, 816),
          (7, 984), (8, 1188), (9, 1416), (10, 1656), (11, 1896)]

scn = bpy.context.scene
os.makedirs(OUT, exist_ok=True)
scn.render.image_settings.file_format = 'PNG'
scn.render.use_persistent_data = True

for i, f in FRAMES:
    scn.frame_set(f)
    scn.render.filepath = os.path.join(OUT, 's%02d.png' % i)
    bpy.ops.render.render(write_still=True)
    print('STILL s%02d f=%d' % (i, f))

print('STILLS_OK', OUT)
