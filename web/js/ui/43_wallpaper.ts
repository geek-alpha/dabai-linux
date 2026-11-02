// ========== 网页壁纸：把任意网页实时挂到桌面壁纸层（WorkerW，GPU 合成，不截屏） ==========
// 后端：/api/wallpaper/{status,start,stop}；service 在 wallpaper_service.py

import type { AppKernel } from '../types/app-kernel.js';

const $btn = () => document.getElementById('wallpaper-btn') as HTMLButtonElement | null;

async function api(path: string, body?: unknown) {
  const res = await fetch(path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((data as any).detail || `HTTP ${res.status}`);
  return data as any;
}

export default function init_43_wallpaper(App: AppKernel) {
  function paint(on: boolean) {
    const b = $btn();
    if (!b) return;
    b.classList.toggle('active', on);
    b.title = on ? '网页壁纸：运行中，点击关闭' : '网页壁纸：把网页实时变成桌面壁纸';
    b.style.color = on ? '#7c5cff' : '';
  }

  async function refresh() {
    try {
      const st = await api('/api/wallpaper/status');
      paint(!!st.running);
    } catch {
      paint(false);
    }
  }

  async function toggle() {
    const b = $btn();
    const on = !!b?.classList.contains('active');
    const toast = (m: string) => (App as any).showToast?.(m);
    if (on) {
      try {
        await api('/api/wallpaper/stop', {});
        paint(false);
        toast('壁纸已关闭，桌面还原');
      } catch (e) {
        toast('关闭失败: ' + (e as Error).message);
      }
      return;
    }
    const input = window.prompt('要把哪个网页当壁纸？（留空 = 大白这个页面）', location.href);
    if (input === null) return; // 取消
    const url = input.trim() || location.href;
    if (b) b.style.opacity = '0.5';
    try {
      await api('/api/wallpaper/start', { url });
      paint(true);
      toast('壁纸已启动（约 1 秒后出现在桌面）');
    } catch (e) {
      toast('启动失败: ' + (e as Error).message);
    } finally {
      if (b) b.style.opacity = '';
    }
  }

  $btn()?.addEventListener('click', (ev) => {
    ev.stopPropagation();
    void toggle();
  });

  // 多端同步：手机和电脑看到的是同一份后端状态，每 3 秒对齐一次
  // （壁纸可能在另一台设备上被打开/关闭，按钮不能只在页面加载时对一次）
  setInterval(() => {
    if (!document.hidden) void refresh();
  }, 3000);

  // 页面加载时对齐后端真实状态（刷新/重连后按钮不会说谎）
  void refresh();
}
