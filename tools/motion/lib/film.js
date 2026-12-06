// 1936 年的放映机质感层。
//
// 为什么必须做这些"缺陷"：观众判断一段影像是"老电影"还是"3D 渲染"，
// 靠的从来不是内容，而是介质痕迹——片门抓不牢画面在跳、颗粒在翻滚、
// 划痕偶发划过、弧光灯亮度在呼吸。画面干净得像屏幕，内容再足也只会被读成 CG。
//
// 全部状态是时间的纯函数：同一毫秒渲染两次，逐像素一致。
(function () {
  const W = 1440, H = 1080;
  let FPS = 24;

  // 只有六级灰。卡通不靠渐变塑形，靠剪影和线条。
  const PAL = {
    ink: '#0b0b0c',     // 描边、剪影
    deep: '#1f1f20',
    dark: '#43433f',
    mid: '#77776f',
    light: '#b2ada2',
    paper: '#e6e0d2',   // 老纸白：纯白会让颗粒和暗角无处附着
  };

  function mulberry32(seed) {
    let a = seed >>> 0;
    return function () {
      a = (a + 0x6D2B79F5) >>> 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }
  const clamp = (x, a, b) => (x < a ? a : x > b ? b : x);
  const smooth = (x) => { x = clamp(x, 0, 1); return x * x * (3 - 2 * x); };

  // ---------- 素材预生成 ----------

  let main = null, mctx = null;
  let content = null;          // 场景画在这一层，合成时才施加抖动
  let grain = [];              // 预生成颗粒贴图：每帧现算 150 万像素会掉到 8fps

  function makeGrain(count) {
    for (let k = 0; k < count; k++) {
      const c = document.createElement('canvas');
      c.width = W; c.height = H;
      const g = c.getContext('2d');
      const img = g.createImageData(W, H);
      const r = mulberry32(9137 + k * 733);
      const d = img.data;
      for (let i = 0; i < W * H; i++) {
        // 三角分布而非均匀分布：均匀噪声像电视雪花，胶片颗粒是丛聚的
        const v = ((r() + r() - 1) * 0.5 + 0.5) * 255;
        const p = i << 2;
        d[p] = d[p + 1] = d[p + 2] = v;
        d[p + 3] = 255;
      }
      g.putImageData(img, 0, 0);
      grain.push(c);
    }
  }

  function setup(canvas, fps) {
    FPS = fps || 24;
    canvas.width = W; canvas.height = H;
    mctx = canvas.getContext('2d');
    content = document.createElement('canvas');
    content.width = W; content.height = H;
    main = canvas;
    makeGrain(6);
    return content.getContext('2d');
  }

  // ---------- 胶片介质 ----------

  // 片门跳动：每帧独立的横向抖 + 一条低频横移。
  // 纯低频会像镜头在飘，纯白噪声又像数字抖动，两者叠加才像机械。
  function shake(t) {
    const fr = Math.round(t * FPS);
    const r = mulberry32(fr * 7919 + 13);
    return {
      x: (r() - 0.5) * 1.9 + 0.85 * Math.sin(t * 2.1),
      y: (r() - 0.5) * 1.5 + 0.60 * Math.sin(t * 1.7 + 1.1),
    };
  }

  function dust(ctx, t) {
    const fr = Math.round(t * FPS);
    const r = mulberry32(fr * 104729 + 7);
    // 划痕：细竖线，约四成帧有
    if (r() < 0.42) {
      const n = 1 + (r() * 2 | 0);
      for (let i = 0; i < n; i++) {
        ctx.fillStyle = 'rgba(232,226,212,' + (0.05 + r() * 0.11).toFixed(3) + ')';
        ctx.fillRect(r() * W, 0, 0.8 + r() * 1.5, H);
      }
    }
    // 灰尘与毛絮：偶发，位置任意
    if (r() < 0.15) {
      for (let i = 0; i < 3; i++) {
        const x = r() * W, y = r() * H, s = 1.5 + r() * 5;
        ctx.fillStyle = 'rgba(18,18,18,' + (0.25 + r() * 0.4).toFixed(2) + ')';
        ctx.beginPath();
        ctx.ellipse(x, y, s, s * (0.5 + r()), r() * 3.14, 0, 6.2832);
        ctx.fill();
      }
    }
  }

  function finish(t, opts) {
    opts = opts || {};
    const sh = shake(t);
    const fr = Math.round(t * FPS);

    mctx.setTransform(1, 0, 0, 1, 0, 0);
    mctx.fillStyle = '#000';
    mctx.fillRect(0, 0, W, H);
    mctx.drawImage(content, sh.x, sh.y);

    // 颗粒用 overlay 混合：正片叠底会把中间调压死，滤色又会发灰。
    // 必须用 pattern 一次铺满——两次 drawImage 拼接会在接缝处叠出亮度断层，
    // 成片里就是画面上突然出现一条竖直的硬边。
    const g = grain[fr % grain.length];
    mctx.save();
    mctx.globalCompositeOperation = 'overlay';
    mctx.globalAlpha = opts.grain == null ? 0.17 : opts.grain;
    const pat = mctx.createPattern(g, 'repeat');
    if (pat) {
      mctx.fillStyle = pat;
      mctx.fillRect(0, 0, W, H);
    }
    mctx.restore();

    mctx.save();
    dust(mctx, t);

    // 弧光灯呼吸：整体亮度有极缓慢的起伏，否则观众潜意识里读到的是"背光屏"
    const fl = 0.018 * Math.sin(t * 11.3) + 0.012 * Math.sin(t * 3.1 + 2.0);
    mctx.globalCompositeOperation = 'lighter';
    mctx.fillStyle = 'rgba(255,248,232,' + Math.max(0, fl).toFixed(4) + ')';
    mctx.fillRect(0, 0, W, H);
    if (fl < 0) {
      mctx.globalCompositeOperation = 'source-over';
      mctx.fillStyle = 'rgba(0,0,0,' + (-fl).toFixed(4) + ')';
      mctx.fillRect(0, 0, W, H);
    }
    mctx.restore();

    // 暗角：放映镜头边缘失光，也是把观众视线按回画心的唯一手段
    const vg = mctx.createRadialGradient(W / 2, H / 2, H * 0.30, W / 2, H / 2, H * 0.90);
    vg.addColorStop(0, 'rgba(0,0,0,0)');
    vg.addColorStop(0.58, 'rgba(0,0,0,0.14)');
    vg.addColorStop(1, 'rgba(0,0,0,0.88)');
    mctx.fillStyle = vg;
    mctx.fillRect(0, 0, W, H);
  }

  // ---------- 默片语汇 ----------

  // 圆形遮罩：r 为负时露黑（iris out），feather 用多层递增半径模拟羽化
  function iris(ctx, cx, cy, r, feather) {
    feather = feather || 34;
    const layers = 5;
    for (let i = 0; i < layers; i++) {
      const rr = Math.max(0, r - feather * (i / layers) * 0.9);
      ctx.save();
      ctx.beginPath();
      ctx.rect(-W, -H, W * 3, H * 3);
      ctx.arc(cx, cy, Math.max(rr, 0.1), 0, 6.2832, true);
      ctx.fillStyle = '#000';
      ctx.fill();
      ctx.restore();
    }
    // 遮罩边缘的虚光：真实 iris 是镜头叶片，边缘被光晕染
    if (r > 2) {
      const g = ctx.createRadialGradient(cx, cy, Math.max(0, r - feather), cx, cy, r + 4);
      g.addColorStop(0, 'rgba(0,0,0,0)');
      g.addColorStop(1, 'rgba(0,0,0,0.82)');
      ctx.beginPath();
      ctx.arc(cx, cy, r + 6, 0, 6.2832);
      ctx.lineWidth = feather * 1.7;
      ctx.strokeStyle = g;
      ctx.stroke();
    }
  }

  // 默片字幕卡：黑底白字，双层装饰椭圆框。
  // 用宋体而非黑体——衬线才是 1936 年印刷物的笔迹。
  function intertitle(ctx, lines, opts) {
    opts = opts || {};
    ctx.fillStyle = '#08080a';
    ctx.fillRect(0, 0, W, H);

    const cx = W / 2, cy = H / 2;
    const bw = opts.w || 780, bh = opts.h || 400;
    if (opts.frame !== false) {
      ctx.strokeStyle = 'rgba(226,220,204,0.62)';
      ctx.lineWidth = 2.4;
      ctx.beginPath();
      ctx.ellipse(cx, cy, bw / 2, bh / 2, 0, 0, 6.2832);
      ctx.stroke();
      ctx.strokeStyle = 'rgba(226,220,204,0.30)';
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.ellipse(cx, cy, bw / 2 - 16, bh / 2 - 16, 0, 0, 6.2832);
      ctx.stroke();
    }

    const arr = Array.isArray(lines) ? lines : [lines];
    let y = cy - (arr.length - 1) * (opts.gap || 62) / 2;
    for (let i = 0; i < arr.length; i++) {
      const it = typeof arr[i] === 'string' ? { text: arr[i] } : arr[i];
      ctx.font = (it.font || (it.size || 46) + 'px "Georgia","SimSun",serif');
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillStyle = it.color || 'rgba(230,224,210,0.95)';
      ctx.fillText(it.text, cx, y);
      y += (opts.gap || 62);
    }
  }

  window.FILM = {
    W, H, PAL, setup, finish, iris, intertitle, shake, clamp, smooth, rnd: mulberry32,
    get content() { return content; },
    get fps() { return FPS; },
  };
})();
