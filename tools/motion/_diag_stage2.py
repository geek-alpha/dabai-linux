#!/usr/bin/env python3
"""验演员：把自建角色（phx_build）放进剧场，渲五个关键构图的剪影。

上一版 _diag_stage.py 里站的是 Michelle，五张剪影的头部轮廓一律是两团圆球——
打光救不了造型。这次换成自建的那副。判据只有一条：不看细节，只看轮廓，
这张黑影像不像一个人、像一个舞者。

跑法：blender.exe -b -P tools/motion/_diag_stage2.py
"""
import sys

import bpy

sys.path.insert(0, r'D:\AI\dabai\tools\motion')

import phx_build            # noqa: E402
import phx_rig              # noqa: E402
import phx_stage            # noqa: E402

OUT = r'D:\AI\dabai\data\motion_out'


def strip_set():
    """进剧场前把棚拍残留全撤掉。两件事：

    1. phx_build 自带一套棚拍灯（白背景看造型用的），留着剪影不成立；
    2. Blender -b 的默认场景里有个 2m 见方的 Cube（z=-1..1），phx_build.wipe() 只删
       PHX_*，它活下来正好把角色腰以下整个包住——渲出来是一条 z=1 的亮线切在胸口，
       人像从腰上锯断。第一版五张图全是这个假故障，不是角色的错。
    """
    for ob in [o for o in bpy.data.objects
               if o.type in ('LIGHT', 'CAMERA')
               or (o.type == 'MESH' and not o.name.startswith(('PHX_', 'ST_')))]:
        bpy.data.objects.remove(ob, do_unlink=True)


def main():
    phx_build.build_all(head_only=False)
    # 渲染尺寸/引擎由舞台统一接管，phx_build 那套 720x1180 人像设置要丢掉
    strip_set()
    phx_rig.rig_all()

    # 站姿：不动就是 T-pose 遗产（A 字垂手），先给一点点重量感——
    # 重心偏一条腿、头略低。幅度故意很小：这一版测的是轮廓，不是表演。
    phx_rig.pose({
        'hips': ((0.0, 0.0, 0.0), (0.012, 0.0, 0.0)),
        'spine': (0.02, 0.0, 0.0),
        'chest': (0.03, 0.0, 0.0),
        'head': (-0.06, 0.0, 0.0),
        'upperarm.L': (0.0, 0.0, -0.10),
        'upperarm.R': (0.0, 0.0, 0.10),
        'forearm.L': (-0.10, 0.0, 0.0),
        'forearm.R': (-0.10, 0.0, 0.0),
    })

    phx_stage.build_stage()
    phx_stage.setup_render()
    phx_stage.shoot_all('phx_actor', OUT)
    print('DIAG_ACTOR_OK')


main()
