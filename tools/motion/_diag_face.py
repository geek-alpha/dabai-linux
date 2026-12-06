#!/usr/bin/env python3
"""渲脸部特写，用来对比造型改动。用法：blender -b -P tools/motion/_diag_face.py

不走 phx_build 的 cam_portrait/cam_face：那两个读 bpy.data.objects['facecam']，
在空场景下会 KeyError，这里统一走 setup_render 建好的 facecam。
"""
import sys

import bpy
from mathutils import Vector

sys.path.insert(0, r'D:\AI\dabai\tools\motion')
import phx_build as B

OUT = r'D:\AI\dabai\data\motion_out'


def shot(name, loc, target, lens=85, fstop=2.4, dof=True):
    cam = bpy.data.objects['facecam']
    B.SCN.camera = cam
    cam.data.lens = lens
    B.SCN.render.resolution_x = 800
    B.SCN.render.resolution_y = 1000
    B.look_at(cam, loc, target)
    cam.data.dof.use_dof = dof
    if dof:
        # 焦点跟不到几何中心：PHX_head 的顶点是绝对坐标，对象原点却在世界
        # 原点，拿它当 focus_object 等于对焦到空处，特写全虚。
        cam.data.dof.focus_object = None
        cam.data.dof.focus_distance = (Vector(loc) - Vector(target)).length
        cam.data.dof.aperture_fstop = fstop
    B.SCN.render.filepath = OUT + '\\' + name
    bpy.ops.render.render(write_still=True)
    print('SHOT', name)


B.build_all(head_only=False)
shot('phx_face_v8.png', (0.0, -1.15, 1.48), (0.0, 0.0, 1.44))
shot('phx_face_v8_34.png', (0.62, -1.02, 1.53), (0.0, 0.0, 1.43))
# 侧面：鼻子从脸里长出来没、鼻梁是不是一道接缝，只有 profile 能看出来
# 镜头对准 y=-0.05：脸前突到 -0.19，瞄 0 会把鼻子切出画框
shot('phx_face_v8_side.png', (1.10, -0.05, 1.45), (0.0, -0.05, 1.44), lens=100)
# 耳特写：光要大光圈小景深会把耳廓的卷边虚掉，这里收到 f/8
shot('phx_face_v8_ear.png', (0.52, 0.020, 1.444), (0.152, 0.012, 1.442), lens=100, fstop=8.0)
shot('phx_face_v8_ear34.png', (0.40, 0.27, 1.50), (0.120, 0.020, 1.440), lens=100, fstop=8.0)
shot('phx_face_v8_ear_back.png', (0.30, 0.36, 1.47), (0.140, 0.030, 1.442), lens=100, fstop=8.0)
print('DIAG_FACE_OK')
