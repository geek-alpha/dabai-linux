import type { AppKernel } from '../types/app-kernel.js';

export default (function init(App: AppKernel) {
  /* ============================================================
   *  内联工具块 —— 编程工具式呈现（三层：本轮摘要 → 阶段分组 → 单步）
   *
   *  旧版是「一次调用 = 一个同级块」的扁平流：一轮几十次调用就是几十行同级
   *  日志，看不出「先读、再改、最后跑验证」的层次。现在改成：
   *    1) 每个回合一张摘要卡：N 步 / 成功 / 失败 / 耗时 / 当前状态；
   *    2) 摘要下面按阶段分组（读取 / 编辑 / 执行 / 委派 / 其他），连续同类调用
   *       归入同一组，换类即开新组；
   *    3) 组内才是原来的单步块（一行头部，点开看参数/结果）。
   *  进行中只自动展开最新一组，历史组自动收起；用户手动展开过的组不再被自动
   *  折叠（userToggled）。失败项强制展开，避免错误被折叠藏起来。
   *  完整执行状态仍投递给任务直播大屏。
   * ============================================================ */

  const TOOL_ICONS: Record<string, string> = {
    web_search: '🌐', search: '🔍', read: '📄', read_image: '🖼️', write: '✏️', edit: '📝',
    glob: '📂', grep: '🔎', pwsh: '💻', run_code: '⚙️',
    subagent: '🧩', subagent_fork: '🧬', send_message: '💬', list_agents: '👥', interrupt_agent: '✋',
    workflow: '🛠️', ralph: '🌀', skill: '📚', exit_plan_mode: '🧭',
    create_goal: '🎯', update_goal: '🎯', get_goal: '🎯', ask_user_question: '❓', todo_write: '✅',
    job_list: '📋', job_output: '📜', job_kill: '⏹️', fetch: '🛠️', evaluate: '🧮', remove: '✂️',
    codex: '🤖', ai: '🧑‍💻', image_gen: '🎨', video_gen: '🎬', music_play: '🎵', browser: '🌐'
  };
  function toolIcon(name: string) {
    const k = String(name || '');
    return TOOL_ICONS[k] || TOOL_ICONS[k.split('_')[0]] || '🔧';
  }
  /** 工具名照原样显示 tool_id：图标已经区分动作，再翻译成中文反而两头都记不住。
   *  缩写过的名字还容易被误读成另一个工具（读文件 vs 检索），宁可留原文。 */
  function toolLabel(name: string) {
    return String(name || '') || 'tool';
  }

  /** 阶段分类：只用于分组标题，不改任何执行语义。
   *  顺序有意义：先匹配到的生效（code_read 不能被 read 规则抢走也没关系，同类）。 */
  const CAT_RULES: Array<[RegExp, string]> = [
    [/^(code_read|code_search|code_glob|read|glob|grep|find_file|view_image|ls|dir|browser|web_)/i, '读取'],
    [/^(code_edit|code_write|apply_patch|write|edit|create|remove|delete|patch)/i, '编辑'],
    [/^(shell_run|wt_run|run|exec|pty|job_)/i, '执行'],
    [/^(sub_agent|agent_|list_agents|send_message|interrupt)/i, '委派'],
  ];
  function catOf(name: string) {
    const n = String(name || '');
    for (let i = 0; i < CAT_RULES.length; i++) {
      if (CAT_RULES[i][0].test(n)) return CAT_RULES[i][1];
    }
    return '其他';
  }

  function fmtArg(a: any) {
    if (a == null || a === '') return '（无参数）';
    let s = typeof a === 'string' ? a : JSON.stringify(a, null, 2);
    return s.trim() || '（无参数）';
  }
  function fmtResult(r: any) {
    if (r == null) return '（无返回）';
    return String(r).trim() || '（无返回）';
  }

  /** 结果被截断时的「查看全文」按钮：点击按 id 拉完整文本（后端只推前 400 字符）。 */
  function addMoreButton(resEl: HTMLElement, rid: string, chars?: number) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'tool-inline-more';
    btn.textContent = '查看全文' + (chars ? '（' + chars + ' 字符）' : '');
    btn.addEventListener('click', async () => {
      if (btn.disabled) return;
      btn.disabled = true;
      btn.textContent = '加载中…';
      try {
        const res = await fetch('/api/tool-result/' + encodeURIComponent(rid), {
          credentials: 'same-origin',
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error((data && (data as any).detail) || ('HTTP ' + res.status));
        const full = document.createElement('div');
        full.className = 'tool-inline-full';
        full.textContent = String((data as any).result || '');
        resEl.textContent = '结果\n';
        resEl.appendChild(full);
        btn.remove();
      } catch (e: any) {
        btn.disabled = false;
        btn.textContent = '加载失败，点击重试';
        btn.title = String((e && e.message) || e);
      }
    });
    resEl.appendChild(btn);
  }
  /** 头部摘要：把参数压成一行人话。
   *  直接 JSON.stringify 会得到 {"files":"a.css:1-20","max_lines":70} 这种括号转义噪声，
   *  一行里一半宽度被符号和键名吃掉；这里优先取语义字段的值，多余参数只报个数。 */
  const ARG_HINT_KEYS = [
    'query', 'queries', 'keyword', 'pattern', 'symbol', 'path', 'file', 'files',
    'command', 'cmd', 'script', 'url', 'name', 'title', 'goal', 'text', 'step', 'task_id',
  ];
  function clipLine(s: string, max = 220) {
    let t = String(s).replace(/\\/g, '/').replace(/\s+/g, ' ').trim();
    if (t.length > max) t = t.slice(0, max) + '…';
    return t;
  }
  function fmtArgShort(a: any): string {
    if (a == null || a === '') return '';
    if (typeof a === 'string') return clipLine(a);
    if (typeof a !== 'object') return clipLine(String(a));
    if (Array.isArray(a)) return clipLine(a.join(' · '));
    const obj = a as Record<string, any>;
    const keys = Object.keys(obj);
    if (!keys.length) return '';
    for (let i = 0; i < ARG_HINT_KEYS.length; i++) {
      const k = ARG_HINT_KEYS[i];
      if (obj[k] == null) continue;
      const v = obj[k];
      const val = Array.isArray(v) ? v.join(' · ')
        : typeof v === 'object' ? JSON.stringify(v) : String(v);
      const extra = keys.length - 1;
      return clipLine(val) + (extra > 0 ? '  +' + extra : '');
    }
    const pairs = keys.slice(0, 4).map(k => {
      const v = obj[k];
      const val = Array.isArray(v) ? v.join(',')
        : typeof v === 'object' ? JSON.stringify(v) : String(v);
      return k + '=' + val;
    });
    return clipLine(pairs.join('  ')) + (keys.length > 4 ? '  +' + (keys.length - 4) : '');
  }

  interface ToolStep {
    name: string;
    status: string;
    success: boolean | undefined;
    el: HTMLElement;
    startedAt: number;   // 起始时间戳：交给游戏化层算耗时评级
    group: ToolGroup | null;
  }

  interface ToolGroup {
    cat: string;
    el: HTMLElement;
    body: HTMLElement;
    head: HTMLElement;
    nameEl: HTMLElement | null;
    metaEl: HTMLElement | null;
    stateEl: HTMLElement | null;
    caretEl: HTMLElement | null;
    steps: ToolStep[];
    userToggled: boolean;   // 用户点过这个组：不再自动折叠
  }

  let round = 0;                    // 当前轮次（thinking 时 +1）
  let steps: ToolStep[] = [];       // 当前轮次步骤记录
  let groups: ToolGroup[] = [];     // 当前轮次阶段分组
  let startAt = 0;
  let turnActive = false;

  // 本轮摘要卡（懒创建：只有真的出现工具调用才显示）
  let flowEl: HTMLElement | null = null;
  let flowBody: HTMLElement | null = null;
  let flowStatEl: HTMLElement | null = null;
  let flowStateEl: HTMLElement | null = null;
  let flowTitleEl: HTMLElement | null = null;
  /** 建卡时气泡里的正文段数：正文再长一段就该换卡 */
  let flowSegs = -1;
  let flowStartedAt = 0;
  let clock: any = null;

  function ensureBubble(): HTMLElement | null {
    let b = App._turnMsgEl;
    if (App.beginTurnBubble && (!b || !document.body.contains(b))) {
      b = App.beginTurnBubble();
    }
    return b;
  }

  // ---------- 摘要卡 ----------

  /** 气泡里已有几个正文段：正文长出新段 = 上一段工具讲完了，该换一张卡 */
  function segCountOf(b: HTMLElement) {
    return b.querySelectorAll(':scope > .turn-seg').length;
  }

  /** 归档一张卡：body 收起，只留一行摘要。历史卡不该占屏。 */
  function sealFlow(f: HTMLElement) {
    f.classList.remove('open');
    f.classList.add('sealed');
    const body = f.querySelector('.tool-flow-body') as HTMLElement | null;
    if (body) body.hidden = true;
    const head = f.querySelector('.tool-flow-head') as HTMLElement | null;
    if (head) head.setAttribute('aria-expanded', 'false');
    const caret = f.querySelector('.tool-flow-caret') as HTMLElement | null;
    if (caret) caret.textContent = '▸';
  }

  /** 取当前这张工具卡：追加到气泡末尾（最新永远在最下面）。
   *  正文又写了一段就另起一张——工具链跟着对话走，而不是全堆在开头。 */
  function ensureFlow(bubble: HTMLElement): HTMLElement {
    const segs = segCountOf(bubble);
    if (flowEl && document.body.contains(flowEl) && segs > flowSegs) {
      sealFlow(flowEl);
      flowEl = null;
      flowBody = null;
      flowStatEl = null;
      flowStateEl = null;
      flowTitleEl = null;
      groups = [];          // 分组按卡隔离，新组不能挂进旧卡
    }
    if (flowEl && document.body.contains(flowEl)) return flowEl;
    flowEl = document.createElement('div');
    flowEl.className = 'tool-flow open running';
    flowEl.innerHTML =
      '<button type="button" class="tool-flow-head" aria-expanded="true">' +
        '<span class="tool-flow-ic">⚙</span>' +
        '<span class="tool-flow-title">执行</span>' +
        '<span class="tool-flow-stat"></span>' +
        '<span class="tool-flow-state">进行中</span>' +
        '<span class="tool-flow-caret">▾</span>' +
      '</button>' +
      '<div class="tool-flow-body"></div>';
    flowBody = flowEl.querySelector('.tool-flow-body') as HTMLElement;
    flowStatEl = flowEl.querySelector('.tool-flow-stat') as HTMLElement;
    flowStateEl = flowEl.querySelector('.tool-flow-state') as HTMLElement;
    flowTitleEl = flowEl.querySelector('.tool-flow-title') as HTMLElement;
    flowSegs = segs;
    flowStartedAt = Date.now();
    const head = flowEl.querySelector('.tool-flow-head') as HTMLElement;
    head.addEventListener('click', () => {
      const open = !flowEl!.classList.contains('open');
      setFlowOpen(open);
    });
    bubble.appendChild(flowEl);
    return flowEl;
  }

  function setFlowOpen(open: boolean) {
    if (!flowEl || !flowBody) return;
    flowEl.classList.toggle('open', open);
    flowBody.hidden = !open;
    const head = flowEl.querySelector('.tool-flow-head') as HTMLElement | null;
    if (head) head.setAttribute('aria-expanded', String(open));
    const caret = flowEl.querySelector('.tool-flow-caret') as HTMLElement | null;
    if (caret) caret.textContent = open ? '▾' : '▸';
  }

  function fmtElapsed(ms: number) {
    const s = Math.max(0, Math.round(ms / 1000));
    if (s < 60) return s + 's';
    const m = Math.floor(s / 60);
    const r = s % 60;
    return m + 'm' + (r ? String(r).padStart(2, '0') + 's' : '');
  }

  /** 摘要刷新：步数 / 成功 / 失败 / 耗时 / 状态。事件驱动 + 每秒一次计时。 */
  function updateSummary() {
    if (!flowStatEl || !flowStateEl || !flowEl) return;
    let ok = 0, fail = 0, running = 0;
    const cats: string[] = [];
    for (let i = 0; i < groups.length; i++) {
      const g = groups[i];
      if (!g.steps.length) continue;
      for (let j = 0; j < g.steps.length; j++) {
        const st = g.steps[j].status;
        if (st === 'running') running += 1;
        else if (st === 'error') fail += 1;
        else if (st === 'done') ok += 1;
      }
      cats.push(g.cat + ' ' + g.steps.length);
    }
    // 标题给阶段计数（读取 3 · 编辑 1 · 执行 2），右侧给状态与耗时：
    // 一行看清这一卡干了什么，笼统的「N 步」等于没信息。
    if (flowTitleEl) flowTitleEl.textContent = cats.length ? cats.join(' · ') : '执行';
    const parts = ['✓ ' + ok];
    if (fail) parts.push('✗ ' + fail);
    if (running) parts.push('⟳ ' + running);
    if (flowStartedAt) parts.push(fmtElapsed(Date.now() - flowStartedAt));
    flowStatEl.textContent = parts.join(' · ');

    flowEl.classList.remove('running', 'done', 'error', 'ended');
    if (running) {
      flowEl.classList.add('running');
      flowStateEl.textContent = '进行中';
    } else if (fail) {
      flowEl.classList.add('error');
      flowStateEl.textContent = '✗ 有失败';
    } else if (turnActive) {
      flowEl.classList.add('running');
      flowStateEl.textContent = '进行中';
    } else {
      flowEl.classList.add('done');
      flowStateEl.textContent = '✓ 完成';
    }
  }

  function startClock() {
    stopClock();
    clock = setInterval(updateSummary, 1000);
  }
  function stopClock() {
    if (clock) {
      clearInterval(clock);
      clock = null;
    }
  }

  // ---------- 阶段分组 ----------

  function createGroup(cat: string): ToolGroup {
    const el = document.createElement('div');
    el.className = 'tool-group open running';
    el.innerHTML =
      '<button type="button" class="tool-group-head" aria-expanded="true">' +
        '<span class="tool-group-name"></span>' +
        '<span class="tool-group-meta"></span>' +
        '<span class="tool-group-state"></span>' +
        '<span class="tool-group-caret">▾</span>' +
      '</button>' +
      '<div class="tool-group-body"></div>';
    const g: ToolGroup = {
      cat,
      el,
      body: el.querySelector('.tool-group-body') as HTMLElement,
      head: el.querySelector('.tool-group-head') as HTMLElement,
      nameEl: el.querySelector('.tool-group-name') as HTMLElement | null,
      metaEl: el.querySelector('.tool-group-meta') as HTMLElement | null,
      stateEl: el.querySelector('.tool-group-state') as HTMLElement | null,
      caretEl: el.querySelector('.tool-group-caret') as HTMLElement | null,
      steps: [],
      userToggled: false,
    };
    if (g.nameEl) g.nameEl.textContent = cat;
    g.head.addEventListener('click', () => {
      g.userToggled = true;   // 用户表过态，之后不再自动折叠
      setGroupOpen(g, !g.el.classList.contains('open'));
    });
    if (flowBody) flowBody.appendChild(el);
    return g;
  }

  function pickGroup(cat: string): ToolGroup {
    const last = groups.length ? groups[groups.length - 1] : null;
    if (last && last.cat === cat) return last;
    const g = createGroup(cat);
    groups.push(g);
    // 新阶段开始：收起上一组（除非用户手动展开过），让「当前阶段」保持唯一
    if (last && !last.userToggled) setGroupOpen(last, false);
    return g;
  }

  function setGroupOpen(g: ToolGroup, open: boolean) {
    g.el.classList.toggle('open', open);
    g.body.hidden = !open;
    g.head.setAttribute('aria-expanded', String(open));
    if (g.caretEl) g.caretEl.textContent = open ? '▾' : '▸';
  }

  function updateGroup(g: ToolGroup) {
    let ok = 0, fail = 0, running = 0;
    for (let i = 0; i < g.steps.length; i++) {
      const st = g.steps[i].status;
      if (st === 'running') running += 1;
      else if (st === 'error') fail += 1;
      else if (st === 'done') ok += 1;
    }
    if (g.metaEl) {
      g.metaEl.textContent = g.steps.length + ' 步'
        + (running > 1 ? ' · ' + running + ' 并行' : '')
        + (fail ? ' · 失败 ' + fail : '');
    }
    g.el.classList.remove('running', 'done', 'error', 'ended');
    if (running) {
      g.el.classList.add('running');
      if (g.stateEl) g.stateEl.textContent = running > 1 ? '● ' + running : '●';
    } else if (fail) {
      g.el.classList.add('error');
      if (g.stateEl) g.stateEl.textContent = '✗ ' + fail;
    } else {
      g.el.classList.add('done');
      if (g.stateEl) g.stateEl.textContent = '✓ ' + ok;
    }
  }

  // ---------- 单步块 ----------

  /** 插入内联工具块：封存当前正文段，块追加到当前阶段组 */
  function addToolBlock(name: string, status: string): HTMLElement | null {
    const b = ensureBubble();
    if (!b) return null;
    if (App.sealTurnSeg) App.sealTurnSeg();
    ensureFlow(b);
    const d = document.createElement('div');
    // 默认收起：工具块只占一行；自动开合会晃眼，细节由用户自己点开
    d.className = 'tool-inline ' + status;
    d.innerHTML =
      '<button type="button" class="tool-inline-head" aria-expanded="false">' +
        '<span class="tool-inline-ic"></span>' +
        '<span class="tool-inline-name"></span>' +
        '<span class="tool-inline-summary"></span>' +
        '<span class="tool-inline-state"></span>' +
        '<span class="tool-inline-caret">▸</span>' +
      '</button>' +
      '<div class="tool-inline-body" hidden>' +
        '<div class="tool-inline-body-in">' +
          '<div class="tool-inline-args"></div>' +
          '<div class="tool-inline-result"></div>' +
        '</div>' +
      '</div>';
    (d.querySelector('.tool-inline-ic') as HTMLElement).textContent = toolIcon(name);
    (d.querySelector('.tool-inline-name') as HTMLElement).textContent = toolLabel(name);
    const state = d.querySelector('.tool-inline-state') as HTMLElement;
    // 运行中不转不停：一屏几十行若各自旋转，眼睛没法落在一处。状态交给左侧色条。
    state.textContent = '';
    // 点击头部展开/收起详细内容
    const head = d.querySelector('.tool-inline-head') as HTMLElement;
    head.addEventListener('click', () => {
      setBodyOpen(d, !d.classList.contains('open'));
    });
    const g = pickGroup(catOf(name));
    g.body.appendChild(d);
    updateGroup(g);
    return d;
  }

  function fmtDur(ms: number) {
    const s = Math.max(0, ms) / 1000;
    return s < 10 ? s.toFixed(1) + 's' : Math.round(s) + 's';
  }

  function setState(st: ToolStep, status: string) {
    st.status = status;
    const state = st.el.querySelector('.tool-inline-state') as HTMLElement | null;
    if (!state) return;
    // 完成态不写「✓ 完成」：一屏几十行全是同一个词等于没信息。
    // 换成这次调用自己的耗时——不重复，还能看出哪一步拖了后腿。
    if (status === 'done') {
      state.textContent = fmtDur(Date.now() - st.startedAt);
      state.title = '耗时';
    } else if (status === 'error') state.textContent = '✗ 失败';
    else if (status === 'ended') state.textContent = '·';
    else state.textContent = '';
    // 只换状态类，不动 open：展开与否归 setBodyOpen 管，否则状态一变就被折叠
    st.el.classList.remove('running', 'done', 'error', 'ended');
    st.el.classList.add(status);
    if (st.group) updateGroup(st.group);
    refreshLive();
    updateSummary();
  }

  // ---------- 对外 API ----------

  /** 新一轮回复开始：上一轮收尾 + 轮次 +1 */
  App.toolChainBeginTurn = function toolChainBeginTurn() {
    finalizePrevious();
    stopClock();
    round += 1;
    steps = [];
    groups = [];
    flowEl = null;
    flowBody = null;
    flowStatEl = null;
    flowStateEl = null;
    flowTitleEl = null;
    flowSegs = -1;
    flowStartedAt = 0;
    startAt = Date.now();
    turnActive = true;
    startClock();
    if (App.game) App.game.onRoundStart();
  };

  /** 会话切换/历史恢复：清空记录 */
  App.toolChainReset = function toolChainReset() {
    stopClock();
    steps = [];
    groups = [];
    flowEl = null;
    flowBody = null;
    flowStatEl = null;
    flowStateEl = null;
    flowTitleEl = null;
    flowSegs = -1;
    flowStartedAt = 0;
    round = 0;
    startAt = 0;
    turnActive = false;
    if (App.game) App.game.onRoundStart();
  };

  /** 工具调用开始：封存当前正文段并插入内联工具块 */
  App.toolChainStart = function toolChainStart(toolName: string, args: any, _toolDesc?: string) {
    // _toolDesc 由后端推送（工具自己的 description）。这里只做透传签名兼容 ——
    // 内联工具块按设计只显示工具名，说明交给屏幕中央的字幕（见 39_cast_fx）。
    const d = addToolBlock(toolName || '工具', 'running');
    if (!d) return;
    const st: ToolStep = {
      name: toolName || '工具',
      status: 'running',
      success: undefined,
      el: d,
      startedAt: Date.now(),
      group: groups.length ? groups[groups.length - 1] : null,
    };
    if (st.group) st.group.steps.push(st);
    steps.push(st);
    const argsEl = d.querySelector('.tool-inline-args') as HTMLElement | null;
    if (argsEl) argsEl.textContent = '参数\n' + fmtArg(args);
    const sumEl = d.querySelector('.tool-inline-summary') as HTMLElement | null;
    if (sumEl) {
      sumEl.textContent = fmtArgShort(args);
      // 行内只放摘要，完整参数悬停即见；点开另有大块等宽详情
      sumEl.title = fmtArg(args);
    }
    if (App.game) App.game.onToolStart(d);
    refreshLive();
    updateSummary();
    App.scrollToBottom();
    pushToBoard();
  };

  /** 工具执行心跳：仅更新执行中状态（不展示耗时，保持简洁） */
  App.toolChainProgress = function toolChainProgress(_toolName: string, _elapsed: number, _message?: string) {};

  /** 工具调用结果：回填到对应内联块 */
  App.toolChainResult = function toolChainResult(toolName: string, result: any, success: boolean,
                                                 resultId?: string, resultChars?: number) {
    let target: ToolStep | null = null;
    for (let i = steps.length - 1; i >= 0; i--) {
      const s = steps[i];
      if (s.status === 'running' && (!toolName || s.name === toolName)) { target = s; break; }
    }
    if (!target) {
      // 孤立结果：补一个只读内联块
      const d = addToolBlock(toolName || '工具', 'running');
      if (!d) return;
      target = {
        name: toolName || '工具',
        status: 'running',
        success: undefined,
        el: d,
        startedAt: Date.now(),
        group: groups.length ? groups[groups.length - 1] : null,
      };
      if (target.group) target.group.steps.push(target);
      steps.push(target);
    }
    target.success = success !== false;
    setState(target, success === false ? 'error' : 'done');
    const resEl = target.el.querySelector('.tool-inline-result') as HTMLElement | null;
    if (resEl) {
      resEl.textContent = '结果\n' + fmtResult(result);
      // 后端只推前 400 字符；被截断时给一个按需拉全文的入口
      if (resultId) addMoreButton(resEl, resultId, resultChars);
    }
    // 失败不许被折叠藏起来：组和单步都强制展开
    if (success === false && target.group) {
      target.group.userToggled = true;
      setGroupOpen(target.group, true);
      setBodyOpen(target.el, true);
      if (flowEl) setFlowOpen(true);
    }
    // 游戏化层：评级 / 连击 / 暴击 / 经验结算（耗时 = 本次调用真实用时）
    if (App.game) App.game.onToolResult(target.el, success !== false, Date.now() - target.startedAt);
    App.scrollToBottom();
    pushToBoard();
  };

  /** 历史恢复：重放出来的块都已结束，直接收起，不占屏 */
  App.toolChainCollapseAll = function toolChainCollapseAll() {
    for (let i = 0; i < steps.length; i++) {
      setBodyOpen(steps[i].el, false);
    }
    for (let i = 0; i < groups.length; i++) {
      groups[i].userToggled = false;
      setGroupOpen(groups[i], false);
    }
  };

  /** 委派子任务：下钻入口由任务中心承载，聊天框不再挂载 */
  App.codexLinkTask = function codexLinkTask(_toolName: string, _taskId: string) {};

  /** 整轮收尾（audio_end：回复完成） */
  App.toolChainEndTurn = function toolChainEndTurn() {
    turnActive = false;
    stopClock();
    for (let i = 0; i < steps.length; i++) {
      if (steps[i].status === 'running') setState(steps[i], 'ended');
    }
    updateSummary();
    collapseCards();
    if (App.finishTurn) App.finishTurn(false);
    if (App.game) App.game.onRoundEnd();
    pushToBoard();
    App.scrollToBottom();
  };

  /** 被打断 / 出错 */
  App.toolChainAbort = function toolChainAbort() {
    turnActive = false;
    stopClock();
    for (let i = 0; i < steps.length; i++) {
      if (steps[i].status === 'running') setState(steps[i], 'ended');
    }
    updateSummary();
    collapseCards();
    if (App.finishTurn) App.finishTurn(true);
    if (App.game) App.game.onRoundEnd();
    pushToBoard();
  };

  // ---------- 内部 ----------

  /** 展开/收起详情：class 管动效，hidden 管兼容 —— 两套信号一起发 */
  function setBodyOpen(d: HTMLElement, open: boolean) {
    d.classList.toggle('open', open);
    // hidden 是旧版折叠契约：CSS 用 grid-template-rows 过渡，但浏览器可能
    // 混用新旧资源（JS 新 / CSS 旧，或反过来）。两套信号都发，任一套生效都能真的收起来。
    const body = d.querySelector('.tool-inline-body') as HTMLElement | null;
    if (body) body.hidden = !open;
    const head = d.querySelector('.tool-inline-head') as HTMLElement | null;
    if (head) head.setAttribute('aria-expanded', String(open));
    const caret = d.querySelector('.tool-inline-caret') as HTMLElement | null;
    if (caret) caret.textContent = open ? '▾' : '▸';
  }

  /** 收尾归档：卡收成一行摘要、组收起（用户亲手展开过或带失败的组保持展开）。
   *  一轮工具几十行，留着一屏全是流水账；要的是结论可见、细节按需。 */
  function collapseCards() {
    for (let i = 0; i < groups.length; i++) {
      const g = groups[i];
      if (g.userToggled) continue;
      if (g.steps.some(s => s.status === 'error')) continue;
      setGroupOpen(g, false);
    }
    if (flowEl && document.body.contains(flowEl)) sealFlow(flowEl);
  }

  /** 只给最后一条在跑的工具开扫描光：并行五条各扫一道，整块画面都在动，眼廉根本静不下来。
   *  想知道别的行也在跑，看组的「● N」与左色条就够。 */
  function refreshLive() {
    let last: ToolStep | null = null;
    for (let i = 0; i < steps.length; i++) {
      if (steps[i].status === 'running') last = steps[i];
    }
    for (let i = 0; i < steps.length; i++) {
      steps[i].el.classList.toggle('live', steps[i] === last);
    }
  }

  function finalizePrevious() {
    turnActive = false;
    for (let i = 0; i < steps.length; i++) {
      if (steps[i].status === 'running') setState(steps[i], 'ended');
    }
    updateSummary();
    collapseCards();
  }

  // ---------- 投递到直播大屏 ----------
  function pushToBoard() {
    if (!App.taskBoardOnToolChain) return;
    App.taskBoardOnToolChain({
      round,
      title: round > 0 ? '对话 · 第 ' + round + ' 轮' : '智能体 · 实时工具链',
      steps: steps.map(s => ({ name: s.name, status: s.status })),
      ts: Date.now()
    });
  }
});
