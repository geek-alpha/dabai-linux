"""Blender GUI 启动钩子：启用 MCP 插件并在 9877 开 socket server（9876 被 ddns-go 占用）。"""
import traceback

import addon_utils
import bpy

LOG = r"D:\AI\dabai\data\_dl\mcp_boot.log"
PORT = 9877


def w(msg):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(str(msg) + "\n")
    print("[MCP-BOOT]", msg)


open(LOG, "w", encoding="utf-8").close()
w(f"blender {bpy.app.version_string}")

try:
    w("enable -> " + str(addon_utils.enable("blender_mcp", default_set=True, persistent=True)))
except Exception:
    w("enable failed:\n" + traceback.format_exc())

try:
    bpy.context.scene.blendermcp_port = PORT
    bpy.context.scene.blendermcp_auto_start_server = True
    w(f"port set to {bpy.context.scene.blendermcp_port}")
    w("start_server -> " + str(bpy.ops.blendermcp.start_server()))
except Exception:
    w("start_server failed:\n" + traceback.format_exc())

w("running flag: " + str(getattr(bpy.context.scene, "blendermcp_server_running", "?")))
w("DONE")
