// 叙事层：确定性旁白字幕。
// 只做机制，台词归各场景自己写——两个片子节奏不同，不该共享一份文本。
// 全部状态是时间的纯函数：同一毫秒渲染两次，字幕位置逐字节一致。
(function () {
  function clamp01(x) { return x < 0 ? 0 : x > 1 ? 1 : x; }
  function smooth(x) { x = clamp01(x); return x * x * (3 - 2 * x); }

  const FADE_IN = 0.55;
  const FADE_OUT = 0.70;

  let cues = [];
  let nodes = [];
  let root = null;

  function build(c, i) {
    const el = document.createElement('div');
    el.className = 'cue' + (c.align === 'left' ? ' left' : '');
    if (c.size === 'big') el.className += ' big';
    // 副句单独一行、更小更灰：主句给冲击，副句给信息
    if (c.sub) {
      const m = document.createElement('div');
      m.className = 'main';
      m.textContent = c.text;
      const s = document.createElement('div');
      s.className = 'sub';
      s.textContent = c.sub;
      el.appendChild(m);
      el.appendChild(s);
    } else {
      el.textContent = c.text;
    }
    el.style.opacity = '0';
    root.appendChild(el);
    return el;
  }

  // 默认版式。场景要改就在自己的 <style> 里用更高特异性覆盖，
  // 别在这里加开关——两套片子口味不同，机制层不该长偏好。
  const CSS = `
#story{position:fixed;inset:0;pointer-events:none;z-index:10;
  font-family:'Microsoft YaHei','Noto Sans SC',sans-serif}
#story .cue{position:absolute;left:8vw;right:8vw;bottom:9.5vh;z-index:1;
  text-align:center;color:rgba(240,238,232,0.96);
  font-weight:300;font-size:2.55vw;letter-spacing:0.10em;line-height:1.48;
  text-shadow:0 2px 34px rgba(0,0,0,0.94),0 0 3px rgba(0,0,0,0.7)}
#story .cue .sub{margin-top:1.1vh;font-size:1.24vw;letter-spacing:0.15em;
  color:rgba(228,226,218,0.58);text-shadow:0 2px 22px rgba(0,0,0,0.9)}
#story .cue.left{text-align:left}
#story .cue.big{font-size:4.0vw;letter-spacing:0.20em;}
/* 底部柔和的压暗：画面一亮台词就读不出来，但硬黑带会比台词更抢戏 */
#story::after{content:'';position:absolute;left:0;right:0;bottom:0;height:34vh;z-index:0;
  opacity:var(--veil,0);
  background:linear-gradient(to top,rgba(0,0,0,0.40) 0%,rgba(0,0,0,0.17) 45%,rgba(0,0,0,0) 100%)}
`;

  function init(list) {
    cues = list || [];
    const st = document.createElement('style');
    st.textContent = CSS;
    document.head.appendChild(st);
    root = document.createElement('div');
    root.id = 'story';
    document.body.appendChild(root);
    nodes = cues.map(build);
    return nodes.length;
  }

  // 同一时刻只让一句在台上：重叠的 cue 会在视觉上打架，
  // 所以取"剩余可见度最高"的那条，其余强制退场。
  function tick(t) {
    let best = -1;
    let bestA = 0;
    let visible = false;
    const alphas = new Array(nodes.length);
    for (let i = 0; i < cues.length; i++) {
      const c = cues[i];
      if (t < c.t0 || t > c.t1) { alphas[i] = 0; continue; }
      const a = Math.min(smooth((t - c.t0) / FADE_IN), smooth((c.t1 - t) / FADE_OUT));
      alphas[i] = a;
      if (a > bestA) { bestA = a; best = i; }
    }
    for (let i = 0; i < nodes.length; i++) {
      const n = nodes[i];
      const a = i === best ? alphas[i] : 0;
      if (a <= 0.004) {
        if (n.style.opacity !== '0') n.style.opacity = '0';
        continue;
      }
      visible = true;
      n.style.opacity = a.toFixed(4);
      // 淡入时轻微上浮 12px：字幕"升起"比纯淡入更有呼吸感
      const rise = 12 * (1 - smooth((t - cues[i].t0) / (FADE_IN * 1.6)));
      n.style.transform = 'translateY(' + rise.toFixed(2) + 'px)';
    }
    // 底衬只在有台词时出现：白闪帧上那条灰带就是它“随时都在”造成的
    if (root) root.style.setProperty('--veil', visible ? '1' : '0');
  }

  window.STORY = { init, tick };
})();
