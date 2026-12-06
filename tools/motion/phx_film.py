"""PHX 短片：Michelle + Mixamo 动捕动作，6 镜硬切。

角色和动作都不是程序化拼的——Michelle.glb 给 65 骨真人拓扑与皮肤贴图，
Xbot.glb 给 idle/walk/run/agree/headShake 五个动捕片段。两者都是
mixamorig: 骨架且 rest 朝向实测差 0.00 度，所以 basis 可以直接搬。

用法：blender.exe -b -P tools\\motion\\phx_film.py -- [预览帧号]
  带帧号只渲那一帧静帧，不带就整片渲到 mp4。
"""
import contextlib
import json
import math
import os
import sys

import bpy
from mathutils import Vector

ASSETS = r'D:\AI\dabai\data\motion_assets'
OUT = r'D:\AI\dabai\data\motion_out'
FPS = 24
LENS_SENSOR_H = 24.0

# (动作名带 glb 前缀, 帧数, 机位, 是否前移, donor)。帧范围从 action 自动取，
# 不硬编码源帧号——之前 idle 只切了 0..47 / headShake 只切了 0..54（实际 60/62），
# 比动作短，循环跳回首帧时会跳一下。
SHOTS = [
    ('X_idle', 96, 'face', False, 'X'),
    ('X_idle', 48, 'full', False, 'X'),
    ('X_walk', 104, 'walk', True, 'X'),
    ('X_agree', 72, 'agree', False, 'X'),
    ('X_headShake', 62, 'near', False, 'X'),
    ('X_run', 54, 'run', True, 'X'),
    ('M_SambaDance', 120, 'dance', False, 'M'),
]

RAW_ARGS = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
# bakeonly：只烘焙并导出落脚点，不渲染。音轨要踩在真实落脚帧上，
# 单独跑一遍烘焙比从成片里看脚步去猜节奏可靠得多，也省一次整片渲。
BAKE_ONLY = 'bakeonly' in RAW_ARGS
PREVIEW = [int(a) for a in RAW_ARGS if a.lstrip('-').isdigit()] or None

for ob in list(bpy.data.objects):
    bpy.data.objects.remove(ob, do_unlink=True)


def import_glb(path, prefix):
    """只保留本次导入的骨架与蒙皮网格，动作加前缀避免多个 glb 撞名。"""
    before_ob = set(bpy.data.objects)
    before_ac = set(bpy.data.actions)
    bpy.ops.import_scene.gltf(filepath=path)
    new = [o for o in bpy.data.objects if o not in before_ob]
    arm = next(o for o in new if o.type == 'ARMATURE' and o.parent is None)
    meshes = [o for o in new if o.type == 'MESH' and any(
        mo.type == 'ARMATURE' and mo.object == arm for mo in o.modifiers)]
    for o in [x for x in new if x.type == 'MESH' and x not in meshes]:
        bpy.data.objects.remove(o, do_unlink=True)
    for a in [a for a in bpy.data.actions if a not in before_ac]:
        a.name = prefix + a.name
        a.use_fake_user = True
    return arm, meshes


def park(arm):
    """把 donor 挪出取景框并藏起来，免得进渲染。"""
    for o in bpy.data.objects:
        if o is arm or o.parent is arm:
            o.location.x += 80.0
            if o.type == 'MESH':
                o.hide_render = True


xbot, _ = import_glb(ASSETS + r'\Xbot.glb', 'X_')
xbot.name = 'DONOR_X'
park(xbot)
mic, mic_meshes = import_glb(ASSETS + r'\Michelle.glb', 'M_')
mic.name = 'MICHELLE'
# 不用 Soldier：它只有 49 骨（Michelle 65）且 rest 朝向不同，按名字硬搬会散架。
DONORS = {'X': xbot, 'M': mic}

# ---- 按镜头表把动作烘到一条时间轴上 ----
mic.animation_data_clear()
mic.animation_data_create()
mic.animation_data.use_nla = False
for pb in mic.pose.bones:
    pb.rotation_mode = 'QUATERNION'
baked = bpy.data.actions.new('PHX_FILM')
mic.animation_data.action = baked
if hasattr(mic.animation_data, 'action_slot'):
    try:
        mic.animation_data.action_slot = baked.slots.new('OBJECT', 'PHX')
    except Exception:
        pass

SCN = bpy.context.scene


@contextlib.contextmanager
def using_action(arm, action):
    ad = arm.animation_data or arm.animation_data_create()
    prev = ad.action
    prev_slot = getattr(ad, 'action_slot', None)
    ad.use_nla = False
    ad.action = action
    if hasattr(ad, 'action_slot'):
        sl = list(action.slots)
        if sl:
            ad.action_slot = sl[0]
    try:
        yield ad
    finally:
        ad.action = prev
        if prev is not None and prev_slot is not None and hasattr(
                ad, 'action_slot'):
            try:
                ad.action_slot = prev_slot
            except Exception:
                pass


def _toe_bones(arm):
    for group in (('mixamorig:LeftToeBase', 'mixamorig:RightToeBase'),
                  ('mixamorig:LeftFoot', 'mixamorig:RightFoot')):
        hit = [n for n in group if n in arm.pose.bones]
        if hit:
            return hit
    return []


def measure_step(arm, action, s0, s1):
    """in-place 动作里支撑脚在地面滑动的速度（米/帧，带符号）。

    落脚判据：toe 世界 z 落在 zmin + 12mm 内的连续帧段；段内 y 的逐帧增量
    就是地面相对身体的移动速度，根按反方向同速度走才不打滑。
    """
    deltas = []
    with using_action(arm, action):
        for bn in _toe_bones(arm):
            pb = arm.pose.bones[bn]
            pts = []
            for f in range(s0, s1 + 1):
                SCN.frame_set(f)
                bpy.context.view_layer.update()
                pts.append((f, (arm.matrix_world @ pb.matrix).translation))
            zmin = min(p.z for _, p in pts)
            prev = None
            for f, p in pts:
                if p.z > zmin + 0.012:
                    prev = None
                    continue
                if prev is not None and f == prev[0] + 1:
                    deltas.append(p.y - prev[1].y)
                prev = (f, p)
    return sum(deltas) / len(deltas) if deltas else 0.0


def foot_track(arm, action, s0, span, n):
    """每个输出帧上各 toe 骨骼的世界 z，给音轨判定落脚点用。

    采样顺序必须跟 snapshot 一致（s0 + i % span），否则算出的落脚帧
    和成片画面差几帧，脚步声就飘了。
    """
    bones = _toe_bones(arm)
    out = []
    with using_action(arm, action):
        for i in range(n):
            SCN.frame_set(s0 + (i % span))
            bpy.context.view_layer.update()
            out.append([round((arm.matrix_world
                               @ arm.pose.bones[b].matrix).translation.z, 4)
                        for b in bones])
    return out


def snapshot(arm, action, s0, span, n):
    """逐帧抓姿势快照。先抓后写，donor 是主角自己时也不会读写打架。"""
    out = []
    with using_action(arm, action):
        for i in range(n):
            SCN.frame_set(s0 + (i % span))
            bpy.context.view_layer.update()
            out.append({pb.name: pb.rotation_quaternion.copy()
                        for pb in arm.pose.bones})
    return out


timeline = []
FOOT = []
cursor = 1
for act_name, n, cam, move, dk in SHOTS:
    dact = bpy.data.actions.get(act_name)
    if dact is None:
        print('MISS_ACT', act_name)
        continue
    don_arm = DONORS[dk]
    s0 = int(round(dact.frame_range[0]))
    span = int(round(dact.frame_range[1])) - s0 + 1
    step = 0.0
    if move:
        step = -measure_step(don_arm, dact, s0, s0 + span - 1)
        print('STEP', act_name, '%.4f m/frame = %.2f m/s' % (step, step * FPS))
    ftrack = foot_track(don_arm, dact, s0, span, n)
    for i, snap in enumerate(snapshot(don_arm, dact, s0, span, n)):
        for bname, q in snap.items():
            pb = mic.pose.bones.get(bname)
            if pb is None:
                continue
            pb.rotation_quaternion = q
            pb.keyframe_insert('rotation_quaternion', frame=cursor + i)
    timeline.append((cursor, cursor + n - 1, cam, act_name, step))
    FOOT.append({'idx': len(FOOT) + 1, 'act': act_name, 'f0': cursor, 'n': n,
                 'bones': _toe_bones(don_arm), 'z': ftrack})
    cursor += n
    print('BAKED_SHOT', act_name, 'span=%d' % span, n, 'frames',
          timeline[-1][0], '-', timeline[-1][1])

F_END = cursor - 1
print('TIMELINE_END', F_END)
_fj = os.path.join(OUT, 'phx_foot.json')
with open(_fj, 'w', encoding='utf-8') as _f:
    json.dump({'fps': FPS, 'frames': F_END,
               'shots': [{'f0': t[0], 'f1': t[1], 'cam': t[2], 'act': t[3],
                          'move': t[4] != 0.0} for t in timeline],
               'foot': FOOT}, _f)
print('FOOT_JSON', _fj)

# ---- 世界：HDRI 环境，不是纯色棚 ----
# 原来这里是 (0.075,0.080,0.095) 的纯色背景，等于把人放在没有环境的黑洞里。
# A/B 实测（data/motion_out/ab_V0..V3.png）：换成日落 HDRI 后皮肤、金属、布料
# 都有了环境反射，人物“站进了一个世界”。
HDRI_DIR = r'D:\blender\4.5\datafiles\studiolights\world'
world = bpy.data.worlds.new('PHX_W')
SCN.world = world
world.use_nodes = True
_wnt = world.node_tree
_wnt.nodes.clear()
_wout = _wnt.nodes.new('ShaderNodeOutputWorld')
_wtc = _wnt.nodes.new('ShaderNodeTexCoord')
# 照明用的环境贴图
_wenv = _wnt.nodes.new('ShaderNodeTexEnvironment')
_wenv.image = bpy.data.images.load(HDRI_DIR + r'\courtyard.exr',
                                   check_existing=True)
_wmap = _wnt.nodes.new('ShaderNodeMapping')
_wmap.inputs['Rotation'].default_value = (0.0, 0.0, 0.9)
_wnt.links.new(_wtc.outputs['Generated'], _wmap.inputs['Vector'])
_wnt.links.new(_wmap.outputs['Vector'], _wenv.inputs['Vector'])
_wlit = _wnt.nodes.new('ShaderNodeBackground')
_wlit.inputs['Strength'].default_value = 0.85
_wnt.links.new(_wenv.outputs['Color'], _wlit.inputs['Color'])

# 背景和照明必须拆开：Blender 自带 HDRI 只有 200~500KB，当 720x1080 竖幅背景
# 一放大就糊成一块橙色板（v4 预览 120/200 帧实测）。所以相机射线走渐变天空，
# 其余射线（漫反射/反射采样）仍吃 HDRI——环境反射留着，可见背景干净。
_sky = _wnt.nodes.new('ShaderNodeBackground')
_skyramp = _wnt.nodes.new('ShaderNodeValToRGB')
_skyramp.color_ramp.elements[0].position = 0.42
_skyramp.color_ramp.elements[0].color = (0.045, 0.048, 0.055, 1)
_skyramp.color_ramp.elements[1].position = 0.55
_skyramp.color_ramp.elements[1].color = (0.50, 0.465, 0.435, 1)
_skyhi = _skyramp.color_ramp.elements.new(1.0)
_skyhi.color = (0.10, 0.15, 0.28, 1)
_sep = _wnt.nodes.new('ShaderNodeSeparateXYZ')
_zmap = _wnt.nodes.new('ShaderNodeMapRange')
_zmap.inputs['From Min'].default_value = -1.0
_zmap.inputs['From Max'].default_value = 1.0
_wnt.links.new(_wtc.outputs['Generated'], _sep.inputs['Vector'])
_wnt.links.new(_sep.outputs['Z'], _zmap.inputs['Value'])
_wnt.links.new(_zmap.outputs['Result'], _skyramp.inputs['Fac'])
_wnt.links.new(_skyramp.outputs['Color'], _sky.inputs['Color'])
_sky.inputs['Strength'].default_value = 1.0

_lp = _wnt.nodes.new('ShaderNodeLightPath')
_mix = _wnt.nodes.new('ShaderNodeMixShader')
_wnt.links.new(_lp.outputs['Is Camera Ray'], _mix.inputs['Fac'])
_wnt.links.new(_wlit.outputs['Background'], _mix.inputs[1])
_wnt.links.new(_sky.outputs['Background'], _mix.inputs[2])
_wnt.links.new(_mix.outputs['Shader'], _wout.inputs['Surface'])

# 大气透视试过体积雾，撤了：EEVEE 里 Principled Volume 把整幅画面洗成灰白，
# 而且 dance 机位直接全黑（实测 film_prev_0500 全黑，200 帧正常，同一个世界节点）。
# 换成更便宜也更干净的办法：地面放到 2km，地平线退到画面外，地天根本不接缝。
print('WORLD_SPLIT courtyard+gradient_sky')


def area(name, loc, target, energy, size, color=(1, 1, 1)):
    ld = bpy.data.lights.new(name, 'AREA')
    ld.energy = energy
    ld.size = size
    ld.color = color
    ob = bpy.data.objects.new(name, ld)
    SCN.collection.objects.link(ob)
    ob.location = Vector(loc)
    ob.rotation_euler = (Vector(target) - ob.location).to_track_quat(
        '-Z', 'Y').to_euler()
    return ob


# 有 HDRI 打底后 area 灯可以压下来：原来 380/200/380/420 是完全没有环境光时的量，
# 叠在环境光上就过曝（A/B 里 V1 的白色背心差点粘成一团）。
LIGHTS = [
    area('key', (-1.5, -1.8, 2.1), (0, 0, 1.0), 190, 1.6, (1.0, 0.94, 0.86)),
    area('fill', (1.9, -1.4, 1.1), (0, 0, 1.0), 90, 2.2, (0.84, 0.91, 1.0)),
    area('rim', (0.6, 2.0, 2.3), (0, 0, 1.3), 240, 1.4, (0.92, 0.96, 1.0)),
    # 正面大柔光：agree / dance 这类低头或转身的段落光靠 key+fill 会黑脸
    area('face', (0.35, -2.3, 1.55), (0.35, 0, 1.0), 210, 3.4, (1.0, 0.98, 0.95)),
]
_LIGHT_BASE = {ob.name: ob.location.copy() for ob in LIGHTS}

# 定向主光：机位一旦转到侧向，四盏围在正前方的 area 灯就有一半跑到背后，
# 人物只剩环境光平照。太阳灯从侧前方高处下来，-20°~50° 的机位都有形体光。
_sun = bpy.data.lights.new('sun', 'SUN')
_sun.energy = 2.6
_sun.angle = 0.09
_sun.color = (1.0, 0.96, 0.90)
_sun_ob = bpy.data.objects.new('sun', _sun)
SCN.collection.objects.link(_sun_ob)
_sun_ob.rotation_euler = (Vector((0.55, -1.0, 0.72)).normalized()
                          ).to_track_quat('-Z', 'Y').to_euler()

bpy.ops.mesh.primitive_plane_add(size=2000, location=(0, 0, 0))
gm = bpy.data.materials.new('ground')
gm.use_nodes = True
_nt = gm.node_tree
gb = next(n for n in _nt.nodes if n.type == 'BSDF_PRINCIPLED')
# 地面必须有细节：纯色平面上角色前进只会变成原地动脚，位移看不出来。
# 但棋盘格是模型师用去看比例的，放在成片里一眼就是“测试渲图”——
# 换成自由噪波：色值、粗糙度、微凹凸三层都由同一个噪声驱动，既有参照物又不像贴图。
_coord = _nt.nodes.new('ShaderNodeTexCoord')
_noise = _nt.nodes.new('ShaderNodeTexNoise')
_noise.inputs['Scale'].default_value = 3.2
_noise.inputs['Detail'].default_value = 8.0
_nt.links.new(_coord.outputs['Object'], _noise.inputs['Vector'])
_ramp = _nt.nodes.new('ShaderNodeValToRGB')
_ramp.color_ramp.elements[0].position = 0.36
_ramp.color_ramp.elements[0].color = (0.068, 0.078, 0.092, 1)
_ramp.color_ramp.elements[1].position = 0.72
_ramp.color_ramp.elements[1].color = (0.172, 0.183, 0.200, 1)
_nt.links.new(_noise.outputs['Fac'], _ramp.inputs['Fac'])
_nt.links.new(_ramp.outputs['Color'], gb.inputs['Base Color'])
_rgh = _nt.nodes.new('ShaderNodeMapRange')
_rgh.inputs['To Min'].default_value = 0.14
_rgh.inputs['To Max'].default_value = 0.52
_nt.links.new(_noise.outputs['Fac'], _rgh.inputs['Value'])
_nt.links.new(_rgh.outputs['Result'], gb.inputs['Roughness'])
_bump = _nt.nodes.new('ShaderNodeBump')
_bump.inputs['Strength'].default_value = 0.12
_nt.links.new(_noise.outputs['Fac'], _bump.inputs['Height'])
_nt.links.new(_bump.outputs['Normal'], gb.inputs['Normal'])
bpy.context.object.data.materials.append(gm)

# 远景体块试过了，删掉：v4 预览里那些灰色板子又硬又亮，贴着人出现在画面上，
# 比留空地更穿帮（真正的建筑靠体块拼不出来）。空景 + 渐变天空 + 地面噪波已经够用。

def dist(lens, cover):
    """要让画面竖直覆盖 cover 米，相机该站多远（sensor_height=24）。"""
    return cover * lens / LENS_SENSOR_H


def world_bbox(meshes):
    """角色的真实世界包围盒。机位全靠它反推，不拍脑袋写 target 高度。"""
    dg = bpy.context.evaluated_depsgraph_get()
    lo = [1e9] * 3
    hi = [-1e9] * 3
    for m in meshes:
        ev = m.evaluated_get(dg)
        me = ev.to_mesh()
        mw = ev.matrix_world
        for v in me.vertices:
            w = mw @ v.co
            for i in range(3):
                lo[i] = min(lo[i], w[i])
                hi[i] = max(hi[i], w[i])
        ev.to_mesh_clear()
    return lo, hi


BBOX_LO, BBOX_HI = world_bbox(mic_meshes)
Z_LO, Z_HI = BBOX_LO[2], BBOX_HI[2]
X_MID = (BBOX_LO[0] + BBOX_HI[0]) / 2.0
print('BBOX z=%.3f..%.3f height=%.3f x_mid=%.3f'
      % (Z_LO, Z_HI, Z_HI - Z_LO, X_MID))

# 画面竖直要盖住 z0..z1 这段高度，相机高度就放在这段的中点（视线水平，
# 透视不歪），水平目标点对准角色 x 中心。
def _cam(lens, z0, z1, x_off=0.0, az=0.0):
    """az=相机绕角色的方位角：0=正面，>0=向左侧前方。

    原来七个机位全部在 -Y 正前方，只有距离和高度不同——剪出来就是同一个
    镜头拉近拉远，没有任何镜头语言。实测包围盒 x 中心与姿势有关，
    所以拍摄点仍从 X_MID 算起，只把机位绕 z 转开。
    """
    cover = z1 - z0
    cz = (z0 + z1) / 2.0
    d = dist(lens, cover)
    _a = math.radians(az)
    loc = (X_MID + x_off + d * math.sin(_a),
           -d * math.cos(_a), cz)
    return (lens, loc, (X_MID, 0.0, cz))


# ---- 机位 ----
CAMS = {
    'face': _cam(85, Z_HI - 0.36, Z_HI + 0.10, 0.08, 12),
    'full': _cam(50, Z_LO - 0.12, Z_HI + 0.12, 0.28, 0),
    'walk': _cam(58, Z_LO - 0.16, Z_HI + 0.28, 0.50, 32),
    'agree': _cam(72, Z_LO + 0.42, Z_HI + 0.08, 0.28, -18),
    'near': _cam(85, Z_LO + 0.78, Z_HI + 0.06, 0.20, 22),
    'run': _cam(45, Z_LO - 0.28, Z_HI + 0.42, 0.35, 48),
    'dance': _cam(52, Z_LO - 0.24, Z_HI + 0.30, 0.26, 30),
}

# 每个机位必须自己的相机对象：marker 只能切相机对象，切不了同一台相机的摆位
CAM_OBJ = {}
for _k, (_lens, _loc, _tgt) in CAMS.items():
    _cd = bpy.data.cameras.new('CAM_' + _k)
    _cd.sensor_fit = 'VERTICAL'
    _cd.sensor_height = LENS_SENSOR_H
    _cd.lens = _lens
    _cd.dof.use_dof = True
    _cd.dof.aperture_fstop = 2.8
    _ob = bpy.data.objects.new('CAM_' + _k, _cd)
    SCN.collection.objects.link(_ob)
    _ob.location = Vector(_loc)
    _ob.rotation_euler = (Vector(_tgt) - _ob.location).to_track_quat(
        '-Z', 'Y').to_euler()
    _cd.dof.focus_distance = (Vector(_tgt) - Vector(_loc)).length
    CAM_OBJ[_k] = _ob


# ---- 根位移 + 机位跟随 ----
# 前移镜头里角色按实测步速匀速走，机位同步平移，构图不变；其它镜头回原点。
# 硬切之间看不到位置重置，所以不需要维护跨镜头的世界连贯性。
mic_base = mic.location.copy()
for (_f0, _f1, _camk, _name, _step) in timeline:
    _end = _step * (_f1 - _f0)
    for _f, _off in ((_f0, 0.0), (_f1, _end)):
        mic.location = mic_base + Vector((0.0, _off, 0.0))
        mic.keyframe_insert('location', frame=_f)
    if _step:
        _cob = CAM_OBJ[_camk]
        _cbase = _cob.location.copy()
        for _f, _off in ((_f0, 0.0), (_f1, _end)):
            _cob.location = _cbase + Vector((0.0, _off, 0.0))
            _cob.keyframe_insert('location', frame=_f)
        # 灯也必须跟着走：灯留在原点时角色走出光锥就成纯剪影（实测 6.5m 后全黑）
        for _lo in LIGHTS:
            _lb = _LIGHT_BASE[_lo.name]
            for _f, _off in ((_f0, 0.0), (_f1, _end)):
                _lo.location = _lb + Vector((0.0, _off, 0.0))
                _lo.keyframe_insert('location', frame=_f)


def _linear_locations(ob):
    ad = ob.animation_data
    if ad is None or ad.action is None:
        return
    for fc in ad.action.fcurves:
        if 'location' in fc.data_path:
            for kp in fc.keyframe_points:
                kp.interpolation = 'LINEAR'


_linear_locations(mic)
for _c in CAM_OBJ.values():
    _linear_locations(_c)
for _lo in LIGHTS:
    _linear_locations(_lo)


# ---- 渲染设置 ----
SCN.render.engine = 'BLENDER_EEVEE_NEXT'
SCN.eevee.taa_render_samples = 48
SCN.render.resolution_x = 720
SCN.render.resolution_y = 1080
SCN.render.resolution_percentage = 100
SCN.render.fps = FPS
SCN.frame_start = 1
SCN.frame_end = F_END
SCN.render.image_settings.file_format = 'FFMPEG'
SCN.render.ffmpeg.format = 'MPEG4'
SCN.render.ffmpeg.codec = 'H264'
SCN.render.ffmpeg.constant_rate_factor = 'HIGH'
SCN.render.filepath = OUT + r'\phx_film_v4.mp4'
# Filmic 是 3.x 时代的，4.x 的 AgX 高光滚降更自然、肤色不偏绿（A/B 实测 V0 vs V1）
SCN.view_settings.view_transform = 'AgX'
SCN.view_settings.look = 'AgX - Medium High Contrast'
# 有 HDRI 环境光兜底后整体可以压一点曝光，画面不再发灰，暗部才有反差。
SCN.view_settings.exposure = -0.25

# 暗角改为渲染后用 ffmpeg 的 vignette 滤镜加：Compositor 的 MixRGB 在 4.5 里
# 已合并成 CompositorNodeMix，inputs["Color1"] 直接 KeyError（实测 VIGNETTE_SKIP）。
# 后期加还有个好处：暗角强度可调，不用重渲。

# marker 硬切机位
for m in list(SCN.timeline_markers):
    SCN.timeline_markers.remove(m)
for (f0, f1, camk, _n, _mv) in timeline:
    mk = SCN.timeline_markers.new('cam_' + camk, frame=f0)
    mk.camera = CAM_OBJ[camk]
SCN.camera = CAM_OBJ[timeline[0][2]]

if BAKE_ONLY:
    print('BAKE_ONLY_SKIP_RENDER')
elif PREVIEW is None:
    bpy.ops.render.render(animation=True)
    print('FILM_OK', SCN.render.filepath, F_END)
else:
    SCN.render.image_settings.file_format = 'PNG'
    for f in [max(1, min(v, F_END)) for v in PREVIEW]:
        hit = next((t for t in timeline if t[0] <= f <= t[1]), timeline[0])
        SCN.frame_set(f)
        cob = CAM_OBJ[hit[2]]
        SCN.camera = cob
        bpy.context.view_layer.update()
        # 打印真实求值结果：构图偏了要能分清是相机没跟上、还是朝向被改
        print('DBG f=%d cam=(%.2f,%.2f,%.2f) rot=(%.3f,%.3f,%.3f) '\
              'mic=(%.2f,%.2f,%.2f)'
              % (f, cob.location.x, cob.location.y, cob.location.z,
                 cob.rotation_euler.x, cob.rotation_euler.y,
                 cob.rotation_euler.z, mic.location.x, mic.location.y,
                 mic.location.z))
        SCN.render.filepath = OUT + r'\film_prev_%04d.png' % f
        bpy.ops.render.render(write_still=True)
        print('PREVIEW_OK', f, hit[2], 'step=%.4f' % hit[4],
              'char_y=%.2f cam_y=%.2f' % (mic.location.y, cob.location.y))
