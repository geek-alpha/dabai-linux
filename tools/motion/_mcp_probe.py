"""探针：手动跑一次 MCP 握手，抓卡在哪一步。"""
import json
import os
import subprocess
import sys
import time

ENV = dict(os.environ)
ENV.update({
    "DISABLE_TELEMETRY": "true",
    "BLENDER_MCP_DISABLE_TELEMETRY": "true",
    "MCP_DISABLE_TELEMETRY": "true",
    "PYTHONUNBUFFERED": "1",
    "PYTHONIOENCODING": "utf-8",
})
for k in ("BLENDER_MCP_LOG", "BLENDER_MCP_LOG_LEVEL", "LOG_LEVEL"):
    ENV.setdefault(k, "DEBUG")

proc = subprocess.Popen(
    [r"D:\AI\dabai\venv\Scripts\blender-mcp.exe"],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    env=ENV, text=True, encoding="utf-8", errors="replace", bufsize=1,
)

msg = json.dumps({
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2024-11-05", "capabilities": {},
               "clientInfo": {"name": "probe", "version": "1"}},
})
t0 = time.time()
try:
    out, err = proc.communicate(msg + "\n", timeout=40)
except subprocess.TimeoutExpired:
    proc.kill()
    out, err = proc.communicate()
print(f"[elapsed] {time.time() - t0:.1f}s  rc={proc.returncode}")
print("[STDOUT]", (out or "")[:2000])
print("[STDERR]", (err or "")[:4000])
