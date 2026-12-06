"""诊断 glTF 导入后动作是否真正驱动骨骼。"""
import bpy
import sys
import os

A = r"D:\AI\dabai\data\motion_assets\RobotExpressive.glb"
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=A)
arm = next(o for o in bpy.data.objects if o.type == "ARMATURE")
print("[d] armature", arm.name, "bones", len(arm.pose.bones))
ad = arm.animation_data
print("[d] anim_data", ad)
if ad:
    print("[d] action", ad.action.name if ad.action else None)
    try:
        print("[d] slot", ad.action_slot)
    except Exception as e:
        print("[d] slot err", e)
    print("[d] nla_tracks", [(t.name, t.strips[0].name if t.strips else None) for t in ad.nla_tracks])
for aidx, a in enumerate(bpy.data.actions):
    print(f"[d] action[{aidx}] {a.name} range={tuple(a.frame_range)} fcurves={len(a.fcurves)}")
    try:
        print(f"[d]   slots={[s.identifier for s in a.slots]}")
    except Exception as e:
        print("[d]   slots err", e)

# 尝试直接分配 Walking
act = next((a for a in bpy.data.actions if "Walk" in a.name), None)
print("[d] pick", act.name if act else None)
if ad is None:
    ad = arm.animation_data_create()
ad.action = act
try:
    if len(act.slots):
        ad.action_slot = act.slots[0]
        print("[d] assigned slot", act.slots[0].identifier)
except Exception as e:
    print("[d] assign slot err", e)

pb = arm.pose.bones[0]
for f in (0, 6, 12, 18, 22):
    bpy.context.scene.frame_set(f)
    bpy.context.view_layer.update()
    print(f"[d] f={f} bone={pb.name} loc={tuple(round(v,4) for v in pb.matrix.translation)} "
          f"quat={tuple(round(v,4) for v in pb.rotation_quaternion)}")
