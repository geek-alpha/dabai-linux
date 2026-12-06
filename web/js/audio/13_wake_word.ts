import type { AppKernel } from '../types/app-kernel.js';

export default (function init(App: AppKernel) {
  /* ============================================================
   *  唤醒词（本机 KWS）
   *  麦克风 PCM 降采样到 16k 喂给服务端的 sherpa-onnx KWS，识别在本机做，
   *  声音一个字节都不出机器。命中后交给已有的 VAD 自动对话跑一轮，
   *  这一轮聊完立刻收回聆听、回到待唤醒 —— 每句话都要先叫一声。
   * ============================================================ */
  const TARGET_RATE = 16000;
  const FRAME = 4096;
  // 唤醒后一直没人说话，就把麦克风收回：常驻听唤醒词已经够用，
  // 不该因为一次误唤醒把「持续聆听」挂在那里
  const IDLE_GIVEUP_MS = 12000;
  // 一轮对话的硬上限：状态机万一回不到干净 IDLE（队列/播放状态卡住），
  // 也不能把麦克风一直借出去——到点无条件下班
  const MAX_ROUND_MS = 60000;

  const A = App as any;
  let enabled = localStorage.getItem('dabai.wake') !== '0';
  // 旧默认词「你好大白」等于没设过：跟着新默认升级，不然老浏览器一辈子念旧词
  if (localStorage.getItem('dabai.wakeWord') === '你好大白') {
    localStorage.setItem('dabai.wakeWord', '大白');
  }
  let word = localStorage.getItem('dabai.wakeWord') || '大白';
  let armed = false;   // 待唤醒
  let busy = false;    // 已唤醒，这一轮还没收工
  let ran = false;     // 这一轮里真的跑过倾听/思考/说话
  let savedMode: string | null = null;
  let phaseStart = 0;
  let stream: MediaStream | null = null;
  let shared = false;   // 流是向 VAD 借的，不能由我们停轨（停了两边一起聋）
  let ctx: AudioContext | null = null;
  let src: MediaStreamAudioSourceNode | null = null;
  let node: ScriptProcessorNode | null = null;
  let sink: GainNode | null = null;
  let poll: ReturnType<typeof setInterval> | null = null;

  const wsSend = (obj: any) => {
    try {
      if (App.ws && App.ws.readyState === 1) App.ws.send(JSON.stringify(obj));
    } catch (e) { /* 连接断了就丢帧，重连后自然续上 */ }
  };

  /** 多相平均降采样：44100/48000 都能落到 16k，不做朴素抽点（会混叠） */
  function downsample(buf: Float32Array, rate: number): Int16Array {
    const ratio = rate / TARGET_RATE;
    const n = Math.floor(buf.length / ratio);
    const out = new Int16Array(n);
    for (let i = 0; i < n; i++) {
      const start = Math.floor(i * ratio);
      const end = Math.min(buf.length, Math.floor((i + 1) * ratio));
      let s = 0;
      for (let j = start; j < end; j++) s += buf[j];
      const v = s / Math.max(1, end - start);
      out[i] = Math.max(-32768, Math.min(32767, Math.round(v * 32767)));
    }
    return out;
  }

  function toBase64(pcm: Int16Array): string {
    const bytes = new Uint8Array(pcm.buffer, pcm.byteOffset, pcm.byteLength);
    let bin = '';
    const step = 0x8000;
    for (let i = 0; i < bytes.length; i += step) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i + step) as any);
    }
    return btoa(bin);
  }

  /* 「叮—咚」回应音：叫醒它得有声音回执，只看屏幕算不上听见。
     现场合成两个正弦音，不引音频文件——省一个资源，也不受加载时序影响。 */
  let sfxCtx: AudioContext | null = null;
  function chime(): string {
    try {
      sfxCtx = sfxCtx || A.audioCtx || new (window.AudioContext || (window as any).webkitAudioContext)();
      if (!sfxCtx) return 'none';
      if (sfxCtx.state === 'suspended') sfxCtx.resume().catch(() => {});
      const t0 = sfxCtx.currentTime + 0.01;
      // 高音在前、低音跟半步：短促清亮，衰减快，不糊住后面的人声
      const notes: [number, number][] = [[1318.5, 0], [880, 0.10]];
      for (const [f, dt] of notes) {
        const o = sfxCtx.createOscillator();
        const g = sfxCtx.createGain();
        o.type = 'sine';
        o.frequency.value = f;
        const t = t0 + dt;
        g.gain.setValueAtTime(0.0001, t);
        g.gain.exponentialRampToValueAtTime(0.16, t + 0.01);
        g.gain.exponentialRampToValueAtTime(0.0001, t + 0.36);
        o.connect(g); g.connect(sfxCtx.destination);
        o.start(t); o.stop(t + 0.4);
      }
      return sfxCtx.state;
    } catch (e) { return 'fail'; }
  }

  // 两种时刻都要听着：待唤醒（叫醒）、它正在说话/思考（打断）。
  // 聆听态不上行——那时麦克风归 VAD，省带宽，也不会把正事里提到的词当唤醒。
  // isPlayingQueue 也要算进来：audio_end 之后哨兵还没播完时状态可能已回 IDLE，
  // 只认状态机的那一瞬间 KWS 会静音，正好漏掉「它还在说最后一句」的打断窗口。
  const shouldSend = () =>
    enabled
    && document.visibilityState === 'visible'
    && !!App.ws && App.ws.readyState === 1
    && (armed || App.currentState === App.State.SPEAKING
        || App.currentState === App.State.THINKING || !!App.isPlayingQueue);

  async function openMic(): Promise<boolean> {
    if (node) return true;
    try {
      // 和 VAD 共用同一路麦克风：各自 getUserMedia 会抢设备，
      // 共享流才能让「它在说话」时 KWS 也听得见我
      if (A._acquireMicStream) {
        stream = (await A._acquireMicStream()).stream;
        shared = true;
      } else {
        stream = await navigator.mediaDevices.getUserMedia({
          audio: A.MIC_CONSTRAINTS || { channelCount: 1 }
        });
        shared = false;
      }
    } catch (e: any) {
      console.warn('[Wake] 麦克风打不开:', e && e.name);
      return false;
    }
    const Ctx = window.AudioContext || (window as any).webkitAudioContext;
    ctx = new Ctx();
    src = ctx.createMediaStreamSource(stream);
    node = ctx.createScriptProcessor(FRAME, 1, 1);
    // 采集节点必须连到 destination 才会被浏览器驱动；用 0 增益静音，避免回授
    sink = ctx.createGain();
    sink.gain.value = 0;
    node.onaudioprocess = e => {
      if (!shouldSend()) return;
      const inp = e.inputBuffer.getChannelData(0);
      const pcm = downsample(inp, ctx!.sampleRate);
      if (pcm.length) wsSend({ type: 'wake_audio', pcm: toBase64(pcm) });
    };
    src.connect(node);
    node.connect(sink);
    sink.connect(ctx.destination);
    if (A._micHold) A._micHold('wake');
    // 借来的流随时可能被别处停掉（VAD 延迟释放 / 录音收尾），
    // 轨一死 KWS 就静默失聪，所以自己盯着，死了立即重开
    stream.getAudioTracks().forEach(t => t.addEventListener('ended', () => {
      console.warn('[Wake] 麦克风轨被停，重新开麦');
      closeMic();
      if (enabled) setTimeout(() => { openMic(); }, 300);
    }));
    armed = true;
    wsSend({ type: 'wake_set', word });
    console.log('[Wake] 待唤醒就绪，词=', word);
    return true;
  }

  function closeMic() {
    armed = false;
    if (A._micRelease) A._micRelease('wake');
    try { if (node) { node.onaudioprocess = null; node.disconnect(); } } catch (e) {}
    try { if (src) src.disconnect(); } catch (e) {}
    try { if (sink) sink.disconnect(); } catch (e) {}
    if (!shared) { try { if (stream) stream.getTracks().forEach(t => t.stop()); } catch (e) {} }
    try { if (ctx && ctx.state !== 'closed') ctx.close(); } catch (e) {}
    node = null; src = null; sink = null; ctx = null; stream = null;
  }

  function stopWatching() {
    if (poll) { clearInterval(poll); poll = null; }
  }

  /** 这一轮收工：把 VAD 关掉、模式还原、回到待唤醒 */
  function finishRound(why?: string) {
    stopWatching();
    try {
      // 收工这一刻还在录的音 = 「没喊大白说的话」，按一轮规则丢弃：
      // 先清掉 PCM 预滚帧、摘掉回退路径的 onstop 回调，停录时才没有残料被提交
      const wasRecording = App.vadState === 'recording';
      if (wasRecording) {
        if (A.vadResumeAfterSpeak) A.vadResumeAfterSpeak();
        if (App.vadChunks) App.vadChunks = [];
        if (App.vadRecorder) { try { App.vadRecorder.onstop = null; } catch (e) {} }
      }
      A.voiceMode = savedMode || 'press';
      if (A.stopVADMode) A.stopVADMode();
      // 停 VAD 只把 vadState 改回 idle，不管状态机：停在 LISTENING 时头部会继续挂着
      // 「倾听」那套前倾低头，看起来就是一直驼着背不回正
      if (App.currentState === App.State.LISTENING) App.setState(App.State.IDLE);
    } catch (e) {}
    // 收工必须把动作系统一起收干净：这一轮残留的动作偏移若没清，
    // 头会保持最后一次的姿态一直歪着（用户反馈过「回不了」）
    try { if (A.interruptMotions) A.interruptMotions(); } catch (e) {}
    busy = false;
    armed = true;
    ran = false;
    phaseStart = 0;
    wsSend({ type: 'wake_reset' });
    // 唤醒时把 KWS 的麦关了（避免和 VAD 抢同一路输入），收工必须重新打开
    if (enabled && !node) openMic();
    if (why) console.log('[Wake] 本轮结束:', why);
  }

  /** 收工判据：见过倾听/思考/说话中的任意一个，再回到彻底安静的 IDLE */
  function startWatching() {
    stopWatching();
    poll = setInterval(() => {
      if (!busy) { stopWatching(); return; }
      const st = App.currentState;
      if (st === App.State.THINKING || st === App.State.SPEAKING
        || App.isPlayingQueue) {
        ran = true;
      }
      // 收工只认状态机：VAD 那一路还在录音不算「没说完」——它自己的尾音、房间里的
      // 人声都会把 vadState 顶回 recording；一旦把它算进安静判据，收工永远不触发，
      // 现象就是喊完「大白」之后它一直在听。这段录音属于「没喊大白说的话」，交给
      // finishRound 丢弃。
      const quiet = st === App.State.IDLE && !App.isPlayingQueue;
      if (!quiet) return;
      if (ran) finishRound('说完并播完');
      else if (performance.now() - phaseStart > IDLE_GIVEUP_MS) finishRound('唤醒后一直没开口');
      else if (performance.now() - phaseStart > MAX_ROUND_MS) finishRound('本轮超时');
    }, 160);
  }

  /* 「我说完就收麦」：这一轮只放行一句。
     音频提交那一刻就是本轮终点——不等回复、不等播放完，VAD 当场关掉，
     必须再喊一次唤醒词才会重新听。原来的收工靠轮询 currentState 抓 IDLE 那一瞬，
     可 VAD 一听环境音就又把它顶成 LISTENING，那个窗口经常抢不到（=一直在听）。 */
  function hookOnceSubmit() {
    if (A._wakeSubmitHooked) return;
    const orig = A.sendAudioBase64;
    if (typeof orig !== 'function') return;
    A._wakeSubmitHooked = true;
    A.sendAudioBase64 = function patchedSendAudioBase64(...args: any[]) {
      const out = orig.apply(App, args);
      if (busy) finishRound('这句已提交，收麦');
      return out;
    };
  }

  async function enterListen() {
    hookOnceSubmit();
    try {
      A.voiceMode = 'auto';
      const ok = A.startVADMode ? await A.startVADMode() : false;
      if (!ok) { finishRound('VAD 起不来'); return; }
      A.vadState = 'idle';
      if (A.vadLoop) A.vadLoop();
    } catch (e) {
      finishRound('VAD 异常');
    }
  }

  function onWakeHit(msg: any) {
    if (!enabled) return;
    const kw = (msg && msg.keyword) || word;
    const inTools = !!A._turnInTools;
    const interrupting = App.currentState === App.State.SPEAKING
      || App.currentState === App.State.THINKING || !!App.isPlayingQueue || inTools;
    // 叫名字 = 「我要说话」：正在跑的工具轮也算打断目标，服务端只有 force=true
    // 才会取消工具（否则它回一句「工具任务执行中，不打断」继续干）
    if (interrupting) {
      if (A.triggerInterrupt) A.triggerInterrupt(inTools);
      else if (A.clearAudioQueue) A.clearAudioQueue();
    }
    // 上一轮的动作还没走完（连叫两声就卡在这）：清掉队列，从抬头重新开始
    if (App._motionActive && A.interruptMotions) A.interruptMotions();
    // 「大白」这两个字不能变成对 AI 说的话：VAD 已经在录的这段直接丢掉。
    // 先清 PCM 预滚帧再停录，停的时候才没有残料可提交。
    const wasRecording = App.vadState === 'recording';
    if (A.vadResumeAfterSpeak) A.vadResumeAfterSpeak();
    if (wasRecording) {
      if (App.vadChunks) App.vadChunks = [];
      if (A.stopVADRecording) A.stopVADRecording();
    }
    if (!busy) savedMode = App.voiceMode || 'press';
    busy = true;
    armed = false;
    ran = false;
    phaseStart = performance.now();
    stopWatching();
    wsSend({ type: 'wake_reset' });
    console.log('[Wake] 命中:', kw, interrupting ? '(打断它)' : '');
    chime();
    // 被叫到就晃一下头 —— 让「听见」这件事看得见。
    // 只留一个动作：原来 wake_look_up+wake_tilt 串起来在 0.6 倍慢速下要 1.7s 以上，
    // 用户观感是「头歪着半天回不来」。单个 wake_tilt 约 0.9s，一两秒内收尾。
    // keepExpr 不再传：唤醒动作的情绪没必要留到回复，留着只会让表情/姿态多拖几秒
    try {
      if (A.playMotion) A.playMotion('wake_tilt', { priority: 'user' });
    } catch (e) { /* 模型还没加载完就只出声回应 */ }
    if (A.showToast) A.showToast('我在');
    if (A.taskBoardOnInteraction) {
      A.taskBoardOnInteraction({
        kind: 'wake',
        title: '🎙 唤醒',
        text: '听到「' + kw + '」',
        accent: '#7c5cff',
        tag: '唤醒'
      });
    }
    enterListen();
    startWatching();
  }

  /* ---------- 对外 ---------- */
  A.wakeStatus = () => ({ enabled, word, armed, busy, mic: !!node, state: App.currentState });
  // 调试口：无头浏览器没有真麦克风，用它查状态、模拟一次命中、单独试听回应音
  (window as any).__dabaiWake = {
    status: () => A.wakeStatus(),
    hit: () => onWakeHit({ type: 'wake_hit', keyword: word }),
    speak: () => { App.setState(App.State.SPEAKING); return App.currentState; },
    // 无麦环境验证「说完即收麦」：走真实提交路径（会发一条假音频）。
    // 只有在 busy（=已唤醒）时才有意义，返回收工前后的状态
    fakeSpeech: () => {
      const before = { busy, armed, state: App.currentState };
      if (A.sendAudioBase64) A.sendAudioBase64('data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAAB', 'audio/wav');
      return { before, after: { busy, armed, state: App.currentState } };
    },
    chime: () => chime()
  };
  A.wakeSetWord = function wakeSetWord(w: string, silent?: boolean) {
    const next = (w || '').trim() || '大白';
    word = next;
    localStorage.setItem('dabai.wakeWord', next);
    wsSend({ type: 'wake_set', word: next });
    if (!silent && A.showToast) A.showToast('唤醒词改成「' + next + '」');
  };
  A.wakeEnable = function wakeEnable(on: boolean) {
    enabled = !!on;
    localStorage.setItem('dabai.wake', on ? '1' : '0');
    if (!on) {
      if (busy) finishRound('关掉了唤醒');
      closeMic();
      if (A.showToast) A.showToast('唤醒词已关闭');
      return;
    }
    openMic().then(ok => {
      if (!ok && A.showToast) A.showToast('麦克风打不开，唤醒词起不来');
      if (ok && A.showToast) A.showToast('唤醒词已开启，说「' + word + '」叫我');
    });
  };
  /** 页面启动后调用：等卡片和 ws 就绪再开麦 */
  A.wakeStart = function wakeStart(cardWord?: string) {
    const w = (cardWord || '').trim();
    if (w && w !== word) { word = w; localStorage.setItem('dabai.wakeWord', w); }
    if (!enabled) return;
    openMic();
  };

  // ws 消息在这里拦：wake_hit 是本模块的，其余原样交给原有分发
  const origHandle = A.handleWSMessage;
  if (typeof origHandle === 'function') {
    A.handleWSMessage = function (msg: any) {
      if (msg && msg.type === 'wake_hit') { onWakeHit(msg); return; }
      if (msg && msg.type === 'wake_status') {
        if (msg.error) console.warn('[Wake] 引擎:', msg.error, msg.phonemes || '');
        else console.log('[Wake] 引擎就绪:', msg.word, msg.phonemes || '');
        return;
      }
      return origHandle.call(App, msg);
    };
  }

  // 自检：该听却听不见（流被别处停掉 / 设备被换）就自动重开，
  // 唤醒词静默死掉比叫不应更烦人——它连个报错都不给你。
  setInterval(() => {
    if (!enabled || busy || document.visibilityState !== 'visible') return;
    const live = !!stream && stream.getAudioTracks().some(t => t.readyState === 'live');
    if (node && live) return;
    if (node) closeMic();
    openMic();
  }, 3000);

  // 浏览器首次授权要用户手势：开麦失败时等第一次点击再试
  if (enabled) {
    const retry = () => {
      window.removeEventListener('pointerdown', retry);
      if (enabled && !node) openMic();
    };
    window.addEventListener('pointerdown', retry, { once: true });
  }
});
