/**
 * 统一身份解析：URL 上的 ?uid=xxx 优先，其次 localStorage，最后新生成。
 *
 * 为什么需要它：局域网直连没有登录 cookie，后端只认前端 set_user 传来的
 * user_id，而 localStorage 按 origin 隔离——127.0.0.1 与 192.168.x.x 是
 * 两个存储桶，每台设备各自生成一个 u_* 身份桶，表现为「电脑和手机各聊各的，
 * 看不到同一条会话」。URL 带 ?uid= 可显式指定身份，并写回 localStorage
 * 保持粘性（后续不带参数访问也还是同一身份）。
 *
 * 公网路径不受影响：后端身份优先级是 cookie > 前端 user_id（见 server.py
 * 的 set_user 分支），公网 ws 已强制登录，此参数不构成越权入口。
 */
export function resolveUserId(): string {
  let override = '';
  try {
    override = (new URLSearchParams(location.search).get('uid') || '').trim();
  } catch (e) {
    override = '';
  }
  const stored = localStorage.getItem('dabai.userId') || '';
  const uid = override || stored || 'u_' + Date.now().toString(36);
  if (uid !== stored) localStorage.setItem('dabai.userId', uid);
  return uid;
}

/**
 * 设备槽标识：同一个账号在手机/电脑/平板上各有一个稳定 id。
 *
 * 为什么需要它：后端按「身份@设备」分执行槽，两个端才能各跑各的任务、
 * 各收各的流式回复。没有它，两端共用一个槽 —— 电脑上发一句话，
 * 手机正在跑的任务当场被掐掉。
 *
 * 存 localStorage 保证刷新/重连不变；清缓存或换浏览器就是换一台设备
 * （旧槽的活跃轮由后端自己收尾，不会残留）。只允许 `[A-Za-z0-9_-]`，
 * 长度卡在 32 以内 —— 后端拿它拼进 token 的点分段凭证。
 */
export function resolveDeviceId(): string {
  try {
    const stored = (localStorage.getItem('dabai.deviceId') || '').trim();
    if (/^[A-Za-z0-9_-]{1,32}$/.test(stored)) return stored;
    let id = '';
    try {
      const rnd = (crypto as any).randomUUID?.() || '';
      id = 'd_' + (rnd || (Date.now().toString(36) + Math.random().toString(36).slice(2)))
        .replace(/[^A-Za-z0-9]/g, '')
        .slice(0, 20);
    } catch (e) {
      id = 'd_' + Math.random().toString(36).slice(2, 12);
    }
    localStorage.setItem('dabai.deviceId', id);
    return id;
  } catch (e) {
    return '';
  }
}
