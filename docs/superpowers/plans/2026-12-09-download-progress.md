# 下载进度（SSE 旁路流）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 浏览器原生下载不变的前提下，通过前端生成的进度 token + 旁路 SSE 流，把「准备中 → 下载中 x% → 合流中 → 完成/失败」实时展示给用户，并用统一的进度浮层替换现有文字 toast。

**Architecture:** 前端点击下载时生成 `pt=uuid`，拼进 `/api/download?...&pt=` 触发原生下载，同时开 `EventSource('/api/download/progress?pt=')`。后端在 `main.py` 维护内存进度注册表（`threading.Lock` 保护，yt-dlp 回调线程写入），SSE 端点 0.5s 轮询快照推送，15s 数据心跳；lifespan 每分钟清理过期条目（终态保留 30s，非终态 5 分钟过期）。

**Tech Stack:** FastAPI（`fastapi.sse.EventSourceResponse`）、yt-dlp `progress_hooks`/`postprocessor_hooks`、Vue3 + Tailwind v4（`@theme` token）、EventSource。

**设计文档:** `docs/superpowers/specs/2026-12-09-download-experience-design.md`

**测试约定:** 项目无 pytest，回归测试是 `/tmp/fvd_*_smoke.py` 脚本（TestClient + 断言函数），运行方式：

```bash
cd /tmp && PYTHONPATH=/Users/mq/Documents/git/free-video-downloader/backend /tmp/fvd-venv/bin/python /tmp/<script>.py
```

后端编译检查：`cd backend && /tmp/fvd-venv/bin/python -m py_compile *.py`
前端构建检查：`cd frontend && npm run build`

---

### Task 1: 后端进度注册表（main.py）

**Files:**
- Modify: `backend/main.py`（在 `_http_error_message` 之后、`_require_same_site` 之前插入注册表代码）
- Test: `/tmp/fvd_progress_smoke.py`（新建）

- [ ] **Step 1: 写失败测试**

创建 `/tmp/fvd_progress_smoke.py`：

```python
"""校验下载进度注册表、下载挂接与 SSE 进度端点"""

import sys

sys.path.insert(0, "/Users/mq/Documents/git/free-video-downloader/backend")

import time

import main

fails = []


def check(name, cond, extra=""):
    if cond:
        print(f"  OK   {name}")
    else:
        print(f"  FAIL {name} {extra}")
        fails.append(name)


print("[1] 注册表生命周期")
PT = "11111111-2222-3333-4444-555555555555"
main._progress_register(PT)
e = main._progress_snapshot(PT)
check("注册后 stage=preparing", e is not None and e["stage"] == "preparing", str(e))
check("注册后 percent=0", e is not None and e["percent"] == 0, str(e))

main._progress_update(PT, "downloading", 42)
e = main._progress_snapshot(PT)
check("更新后 percent=42", e["percent"] == 42, str(e))

# muxing 阶段 percent=None：保留上一次的百分比，不清空
main._progress_update(PT, "muxing", None)
e = main._progress_snapshot(PT)
check("percent=None 时保留旧值", e["stage"] == "muxing" and e["percent"] == 42, str(e))

# 终态保留 30s：把 ts 拨回 31s 前，sweep 应删除
main._progress_update(PT, "done", 100, filename="demo.mp4")
with main._progress_lock:
    main._download_progress[PT]["ts"] = time.time() - 31
main._progress_sweep(now=time.time())
check("终态超 30s 被清理", main._progress_snapshot(PT) is None)

# 非终态 300s 过期
PT2 = "22222222-3333-4444-5555-666666666666"
main._progress_register(PT2)
with main._progress_lock:
    main._download_progress[PT2]["ts"] = time.time() - 301
main._progress_sweep(now=time.time())
check("非终态超 300s 被清理", main._progress_snapshot(PT2) is None)

# 容量上限：注册 501 条后不超过 500
for i in range(501):
    main._progress_register(f"{i:032x}")
with main._progress_lock:
    count = len(main._download_progress)
check("注册表容量不超过 500", count <= 500, str(count))
with main._progress_lock:
    main._download_progress.clear()

# 已清理的 pt 更新应被忽略（不复活）
main._progress_update(PT, "downloading", 10)
check("已清理 pt 的更新被忽略", main._progress_snapshot(PT) is None)

print(f"\n{'FAIL: ' + str(fails) if fails else 'ALL PASS'}")
sys.exit(1 if fails else 0)
```

- [ ] **Step 2: 运行确认失败**

Run: `cd /tmp && PYTHONPATH=/Users/mq/Documents/git/free-video-downloader/backend /tmp/fvd-venv/bin/python /tmp/fvd_progress_smoke.py`
Expected: `AttributeError: module 'main' has no attribute '_progress_register'`（非零退出码）

- [ ] **Step 3: 实现注册表**

在 `backend/main.py` 的 `_http_error_message` 函数之后、`_require_same_site` 之前插入：

```python
# ---- 下载进度注册表：原生下载与旁路 SSE 进度流通过前端生成的 pt 关联 ----
_progress_lock = threading.Lock()
_download_progress: dict[str, dict] = {}
_PROGRESS_MAX_ENTRIES = 500
_PROGRESS_TERMINAL_SECONDS = 30   # 终态保留 30s，供前端收完最后一条事件
_PROGRESS_STALE_SECONDS = 300     # 非终态 5 分钟无更新视为已死
_PROGRESS_TERMINAL_STAGES = ("done", "error")


def _progress_register(pt: str) -> None:
    """登记新下载的进度条目；超容量先清过期、再淘汰最旧，防止无效 pt 撑爆内存"""
    with _progress_lock:
        now = time.time()
        for k, v in list(_download_progress.items()):
            limit = _PROGRESS_TERMINAL_SECONDS if v["stage"] in _PROGRESS_TERMINAL_STAGES else _PROGRESS_STALE_SECONDS
            if now - v["ts"] > limit:
                _download_progress.pop(k, None)
        while len(_download_progress) >= _PROGRESS_MAX_ENTRIES:
            oldest = min(_download_progress, key=lambda k: _download_progress[k]["ts"])
            _download_progress.pop(oldest, None)
        _download_progress[pt] = {
            "stage": "preparing",
            "percent": 0,
            "ts": now,
            "message": "",
            "filename": "",
        }


def _progress_update(pt: str, stage: str, percent: int | None = None, message: str = "", filename: str = "") -> None:
    with _progress_lock:
        entry = _download_progress.get(pt)
        if entry is None:
            return  # 已被清理（过期/终态到期），不再复活
        entry["stage"] = stage
        if percent is not None:
            entry["percent"] = percent
        if message:
            entry["message"] = message
        if filename:
            entry["filename"] = filename
        entry["ts"] = time.time()


def _progress_snapshot(pt: str) -> dict | None:
    with _progress_lock:
        entry = _download_progress.get(pt)
        return dict(entry) if entry else None


def _progress_sweep(now: float | None = None) -> None:
    now = time.time() if now is None else now
    with _progress_lock:
        for k, v in list(_download_progress.items()):
            limit = _PROGRESS_TERMINAL_SECONDS if v["stage"] in _PROGRESS_TERMINAL_STAGES else _PROGRESS_STALE_SECONDS
            if now - v["ts"] > limit:
                _download_progress.pop(k, None)
```

- [ ] **Step 4: 运行确认通过**

Run: `cd /tmp && PYTHONPATH=/Users/mq/Documents/git/free-video-downloader/backend /tmp/fvd-venv/bin/python /tmp/fvd_progress_smoke.py`
Expected: `ALL PASS`，退出码 0

- [ ] **Step 5: 编译检查 + 提交**

```bash
cd /Users/mq/Documents/git/free-video-downloader/backend && /tmp/fvd-venv/bin/python -m py_compile main.py
cd /Users/mq/Documents/git/free-video-downloader && git add backend/main.py && git commit -m "feat: 下载进度注册表（内存态，终态30s/非终态5min 清理）"
```

---

### Task 2: 下载链路挂接进度回调

**Files:**
- Modify: `backend/downloader.py:191-209`（`download_video` 签名与 hooks）
- Modify: `backend/main.py:272-371`（`_prepare_download`、`download_video_get`）
- Test: `/tmp/fvd_progress_smoke.py`（追加 [2] 节）

- [ ] **Step 1: 追加失败测试**

在 `/tmp/fvd_progress_smoke.py` 的 `print(f"\n{'FAIL: ...` 收尾行**之前**插入：

```python
print("[2] 进度百分比换算与下载挂接")
from downloader import _hook_percent

check("percent 换算", _hook_percent({"downloaded_bytes": 50, "total_bytes": 100}) == 50)
check("total 未知返回 None", _hook_percent({"downloaded_bytes": 50}) is None)
check("超过 100 封顶 99", _hook_percent({"downloaded_bytes": 200, "total_bytes": 100}) == 99)
check("total_bytes_estimate 兜底", _hook_percent({"downloaded_bytes": 30, "total_bytes_estimate": 60}) == 50)

import inspect

check(
    "download_video 接受 progress_cb",
    "progress_cb" in inspect.signature(main.downloader.download_video).parameters,
)

# 成功路径：monkeypatch _prepare_download，避免真实网络下载
import os
import tempfile
from fastapi import HTTPException

_real_prepare = main._prepare_download


async def _fake_ok(url, format_id, progress_cb=None):
    if progress_cb:
        progress_cb("downloading", 50)
    fd, path = tempfile.mkstemp(suffix=".mp4")
    os.write(fd, b"fake")
    os.close(fd)
    return path, "测试视频.mp4"


async def _fake_fail(url, format_id, progress_cb=None):
    raise HTTPException(status_code=400, detail="测试失败")


NAV = {"sec-fetch-site": "same-origin", "sec-fetch-dest": "document", "sec-fetch-mode": "navigate"}
PT_OK = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
PT_ERR = "ffffffff-0000-1111-2222-333333333333"

main._prepare_download = _fake_ok
try:
    r = client.get(
        f"/api/download?url=https://example.com/v&format_id=best&pt={PT_OK}",
        headers=NAV,
    )
finally:
    main._prepare_download = _real_prepare
check("成功下载返回 200", r.status_code == 200, str(r.status_code))
e = main._progress_snapshot(PT_OK)
check("成功后 stage=done", e is not None and e["stage"] == "done", str(e))
check("成功后带文件名", e is not None and e["filename"] == "测试视频.mp4", str(e))

main._prepare_download = _fake_fail
try:
    r = client.get(
        f"/api/download?url=https://example.com/v&format_id=best&pt={PT_ERR}",
        headers=NAV,
    )
finally:
    main._prepare_download = _real_prepare
check("失败下载返回 4xx", 400 <= r.status_code < 500, str(r.status_code))
e = main._progress_snapshot(PT_ERR)
check("失败后 stage=error", e is not None and e["stage"] == "error", str(e))
check("失败消息可读", e is not None and "测试失败" in e["message"], str(e))
```

注意：该文件顶部已有的导入区需补两行（保持在 `import main` 之后）：

```python
from fastapi.testclient import TestClient

client = TestClient(main.app)
```

（若 Step 1 的完整初版已包含这两行则无需重复添加。）

- [ ] **Step 2: 运行确认失败**

Run: `cd /tmp && PYTHONPATH=/Users/mq/Documents/git/free-video-downloader/backend /tmp/fvd-venv/bin/python /tmp/fvd_progress_smoke.py`
Expected: `FAIL percent 换算`（`_hook_percent` 不存在，ImportError 或检查失败）

- [ ] **Step 3: 实现 downloader.py 改动**

`backend/downloader.py`：在 `import uuid` 之后的模块级区域（`VideoDownloader` 类之前）加换算函数：

```python
def _hook_percent(d: dict) -> Optional[int]:
    """由 yt-dlp 进度信息换算百分比；总大小未知时返回 None（前端显示不确定进度）"""
    total = d.get("total_bytes") or d.get("total_bytes_estimate")
    if not total or total <= 0:
        return None
    done = d.get("downloaded_bytes") or 0
    # 封顶 99：100% 留给 sending/done 终态
    return min(99, int(done * 100 / total))
```

`download_video` 签名与 hooks 改为（`downloader.py:191-209`）：

```python
    def download_video(self, url: str, format_id: str, progress_cb=None) -> dict:
        """下载视频到服务器临时目录，返回文件路径和元数据"""
        if not self.has_ffmpeg and "+" in format_id:
            format_id = "best"

        # 每次下载使用唯一文件名，避免并发同名冲突，也便于响应结束后安全删除
        token = uuid.uuid4().hex[:8]

        def _report(d):
            _check_size(d)
            if progress_cb is not None:
                progress_cb("downloading", _hook_percent(d))

        def _pp(d):
            # 合流/转码开始时进入 muxing 阶段（postprocessor_hooks 的 started 状态）
            if progress_cb is not None and d.get("status") == "started":
                progress_cb("muxing", None)

        ydl_opts = {
            **_COMMON_YDL_OPTS,
            "format": format_id,
            "outtmpl": os.path.join(self.DOWNLOAD_DIR, f"%(title).80s-%(id)s-{token}.%(ext)s"),
            "max_filesize": DOWNLOAD_MAX_BYTES,
            "progress_hooks": [_report],
        }
        if progress_cb is not None:
            ydl_opts["postprocessor_hooks"] = [_pp]
```

（`_check_size` 函数保持原样、仍定义在 `ydl_opts` 之前；原 `"progress_hooks": [_check_size]` 行被 `_report` 替代。）

- [ ] **Step 4: 实现 main.py 挂接**

4a. `_prepare_download` 改签名并在分支里传回调（`main.py:272-317`）：

```python
async def _prepare_download(url: str, format_id: str, progress_cb=None) -> tuple[str, str]:
    """下载到服务端临时目录，返回 (文件路径, 下载文件名)"""
    global _inflight_download_bytes
    url = extract_first_url(url)
    await require_public_url(url)
    async with _DOWNLOAD_SEMAPHORE:
        # ……容量检查与排队逻辑保持原样（main.py:278-304 不动）……
        try:
            if is_douyin_url(url):
                # 抖音解析器没有 yt-dlp hooks，手动推进到 downloading 阶段
                if progress_cb is not None:
                    progress_cb("downloading", None)
                mode = "audio" if format_id == "douyin_audio" else "video"
                result = await run_media(douyin_parser.download, url, mode)
            else:
                # run_media 只支持位置参数，progress_cb 按位置传入
                result = await run_media(downloader.download_video, url, format_id, progress_cb)
        finally:
            with _inflight_lock:
                _inflight_download_bytes = max(0, _inflight_download_bytes - _DOWNLOAD_RESERVE_BYTES)
    # ……文件存在性检查保持原样（main.py:314-317 不动）……
```

4b. 在注册表代码块之后加回调工厂：

```python
def _make_progress_cb(pt: str):
    """把 yt-dlp 线程里的进度回调桥接到注册表；无 pt 时不注册回调"""
    if not pt:
        return None

    def _cb(stage: str, percent: int | None = None) -> None:
        _progress_update(pt, stage, percent)

    return _cb
```

4c. `download_video_get` 加 `pt` 参数与状态推进（`main.py:342-371` 整体替换为）：

```python
@app.get("/api/download")
async def download_video_get(
    request: Request,
    url: str = Query(..., max_length=2048, description="视频链接"),
    format_id: str = Query("bestvideo+bestaudio/best", max_length=64, description="格式ID"),
    pt: str = Query(
        "",
        max_length=64,
        pattern=r"^(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?$",
        description="进度token（前端生成的 uuid）",
    ),
):
    """GET 版下载接口，供浏览器原生下载（避免前端把整段视频读入内存）"""
    if pt:
        # 先登记再做校验：限流/同源失败也要把错误推给进度流
        _progress_register(pt)
    try:
        _require_same_site(request)
        _check_download_rate(request)
        filepath, filename = await _prepare_download(url, format_id, progress_cb=_make_progress_cb(pt))
        if pt:
            # 文件就绪、响应开始传输：sending 随后立即 done（传输由浏览器接管）
            _progress_update(pt, "sending", 100)
            _progress_update(pt, "done", 100, filename=filename)
        return FileResponse(
            path=filepath,
            filename=filename,
            media_type="application/octet-stream",
            background=BackgroundTask(_remove_temp_file, filepath),
        )
    except HTTPException as e:
        if pt:
            _progress_update(pt, "error", message=_http_error_message(e) or "下载失败，请稍后再试")
        # 浏览器导航下载失败时返回可读的错误页，接口调用保持 JSON
        if _wants_html_error(request):
            return _download_error_page(e.status_code, _http_error_message(e))
        raise
    except Exception as e:
        logger.warning("[Download] 下载失败: %s", e)
        if pt:
            _progress_update(pt, "error", message="下载失败，请稍后再试")
        if _wants_html_error(request):
            return _download_error_page(400, "下载失败，请稍后再试")
        raise HTTPException(status_code=400, detail={
            "success": False,
            "error": "下载失败，请稍后再试"
        })
```

POST `/api/download`（`main.py:320`）不传 `pt`，走默认值，行为不变。

- [ ] **Step 5: 运行确认通过**

Run: `cd /tmp && PYTHONPATH=/Users/mq/Documents/git/free-video-downloader/backend /tmp/fvd-venv/bin/python /tmp/fvd_progress_smoke.py`
Expected: `[1]` `[2]` 全 OK，`ALL PASS`

- [ ] **Step 6: 编译检查 + 提交**

```bash
cd /Users/mq/Documents/git/free-video-downloader/backend && /tmp/fvd-venv/bin/python -m py_compile main.py downloader.py
cd /Users/mq/Documents/git/free-video-downloader && git add backend/main.py backend/downloader.py && git commit -m "feat: 下载链路挂接进度回调（yt-dlp hooks → 注册表）"
```

---

### Task 3: SSE 进度端点 + 同源放行改造 + 清理任务

**Files:**
- Modify: `backend/main.py:1-18`（导入 json、EventSourceResponse）
- Modify: `backend/main.py:65-73`（lifespan 挂清理任务）
- Modify: `backend/main.py:231-257`（`_require_same_site` 加 `allow_non_navigation`）
- Modify: `backend/main.py`（`download_video_get` 之后新增端点与流生成器）
- Test: `/tmp/fvd_progress_smoke.py`（追加 [3] 节）

- [ ] **Step 1: 追加失败测试**

在 `/tmp/fvd_progress_smoke.py` 收尾行之前插入：

```python
print("[3] SSE 进度端点")
EHEAD = {"sec-fetch-site": "same-origin", "sec-fetch-dest": "empty", "sec-fetch-mode": "cors"}
PT_SSE = "abcdabcd-abcd-abcd-abcd-abcdabcdabcd"

main._progress_register(PT_SSE)
main._progress_update(PT_SSE, "done", 100, filename="demo.mp4")
r = client.get(f"/api/download/progress?pt={PT_SSE}", headers=EHEAD)
check("同源 EventSource 返回 200", r.status_code == 200, str(r.status_code))
check(
    "content-type 为 event-stream",
    "text/event-stream" in r.headers.get("content-type", ""),
    r.headers.get("content-type"),
)
check("流含终态事件与文件名", '"done"' in r.text and "demo.mp4" in r.text, r.text[:200])

r = client.get(f"/api/download/progress?pt={PT_SSE}", headers={**EHEAD, "sec-fetch-site": "cross-site"})
check("跨站 EventSource 被拒", r.status_code == 403, str(r.status_code))

r = client.get("/api/download/progress?pt=not-a-uuid", headers=EHEAD)
check("非法 pt 返回 422", r.status_code == 422, str(r.status_code))

r = client.get("/api/download/progress?pt=99999999-9999-9999-9999-999999999999", headers=EHEAD)
check("未注册 pt 宽限期后返回 error 事件", '"error"' in r.text, r.text[:120])
```

- [ ] **Step 2: 运行确认失败**

Run: `cd /tmp && PYTHONPATH=/Users/mq/Documents/git/free-video-downloader/backend /tmp/fvd-venv/bin/python /tmp/fvd_progress_smoke.py`
Expected: `[3]` 中 `同源 EventSource 返回 200` FAIL（404，端点不存在）

- [ ] **Step 3: 导入与同源改造**

3a. `main.py` 导入区（第 3 行 `import html` 之后）加：

```python
import json
```

`from fastapi.responses import ...` 行之后加：

```python
from fastapi.sse import EventSourceResponse, ServerSentEvent
```

3b. `main.py:231` 起 `_require_same_site` 只改两处，其余逐字保留：

第一处——签名行（231 行）：

```python
def _require_same_site(request: Request, *, allow_non_navigation: bool = False) -> None:
```

第二处——导航判定（242 行的 `if not is_navigation:` 一行），并补注释：

```python
        # EventSource 请求（dest=empty、mode=cors）不是导航，由调用方通过
        # allow_non_navigation 放行；跨站已在上面统一 403 拦截
        is_navigation = mode == "navigate" and dest in {"document", "iframe", "frame", ""}
        if not allow_non_navigation and not is_navigation:
            raise HTTPException(status_code=403, detail="禁止非导航方式调用下载接口")
        return
```

（`site == "cross-site"` 拦截、docstring、以及 246-255 行的 Origin/Host 兜底逻辑全部原样不动。）

- [ ] **Step 4: 端点、流生成器与清理任务**

4a. 在 `download_video_get` 函数之后新增：

```python
@app.get("/api/download/progress")
async def download_progress(
    request: Request,
    pt: str = Query(
        ...,
        max_length=64,
        pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
        description="进度token",
    ),
):
    """旁路进度流：前端生成 pt，与原生下载请求通过注册表关联"""
    _require_same_site(request, allow_non_navigation=True)
    _check_download_rate(request)
    return EventSourceResponse(_progress_stream(pt))


async def _progress_stream(pt: str):
    # 下载请求与本流几乎同时发出，给 5s 宽限等待注册；超时视为无效 token
    entry = None
    for _ in range(25):
        entry = _progress_snapshot(pt)
        if entry:
            break
        await asyncio.sleep(0.2)
    if not entry:
        yield ServerSentEvent(
            raw_data=json.dumps({"stage": "error", "message": "进度不存在或已过期"}, ensure_ascii=False),
            event="progress",
        )
        return
    last_payload, last_sent = "", 0.0
    while True:
        payload = json.dumps(
            {k: entry.get(k) for k in ("stage", "percent", "message", "filename")},
            ensure_ascii=False,
        )
        now = time.monotonic()
        # 内容变化才推送；另每 15s 重发一次心跳，前端据此判断流还活着
        if payload != last_payload or now - last_sent >= 15:
            yield ServerSentEvent(raw_data=payload, event="progress")
            last_payload, last_sent = payload, now
        if entry["stage"] in ("done", "error"):
            return
        await asyncio.sleep(0.5)
        entry = _progress_snapshot(pt)
        if entry is None:
            # 条目被清扫（非终态超时）：下载已死，报错收口
            yield ServerSentEvent(
                raw_data=json.dumps({"stage": "error", "message": "进度已过期"}, ensure_ascii=False),
                event="progress",
            )
            return
```

4b. `lifespan`（`main.py:65-73`）改为：

```python
async def _progress_sweeper() -> None:
    """每分钟清扫过期进度条目，避免注册表无限增长"""
    while True:
        await asyncio.sleep(60)
        try:
            _progress_sweep()
        except Exception:
            logger.exception("[Download] 进度注册表清扫失败")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    # 启动时也清理一次：进程非正常退出时残留的临时文件不会被回收
    _clear_download_dir()
    with _progress_lock:
        _download_progress.clear()
    sweeper = asyncio.create_task(_progress_sweeper())
    yield
    sweeper.cancel()
    _clear_download_dir()
    # 回收专用线程池，避免残留线程拖住退出
    shutdown_executors()
```

- [ ] **Step 5: 运行确认通过**

Run: `cd /tmp && PYTHONPATH=/Users/mq/Documents/git/free-video-downloader/backend /tmp/fvd-venv/bin/python /tmp/fvd_progress_smoke.py`
Expected: `[1]` `[2]` `[3]` 全 OK，`ALL PASS`（[3] 最后一项约耗时 10s）

- [ ] **Step 6: 编译检查 + 提交**

```bash
cd /Users/mq/Documents/git/free-video-downloader/backend && /tmp/fvd-venv/bin/python -m py_compile *.py
cd /Users/mq/Documents/git/free-video-downloader && git add backend/main.py && git commit -m "feat: SSE 下载进度端点与注册表定时清扫"
```

---

### Task 4: 后端全量回归

**Files:**
- Test: 既有 9 个回归脚本 + `/tmp/fvd_progress_smoke.py`

- [ ] **Step 1: 跑全量回归**

```bash
cd /Users/mq/Documents/git/free-video-downloader/backend && /tmp/fvd-venv/bin/python -m py_compile *.py && echo COMPILE_OK
for s in fvd_ai fvd_core fvd_media fvd_misc fvd_pay fvd_ssrf fvd_subtitle fvd_pending fvd_reconcile fvd_progress; do
  echo "== $s =="
  (cd /tmp && PYTHONPATH=/Users/mq/Documents/git/free-video-downloader/backend /tmp/fvd-venv/bin/python /tmp/${s}_smoke.py) || echo "FAILED: $s"
done
```

Expected: `COMPILE_OK`，10 个脚本全部输出 `ALL PASS`（或等价 PASS），无 `FAILED:` 行。

- [ ] **Step 2: 如有失败，逐个修复后重跑本 Step（禁止批量脚本修改）**

- [ ] **Step 3: 全绿后无需单独提交**（改动已在 Task 1-3 提交）

---

### Task 5: 前端进度浮层组件 DownloadProgress.vue

**Files:**
- Create: `frontend/src/components/DownloadProgress.vue`

- [ ] **Step 1: 创建组件**

```vue
<template>
  <Teleport to="body">
    <div
      class="fixed bottom-8 left-1/2 -translate-x-1/2 z-[200] flex flex-col gap-2 items-center w-[calc(100vw-2rem)] max-w-md"
      aria-live="polite"
    >
      <div
        v-for="t in visible"
        :key="t.id"
        class="w-full px-4 py-3 rounded-2xl shadow-xl border animate-toast-in flex items-start gap-3"
        :class="cardClass(t.stage)"
      >
        <!-- 完成：对勾 -->
        <svg
          v-if="t.stage === 'done'"
          class="w-5 h-5 flex-shrink-0 mt-0.5 text-success"
          fill="none" viewBox="0 0 24 24" stroke="currentColor" aria-hidden="true"
        >
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M5 13l4 4L19 7" />
        </svg>
        <!-- 失败：感叹号 -->
        <svg
          v-else-if="t.stage === 'error'"
          class="w-5 h-5 flex-shrink-0 mt-0.5 text-error"
          fill="none" viewBox="0 0 24 24" stroke="currentColor" aria-hidden="true"
        >
          <path
            stroke-linecap="round" stroke-linejoin="round" stroke-width="2"
            d="M12 8v4m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"
          />
        </svg>
        <!-- 进行中：旋转 -->
        <svg
          v-else
          class="w-5 h-5 flex-shrink-0 mt-0.5 text-primary animate-spin"
          fill="none" viewBox="0 0 24 24" aria-hidden="true"
        >
          <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
          <path
            class="opacity-75" fill="currentColor"
            d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"
          ></path>
        </svg>

        <div class="flex-1 min-w-0">
          <div class="flex items-center justify-between gap-2">
            <span class="font-medium text-sm truncate">{{ title(t) }}</span>
            <button
              v-if="t.stage === 'error'"
              type="button"
              class="text-text-muted hover:text-text-primary flex-shrink-0 text-base leading-none px-1"
              aria-label="关闭"
              @click="$emit('dismiss', t.id)"
            >×</button>
          </div>
          <!-- 已知百分比：确定进度条 -->
          <div
            v-if="t.stage === 'downloading' && typeof t.percent === 'number'"
            class="mt-2 h-1.5 rounded-full bg-border-light overflow-hidden"
          >
            <div
              class="h-full rounded-full bg-primary transition-all duration-500 ease-out"
              :style="{ width: t.percent + '%' }"
            ></div>
          </div>
          <!-- 未知百分比（排队/合流）：不确定进度条 -->
          <div
            v-else-if="!['done', 'error'].includes(t.stage)"
            class="mt-2 h-1.5 rounded-full bg-border-light overflow-hidden"
          >
            <div class="h-full w-1/3 rounded-full bg-primary animate-pulse"></div>
          </div>
          <p v-if="t.stage === 'error' && t.message" class="mt-1 text-xs text-text-muted truncate">
            {{ t.message }}
          </p>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  tasks: { type: Array, default: () => [] },
})
defineEmits(['dismiss'])

// 最多同时展示最近 3 条，更早的保留在任务列表里继续收事件
const visible = computed(() => props.tasks.slice(-3))

function title(t) {
  const name = t.filename || '视频'
  switch (t.stage) {
    case 'preparing':
      return `正在准备：${name}`
    case 'downloading':
      return typeof t.percent === 'number' ? `下载中 ${t.percent}%：${name}` : `下载中：${name}`
    case 'muxing':
      return `合流中：${name}`
    case 'sending':
      return `开始传输：${name}`
    case 'done':
      return `已开始传输：${name}`
    default:
      return `下载失败：${name}`
  }
}

function cardClass(stage) {
  if (stage === 'done') return 'bg-bg-main border-success/40 text-text-primary'
  if (stage === 'error') return 'bg-bg-main border-error/40 text-text-primary'
  return 'bg-bg-main border-border text-text-primary'
}
</script>
```

- [ ] **Step 2: 确认组件被后续任务引用前不单独构建**

（组件将在 Task 6 接线后统一 `npm run build` 验证，本 Task 不单独提交。）

---

### Task 6: App.vue 接线 + 移除旧 toast

**Files:**
- Modify: `frontend/src/App.vue`（导入、模板、handleDownload、onBeforeUnmount）

- [ ] **Step 1: 接线代码**

1a. 导入区（`import BatchDownloadModal ...` 之后）加：

```js
import DownloadProgress from './components/DownloadProgress.vue'
```

1b. 模板中把旧的「下载发起提示」Teleport 块（`<!-- 下载发起提示：... -->` 到 `</Teleport>`，即现 78-89 行）整体替换为：

```vue
    <!-- 下载进度浮层：准备中/下载中 x%/合流中/完成/失败 三态展示 -->
    <DownloadProgress :tasks="downloadTasks" @dismiss="removeTask" />
```

1c. `onBeforeUnmount`（现 154 行）改为：

```js
onBeforeUnmount(() => {
  document.removeEventListener('keydown', onKeyDown)
  // 关闭所有进度流，避免组件卸载后 EventSource 继续重连
  progressStreams.forEach((es) => es.close())
  progressStreams.clear()
})
```

1d. 脚本区把「下载发起提示」段（现 370-400 行 `// ===== 下载发起提示 =====` 到 `handleDownload` 结束）整体替换为：

```js
// ===== 下载进度：原生下载旁路 SSE 流，浮层展示三态 =====
const downloadTasks = ref([])
const progressStreams = new Map()
let lastDownloadAt = {}

function handleDownload(formatId) {
  if (!formatId) return
  // 同一画质连点会重复触发服务端下载，短暂冷却拦截；切换画质不受影响
  const now = Date.now()
  if (now - (lastDownloadAt[formatId] || 0) < 2000) return
  lastDownloadAt[formatId] = now

  // 记录下载历史：失败不影响实际下载
  if (isLoggedIn()) {
    addHistory('download', currentUrl.value, videoData.value?.title || '').catch(() => {})
  }
  const pt = crypto.randomUUID()
  const params = new URLSearchParams({ url: currentUrl.value, format_id: formatId, pt })
  // 交给浏览器原生下载，避免把整段视频读入前端内存
  const a = document.createElement('a')
  a.href = `/api/download?${params.toString()}`
  // 新标签页打开：成功时附件直接下载，失败时错误页不会顶掉当前页面
  a.target = '_blank'
  a.rel = 'noopener'
  document.body.appendChild(a)
  a.click()
  a.remove()

  startDownloadProgress(pt, videoData.value?.title || '')
}

function startDownloadProgress(pt, fallbackTitle) {
  const task = reactive({ id: pt, stage: 'preparing', percent: 0, filename: fallbackTitle, message: '' })
  downloadTasks.value.push(task)

  let es
  try {
    es = new EventSource(`/api/download/progress?pt=${pt}`)
  } catch {
    // EventSource 不可用时静默降级：下载本身不受影响
    return
  }
  progressStreams.set(pt, es)

  let timer = null
  const close = () => {
    clearTimeout(timer)
    progressStreams.delete(pt)
    es.close()
  }
  const settle = (stage, message) => {
    close()
    task.stage = stage
    if (message) task.message = message
    if (stage === 'done') setTimeout(() => removeTask(pt), 5000)
  }
  // 服务端每 15s 发数据心跳，60s 无任何事件视为进度流已死
  const armTimeout = () => {
    clearTimeout(timer)
    timer = setTimeout(() => settle('error', '进度连接中断'), 60000)
  }
  armTimeout()

  es.onmessage = (e) => {
    armTimeout()
    let data
    try {
      data = JSON.parse(e.data)
    } catch {
      return
    }
    if (data.stage) task.stage = data.stage
    if (typeof data.percent === 'number') task.percent = data.percent
    if (data.filename) task.filename = data.filename
    if (data.message) task.message = data.message
    if (data.stage === 'done' || data.stage === 'error') settle(data.stage, data.message)
  }
  // 连接抖动交给 EventSource 自动重连：服务端终态保留 30s，重连可续收；
  // 真正断死由上面的 60s 兜底收口
}

function removeTask(pt) {
  downloadTasks.value = downloadTasks.value.filter((t) => t.id !== pt)
}
```

1e. 脚本顶部导入行（现 112 行）补 `reactive`：

```js
import { ref, computed, reactive, onMounted, onBeforeUnmount, defineAsyncComponent } from 'vue'
```

1f. 删除已无引用的 `downloadNotice` / `downloadNoticeTimer`（若 1d 替换后仍残留）。

- [ ] **Step 2: 构建验证**

Run: `cd /Users/mq/Documents/git/free-video-downloader/frontend && npm run build`
Expected: 构建成功（Vite 输出 dist，无报错）

- [ ] **Step 3: 提交**

```bash
cd /Users/mq/Documents/git/free-video-downloader && git add frontend/src/App.vue frontend/src/components/DownloadProgress.vue && git commit -m "feat: 下载进度浮层组件替换文字提示，接线 SSE 进度流"
```

---

### Task 7: 浏览器端到端验证（复用用户已开 GUI Chrome）

**Files:** 无代码改动（验证 + 如有问题回到对应 Task 修复）

- [ ] **Step 1: 启动本地前后端**

```bash
# 终端 A：后端
cd /Users/mq/Documents/git/free-video-downloader/backend && /tmp/fvd-venv/bin/python -m uvicorn main:app --port 8000
# 终端 B：前端
cd /Users/mq/Documents/git/free-video-downloader/frontend && npm run dev
```

- [ ] **Step 2: 用用户已开的 GUI Chrome 打开 `http://localhost:5173`**

不新起 headless（8GB 内存硬约束）。通过浏览器工具在用户 Chrome 中操作。

- [ ] **Step 3: 验证清单（逐项打勾）**

1. 粘贴一个短视频链接（如 B 站短片）→ 解析 → 点任一画质下载：
   - 新标签页开始下载（原生下载不变）；
   - 页面底部出现进度浮层：`正在准备` → `下载中 x%`（进度条推进）→ `已开始传输：标题`，约 5s 后自动消失。
2. 断开后端（Ctrl+C 终端 A）再点下载：浮层在 60s 内变为 `下载失败：… 进度连接中断`，可点 × 关闭。
3. 快速连点同一画质两次：第二次被 2s 冷却拦截，只出现一条浮层。
4. 手机宽度（DevTools 375px）下浮层不溢出、可读。

- [ ] **Step 4: 如有缺陷，回对应 Task 修复并重跑该 Task 验证步骤**

- [ ] **Step 5: 收尾清理**

关闭本地前后端进程；若期间新起过任何 headless 实例，按资源硬约束执行收尾清理（复用 GUI Chrome 的路径不执行 kill）。

---

### Task 8: 部署（用户下令后执行）

**Files:** 无代码改动

- [ ] **Step 1: 防漂移比对**

```bash
cd /Users/mq/Documents/git/free-video-downloader/backend && md5 -r *.py | sort > /tmp/fvd_local_md5.txt
ssh root@43.155.104.53 "cd /www/wwwroot/video.ytn520.top/backend && md5sum *.py | awk '{print \$1\" \"\$2}' | sort" > /tmp/fvd_remote_md5.txt
diff /tmp/fvd_local_md5.txt /tmp/fvd_remote_md5.txt
# 预期差异：main.py、downloader.py
```

- [ ] **Step 2: 仅上传差异文件并重建**

```bash
rsync -az backend/main.py backend/downloader.py root@43.155.104.53:/www/wwwroot/video.ytn520.top/backend/
rsync -az frontend/dist/ root@43.155.104.53:/www/wwwroot/video.ytn520.top/   # 禁止 --delete
ssh root@43.155.104.53 "cd /www/wwwroot/video.ytn520.top && docker compose up -d --build"
```

- [ ] **Step 3: 线上验证**

```bash
curl -s -o /dev/null -w "health=%{http_code} " https://video.ytn520.top/api/health
curl -s -o /dev/null -w "plans=%{http_code} " https://video.ytn520.top/api/payment/plans
curl -s -o /dev/null -w "history=%{http_code} " https://video.ytn520.top/api/history   # 期望 401
curl -s https://video.ytn520.top/ | grep -o 'assets/index-[^"]*' | head -2
grep -o 'assets/index-[^"]*' frontend/dist/index.html | head -2                        # 两者一致
```

Expected: health=200、plans=200、history=401、首页指纹一致；容器 Up 且日志 `Application startup complete`。
