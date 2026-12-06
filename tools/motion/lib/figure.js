// 橡胶管四肢卡通人物：礼帽、小胡子、肥大裤子、巨大皮鞋。
//
// 1936 年赛璐璐动画的形体诀窍不是"画得准"，是比例错得有个性：
// 上衣窄小、裤子极肥、鞋子大得站不稳，头几乎和肩同宽。
// 全部姿势由角度驱动（FK），所以任何时刻都能从时间 t 直接算出姿势，
// 不需要状态机，也不会出现"两次渲染不一样"。
//
// 角度约定（只对四肢）：0 = 指向画面下方，正值向画面右侧偏。
// 躯干不走这个约定——它是从髋往"上"长的，单独算。
(function () {
  const P = window.FILM.PAL;

  function limbAt(x, y, ang, len) {
    return { x: x + Math.sin(ang) * len, y: y + Math.cos(ang) * len };
  }

  function tube(ctx, a, b, w, col) {
    ctx.beginPath();
    ctx.moveTo(a.x, a.y);
    ctx.lineTo(b.x, b.y);
    ctx.lineWidth = w;
    ctx.strokeStyle = col;
    ctx.lineCap = 'round';
    ctx.stroke();
  }

  function disc(ctx, x, y, rx, ry, rot, col) {
    ctx.beginPath();
    ctx.ellipse(x, y, Math.abs(rx), Math.abs(ry), rot || 0, 0, 6.2832);
    ctx.fillStyle = col;
    ctx.fill();
  }

  // 默认姿势：全部基准值，各姿势函数在此基础上覆盖
  function basePose() {
    return {
      x: 0, y: 0, s: 1, lean: 0,
      headTilt: 0,
      // 角度为正=向画面右。左臂必须为负、右臂必须为正，
      // 写反会让两条手臂都往身体内侧走，在胸前交叉成一堆看不清的东西。
      armL: [-0.30, -0.12], armR: [0.30, 0.12],
      legL: [0.05, -0.02], legR: [-0.05, 0.02],
      mouth: 'line', brow: 0, hat: true, cane: false,
      eye: 1,           // 眼白大小：0=眯 1=正常 2=惊恐
    };
  }

  // ---------- 姿势库 ----------

  // 走路：卡通走路靠上下颠 + 手臂反向摆动，腿只是陪衬
  function walk(t, speed) {
    const p = basePose();
    const ph = t * (speed || 5.2) * 6.2832;
    const sw = Math.sin(ph), cw = Math.cos(ph);
    p.legL = [0.34 * sw, 0.30 * Math.max(0, -cw) - 0.06];
    p.legR = [-0.34 * sw, 0.30 * Math.max(0, cw) - 0.06];
    p.armL = [-0.42 - 0.22 * sw, -0.10];
    p.armR = [0.42 + 0.22 * sw, 0.10];
    p.lean = 0.035;
    p.headTilt = 0.02 * sw;
    return p;
  }

  // 拧螺丝：前臂高频上下，肩膀跟着起伏。工人被节奏驯服的样子
  function tighten(t, rate) {
    const p = basePose();
    const ph = t * (rate || 3.1) * 6.2832;
    const k = Math.sin(ph);
    // 拧螺下的手在胸前：上臂垂下来、前臂向上折回，
    // 这是正面视角里唯一能让“手在身前”读得清的写法
    p.armR = [0.20, -1.20 - 0.38 * k];
    p.armL = [-0.36, -0.20];
    p.lean = 0.14;
    p.headTilt = -0.06 + 0.03 * k;
    p.legL = [0.13, -0.05];
    p.legR = [-0.13, 0.05];
    p.brow = 0.5;
    return p;
  }

  // 痉挛：被机器节奏带着走，全身高频抖
  function spasm(t, amp) {
    const p = basePose();
    const A = amp == null ? 1 : amp;
    const f = (hz, off) => Math.sin((t * hz + (off || 0)) * 6.2832);
    // 上臂+前臂的合角封在 92° 以内。摊得更开时手会绕过肩膀举到帽子上，
    // 头又是最后画的，看上去就是胳膊从脸上穿过去
    p.armR = [0.55 + 0.42 * A * f(6.3), 0.30 + 0.34 * A * f(7.9, 0.3)];
    p.armL = [-0.55 - 0.40 * A * f(5.7), -0.30 - 0.32 * A * f(8.3, 0.1)];
    p.lean = 0.22 + 0.10 * A * f(4.1);
    p.headTilt = 0.16 * A * f(6.9, 0.4);
    p.legL = [0.20 + 0.12 * A * f(5.1), -0.10];
    p.legR = [-0.20 - 0.12 * A * f(5.9, 0.5), 0.10];
    p.eye = 2;
    p.mouth = 'open';
    p.brow = -0.6;
    return p;
  }

  // 坐在被绑的椅子上：躯干直、双腿并拢前伸、双臂下垂被约束
  function strapped(t) {
    const p = basePose();
    const w = Math.sin(t * 6.3) * 0.02;
    p.lean = -0.06 + w;
    p.legL = [0.85, -0.75];     // 第二条是相对膝关节的增量，不是绝对角度
    p.legR = [0.80, -0.70];
    p.armL = [-0.34, -0.12];
    p.armR = [0.34, 0.12];
    p.headTilt = w;
    return p;
  }

  // 站立（微微呼吸，避免完全静止像贴图）
  function idle(t, ph) {
    const p = basePose();
    const b = Math.sin((t + (ph || 0)) * 1.3) * 0.012;
    p.lean = b;
    p.headTilt = b * 1.6;
    p.armL = [-0.31, -0.14];
    p.armR = [0.31, 0.14];
    return p;
  }

  // ---------- 绘制 ----------

  function draw(ctx, pose) {
    const p = Object.assign(basePose(), pose);
    const S = p.s;

    const TORSO = 96 * S;                  // 髋→肩，短上身是卡通比例的关键
    const HR = 40 * S;                     // 头半径
    const L1 = 58 * S, L2 = 52 * S;         // 髋→膝、膝→脚
    const UARM = 52 * S, FARM = 50 * S;

    // p.y 是脚底而不是髋部：场景里直接对着地面高度摆人，少一整类错位
    const hip = { x: p.x, y: p.y - (L1 + L2) * 0.95 };

    // 躯干朝上长：这一点搞反会导致头和腿在同一侧叠在一起
    const shoulder = { x: hip.x + Math.sin(p.lean) * TORSO, y: hip.y - Math.cos(p.lean) * TORSO };

    const kneeL = limbAt(hip.x - 13 * S, hip.y, p.legL[0], L1);
    const footL = limbAt(kneeL.x, kneeL.y, p.legL[0] + p.legL[1], L2);
    const kneeR = limbAt(hip.x + 13 * S, hip.y, p.legR[0], L1);
    const footR = limbAt(kneeR.x, kneeR.y, p.legR[0] + p.legR[1], L2);

    // 肩关节埋在衣身里面（衣身半宽 29*S）：上臂从身体内部出发、被衣身压在下层，
    // 只有伸到轮廓外的部分看得见。手臂永远是「长在身上」的，不会飘成一根挂件。
    const shL = { x: shoulder.x - 15 * S, y: shoulder.y + 2 * S };
    const elbowL = limbAt(shL.x, shL.y, p.lean + p.armL[0], UARM);
    const handL = limbAt(elbowL.x, elbowL.y, p.lean + p.armL[0] + p.armL[1], FARM);
    const shR = { x: shoulder.x + 15 * S, y: shoulder.y + 2 * S };
    const elbowR = limbAt(shR.x, shR.y, p.lean + p.armR[0], UARM);
    const handR = limbAt(elbowR.x, elbowR.y, p.lean + p.armR[0] + p.armR[1], FARM);

    // 白缝宽度。只够在成片里读出一道分界，粗一点人物就散成零件拼装的了
    const GAP = 3.4 * S;

    // 后侧肢体用深一级的黑，制造前后关系而不破坏剪影
    const BACK = '#161617';

    // 后腿 + 后臂（裤腿要肥，细腿会变竹竿，全片的滑稽感就没了）
    tube(ctx, { x: hip.x + 13 * S, y: hip.y }, kneeR, 33 * S + GAP, P.paper);
    tube(ctx, kneeR, footR, 27 * S + GAP, P.paper);
    drawShoe(ctx, kneeR, footR, S, P.paper, GAP);
    tube(ctx, shR, elbowR, 17 * S + GAP, P.paper);
    tube(ctx, shR, elbowR, 17 * S, BACK);
    tube(ctx, { x: hip.x + 13 * S, y: hip.y }, kneeR, 33 * S, BACK);
    tube(ctx, kneeR, footR, 27 * S, BACK);
    drawShoe(ctx, kneeR, footR, S, BACK);
    tube(ctx, elbowR, handR, 16 * S, BACK);
    disc(ctx, handR.x, handR.y, 8.9 * S, 8.9 * S, 0, P.ink);
    disc(ctx, handR.x, handR.y, 7.4 * S, 7.4 * S, 0, P.light);

    // 前腿
    tube(ctx, { x: hip.x - 13 * S, y: hip.y }, kneeL, 34 * S + GAP, P.paper);
    tube(ctx, kneeL, footL, 28 * S + GAP, P.paper);
    drawShoe(ctx, kneeL, footL, S, P.paper, GAP);
    tube(ctx, { x: hip.x - 13 * S, y: hip.y }, kneeL, 34 * S, P.ink);
    tube(ctx, kneeL, footL, 28 * S, P.ink);
    drawShoe(ctx, kneeL, footL, S, P.ink);

    // 上臂：画在衣身之前，根部整段被西装盖住
    tube(ctx, shL, elbowL, 18 * S, P.ink);

    // 西装：收腰 + 外张下摆，靠这一对反差撑出"窄上衣配肥裤子"
    ctx.save();
    ctx.translate(hip.x, hip.y);
    // 旋转方向必须和 shoulder.x 的 +sin(lean) 同号：一个往左倒、一个往右偏，
    // 差出 2*sin(lean)*TORSO，头就骑到裤裆上去了
    ctx.rotate(p.lean);
    ctx.beginPath();
    const wS = 29 * S, wW = 27 * S, wB = 34 * S;
    ctx.moveTo(-wS, -TORSO + 4 * S);
    ctx.lineTo(wS, -TORSO + 4 * S);
    ctx.quadraticCurveTo(wW + 3 * S, -TORSO * 0.40, wB, 11 * S);
    ctx.quadraticCurveTo(0, 18 * S, -wB, 11 * S);
    ctx.quadraticCurveTo(-wW - 3 * S, -TORSO * 0.40, -wS, -TORSO + 4 * S);
    ctx.closePath();
    // 衣身自己也描一圈纸色：西装下摆和裤腿同色，不描边就是一整块黑，
    // 分不清哪里是腰、哪里是腿。
    ctx.lineJoin = 'round';
    ctx.lineWidth = GAP * 2;
    ctx.strokeStyle = P.paper;
    ctx.stroke();
    ctx.fillStyle = P.ink;
    ctx.fill();

    // 白衬衫 V 领：黑白片里唯一的"高光点"必须给脸和胸口，否则人物是块墨
    ctx.beginPath();
    ctx.moveTo(-11 * S, -TORSO + 5 * S);
    ctx.lineTo(11 * S, -TORSO + 5 * S);
    ctx.lineTo(0, -TORSO + 28 * S);
    ctx.closePath();
    ctx.fillStyle = P.light;
    ctx.fill();

    for (let i = 0; i < 3; i++) {
      disc(ctx, 0, -TORSO + 38 * S + i * 15 * S, 2.2 * S, 2.2 * S, 0, P.mid);
    }
    ctx.restore();

    // 前臂：在衣身之上（拧螺丝时手要在身前），细白缝把袖子和衣身分开
    tube(ctx, elbowL, handL, 17 * S + GAP, P.paper);
    tube(ctx, elbowL, handL, 17 * S, P.ink);
    disc(ctx, handL.x, handL.y, 8.7 * S, 8.7 * S, 0, P.ink);
    disc(ctx, handL.x, handL.y, 7.2 * S, 7.2 * S, 0, P.paper);

    if (p.cane) {
      // 用前手：后手在身后，拐杖会被身体整个挡住
      ctx.beginPath();
      ctx.moveTo(handL.x + 16 * S, handL.y - 10 * S);
      ctx.lineTo(handL.x + 6 * S, p.y - 2 * S);
      ctx.lineWidth = 3.4 * S;
      ctx.strokeStyle = P.ink;
      ctx.lineCap = 'round';
      ctx.stroke();
    }

    drawHead(ctx, shoulder.x, shoulder.y, S, p);
  }

  function drawShoe(ctx, knee, foot, S, col, gap) {
    // 皮鞋朝膝关节反方向甩出去：卡通鞋永远指着"前进方向"
    const ang = Math.atan2(foot.x - knee.x, foot.y - knee.y);
    const sx = foot.x + Math.sin(ang + 1.5708) * 16 * S;
    const sy = foot.y + Math.cos(ang + 1.5708) * 3 * S;
    if (gap) disc(ctx, sx, sy, 32 * S + gap * 0.5, 13 * S + gap * 0.5, -ang, P.paper);
    disc(ctx, sx, sy, 32 * S, 13 * S, -ang, col);
  }

  function drawHead(ctx, sx, sy, S, p) {
    const HR = 40 * S;
    const hx = sx + Math.sin(p.headTilt) * HR * 0.42;
    const hy = sy - HR * 0.84;

    // 短脖子：撑不住这么大的头，这正是滑稽的来源
    tube(ctx, { x: sx, y: sy + 3 * S }, { x: hx, y: hy + HR * 0.70 }, 13 * S, P.ink);

    // 脸
    disc(ctx, hx, hy, HR * 0.94, HR * 0.93, 0, P.paper);

    if (p.hat) {
      const bw = HR * 1.30;                 // 帽檐半宽
      const brimY = hy - HR * 0.80;
      // 帽檐要有厚度：两个扁椭圆夹一条黑边，纯单线在成片里会消失
      ctx.beginPath();
      ctx.ellipse(hx, brimY, bw, HR * 0.20, 0, 0, 6.2832);
      ctx.fillStyle = P.ink;
      ctx.fill();
      ctx.beginPath();
      ctx.ellipse(hx, brimY - HR * 0.06, bw * 0.97, HR * 0.13, 0, 0, 6.2832);
      ctx.fillStyle = P.dark;
      ctx.fill();

      // 圆顶：矮而圆，高筒帽会变成魔术师
      const wd = HR * 0.92;
      ctx.beginPath();
      ctx.moveTo(hx - wd, brimY - HR * 0.10);
      ctx.quadraticCurveTo(hx - wd * 0.94, brimY - HR * 0.92, hx, brimY - HR * 0.94);
      ctx.quadraticCurveTo(hx + wd * 0.94, brimY - HR * 0.92, hx + wd, brimY - HR * 0.10);
      ctx.closePath();
      ctx.fillStyle = P.ink;
      ctx.fill();
      // 帽带的一道浅灰：整个头全靠这条线才不是一团黑
      ctx.beginPath();
      ctx.moveTo(hx - wd * 0.93, brimY - HR * 0.24);
      ctx.lineTo(hx + wd * 0.93, brimY - HR * 0.24);
      ctx.lineWidth = 3 * S;
      ctx.strokeStyle = P.mid;
      ctx.stroke();
    }

    const ey = hy - HR * 0.12;
    const ex = HR * 0.35;
    if (p.eye > 1.4) {
      disc(ctx, hx - ex, ey, 8.5 * S, 10 * S, 0, '#f6f1e4');
      disc(ctx, hx + ex, ey, 8.5 * S, 10 * S, 0, '#f6f1e4');
      disc(ctx, hx - ex, ey + 1 * S, 2.8 * S, 2.8 * S, 0, P.ink);
      disc(ctx, hx + ex, ey + 1 * S, 2.8 * S, 2.8 * S, 0, P.ink);
    } else {
      const r = (p.eye < 0.6 ? 1.8 : 3.2) * S;
      disc(ctx, hx - ex, ey, r, r, 0, P.ink);
      disc(ctx, hx + ex, ey, r, r, 0, P.ink);
    }

    // 眉毛：两眉必须对称。原来按 dir 取反会让左边生气、右边傻伤，
    // 整张脸读起来是“愤怒又委屈”。brow>0 外扬=忧虑，brow<0 内压=严厉。
    const by = ey - 11 * S;
    ctx.lineWidth = 3.2 * S;
    ctx.strokeStyle = P.ink;
    ctx.lineCap = 'round';
    for (const dir of [-1, 1]) {
      ctx.beginPath();
      ctx.moveTo(hx + dir * (ex - 8 * S), by + p.brow * 4 * S);
      ctx.lineTo(hx + dir * (ex + 8 * S), by - p.brow * 4 * S);
      ctx.stroke();
    }

    // 小胡子：一撮，宽度略超两眼间距
    const my = hy + HR * 0.30;
    ctx.beginPath();
    ctx.ellipse(hx, my, HR * 0.36, HR * 0.11, 0, 0, 6.2832);
    ctx.fillStyle = P.ink;
    ctx.fill();

    ctx.lineWidth = 2.6 * S;
    ctx.strokeStyle = P.ink;
    if (p.mouth === 'open') {
      ctx.beginPath();
      ctx.ellipse(hx, my + HR * 0.28, HR * 0.15, HR * 0.18, 0, 0, 6.2832);
      ctx.fillStyle = P.ink;
      ctx.fill();
    } else if (p.mouth === 'grin') {
      ctx.beginPath();
      ctx.arc(hx, my + HR * 0.06, HR * 0.26, 0.35, 2.79);
      ctx.stroke();
    } else if (p.mouth === 'frown') {
      ctx.beginPath();
      ctx.arc(hx, my + HR * 0.36, HR * 0.24, 3.49, 5.94);
      ctx.stroke();
    } else {
      ctx.beginPath();
      ctx.moveTo(hx - HR * 0.12, my + HR * 0.26);
      ctx.lineTo(hx + HR * 0.12, my + HR * 0.26);
      ctx.stroke();
    }
  }

  // ---------- 羊 ----------
  // 开场的羊群是全片立意的引信：羊挤过栅栏 → 工人挤过闸门。
  function drawSheep(ctx, x, y, s, phase, col) {
    const c = col || P.paper;
    const step = Math.sin(phase * 6.2832);
    ctx.lineCap = 'round';
    ctx.strokeStyle = P.ink;
    for (let i = 0; i < 4; i++) {
      const lx = x + (i < 2 ? -12 : 12) * s + (i % 2 ? 7 : -6) * s;
      const sw = step * (i < 2 ? 1 : -1) * 7 * s;
      ctx.lineWidth = 6.5 * s;
      ctx.beginPath();
      ctx.moveTo(lx, y - 26 * s);
      ctx.lineTo(lx + sw, y);
      ctx.stroke();
    }
    // 羊毛：先刷一遍放大的黑轮廓，再盖纸白。
    // 每个圆各自描边会在重叠处留下内圈线，整只羊看起来像花；
    // 先轮廓后填充才能得到「一朵云」的外沿。
    const puffs = [
      [0, -22, 23, 18], [-14, -27, 14, 13], [12, -28, 15, 13],
      [1, -37, 14, 12], [-9, -16, 14, 11], [10, -17, 13, 11],
    ];
    for (const p of puffs) disc(ctx, x + p[0] * s, y + p[1] * s, (p[2] + 3.2) * s, (p[3] + 3.2) * s, 0, P.ink);
    for (const p of puffs) disc(ctx, x + p[0] * s, y + p[1] * s, p[2] * s, p[3] * s, 0, c);
    disc(ctx, x + 27 * s, y - 30 * s, 10 * s, 9 * s, -0.2, P.ink);
    disc(ctx, x + 29.5 * s, y - 32 * s, 2.4 * s, 2.4 * s, 0, P.paper);
    disc(ctx, x + 22 * s, y - 37 * s, 5.2 * s, 2.8 * s, -0.85, P.ink);
  }

  window.FIG = { draw, drawSheep, basePose, walk, tighten, spasm, strapped, idle, tube, disc, limbAt };
})();
