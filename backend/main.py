import os
import asyncio
import html
import json
import logging
import threading
import time
from contextlib import asynccontextmanager
from urllib.parse import urljoin, urlparse

from dotenv import load_dotenv
load_dotenv()

import httpx
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from downloader import VideoDownloader
from douyin import DouyinParser, is_douyin_url
from database import init_db
from executors import run_blocking, run_media, shutdown_executors
from url_guard import extract_first_url, is_public_http_url, require_public_url


downloader = VideoDownloader()
douyin_parser = DouyinParser(download_dir=downloader.DOWNLOAD_DIR)
logger = logging.getLogger("main")


_STALE_DOWNLOAD_SECONDS = 2 * 60 * 60


def _clear_download_dir() -> None:
    """清空下载临时目录；目录不存在时静默跳过"""
    download_dir = downloader.DOWNLOAD_DIR
    if not os.path.exists(download_dir):
        return
    for name in os.listdir(download_dir):
        try:
            os.remove(os.path.join(download_dir, name))
        except OSError:
            pass


def _purge_stale_downloads(max_age: float = _STALE_DOWNLOAD_SECONDS) -> None:
    """清理长时间未更新的残留文件（正在下载的文件 mtime 会持续刷新）"""
    now = time.time()
    try:
        entries = list(os.scandir(downloader.DOWNLOAD_DIR))
    except OSError:
        return
    for entry in entries:
        try:
            if not entry.is_file():
                continue
            if now - entry.stat().st_mtime < max_age:
                continue
            os.remove(entry.path)
        except OSError:
            continue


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


app = FastAPI(
    title="万能视频下载器 API",
    description="基于 yt-dlp 的万能视频下载服务，支持 1800+ 平台",
    version="1.0.0",
    lifespan=lifespan,
)

def _cors_origins() -> list[str]:
    """CORS 白名单：优先读 CORS_ORIGINS，否则仅放行本地前端与 FRONTEND_URL。"""
    raw = os.getenv("CORS_ORIGINS", "")
    if raw.strip():
        return [origin.strip() for origin in raw.split(",") if origin.strip()]
    frontend = os.getenv("FRONTEND_URL", "http://localhost:5173").strip()
    return sorted({frontend, "http://localhost:5173", "http://127.0.0.1:5173"})


app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    # JWT 通过 Authorization 头传递，不依赖 Cookie，无需携带凭证
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ParseRequest(BaseModel):
    url: str = Field(..., max_length=2048)


class DownloadRequest(BaseModel):
    url: str = Field(..., max_length=2048)
    format_id: str = Field(default="bestvideo+bestaudio/best", max_length=64)


# 匿名接口按 IP 限流，避免被当作开放式解析/下载代理滥用
_DOWNLOAD_MAX_PER_WINDOW = 30
_DOWNLOAD_WINDOW_SECONDS = 10 * 60
_PARSE_MAX_PER_WINDOW = 60
_PARSE_WINDOW_SECONDS = 10 * 60
_THUMBNAIL_MAX_PER_WINDOW = 120
_THUMBNAIL_WINDOW_SECONDS = 10 * 60

_download_hits: dict[str, list[float]] = {}
_parse_hits: dict[str, list[float]] = {}
_thumbnail_hits: dict[str, list[float]] = {}
_rate_lock = threading.Lock()


def _client_ip(request: Request) -> str:
    """反代场景下按受信层数取 X-Forwarded-For；TRUSTED_PROXY_HOPS=0 时忽略该头。"""
    try:
        hops = int(os.getenv("TRUSTED_PROXY_HOPS", "0") or 0)
    except ValueError:
        hops = 0
    if hops > 0:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            parts = [p.strip() for p in forwarded.split(",") if p.strip()]
            if parts:
                return parts[max(0, len(parts) - hops)]
    return request.client.host if request.client else "unknown"


def _check_rate(store, lock, request: Request, limit: int, window: float, detail: str):
    ip = _client_ip(request)
    now = time.monotonic()
    with lock:
        hits = [t for t in store.get(ip, []) if now - t < window]
        if len(hits) >= limit:
            raise HTTPException(status_code=429, detail=detail)
        hits.append(now)
        store[ip] = hits

        if len(store) > 2000:
            stale = [
                key for key, values in store.items()
                if not values or now - values[-1] >= window
            ]
            for key in stale:
                store.pop(key, None)


def _check_download_rate(request: Request):
    _check_rate(
        _download_hits, _rate_lock, request,
        _DOWNLOAD_MAX_PER_WINDOW, _DOWNLOAD_WINDOW_SECONDS,
        "下载过于频繁，请稍后再试",
    )


def _check_parse_rate(request: Request):
    _check_rate(
        _parse_hits, _rate_lock, request,
        _PARSE_MAX_PER_WINDOW, _PARSE_WINDOW_SECONDS,
        "解析过于频繁，请稍后再试",
    )


def _check_thumbnail_rate(request: Request):
    _check_rate(
        _thumbnail_hits, _rate_lock, request,
        _THUMBNAIL_MAX_PER_WINDOW, _THUMBNAIL_WINDOW_SECONDS,
        "缩略图请求过于频繁，请稍后再试",
    )


# 限制同时解析数，避免并发请求把 yt-dlp 线程与带宽占满
_PARSE_SEMAPHORE = asyncio.Semaphore(6)


@app.get("/api/health")
async def health_check():
    return {"status": "ok", "message": "万能视频下载器服务运行中"}


@app.post("/api/parse")
async def parse_video(req: ParseRequest, request: Request):
    """解析视频信息（抖音走专用模块，其他走 yt-dlp）"""
    _check_parse_rate(request)
    url = extract_first_url(req.url)
    await require_public_url(url)
    try:
        # 限制并发解析数，避免大量请求同时拉起 yt-dlp 耗尽线程与带宽
        async with _PARSE_SEMAPHORE:
            if is_douyin_url(url):
                result = await run_media(douyin_parser.parse, url)
            else:
                result = await run_media(downloader.parse_video, url)
        # 剔除内部字段（如抖音的 _direct_url），避免绕过直链接口的校验与限流
        for fmt in result.get("formats") or []:
            for key in [k for k in fmt if k.startswith("_")]:
                fmt.pop(key, None)
        return {"success": True, "data": result}
    except Exception as e:
        logger.warning("[Parse] %s 解析失败: %s", url, e)
        raise HTTPException(status_code=400, detail={
            "success": False,
            "error": "解析失败，请检查链接是否有效或稍后再试"
        })


# 限制同时下载数，避免多个大文件并发落盘耗尽磁盘/内存
_DOWNLOAD_SEMAPHORE = asyncio.Semaphore(3)

# 临时目录容量阈值：超过后拒绝新下载，避免慢客户端/并发把磁盘占满
_MAX_DOWNLOAD_DIR_BYTES = 4 * 1024 * 1024 * 1024
# 单次下载在完成前按 2GB 预估占用，把“在途下载”也计入容量判断
_DOWNLOAD_RESERVE_BYTES = 2 * 1024 * 1024 * 1024
# 容量被在途下载临时占满时的最长排队等待，避免批量下载直接失败
_DOWNLOAD_WAIT_SECONDS = 120
_inflight_download_bytes = 0
_inflight_lock = threading.Lock()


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


def _make_progress_cb(pt: str):
    """把 yt-dlp 线程里的进度回调桥接到注册表；无 pt 时不注册回调"""
    if not pt:
        return None

    def _cb(stage: str, percent: int | None = None) -> None:
        _progress_update(pt, stage, percent)

    return _cb


def _require_same_site(request: Request, *, allow_non_navigation: bool = False) -> None:
    """GET 下载会被 <img>/<script> 等跨站资源触发，用 Fetch Metadata 拦截非导航请求"""
    site = request.headers.get("sec-fetch-site", "").lower()
    dest = request.headers.get("sec-fetch-dest", "").lower()
    mode = request.headers.get("sec-fetch-mode", "").lower()
    if site or dest or mode:
        if site == "cross-site":
            raise HTTPException(status_code=403, detail="禁止跨站调用下载接口")
        # 附件下载落在隐藏 iframe 里时也是一次导航（dest=iframe、mode=navigate），
        # 批量下载依赖该通道；只放行同站导航，图片/脚本/字体等隐蔽通道仍然拦截。
        # EventSource 请求（dest=empty、mode=cors）不是导航，由调用方通过
        # allow_non_navigation 放行；跨站已在上面统一 403 拦截
        is_navigation = mode == "navigate" and dest in {"document", "iframe", "frame", ""}
        if not allow_non_navigation and not is_navigation:
            raise HTTPException(status_code=403, detail="禁止非导航方式调用下载接口")
        return

    # 老浏览器或部分客户端不带 Fetch Metadata：退回比对 Origin/Referer 与 Host，
    # 同时允许 CORS 白名单内的前端域名，避免前后端分域部署时被误拦
    source = request.headers.get("origin") or request.headers.get("referer")
    host = (request.headers.get("host") or "").lower()
    if source and host:
        parsed = urlparse(source)
        origin = f"{parsed.scheme}://{parsed.netloc}".lower()
        allowed = {o.lower().rstrip("/") for o in _cors_origins()}
        if parsed.netloc.lower() != host and origin not in allowed:
            raise HTTPException(status_code=403, detail="禁止跨站调用下载接口")


def _download_dir_size() -> int:
    """统计下载临时目录当前占用字节数（失败时按 0 处理）"""
    total = 0
    try:
        for name in os.listdir(downloader.DOWNLOAD_DIR):
            try:
                total += os.path.getsize(os.path.join(downloader.DOWNLOAD_DIR, name))
            except OSError:
                continue
    except OSError:
        return 0
    return total


async def _prepare_download(url: str, format_id: str, progress_cb=None) -> tuple[str, str]:
    """下载到服务端临时目录，返回 (文件路径, 下载文件名)"""
    global _inflight_download_bytes
    url = extract_first_url(url)
    await require_public_url(url)
    async with _DOWNLOAD_SEMAPHORE:
        # 容量检查放进信号量内，并把在途下载与本次预留一起算上，避免超卖。
        # 批量下载会并发打到该接口：容量被在途任务临时占满时排队等待，
        # 只有确实没有在途任务且残留清理后仍超限，才判定为磁盘满
        deadline = time.monotonic() + _DOWNLOAD_WAIT_SECONDS
        while True:
            used = await run_blocking(_download_dir_size)
            # 判断与增量必须同一把锁内完成，否则并发请求会在间隙同时通过判断导致超卖
            with _inflight_lock:
                if used + _inflight_download_bytes + _DOWNLOAD_RESERVE_BYTES <= _MAX_DOWNLOAD_DIR_BYTES:
                    _inflight_download_bytes += _DOWNLOAD_RESERVE_BYTES
                    break
                inflight = _inflight_download_bytes
            if inflight == 0:
                # 触及上限时先清理长时间未更新的残留文件，再复检一次
                await run_blocking(_purge_stale_downloads)
                used = await run_blocking(_download_dir_size)
                with _inflight_lock:
                    if used + _inflight_download_bytes + _DOWNLOAD_RESERVE_BYTES <= _MAX_DOWNLOAD_DIR_BYTES:
                        _inflight_download_bytes += _DOWNLOAD_RESERVE_BYTES
                        break
                    inflight = _inflight_download_bytes
                if inflight == 0:
                    # 清理后仍超限且没有在途任务，确认是磁盘真的满了
                    raise HTTPException(status_code=503, detail="服务器临时空间不足，请稍后再试")
            if time.monotonic() >= deadline:
                raise HTTPException(status_code=503, detail="服务器繁忙，请稍后再试")
            await asyncio.sleep(1.0)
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
    filepath = result["filepath"]
    if not os.path.exists(filepath):
        raise HTTPException(status_code=500, detail="下载的文件不存在")
    return filepath, result["filename"]


@app.post("/api/download")
async def download_video(req: DownloadRequest, request: Request):
    """服务端下载视频后提供文件下载（抖音走专用模块）"""
    _check_download_rate(request)
    try:
        filepath, filename = await _prepare_download(req.url, req.format_id)
        return FileResponse(
            path=filepath,
            filename=filename,
            media_type="application/octet-stream",
            background=BackgroundTask(_remove_temp_file, filepath),
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.warning("[Download] 下载失败: %s", e)
        raise HTTPException(status_code=400, detail={
            "success": False,
            "error": "下载失败，请稍后再试"
        })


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


async def _progress_guard(request: Request) -> None:
    """进度端点前置校验：放在 Depends 里执行，HTTPException 才能正常转成状态码
    （在 generator 体内抛出会被 SSE TaskGroup 包成 ExceptionGroup）"""
    _require_same_site(request, allow_non_navigation=True)
    _check_download_rate(request)


@app.get("/api/download/progress", response_class=EventSourceResponse)
async def download_progress(
    _guard: Annotated[None, Depends(_progress_guard)],
    pt: str = Query(
        ...,
        max_length=64,
        pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
        description="进度token",
    ),
):
    """旁路进度流：前端生成 pt，与原生下载请求通过注册表关联"""
    async for event in _progress_stream(pt):
        yield event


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


@app.post("/api/direct-url")
async def get_direct_url(req: DownloadRequest, request: Request):
    """获取视频直链"""
    _check_parse_rate(request)
    url = extract_first_url(req.url)
    await require_public_url(url)
    try:
        async with _PARSE_SEMAPHORE:
            if is_douyin_url(url):
                result = await run_media(douyin_parser.get_direct_url, url, req.format_id)
            else:
                result = await run_media(downloader.get_direct_url, url, req.format_id)
        return {"success": True, "data": result}
    except Exception as e:
        logger.warning("[DirectURL] %s 获取失败: %s", url, e)
        raise HTTPException(status_code=400, detail={
            "success": False,
            "error": "获取直链失败，请稍后再试"
        })


MAX_THUMBNAIL_BYTES = 10 * 1024 * 1024
# 限制缩略图代理的全局并发，避免被当作无上限的流量中继
_THUMBNAIL_SEMAPHORE = asyncio.Semaphore(6)
# 只允许白名单内的位图类型，避免 image/svg+xml 等可执行内容造成 XSS
_ALLOWED_THUMBNAIL_TYPES = {
    "image/jpeg", "image/png", "image/webp", "image/gif", "image/avif",
}


def _remove_temp_file(path: str):
    """响应发送完成后删除服务端临时文件"""
    try:
        os.remove(path)
    except OSError:
        pass


def _wants_html_error(request: Request) -> bool:
    """浏览器以导航方式请求下载（新标签页/隐藏 iframe）时，错误页比原始 JSON 更友好"""
    dest = (request.headers.get("sec-fetch-dest") or "").lower()
    if dest in {"document", "iframe", "frame"}:
        return True
    accept = (request.headers.get("accept") or "").lower()
    return "text/html" in accept and "application/json" not in accept


def _http_error_message(exc: HTTPException) -> str:
    detail = exc.detail
    if isinstance(detail, dict):
        return str(detail.get("error") or "下载失败，请稍后再试")
    return str(detail or "下载失败，请稍后再试")


def _download_error_page(status_code: int, message: str) -> HTMLResponse:
    safe_message = html.escape(message)
    return HTMLResponse(
        status_code=status_code,
        content=f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>下载未完成</title>
<style>
body{{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#f8fafc;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:#1e293b}}
.box{{max-width:420px;margin:16px;padding:32px 28px;background:#fff;border:1px solid #e2e8f0;border-radius:16px;box-shadow:0 10px 30px rgba(15,23,42,.08);text-align:center}}
h1{{font-size:18px;margin:0 0 12px}}
p{{font-size:14px;line-height:1.7;color:#475569;margin:0 0 24px;word-break:break-word}}
a{{display:inline-block;padding:10px 22px;border-radius:999px;background:#2563eb;color:#fff;font-size:14px;text-decoration:none}}
</style></head><body>
<div class="box"><h1>下载未完成</h1><p>{safe_message}</p>
<a href="/">返回首页</a></div>
</body></html>""",
    )


# 各站点 CDN 的防盗链白名单要求 Referer 来自站点自身域名，
# 拿图片地址当 Referer 会被判成外链直接 403，这里按 CDN 域名映射到站点首页
_THUMBNAIL_REFERERS = {
    "bilibili.com": "https://www.bilibili.com/",
    "hdslb.com": "https://www.bilibili.com/",
    "douyin.com": "https://www.douyin.com/",
    "iesdouyin.com": "https://www.douyin.com/",
    "douyinpic.com": "https://www.douyin.com/",
    "ytimg.com": "https://www.youtube.com/",
}


def _thumbnail_referer(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    for domain, referer in _THUMBNAIL_REFERERS.items():
        if host == domain or host.endswith("." + domain):
            return referer
    # 未识别的站点不带 Referer：多数 CDN 允许空 Referer，外链 Referer 反而会被拒
    return ""


@app.get("/api/proxy/thumbnail")
async def proxy_thumbnail(
    request: Request,
    url: str = Query(..., max_length=2048, description="缩略图URL"),
):
    """代理获取视频缩略图，绕过防盗链（仅限公网 http/https 图片）"""
    _check_thumbnail_rate(request)
    user_agent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    await _THUMBNAIL_SEMAPHORE.acquire()
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            for _ in range(4):
                if not await is_public_http_url(url):
                    raise HTTPException(status_code=400, detail="不支持的缩略图地址")
                # 每一跳按当前域名重新计算 Referer：重定向到其他主机时不能沿用上一跳站点的 Referer
                headers = {"User-Agent": user_agent}
                referer = _thumbnail_referer(url)
                if referer:
                    headers["Referer"] = referer
                async with client.stream("GET", url, headers=headers) as resp:
                    if resp.is_redirect:
                        location = resp.headers.get("location")
                        if not location:
                            break
                        url = urljoin(url, location)
                        continue

                    resp.raise_for_status()
                    content_type = resp.headers.get("content-type", "")
                    media_type = (content_type or "").split(";")[0].strip().lower()
                    if media_type not in _ALLOWED_THUMBNAIL_TYPES:
                        raise HTTPException(status_code=502, detail="缩略图加载失败")

                    body = bytearray()
                    async for chunk in resp.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > MAX_THUMBNAIL_BYTES:
                            raise HTTPException(status_code=502, detail="缩略图加载失败")

                    return Response(
                        content=bytes(body),
                        media_type=media_type,
                        headers={
                            "Cache-Control": "public, max-age=86400",
                            "X-Content-Type-Options": "nosniff",
                        },
                    )
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=502, detail="缩略图加载失败")
    finally:
        _THUMBNAIL_SEMAPHORE.release()

    raise HTTPException(status_code=502, detail="缩略图加载失败")


# 挂载功能模块路由
from api_summarize import router as summarize_router
from api_auth import router as auth_router
from api_payment import router as payment_router
from api_history import router as history_router
from api_share import router as share_router

app.include_router(summarize_router)
app.include_router(auth_router)
app.include_router(payment_router)
app.include_router(history_router)
app.include_router(share_router)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
