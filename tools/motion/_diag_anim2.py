"""诊断2：清空 NLA 后单条动作能否驱动骨骼；找出会动的骨头。"""
import bpy

A = r"D:\AI\dabai\data\motion_assets\RobotExpressive.glb"
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=A)
arm = next(o for o in bpy.data.objects if o.type == "ARMATURE")
ad = arm.animation_data
print("[d] bones:", [b.name for b in arm.pose.bones][:12])

# 清空 NLA，避免覆盖
for t in list(ad.nla_tracks):
    ad.nla_tracks.remove(t)
print("[d] nla cleared ->", len(ad.nla_tracks))

act = next(a for a in bpy.data.actions if "Walking" in a.name)
ad.action = act
if len(act.slots):
    ad.action_slot = act.slots[0]

# 找 fcurve 里有明显变化的骨名
moving = set()
for fc in act.fcurves:
    vals = [k.co[1] for k in fc.keyframe_points]
    if vals and (max(vals) - min(vals)) > 0.05:
        moving.add(fc.data_path.split('"')[1] if '"' in fc.data_path else fc.data_path)
print("[d] moving bones:", sorted(moving)[:15])

probe = sorted(moving)[0] if moving else arm.pose.bones[0].name
pb = arm.pose.bones.get(probe)
print("[d] probe bone:", probe)
for f in (0, 4, 8, 12, 16, 20):
    bpy.context.scene.frame_set(f)
    bpy.context.view_layer.update()
    mw = pb.matrix.translation
    print(f"[d] f={f} loc={tuple(round(v,4) for v in mw)} quat={tuple(round(v,4) for v in pb.rotation_quaternion)}")

# 检查 KEHead slot 对应什么（表情）
print("[d] KEHead slot fcurves:")
for a in bpy.data.actions:
    for fc in a.fcurves:
        if "key_blocks" in fc.data_path or "KEHead" in fc.data_path:
            print("[d]  ", a.name, fc.data_path, fc.array_index)
            break
