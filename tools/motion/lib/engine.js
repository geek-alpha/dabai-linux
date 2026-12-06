// 电影级多 pass 渲染引擎：HDR 浮点场景 → 亮度提取 → 多级 Bloom → ACES 合成
// 场景只负责写一个 render(uv, t) 函数，管线、色彩科学、后处理都在这里。
(function () {
  const VS = window.GLSL.fullscreenVS;

  function compile(gl, type, src, label) {
    const s = gl.createShader(type);
    gl.shaderSource(s, src);
    gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) {
      const log = gl.getShaderInfoLog(s);
      // 把报错行号翻成源码片段，否则只有 "ERROR: 0:137" 根本无从下手
      const m = /ERROR:\s*\d+:(\d+)/.exec(log || '');
      let ctx = '';
      if (m) {
        const ln = parseInt(m[1], 10);
        const lines = src.split('\n');
        for (let i = Math.max(0, ln - 3); i < Math.min(lines.length, ln + 2); i++)
          ctx += (i + 1) + ' | ' + lines[i] + '\n';
      }
      const err = new Error(label + ' 编译失败：' + log + '\n' + ctx);
      window.__error = err.message;
      throw err;
    }
    return s;
  }

  function program(gl, fs, label) {
    const p = gl.createProgram();
    gl.attachShader(p, compile(gl, gl.VERTEX_SHADER, VS, label + '.vs'));
    gl.attachShader(p, compile(gl, gl.FRAGMENT_SHADER, fs, label + '.fs'));
    gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) {
      window.__error = label + ' link 失败：' + gl.getProgramInfoLog(p);
      throw new Error(window.__error);
    }
    return p;
  }

  function tex(gl, w, h) {
    const t = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, t);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA16F, w, h, 0, gl.RGBA, gl.HALF_FLOAT, null);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    return t;
  }

  function fbo(gl, t) {
    const f = gl.createFramebuffer();
    gl.bindFramebuffer(gl.FRAMEBUFFER, f);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, t, 0);
    if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE)
      throw new Error('浮点 FBO 不完整，显卡不支持 RGBA16F 渲染');
    return f;
  }

  const Engine = {
    gl: null, canvas: null, W: 0, H: 0, levels: 4, ssaa: 1,
    prog: {}, bloom: [], passes: 0,

    init(cfg) {
      const canvas = document.getElementById('stage') || document.createElement('canvas');
      canvas.id = 'stage';
      canvas.width = cfg.width;
      canvas.height = cfg.height;
      // 只在 canvas 还没入 DOM 时 append：已存在的 canvas 会被 appendChild
      // 移到 body 末尾，盖住写在它后面的 DOM 文字层（片名就是这么消失的）
      if (!canvas.parentNode) document.body.appendChild(canvas);
      const gl = canvas.getContext('webgl2', {
        antialias: false, alpha: false, depth: false, stencil: false,
        preserveDrawingBuffer: true,          // 截图必须，否则可能抓到已清空的缓冲
        powerPreference: 'high-performance'
      });
      if (!gl) throw new Error('WebGL2 不可用');
      if (!gl.getExtension('EXT_color_buffer_float'))
        throw new Error('缺 EXT_color_buffer_float，做不了 HDR 管线');

      this.gl = gl; this.canvas = canvas;
      this.W = canvas.width; this.H = canvas.height;
      this.ssaa = cfg.ssaa || 1;
      this.levels = cfg.bloomLevels == null ? 4 : cfg.bloomLevels;

      const iw = Math.round(this.W * this.ssaa), ih = Math.round(this.H * this.ssaa);
      this.iw = iw; this.ih = ih;

      gl.bindVertexArray(gl.createVertexArray());
      gl.disable(gl.BLEND); gl.disable(gl.DEPTH_TEST);

      const head = `#version 300 es
precision highp float;
precision highp int;
in vec2 vUv;
out vec4 outColor;
uniform float uTime;
uniform vec2 uRes;
uniform float uFrame;
${window.GLSL.common}
${window.GLSL.camera}
${window.GLSL.color}
`;
      this.prog.scene = program(gl, head + cfg.frag, 'scene');

      // 场景 HDR 缓冲（可超采样）
      this.sceneTex = tex(gl, iw, ih);
      this.sceneFbo = fbo(gl, this.sceneTex);
      this.sceneSrc = { tex: this.sceneTex, fbo: this.sceneFbo, w: iw, h: ih };

      // Bloom 金字塔：每级 ping-pong 两张，做可分离高斯
      this.bloom = [];
      let bw = iw, bh = ih;
      for (let i = 0; i < this.levels; i++) {
        bw = Math.max(1, Math.round(bw / 2));
        bh = Math.max(1, Math.round(bh / 2));
        const a = tex(gl, bw, bh), b = tex(gl, bw, bh);
        this.bloom.push({ a, b, fa: fbo(gl, a), fb: fbo(gl, b), w: bw, h: bh });
      }

      const DS = head + `
uniform sampler2D uSrc;
uniform vec2 uTexel;
uniform float uThreshold;
uniform float uKnee;
void main(){
  // 13-tap 降采样（COD 那套），比 2x2 box 少闪烁
  vec2 t = uTexel;
  vec3 s = texture(uSrc, vUv).rgb * 4.0;
  s += texture(uSrc, vUv + t * vec2(-1.0, -1.0)).rgb;
  s += texture(uSrc, vUv + t * vec2( 1.0, -1.0)).rgb;
  s += texture(uSrc, vUv + t * vec2(-1.0,  1.0)).rgb;
  s += texture(uSrc, vUv + t * vec2( 1.0,  1.0)).rgb;
  s += texture(uSrc, vUv + t * vec2(-2.0,  0.0)).rgb * 0.5;
  s += texture(uSrc, vUv + t * vec2( 2.0,  0.0)).rgb * 0.5;
  s += texture(uSrc, vUv + t * vec2( 0.0, -2.0)).rgb * 0.5;
  s += texture(uSrc, vUv + t * vec2( 0.0,  2.0)).rgb * 0.5;
  s /= 8.0;
  // 软膝阈值：硬阈值会让高光边缘出现跳变
  float l = max(max(s.r, s.g), s.b);
  float soft = clamp(l - uThreshold + uKnee, 0.0, 2.0 * uKnee);
  soft = soft * soft / (4.0 * uKnee + 1e-4);
  float contrib = max(soft, l - uThreshold) / max(l, 1e-4);
  outColor = vec4(s * contrib, 1.0);
}`;
      this.prog.down = program(gl, DS, 'downsample');

      const BLUR = head + `
uniform sampler2D uSrc;
uniform vec2 uDir;      // 已含 texel 缩放
void main(){
  // 9-tap 高斯，权重来自 sigma≈2 的二项式近似
  vec3 c = texture(uSrc, vUv).rgb * 0.227027;
  c += texture(uSrc, vUv + uDir * 1.3846153846).rgb * 0.3162162162;
  c += texture(uSrc, vUv - uDir * 1.3846153846).rgb * 0.3162162162;
  c += texture(uSrc, vUv + uDir * 3.2307692308).rgb * 0.0702702703;
  c += texture(uSrc, vUv - uDir * 3.2307692308).rgb * 0.0702702703;
  outColor = vec4(c, 1.0);
}`;
      this.prog.blur = program(gl, BLUR, 'blur');

      const COMP = head + `
uniform sampler2D uScene;
uniform sampler2D uB0, uB1, uB2, uB3;
uniform float uExposure;
uniform float uBloom;
uniform float uCA;       // 色差
uniform float uVignette;
uniform float uGrain;
uniform float uHalation;
uniform vec3 uTint;
uniform float uFade;
uniform vec2 uSampleOff;

vec3 sampleAA(sampler2D t, vec2 uv){
  // 4 个固定抖动偏移：超采样降采样时当作 4x SSAA，否则只轻微柔化
  vec3 s = texture(t, uv + uSampleOff * vec2( 0.25,  0.25)).rgb;
  s += texture(t, uv + uSampleOff * vec2(-0.25,  0.25)).rgb;
  s += texture(t, uv + uSampleOff * vec2( 0.25, -0.25)).rgb;
  s += texture(t, uv + uSampleOff * vec2(-0.25, -0.25)).rgb;
  return s * 0.25;
}

void main(){
  vec2 uv = vUv;
  vec2 c = uv - 0.5;
  float r2 = dot(c, c);

  // 色差：越靠边越分离，中心保持锐利——真实镜头就是这样
  vec2 off = c * uCA * r2;
  vec3 col;
  col.r = sampleAA(uScene, uv + off).r;
  col.g = sampleAA(uScene, uv).g;
  col.b = sampleAA(uScene, uv - off).b;

  // Bloom：近层锐利、远层弥散，权重按级递减做出"光晕呼吸"
  vec3 bl = texture(uB0, uv).rgb * 0.55
          + texture(uB1, uv).rgb * 0.42
          + texture(uB2, uv).rgb * 0.33
          + texture(uB3, uv).rgb * 0.26;
  col += bl * uBloom * uTint;

  // Halation：底片背层反射造成的暖红溢出，只加在极亮处
  float lum = dot(col, vec3(0.2126, 0.7152, 0.0722));
  col += texture(uB1, uv).rgb * uHalation * smoothstep(0.55, 1.6, lum) * vec3(1.0, 0.42, 0.22);

  col *= uExposure;
  col *= uTint;

  // 暗角：在线性空间做，避免把暗部压成死黑
  float vig = smoothstep(1.05, 0.18, length(c) * uVignette);
  col *= mix(0.35, 1.0, vig);

  col = aces(col);
  col = linearToSrgb(col);

  // 颗粒加在 sRGB 空间：底片颗粒是银盐显影后的事，不在线性域。
  // 权重中间调最高：纯黑处加颗粒会变雪花噪点（背景永远压不纯黑），纯白处会被冲掉
  float g = grain(gl_FragCoord.xy, uTime * 24.0, uGrain);
  float gw = smoothstep(0.015, 0.10, lum) * (1.0 - smoothstep(0.70, 1.0, lum));
  col += g * gw;

  col *= uFade;
  outColor = vec4(clamp(col, 0.0, 1.0), 1.0);
}`;
      this.prog.comp = program(gl, COMP, 'composite');

      // 统一取 uniform 位置，渲染循环里零查找
      this.u = {};
      const cache = (p, name, names) => {
        this.u[name] = {};
        for (const n of names) this.u[name][n] = gl.getUniformLocation(p, n);
      };
      cache(this.prog.scene, 'scene', ['uTime', 'uRes', 'uFrame']);
      cache(this.prog.down, 'down', ['uSrc', 'uTexel', 'uThreshold', 'uKnee', 'uTime', 'uRes', 'uFrame']);
      cache(this.prog.blur, 'blur', ['uSrc', 'uDir', 'uTime', 'uRes', 'uFrame']);
      cache(this.prog.comp, 'comp', ['uScene', 'uB0', 'uB1', 'uB2', 'uB3', 'uExposure',
        'uBloom', 'uCA', 'uVignette', 'uGrain', 'uHalation', 'uTint', 'uFade',
        'uSampleOff', 'uTime', 'uRes', 'uFrame']);

      this.post = Object.assign({
        exposure: 1.0, bloom: 0.55, ca: 0.006, vignette: 1.05,
        grain: 0.018, halation: 0.22, fade: 1.0, threshold: 0.75, knee: 0.35,
        tint: [1.0, 1.0, 1.0]
      }, cfg.post || {});

      this.draw(0);
    },

    bindTex(unit, t, loc) {
      const gl = this.gl;
      gl.activeTexture(gl.TEXTURE0 + unit);
      gl.bindTexture(gl.TEXTURE_2D, t);
      gl.uniform1i(loc, unit);
    },

    draw(t) {
      const gl = this.gl, u = this.u;

      // 1) 场景 → HDR 浮点缓冲
      gl.bindFramebuffer(gl.FRAMEBUFFER, this.sceneFbo);
      gl.viewport(0, 0, this.iw, this.ih);
      gl.useProgram(this.prog.scene);
      gl.uniform1f(u.scene.uTime, t);
      gl.uniform1f(u.scene.uFrame, t * 60.0);
      gl.uniform2f(u.scene.uRes, this.iw, this.ih);
      gl.drawArrays(gl.TRIANGLES, 0, 3);

      // 2) Bloom 金字塔：降采样 + 各级可分离模糊
      if (this.levels > 0) {
        gl.useProgram(this.prog.down);
        let src = this.sceneSrc;
        for (let i = 0; i < this.levels; i++) {
          const b = this.bloom[i];
          gl.bindFramebuffer(gl.FRAMEBUFFER, b.fa);
          gl.viewport(0, 0, b.w, b.h);
          gl.uniform1f(u.down.uTime, t);
          this.bindTex(0, src.tex, u.down.uSrc);
          gl.uniform2f(u.down.uTexel, 1 / src.w, 1 / src.h);
          // 第一级才做亮度提取，之后只做柔化——否则暗部会被反复提亮成灰雾
          gl.uniform1f(u.down.uThreshold, i === 0 ? this.post.threshold : 0.0);
          gl.uniform1f(u.down.uKnee, i === 0 ? this.post.knee : 1.0);
          gl.drawArrays(gl.TRIANGLES, 0, 3);
          src = { tex: b.a, w: b.w, h: b.h };
        }

        gl.useProgram(this.prog.blur);
        for (let i = 0; i < this.levels; i++) {
          const b = this.bloom[i];
          for (let pass = 0; pass < 2; pass++) {
            const horizontal = pass === 0;
            gl.bindFramebuffer(gl.FRAMEBUFFER, horizontal ? b.fb : b.fa);
            gl.viewport(0, 0, b.w, b.h);
            gl.uniform1f(u.blur.uTime, t);
            this.bindTex(0, horizontal ? b.a : b.b, u.blur.uSrc);
            gl.uniform2f(u.blur.uDir,
              horizontal ? 1 / b.w : 0, horizontal ? 0 : 1 / b.h);
            gl.drawArrays(gl.TRIANGLES, 0, 3);
          }
        }
      }

      // 3) 合成到屏幕
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      gl.viewport(0, 0, this.W, this.H);
      gl.useProgram(this.prog.comp);
      const cu = u.comp;
      this.bindTex(0, this.sceneTex, cu.uScene);
      for (let i = 0; i < 4; i++) {
        const b = this.bloom[Math.min(i, this.levels - 1)];
        gl.activeTexture(gl.TEXTURE1 + i);
        gl.bindTexture(gl.TEXTURE_2D, b ? b.a : this.sceneTex);
        gl.uniform1i(cu['uB' + i], 1 + i);
      }
      gl.uniform1f(cu.uTime, t);
      gl.uniform2f(cu.uRes, this.W, this.H);
      gl.uniform1f(cu.uExposure, this.post.exposure);
      gl.uniform1f(cu.uBloom, this.post.bloom);
      gl.uniform1f(cu.uCA, this.post.ca);
      gl.uniform1f(cu.uVignette, this.post.vignette);
      gl.uniform1f(cu.uGrain, this.post.grain);
      gl.uniform1f(cu.uHalation, this.post.halation);
      gl.uniform1f(cu.uFade, this.post.fade);
      gl.uniform3f(cu.uTint, this.post.tint[0], this.post.tint[1], this.post.tint[2]);
      gl.uniform2f(cu.uSampleOff,
        this.ssaa > 1 ? 1 / this.W : 0.6 / this.W,
        this.ssaa > 1 ? 1 / this.H : 0.6 / this.H);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
      gl.finish();
      this.passes++;
    }
  };

  window.Engine = Engine;
  window.__seek = (ms) => {
    if (window.SCENE && typeof window.SCENE.onFrame === 'function')
      window.SCENE.onFrame(ms / 1000, Engine);
    Engine.draw(ms / 1000);
  };
  window.__waitFor = async () => {
    if (window.SCENE && typeof window.SCENE.ready === 'function')
      await window.SCENE.ready();
    Engine.draw(0);
    await new Promise(r => requestAnimationFrame(r));
  };
})();
