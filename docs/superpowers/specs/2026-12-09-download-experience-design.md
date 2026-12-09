# 下载体验升级设计（SSE 进度 / MP3 / 字幕 / 播放列表批量 / 样式体系）

日期：2026-12-09
状态：已评审通过，待编写实施计划

## 背景与目标

free-video-downloader 现有下载链路为浏览器原生下载（`a.href` 触发 GET /api/download），
前端无法感知进度，状态反馈只有一个纯文字 toast。本设计分三批纵切补齐下载体验：

1. SSE 下载进度通道 + 下载状态视觉统一
2. 用户侧 MP3 音频提取、字幕下载、播放列表批量（拉目录勾选）
3. 移动端适配、动效过渡、暗色模式

## 权限与额度口径（三批通用）

- 所有新下载能力与现有下载一致：**无需登录即可用**，只受同源拦截 + 下载限流约束。
- **一律不接入 AI 额度体系**（不进 reserve/release），失败不产生任何计费副作用。
- 进度、队列均为内存态：服务重启即清空，不落库、不引入新持久化状态。
- 批量能力必须有边界：播放列表单次勾选上限 20；playlist 端点展示条目上限 100 并单独限频。

## 批1：SSE 下载进度通道 + 状态视觉统一

### 架构

- 进度 token 由**前端生成**：点击下载时生成 `pt=uuid`，
  `a.href=/api/download?...&pt=<uuid>` 触发原生下载，同时
  `EventSource('/api/download/progress?pt=<uuid>')` 开旁路进度流。
  无 prepare 往返；下载链接仍是普通 GET（可分享、可 iframe 批量）。
- 取舍说明：token 不由服务端签发，但只有在内存注册表中注册过才推事件；
  未注册先给 10s 宽限（浏览器新建下载标签页可能延迟），仍未注册则推一条
  `error` 后结束，不泄露内部信息。

### 后端（main.py 下载相关代码）

- 模块级进度注册表 `_download_progress: dict[str, dict]` + `threading.Lock`。
- 生命周期：
  - `download_video_get` 收到 `pt` 后注册 `{stage: "preparing", percent: 0, ts}`；
  - yt-dlp `progress_hooks` 换算百分比并置 `downloading`；分离流（bestvideo+bestaudio）按段索引映射成整体进度且单调不回退；
  - 合流阶段置 `muxing`；`FileResponse` 返回前置 `sending`；
  - 成功置 `done`，异常置 `error` + 脱敏后的可读消息（不带内部路径）；
  - 终态保留 30s 供前端收尾后删除；非终态条目 5 分钟过期；
  - lifespan 增加每分钟清理任务，启动时清空注册表。
- SSE 端点 `GET /api/download/progress?pt=`：
  - 注册表无此 pt 或已到终态 → 推完最后事件即结束；
  - 15s 心跳；0.5s 轮询注册表推送；
  - EventSource 实际发送 `sec-fetch-dest=empty`、`mode=cors`，端点用 `_progress_guard` 放行非导航请求并做同源校验；
  - 限流与下载共用 `_check_download_rate` 计数。
- 事件契约：`stage`（preparing/downloading/muxing/sending/done/error）+
  `percent`（0-100；total_bytes 未知时保持旧值，前端把 0 视作不确定态）。

### 前端

- `handleDownload`：生成 uuid 拼进下载 URL，同时开 EventSource；
  收到 `done`/`error` 即关；**60s 无任何事件**视为流已死（有 15s 心跳保活），
  兜底关闭收尾。现有 2s 同画质冷却保留。
- 新组件 `DownloadProgress.vue`（Teleport 浮层，替换现有 `downloadNotice` 文字 toast）：
  - 进行中：进度条 + 阶段文案（准备中 / 下载中 x% / 合流中 / 开始传输）；
  - 完成：对勾 + 文件名；
  - 失败：错误图标 + 可读原因；
  - 并发下载可堆叠，最多同时展示 3 条。

## 批2：MP3 / 字幕 / 播放列表批量

三个能力共用批1 的 `pt` + SSE 进度骨架，只扩展解析与下载入口。

### MP3 音频提取

- 后端 `VideoDownloader.download_mp3(url)`：复用 `download_audio` 的
  `FFmpegExtractAudio` 配置，去掉 `ASR_MAX_BYTES` 限制、码率 192k；
  `GET /api/download` 的 `format_id` 增加保留值 `audio`
  （沿用现有参数风格，不新增参数），走同一条同源拦截 + 限流 + 进度链路。
- 前端：解析结果卡片清晰度选择旁加「仅音频 MP3」按钮。
- 环境事实：Dockerfile 已装 ffmpeg，`downloader.py` 已有 static-ffmpeg 兜底。

### 字幕下载

- `/parse` 扩展返回 `subtitles: [{lang, label, ext}]`（来自 yt-dlp
  `info["subtitles"]` / `automatic_captions`，去重、优先人工字幕）。
- 新端点 `GET /api/subtitles?url=&lang=&ext=`：yt-dlp 拉取后以附件流式转发
  （SRT/VTT 原样），不落盘；走同源拦截与限流。
- 前端：解析结果列出字幕语言，点击即下载；无字幕时按钮隐藏。

### 播放列表批量

- 批量弹窗新增「从播放列表导入」：输入列表链接 →
  `GET /api/playlist?url=` 返回条目（标题 + 时长 + 缩略图，展示上限 100）
  → 勾选 → 加入现有下载队列，**单次勾选上限 20**，超限前端拦截并提示。
- 下载队列复用现有批量机制（顺序执行、双令牌中断），每项走批1 进度通道。
- playlist 端点单独限频，匿名调用计入现有下载限流计数。

## 批3：移动端 / 动效 / 暗色模式

### 暗色模式

- 以 `style.css :root` 的 13 个 `--color-*` token 为切入口：
  新增 `[data-theme="dark"]` 覆盖同一组 token，组件只引用 token、不改色值。
- 切换：`localStorage` 记忆 + `prefers-color-scheme` 跟随系统，默认跟随；
  `<head>` 内联防闪烁脚本在 Vue 挂载前设好 `data-theme`。
- 逐文件 grep 排查硬编码色值（`bg-white`、`text-slate-*` 等）改引 token，
  **逐文件 Edit，禁止批量脚本**。

### 移动端适配

- 断点 375px / 768px：解析结果卡片、清晰度选择、批量列表、AI 总结面板、
  进度浮层（堆叠改单列、贴底）。
- 触控目标 ≥44px；输入框 font-size ≥16px 防 iOS 聚焦缩放。

### 动效与过渡

- 低风险增强：卡片/浮层进出场、按钮按压反馈、进度条平滑过渡、面板
  opacity/translate 过渡；只用 CSS `transition`/`@keyframes`，不动 JS 动画库。
- `prefers-reduced-motion` 下全部降级为无动画。

## 错误处理原则（三批通用）

- 新端点失败回落现有语义：HTTPException 走 JSON，浏览器导航走已有的
  HTML 错误页分流（`_wants_html_error`）。
- SSE 断开不影响实际下载（原生下载独立）；`pt` 未注册时 10s 宽限后推 `error` 结束。
- 下载产物沿用现有临时文件清理机制（`_purge_stale_downloads` 按 mtime）。

## 验收判据（每批完成时）

1. 后端 `py_compile` + 既有 9 个回归脚本 + 该批新增 smoke 全 PASS；
2. 前端 `npm run build` 通过；
3. 浏览器验证只复用用户已开的 GUI Chrome（不新起 headless）：
   批1 过进度三态、批2 过三个新能力、批3 过暗色切换与 375px 排版；
4. 防漂移部署 + 线上四点验证（/api/health、/api/payment/plans、
   /api/history=401、首页指纹一致）。

## 部署约束

- nginx SSE 已关 buffering/gzip、read_timeout 300s，批1 无需改网关；
  新端点均在 `/api/` 前缀下自动走反代。
- rsync 禁止 `--delete`；部署前对全部 `*.py` 做 md5 比对、比对
  `frontend/dist/assets` 清单，仅上传差异文件，`docker compose up -d --build`。
