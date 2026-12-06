#!/usr/bin/env python3
"""探测 headless Chromium 的 WebGL2 能力与真实帧时间，决定渲染方案精度上限。"""
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

PAGE = r"""
<!doctype html><meta charset="utf-8">
<canvas id="c" width="1920" height="1080"></canvas>
<script>
const c = document.getElementById('c');
const gl = c.getContext('webgl2', {antialias:false, preserveDrawingBuffer:true});
const out = {ok: !!gl};
if (gl) {
  const dbg = gl.getExtension('WEBGL_debug_renderer_info');
  out.renderer = dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER);
  out.vendor = dbg ? gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR);
  out.version = gl.getParameter(gl.VERSION);
  out.maxTex = gl.getParameter(gl.MAX_TEXTURE_SIZE);
  out.maxSamples = gl.getParameter(gl.MAX_SAMPLES);
  out.colorFloat = !!gl.getExtension('EXT_color_buffer_float');
  out.floatLinear = !!gl.getExtension('OES_texture_float_linear');
  out.floatBlend = !!gl.getExtension('EXT_float_blend');
  out.maxDrawBuf = gl.getParameter(gl.MAX_DRAW_BUFFERS);

  const vs = `#version 300 es
  in vec2 p; void main(){ gl_Position = vec4(p,0,1); }`;
  // 64 步体积光线步进 + fbm 噪声：接近正片单个镜头的真实负载
  const fs = `#version 300 es
  precision highp float;
  out vec4 o;
  uniform float uT; uniform vec2 uRes;
  float hash(vec3 p){ p=fract(p*0.3183099+0.1); p*=17.0; return fract(p.x*p.y*p.z*(p.x+p.y+p.z)); }
  float noise(vec3 x){ vec3 i=floor(x), f=fract(x); f=f*f*(3.0-2.0*f);
    return mix(mix(mix(hash(i),hash(i+vec3(1,0,0)),f.x),mix(hash(i+vec3(0,1,0)),hash(i+vec3(1,1,0)),f.x),f.y),
               mix(mix(hash(i+vec3(0,0,1)),hash(i+vec3(1,0,1)),f.x),mix(hash(i+vec3(0,1,1)),hash(i+vec3(1,1,1)),f.x),f.y),f.z); }
  float fbm(vec3 p){ float a=0.5,s=0.0; for(int i=0;i<5;i++){ s+=a*noise(p); p*=2.02; a*=0.5; } return s; }
  float map(vec3 p){ return length(p-vec3(0,0,3.0))-1.0 - 0.35*fbm(p*1.7+uT*0.2); }
  void main(){
    vec2 uv=(gl_FragCoord.xy-0.5*uRes)/uRes.y;
    vec3 ro=vec3(0,0,0), rd=normalize(vec3(uv,1.4));
    float t=0.0, acc=0.0;
    for(int i=0;i<64;i++){
      vec3 p=ro+rd*t;
      float d=map(p);
      acc += exp(-abs(d)*3.0)*0.02;
      t += max(d*0.15, 0.02);
      if(t>9.0) break;
    }
    o=vec4(vec3(acc*1.4, acc*1.1, acc), 1.0);
  }`;
  const mk = (t, s) => { const sh = gl.createShader(t); gl.shaderSource(sh, s); gl.compileShader(sh);
    if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(sh)); return sh; };
  const prog = gl.createProgram();
  gl.attachShader(prog, mk(gl.VERTEX_SHADER, vs));
  gl.attachShader(prog, mk(gl.FRAGMENT_SHADER, fs));
  gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog));
  gl.useProgram(prog);
  const buf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1,-1, 3,-1, -1,3]), gl.STATIC_DRAW);
  const loc = gl.getAttribLocation(prog, 'p');
  gl.enableVertexAttribArray(loc);
  gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
  const uT = gl.getUniformLocation(prog, 'uT'), uR = gl.getUniformLocation(prog, 'uRes');
  gl.uniform2f(uR, 1920, 1080);

  // 画一帧 + readPixels 强制同步，模拟逐帧截图路径
  const px = new Uint8Array(4);
  const drawOnce = (t) => { gl.uniform1f(uT, t); gl.drawArrays(gl.TRIANGLES, 0, 3);
                            gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, px); };
  drawOnce(0.0); // 首帧含编译预热，不计入
  const N = 8, t0 = performance.now();
  for (let i = 0; i < N; i++) drawOnce(i * 0.05);
  out.msPerFrame = (performance.now() - t0) / N;
  out.compiles = true;
}
window.__probe = out;
</script>
"""

CONFIGS = {
    "default": [],
    "angle_d3d11": ["--use-angle=d3d11", "--enable-gpu"],
    "swiftshader": ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--disable-gpu-sandbox"],
}


def run(name, args):
    tmp = Path("data/_vf2tmp/_glprobe.html")
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(PAGE, encoding="utf-8")
    t0 = time.time()
    try:
        with sync_playwright() as pw:
            b = pw.chromium.launch(headless=True, args=args)
            pg = b.new_page(viewport={"width": 1920, "height": 1080})
            pg.goto(tmp.resolve().as_uri())
            pg.wait_for_function("window.__probe !== undefined", timeout=60000)
            info = pg.evaluate("window.__probe")
            b.close()
        info["config"] = name
        info["launch_s"] = round(time.time() - t0, 2)
        return info
    except Exception as e:  # noqa: BLE001
        return {"config": name, "ok": False, "error": str(e)[:400]}


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    results = [run(k, v) for k, v in CONFIGS.items()]
    for r in results:
        if r.get("ok") and "msPerFrame" in r:
            r["est_900f_s"] = round(r["msPerFrame"] * 900 / 1000, 1)
        print(json.dumps(r, ensure_ascii=False, indent=2))
    Path("data/_vf2tmp/gl_probe_result.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
