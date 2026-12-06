# motion — 分镜即代码

把一份 HTML 场景渲染成 MP4。**一个场景 = 一个 html 文件 = 一条命令**，
渲染器不认识任何模板，只认「场景 + 自描述规格」。

```bash
venv\Scripts\python.exe tools/motion/render.py --scene tools/motion/scenes/demo.html
# → data/motion_out/demo.mp4
```

## 为什么不录屏

录屏依赖实时帧率：掉帧、字体加载抖动、合成顺序都会写进画面，同一份场景两次跑出不同结果。
这里把时间轴钉死——每帧先 `currentTime = n/fps` 精确 seek，再截图，再喂给 ffmpeg 管道。
产物只由场景 HTML 决定，**已验证两次渲染逐帧字节一致 6/6**。

## 新建一个片

```bash
venv\Scripts\python.exe tools/motion/render.py --init 我的片子   # 复制 demo 当骨架
# 改文案、改 <style> 里的节奏，然后：
venv\Scripts\python.exe tools/motion/render.py --scene tools/motion/scenes/我的片子.html
```

## 场景契约（都可选）

```html
<meta name="motion" content='{"duration":12,"fps":30,"size":"1920x1080"}'>
```

| 钩子 | 用途 |
| --- | --- |
| `window.__seek(ms)` | 自定义时间轴（GSAP 等）；不给则统一 seek 所有 CSS/WAAPI 动画 |
| `window.__waitFor()` | 异步就绪（等图片、接口数据）；字体已经在外面等过了 |

只写 CSS 动画最省事：`kit.css` 提供 `rise / fadein / sweep / zoom` 四个关键帧，
场景里只写 `animation-delay`，一条时间轴一个节奏。

## 常用参数

| 参数 | 说明 |
| --- | --- |
| `--duration` `--fps` `--size` | 覆盖 html 里的规格 |
| `--limit N` | 只渲染前 N 帧，改样式时先出 8 帧看效果，别等 40 秒 |
| `--frames-dir DIR` | 存下每帧 PNG，排错用 |
| `--audio file.mp3` | 最后混流（视频流 copy，不重编码） |
| `--crf` `--preset` | x264 质量；默认 18 / medium |

## 复用边界

- `kit.css` 只放**形状**（变量、版式、关键帧）。节奏写在场景的 `<style>` 里——两个片子节奏不同，不该互相牵制。
- 尺寸全用 `vw/vh`，换 1080p / 4K 不改场景。
- 场景专属动画（比如光带扫过）就写在场景里，不往 kit 塞。

## 环境

ffmpeg / ffprobe 需在 PATH；playwright 浏览器用内置 chromium，缺失时自动退到系统 Edge / Chrome。
Windows 上中文走 `Microsoft YaHei`，字号用 `vw` 保证换分辨率不变形。
