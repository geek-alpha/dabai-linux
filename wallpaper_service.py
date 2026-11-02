"""把网页实时渲染成桌面壁纸 —— WorkerW 挂载方案（Windows 10/11）

原理：桌面壁纸层是 Progman 下的 WorkerW 窗口，把浏览器窗口 SetParent 进去，
由 DWM/GPU 直接合成，代价等同「多开一个网页标签」，不是截屏刷新。

对外只有一个单例：`service.start(url) / service.stop() / service.status()`。
"""
from __future__ import annotations

import atexit
import ctypes
import os
import shutil
import subprocess
import tempfile
import threading
import time
from ctypes import wintypes
from pathlib import Path

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

GWL_STYLE = -16
GWL_EXSTYLE = -20
WS_CHILD = 0x40000000
WS_POPUP = 0x80000000
WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000
WS_SYSMENU = 0x00080000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000
WS_VISIBLE = 0x10000000
WS_EX_NOACTIVATE = 0x08000000
WS_EX_APPWINDOW = 0x00040000
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040
SM_CXSCREEN = 0
SM_CYSCREEN = 1
WM_SPAWN_WORKER = 0x052C
DPI_PER_MONITOR_AWARE_V2 = -4

_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowExW.restype = wintypes.HWND
user32.SetParent.argtypes = [wintypes.HWND, wintypes.HWND]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM,
                                       ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_size_t)]
user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.EnumChildWindows.argtypes = [wintypes.HWND, _WNDENUMPROC, wintypes.LPARAM]
user32.IsWindow.argtypes = [wintypes.HWND]


def enable_dpi_awareness() -> None:
    """必须在取屏幕尺寸/摆窗前调用，否则拿到的是被缩放过的逻辑坐标。

    服务进程里进程级设置会失败（python.exe 早已定型 awareness，返回 E_ACCESSDENIED），
    实测 status 报的是 1707x1067 而不是 2560x1600 —— 窗口按逻辑尺寸建出来，
    桌面边上就露出白边。所以再补一层线程级设置：SetThreadDpiAwarenessContext
    对本线程后续所有 Win32 坐标调用生效，不受进程已定型的影响。
    """
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(DPI_PER_MONITOR_AWARE_V2))
    except Exception:
        pass
    try:
        user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(DPI_PER_MONITOR_AWARE_V2))
    except Exception:
        pass


def _physical_screen() -> tuple[int, int]:
    """拿走显存的物理分辨率（EnumDisplaySettings 给的从不受 DPI 虚拟化影响）。"""
    class DEVMODE(ctypes.Structure):
        _fields_ = [("dmDeviceName", ctypes.c_wchar * 32), ("dmSpecVersion", ctypes.c_ushort),
                    ("dmDriverVersion", ctypes.c_ushort), ("dmSize", ctypes.c_ushort),
                    ("dmDriverExtra", ctypes.c_ushort), ("dmFields", ctypes.c_ulong),
                    ("dmPositionX", ctypes.c_long), ("dmPositionY", ctypes.c_long),
                    ("dmDisplayOrientation", ctypes.c_ulong), ("dmDisplayFixedOutput", ctypes.c_ulong),
                    ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short),
                    ("dmYResolution", ctypes.c_short), ("dmTTOption", ctypes.c_short),
                    ("dmCollate", ctypes.c_short), ("dmFormName", ctypes.c_wchar * 32),
                    ("dmLogPixels", ctypes.c_ushort), ("dmBitsPerPel", ctypes.c_ulong),
                    ("dmPelsWidth", ctypes.c_ulong), ("dmPelsHeight", ctypes.c_ulong),
                    ("dmDisplayFlags", ctypes.c_ulong), ("dmDisplayFrequency", ctypes.c_ulong)]
    dm = DEVMODE()
    dm.dmSize = ctypes.sizeof(DEVMODE)
    if user32.EnumDisplaySettingsW(None, -1, ctypes.byref(dm)) and dm.dmPelsWidth:
        return int(dm.dmPelsWidth), int(dm.dmPelsHeight)
    return (user32.GetSystemMetrics(SM_CXSCREEN), user32.GetSystemMetrics(SM_CYSCREEN))


def screen_size() -> tuple[int, int]:
    enable_dpi_awareness()   # 每个线程都要自己设一遍，否则量到逻辑尺寸
    return _physical_screen()


def _class_of(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def find_wallpaper_host() -> int:
    """返回可以挂子窗口的壁纸渲染层。

    实测 Win11 26200 的结构是 Progman → SHELLDLL_DefView（图标层）+ Progman → WorkerW（渲染层），
    顶层那批 WorkerW 全是 vis=False 的死壳；Win10 老结构才是 DefView owner 的下一个顶层 WorkerW。
    两条都试，都拿不到才退回 Progman（那时挂上去看不见，调用方会报错）。
    """
    progman = user32.FindWindowW("Progman", None)
    if progman:
        res = ctypes.c_size_t()
        # 让 Progman 孵化出 WorkerW（Win10 起壁纸渲染在这层）
        user32.SendMessageTimeoutW(progman, WM_SPAWN_WORKER, 0, 0, 0, 1000, ctypes.byref(res))
        child = user32.FindWindowExW(progman, None, "WorkerW", None)
        if child:
            return child

    found: list[int] = []

    def _cb(hwnd, _lp):
        if user32.FindWindowExW(hwnd, None, "SHELLDLL_DefView", None):
            nxt = user32.FindWindowExW(None, hwnd, "WorkerW", None)
            if nxt:
                found.append(nxt)
        return True

    user32.EnumWindows(_WNDENUMPROC(_cb), 0)
    if found:
        return found[0]
    return 0


def _find_browser_window(pid: int, title_hint: str = "", timeout: float = 20.0) -> int:
    """按 PID 找浏览器顶层窗口，找不到再按窗口类兜底。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        hits: list[int] = []

        def _cb(hwnd, _lp):
            wpid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
            if wpid.value != pid or not user32.IsWindowVisible(hwnd):
                return True
            if _class_of(hwnd) == "Chrome_WidgetWin_1":
                hits.append(hwnd)
            return True

        user32.EnumWindows(_WNDENUMPROC(_cb), 0)
        if hits:
            return hits[0]
        time.sleep(0.15)
    return 0


def _browser_exe() -> str:
    candidates = [
        os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
    ]
    for path in candidates:
        if path and Path(path).exists():
            return path
    found = shutil.which("chrome") or shutil.which("msedge")
    if found:
        return found
    raise RuntimeError("没找到 Edge / Chrome，无法渲染壁纸")


class WallpaperService:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._hwnd = 0
        self._host = 0
        self._url = ""
        self._profile: str | None = None
        self._started_at = 0.0
        self._last_error = ""

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def status(self) -> dict:
        w, h = screen_size()
        return {
            "running": self.running,
            "url": self._url if self.running else "",
            "pid": self._proc.pid if self.running else 0,
            "host_hwnd": self._host if self.running else 0,
            "window_hwnd": self._hwnd if self.running else 0,
            "screen": [w, h],
            "uptime": round(time.time() - self._started_at, 1) if self.running else 0,
            "error": self._last_error,
        }

    def start(self, url: str, cover: bool = True, scale: float | None = None) -> dict:
        with self._lock:
            if self.running:
                return {"ok": True, **self.status()}
            if not url:
                raise RuntimeError("url required")
            enable_dpi_awareness()
            sw, sh = screen_size()
            exe = _browser_exe()
            self._profile = self._profile or tempfile.mkdtemp(prefix="dabai_wp_")
            args = [
                exe,
                f"--app={url}",
                f"--window-position=0,0",
                f"--window-size={sw},{sh}",
                f"--user-data-dir={self._profile}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-features=Translate,MediaRouter,OptimizationHints",
                "--autoplay-policy=no-user-gesture-required",
                "--hide-crash-restore-bubble",
                # 大白自己走自签 CA 的 HTTPS，壁纸用独立 profile，放行本地证书
                "--ignore-certificate-errors",
                # 壁纸是常驻进程，把用不到的子系统全关掉压内存：实测 500MB → 见 perf 日志
                "--disable-extensions",
                "--disable-background-networking",
                "--disable-sync",
                "--disable-component-update",
                "--disable-default-apps",
                "--disable-dev-shm-usage",
                "--disable-gpu-shader-disk-cache",
                "--renderer-process-limit=2",
                "--mute-audio",
            ]
            if scale:
                args.append(f"--force-device-scale-factor={scale}")
            self._proc = subprocess.Popen(args, close_fds=True)
            self._started_at = time.time()
            self._url = url
            self._last_error = ""

        hwnd = _find_browser_window(self._proc.pid, timeout=25)
        if not hwnd:
            self.stop()
            raise RuntimeError("浏览器窗口没起来（可能被代理或安全软件拦截）")

        host = find_wallpaper_host()
        if not host:
            self.stop()
            raise RuntimeError("找不到桌面壁纸层 WorkerW")

        self._detach_stale(host)
        style = user32.GetWindowLongW(hwnd, GWL_STYLE)
        style = (style & ~(WS_POPUP | WS_CAPTION | WS_THICKFRAME | WS_SYSMENU
                           | WS_MINIMIZEBOX | WS_MAXIMIZEBOX)) | WS_CHILD | WS_VISIBLE
        user32.SetWindowLongW(hwnd, GWL_STYLE, style)
        exstyle = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, (exstyle | WS_EX_NOACTIVATE) & ~WS_EX_APPWINDOW)
        user32.SetParent(hwnd, host)

        win_w, win_h = self._fit(sw, sh, cover)
        x = (sw - win_w) // 2
        y = (sh - win_h) // 2
        # 先逼 Windows 重算非客户区：改样式后不重发 WM_NCCALCSIZE，Chromium 会
        # 继续按「边框 10px + 标题栏 111px」内缩绘制（实测内容区 10,111→2551,1590），
        # 桌面四周就是原壁纸/白边。
        user32.SetWindowPos(hwnd, None, 0, 0, 0, 0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER
                            | SWP_NOACTIVATE | SWP_FRAMECHANGED)
        user32.SetWindowPos(hwnd, None, x, y, win_w, win_h,
                            SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW)
        user32.ShowWindow(hwnd, 5)

        self._hwnd, self._host = hwnd, host
        self._cover_screen(hwnd, sw, sh)
        return {"ok": True, **self.status()}

    def _content_rect(self, hwnd) -> tuple[int, int, int, int] | None:
        """Chromium 实际绘制的页面区（Chrome_RenderWidgetHostHWND 的屏幕矩形）。"""
        enable_dpi_awareness()
        found: list = []

        def cb(h, _l):
            if _class_of(h) == "Chrome_RenderWidgetHostHWND":
                r = wintypes.RECT()
                user32.GetWindowRect(h, ctypes.byref(r))
                found.append((r.left, r.top, r.right, r.bottom))
                return False
            return True

        user32.EnumChildWindows(hwnd, _WNDENUMPROC(cb), 0)
        return found[0] if found else None

    def _cover_screen(self, hwnd, sw: int, sh: int, tries: int = 6, pad: int = 24) -> None:
        """把窗口撑到内容区四边都盖住整屏（宁可溢出，父窗口 WorkerW 会裁掉）。

        精确逼近行不通：Chromium 自绘客户区，改窗口尺寸会连带改边框偏移，
        逐像素补差会在「少 1px ↔ 多 1px」之间来回振荡（实测内容区 2559↔2561），
        永远收敛不到「正好等于屏幕」。所以每轮按实测差额补出去，再额外给自己
        留 pad 的溢出量——只放大不回缩，一轮就过判据。
        """
        enable_dpi_awareness()
        for _ in range(tries):
            box = self._content_rect(hwnd)
            if box is None:
                return
            cl, ct, cr, cb_ = box
            if cl <= 0 and ct <= 0 and cr >= sw and cb_ >= sh:
                return
            wr = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(wr))
            ww, wh = wr.right - wr.left, wr.bottom - wr.top
            ox, oy = cl - wr.left, ct - wr.top
            cw, ch = cr - cl, cb_ - ct
            if ww > sw + pad * 4 or wh > sh + pad * 4:
                # 已经溢出很多还不达标：说明不是边框内缩而是别的毛病（页面没画/尺寸被锁），
                # 再补下去只会把窗口撑到失控，交给日志暴露
                self._last_error = f"cover failed: window {ww}x{wh} content {cw}x{ch}"
                return
            user32.SetWindowPos(
                hwnd, None,
                -(ox + pad), -(oy + pad),
                ww + (sw - cw) + pad * 2, wh + (sh - ch) + pad * 2,
                SWP_NOZORDER | SWP_NOACTIVATE)
            time.sleep(0.2)
        self._last_error = "cover failed: 内容区没撑满"

    def _detach_stale(self, host: int) -> None:
        """摘掉 host 下残留的浏览器窗口（上次异常退出/进程被外部杀掉留下的）。

        残留窗口会盖在新窗口上面，表现为「画面不对/边缘露出旧内容」。
        """
        stale: list = []
        mine = self._proc.pid if self._proc else 0

        def cb(h, _l):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
            if _class_of(h) == "Chrome_WidgetWin_1" and pid.value != mine:
                stale.append(h)
            return True

        user32.EnumChildWindows(host, _WNDENUMPROC(cb), 0)
        for h in stale:
            try:
                user32.SetParent(h, None)
                user32.ShowWindow(h, 0)
            except Exception:
                pass


    def _fit(self, sw: int, sh: int, cover: bool) -> tuple[int, int]:
        """等比：cover 铺满（裁溢出），contain 完整显示（留黑边）。"""
        if cover:
            return sw, sh
        ratio = sw / sh
        return sw, int(sw / ratio)

    def stop(self) -> dict:
        with self._lock:
            proc, hwnd = self._proc, self._hwnd
            self._proc, self._hwnd, self._host, self._url = None, 0, 0, ""
            if hwnd:
                try:
                    user32.SetParent(hwnd, None)
                except Exception:
                    pass
            if proc and proc.poll() is None:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               capture_output=True, timeout=15)
            if self._profile:
                shutil.rmtree(self._profile, ignore_errors=True)
                self._profile = None
            return {"ok": True, **self.status()}


service = WallpaperService()
atexit.register(lambda: service.running and service.stop())
