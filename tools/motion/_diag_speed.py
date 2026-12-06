"""隔离测时：build_stage / setup_render 在空场景里各要多久。"""
import sys
import time

sys.path.insert(0, r'D:\AI\dabai\tools\motion')
sys.stdout.reconfigure(line_buffering=True)

import phx_stage      # noqa: E402

t = time.time()
phx_stage.build_stage()
print('build_stage %.2fs' % (time.time() - t))

t = time.time()
phx_stage.setup_render()
print('setup_render %.2fs' % (time.time() - t))
print('DIAG_DONE')
