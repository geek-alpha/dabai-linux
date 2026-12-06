"""扫 Polygonal Mind CC0 资产索引，筛出角色类模型直链。"""
import json
import glob
import os
import re
import sys

ROOT = sys.argv[1] if len(sys.argv) > 1 else r"D:\AI\dabai\data\motion_assets\open-source-3D-assets-main"
KEY = re.compile(r"char|human|person|avatar|man_|woman|robot|kid|child|people|face|body|crowd|npc", re.I)

rows = []
for f in glob.glob(os.path.join(ROOT, "data", "assets", "*.json")):
    try:
        data = json.load(open(f, encoding="utf-8"))
    except Exception:
        continue
    if not isinstance(data, list):
        continue
    for it in data:
        name = it.get("name") or ""
        if KEY.search(name) and (it.get("model_file_url") or "").lower().endswith(".glb"):
            rows.append({
                "proj": os.path.basename(f).replace(".json", ""),
                "name": name,
                "url": it["model_file_url"],
                "thumb": it.get("thumbnail_url", ""),
            })

print(f"[scan] 总命中 {len(rows)} 个候选")
for r in rows[:60]:
    print(f"  {r['proj']:28s} {r['name']}")
json.dump(rows, open(os.path.join(os.path.dirname(ROOT), "cc0_chars.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
print("[scan] 落盘 cc0_chars.json")
