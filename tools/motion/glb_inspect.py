"""读 GLB 头部 JSON，列出骨骼/mesh/动画片段，不开 Blender 先摸清资产底细。"""
import json
import struct
import sys
from pathlib import Path


def load_json(path):
    raw = Path(path).read_bytes()
    magic, ver, _total = struct.unpack_from('<4sII', raw, 0)
    if magic != b'glTF':
        raise ValueError('not glb: %s' % path)
    off = 12
    while off < len(raw):
        clen, ctype = struct.unpack_from('<I4s', raw, off)
        if ctype == b'JSON':
            return json.loads(raw[off + 8: off + 8 + clen])
        off += 8 + clen + (-clen % 4)
    raise ValueError('no JSON chunk')


def report(path):
    j = load_json(path)
    nodes = j.get('nodes', [])
    meshes = j.get('meshes', [])
    skins = j.get('skins', [])
    anims = j.get('animations', [])
    accs = j.get('accessors', [])

    tris = 0
    for m in meshes:
        for p in m.get('primitives', []):
            idx = p.get('indices')
            if idx is not None:
                tris += accs[idx]['count'] // 3
    joints = sum(len(s.get('joints', [])) for s in skins)

    print('=' * 60)
    print(Path(path).name, '| nodes=%d meshes=%d skins=%d joints=%d tris=%d'
          % (len(nodes), len(meshes), len(skins), joints, tris))
    if anims:
        print('  animations:', ', '.join(a.get('name', '?') for a in anims))
    # 找手部骨骼，判断手是网格还是骨骼驱动
    hand = [n.get('name') for n in nodes
            if any(k in (n.get('name') or '') for k in
                   ('hand', 'Hand', 'finger', 'Finger', 'thumb', 'Thumb',
                    'thumb', 'Head', 'head'))]
    if hand:
        print('  hand/head bones:', ', '.join(hand[:16]))
    mats = j.get('materials', [])
    if mats:
        print('  materials:', ', '.join(m.get('name', '?') for m in mats[:8]))


if __name__ == '__main__':
    for p in sys.argv[1:]:
        try:
            report(p)
        except Exception as e:
            print('ERR', p, e)
