import os
import asyncio
import html
import json
import logging
import threading
import time
import uuid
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

from bilibili import BilibiliUnavailableError, bili_parser, is_bilibili_url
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
    """每分钟清扫过期进度条目、过期缓存与残留文件，避免注册表/磁盘无限增长"""
    while True:
        await asyncio.sleep(60)
        try:
            _progress_sweep()
            # 缓存文件也要定时回收：没有新请求时，过期文件不会因 lookup/准入被清理
            if _download_artifacts:
                await run_blocking(_evict_artifacts)
            # 同链接并发重复下载会留下未被登记的旧文件，异常中断也可能残留 .part；
            # 之前只有“容量告急”才清理，磁盘没满时这些文件会一直留着
            await run_blocking(_purge_stale_downloads)
        except Exception:
            logger.exception("[Download] 进度注册表/缓存清扫失败")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    # 启动时也清理一次：进程非正常退出时残留的临时文件不会被回收
    _clear_download_dir()
    with _progress_lock:
        _download_progress.clear()
    # 文件已被清空，缓存表不能残留失效路径
    with _artifact_lock:
        _download_artifacts.clear()
    sweeper = asyncio.create_task(_progress_sweeper())
    yield
    # 取消后必须等待任务真正结束，否则退出时可能留下 "Task was destroyed but it is pending"
    sweeper.cancel()
    try:
        await sweeper
    except asyncio.CancelledError:
        pass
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


class ParsePlaylistRequest(BaseModel):
    url: str = Field(..., max_length=2048)
    # 合集条目上限：一次解析过多条目会拖慢 yt-dlp 且很快耗尽解析限流
    limit: int = Field(default=10, ge=1, le=20)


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
# 进度流与下载一一对应，单独限流：一次下载不应消耗两份额度，重连也不挤占下载配额
_PROGRESS_MAX_PER_WINDOW = 90
_PROGRESS_WINDOW_SECONDS = 10 * 60
# 合集解析需要逐条返回元数据，成本高于单条解析，单独收紧额度
_PLAYLIST_MAX_PER_WINDOW = 10
_PLAYLIST_WINDOW_SECONDS = 10 * 60

_download_hits: dict[str, list[float]] = {}
_parse_hits: dict[str, list[float]] = {}
_thumbnail_hits: dict[str, list[float]] = {}
_progress_hits: dict[str, list[float]] = {}
_playlist_hits: dict[str, list[float]] = {}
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


def _check_progress_rate(request: Request):
    _check_rate(
        _progress_hits, _rate_lock, request,
        _PROGRESS_MAX_PER_WINDOW, _PROGRESS_WINDOW_SECONDS,
        "进度请求过于频繁，请稍后再试",
    )


def _check_playlist_rate(request: Request):
    _check_rate(
        _playlist_hits, _rate_lock, request,
        _PLAYLIST_MAX_PER_WINDOW, _PLAYLIST_WINDOW_SECONDS,
        "合集解析过于频繁，请稍后再试",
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
            elif is_bilibili_url(url):
                result = await run_media(bili_parser.parse, url)
            else:
                result = await run_media(downloader.parse_video, url)
        # 剔除内部字段（如抖音的 _direct_url），避免绕过直链接口的校验与限流
        for fmt in result.get("formats") or []:
            for key in [k for k in fmt if k.startswith("_")]:
                fmt.pop(key, None)
        return {"success": True, "data": result}
    except BilibiliUnavailableError as e:
        # 区域限制不是链接失效，返回具体原因，避免用户反复重试
        raise HTTPException(status_code=400, detail={
            "success": False,
            "error": str(e)
        })
    except Exception as e:
        logger.warning("[Parse] %s 解析失败: %s", url, e)
        raise HTTPException(status_code=400, detail={
            "success": False,
            "error": "解析失败，请检查链接是否有效或稍后再试"
        })


@app.post("/api/parse/playlist")
async def parse_playlist(req: ParsePlaylistRequest, request: Request):
    """解析播放列表/合集，返回条目列表供批量下载（一期仅支持 yt-dlp 通用平台）"""
    _check_playlist_rate(request)
    url = extract_first_url(req.url)
    if not url:
        raise HTTPException(status_code=400, detail={
            "success": False,
            "error": "请提供有效的播放列表链接",
        })
    await require_public_url(url)
    if is_douyin_url(url):
        # 抖音专用解析器暂无合集接口，明确提示避免用户反复重试
        raise HTTPException(status_code=400, detail={
            "success": False,
            "error": "抖音暂不支持合集解析，请用批量下载逐个粘贴链接",
        })
    try:
        async with _PARSE_SEMAPHORE:
            if is_bilibili_url(url):
                # B 站合集复用 view 接口的多P/ugc_season 结构，不逐条请求 playurl
                result = await run_media(bili_parser.parse_playlist, url, req.limit)
            else:
                result = await run_media(downloader.parse_playlist, url, req.limit)
    except Exception as e:
        logger.warning("[Playlist] %s 解析失败: %s", url, e)
        # B 站 resolve_view 抛出的是面向用户的中文提示（链接类型不支持/视频失效/分P越界），
        # 直接透出，避免用户只看到笼统的“合集解析失败”而反复重试；其它平台保持通用提示
        if isinstance(e, ValueError) and is_bilibili_url(url) and str(e):
            message = str(e)
        else:
            message = "合集解析失败，请确认是播放列表链接或稍后再试"
        raise HTTPException(status_code=400, detail={
            "success": False,
            "error": message,
        })
    if not result.get("items"):
        raise HTTPException(status_code=400, detail={
            "success": False,
            "error": "该链接未识别到可用视频，请确认是播放列表链接",
        })
    return {"success": True, "data": result}


# 限制同时下载数，避免多个大文件并发落盘耗尽磁盘/内存
_DOWNLOAD_SEMAPHORE = asyncio.Semaphore(3)

# 临时目录容量阈值：超过后拒绝新下载，避免慢客户端/并发把磁盘占满
_MAX_DOWNLOAD_DIR_BYTES = 4 * 1024 * 1024 * 1024
# 单次下载在完成前按 2GB 预估占用，把“在途下载”也计入容量判断
_DOWNLOAD_RESERVE_BYTES = 2 * 1024 * 1024 * 1024
# 容量被在途下载临时占满时的最长排队等待，避免批量下载直接失败
_DOWNLOAD_WAIT_SECONDS = 120
_inflight_download_bytes = 0
# 在途下载的文件名 token：用于从目录占用中剔除“正被写入”的字节，避免与预留重复计入
_active_download_tokens: set[str] = set()
_inflight_lock = threading.Lock()

# ---- 完成文件短时缓存：同链接重试/断点续传直接复用，避免从头重下 ----
# 文件保留 TTL 由下载完成时刻起算；命中时只刷新 LRU 时间，避免被反复重试无限续命
_ARTIFACT_TTL_SECONDS = 10 * 60
# 缓存总量上限取目录上限的一半，保证缓存占满时仍能容纳一次 2GB 预留
_ARTIFACT_MAX_BYTES = 2 * 1024 * 1024 * 1024
_artifact_lock = threading.Lock()
# key=f"{规范化url}|{format_id}" -> {path, filename, size, created, last_used}
_download_artifacts: dict[str, dict] = {}


# ---- 下载进度注册表：原生下载与旁路 SSE 进度流通过前端生成的 pt 关联 ----
# 进程内状态：uvicorn 必须 --workers 1，否则 SSE 与下载可能落在不同进程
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


def _scan_download_dir() -> tuple[int, list[tuple[tuple[str, ...], int]]]:
    """一次扫描返回（目录总占用, [(命中 token, 文件字节数)]）

    总占用与在途文件必须来自同一次扫描：分两次扫描时，期间的完成/写入会让
    “已占用”与“在途字节”对不上，扣减后反而低估占用，导致超卖。
    """
    with _inflight_lock:
        tokens = tuple(_active_download_tokens)
    total = 0
    inflight_files: list[tuple[tuple[str, ...], int]] = []
    try:
        for name in os.listdir(downloader.DOWNLOAD_DIR):
            try:
                size = os.path.getsize(os.path.join(downloader.DOWNLOAD_DIR, name))
            except OSError:
                continue
            total += size
            if tokens:
                matched = tuple(t for t in tokens if t in name)
                if matched:
                    inflight_files.append((matched, size))
    except OSError:
        return 0, []
    return total, inflight_files


async def _try_admit_download(token: str) -> bool:
    """判断能否放下一次下载；可以时登记 token 并计入整份预留"""
    global _inflight_download_bytes
    used, inflight_files = await run_blocking(_scan_download_dir)
    # 判断与增量必须同一把锁内完成，否则并发请求会在间隙同时通过判断导致超卖
    with _inflight_lock:
        # 在途文件已落盘的字节由其整份预留覆盖，必须从“已占用”里剔除，
        # 否则同一批字节会被 used 与预留重复计入，导致容量被无谓占满；
        # 只剔除扫描后仍活跃的 token：期间已完成的任务已转为普通占用，不能再减，
        # 且扣减额不超过预留总额，最坏情况仍按“每任务 2GB”估算，不放大超卖
        inflight_on_disk = sum(
            size for matched, size in inflight_files
            if any(t in _active_download_tokens for t in matched)
        )
        covered = min(inflight_on_disk, _inflight_download_bytes)
        completed = max(0, used - covered)
        if completed + _inflight_download_bytes + _DOWNLOAD_RESERVE_BYTES > _MAX_DOWNLOAD_DIR_BYTES:
            return False
        _active_download_tokens.add(token)
        _inflight_download_bytes += _DOWNLOAD_RESERVE_BYTES
        return True


async def _prepare_download(url: str, format_id: str, progress_cb=None) -> tuple[str, str, bool]:
    """下载到服务端临时目录，返回 (文件路径, 下载文件名, 是否保留在缓存中)"""
    global _inflight_download_bytes
    url = extract_first_url(url)
    # 命中缓存直接返回：既不重新解析下载，也不占用容量预留；
    # 登记只发生在下载成功（已通过公网校验）之后，命中不发新请求，无新增 SSRF 面
    cached = _artifact_lookup(url, format_id)
    if cached is not None:
        return cached["path"], cached["filename"], True
    await require_public_url(url)
    async with _DOWNLOAD_SEMAPHORE:
        # 容量检查放进信号量内：已完成占用 + 在途预留，避免超卖。
        # 批量下载会并发打到该接口：容量被在途任务临时占满时排队等待，
        # 只有确实没有在途任务且残留清理后仍超限，才判定为磁盘满
        token = uuid.uuid4().hex[:8]
        deadline = time.monotonic() + _DOWNLOAD_WAIT_SECONDS
        while True:
            if await _try_admit_download(token):
                break
            with _inflight_lock:
                inflight = _inflight_download_bytes
            if inflight == 0:
                # 先按“实际超额”精确淘汰缓存：直接传预留 2GB 会让预算变成 0，
                # 轻微超额也会清空全部可复用缓存；再清理长时间未更新的残留文件，然后复检
                used, _ = await run_blocking(_scan_download_dir)
                overshoot = used + _DOWNLOAD_RESERVE_BYTES - _MAX_DOWNLOAD_DIR_BYTES
                await run_blocking(_evict_artifacts, max(0, overshoot))
                await run_blocking(_purge_stale_downloads)
                if await _try_admit_download(token):
                    break
                with _inflight_lock:
                    inflight = _inflight_download_bytes
                if inflight == 0:
                    # 清理后仍超限且没有在途任务，确认是磁盘真的满了
                    raise HTTPException(status_code=503, detail="服务器临时空间不足，请稍后再试")
            if time.monotonic() >= deadline:
                raise HTTPException(status_code=503, detail="服务器繁忙，请稍后再试")
            await asyncio.sleep(1.0)
        try:
            if is_douyin_url(url):
                # 抖音没有 yt-dlp hooks：先推进到 downloading，再按 Content-Length 上报百分比
                if progress_cb is not None:
                    progress_cb("downloading", None)
                mode = "audio" if format_id == "douyin_audio" else "video"
                result = await run_media(douyin_parser.download, url, mode, token, progress_cb)
            elif is_bilibili_url(url):
                # B 站解析器自带进度回调（yt-dlp hooks 不适用），按位置透传
                result = await run_media(bili_parser.download, url, format_id, progress_cb, token)
            else:
                if format_id == "audio_mp3":
                    # 通用平台音频：yt-dlp 取最佳音频流并转码为 MP3
                    result = await run_media(downloader.download_audio_file, url, progress_cb, token)
                else:
                    # run_media 只支持位置参数，progress_cb 按位置传入
                    result = await run_media(downloader.download_video, url, format_id, progress_cb, token)
        finally:
            # 任务结束（成功/失败）都释放预留；遗留文件之后按“已占用”计入，不会漏算
            with _inflight_lock:
                _active_download_tokens.discard(token)
                _inflight_download_bytes = max(0, _inflight_download_bytes - _DOWNLOAD_RESERVE_BYTES)
    filepath = result["filepath"]
    if not os.path.exists(filepath):
        raise HTTPException(status_code=500, detail="下载的文件不存在")
    # 登记成功则文件留在缓存供重试/续传命中；超大或空文件仍按一次性文件由响应结束后删除
    retained = _artifact_register(url, format_id, filepath, result["filename"])
    return filepath, result["filename"], retained


@app.post("/api/download")
async def download_video(req: DownloadRequest, request: Request):
    """服务端下载视频后提供文件下载（抖音走专用模块）"""
    _check_download_rate(request)
    try:
        filepath, filename, retained = await _prepare_download(req.url, req.format_id)
        # 已登记缓存的文件不能删：后续重试/断点续传还要复用；
        # 未登记（超大/空文件）则在响应发送完后立即清理
        background = None if retained else BackgroundTask(_remove_temp_file, filepath)
        return FileResponse(
            path=filepath,
            filename=filename,
            media_type="application/octet-stream",
            background=background,
        )
    except HTTPException:
        raise
    except BilibiliUnavailableError as e:
        raise HTTPException(status_code=400, detail={
            "success": False,
            "error": str(e)
        })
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
        filepath, filename, retained = await _prepare_download(url, format_id, progress_cb=_make_progress_cb(pt))
        if pt:
            # 文件就绪、响应开始传输：sending 随后立即 done（传输由浏览器接管）
            _progress_update(pt, "sending", 100)
            _progress_update(pt, "done", 100, filename=filename)
        # 缓存命中的文件必须保留；未登记的一次性文件在响应结束后删除
        background = None if retained else BackgroundTask(_remove_temp_file, filepath)
        return FileResponse(
            path=filepath,
            filename=filename,
            media_type="application/octet-stream",
            background=background,
        )
    except HTTPException as e:
        if pt:
            _progress_update(pt, "error", message=_http_error_message(e) or "下载失败，请稍后再试")
        # 浏览器导航下载失败时返回可读的错误页，接口调用保持 JSON
        if _wants_html_error(request):
            return _download_error_page(e.status_code, _http_error_message(e))
        raise
    except BilibiliUnavailableError as e:
        if pt:
            _progress_update(pt, "error", message=str(e))
        if _wants_html_error(request):
            return _download_error_page(400, str(e))
        raise HTTPException(status_code=400, detail={
            "success": False,
            "error": str(e)
        })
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
    _check_progress_rate(request)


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
    # 下载请求与本流几乎同时发出，但浏览器新建下载标签页可能延迟数秒，
    # 给 10s 宽限等待注册；超时视为无效 token
    entry = None
    for _ in range(50):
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
            elif is_bilibili_url(url):
                result = await run_media(bili_parser.get_direct_url, url, req.format_id)
            else:
                result = await run_media(downloader.get_direct_url, url, req.format_id)
        return {"success": True, "data": result}
    except BilibiliUnavailableError as e:
        raise HTTPException(status_code=400, detail={
            "success": False,
            "error": str(e)
        })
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


def _artifact_key(url: str, format_id: str) -> str:
    return f"{url}|{format_id}"


def _artifact_lookup(url: str, format_id: str) -> dict | None:
    """命中未过期的完成文件时刷新 LRU 时间；过期或文件已消失则移除条目"""
    key = _artifact_key(url, format_id)
    now = time.time()
    with _artifact_lock:
        entry = _download_artifacts.get(key)
        if entry is None:
            return None
        if now - entry["created"] > _ARTIFACT_TTL_SECONDS or not os.path.exists(entry["path"]):
            _download_artifacts.pop(key, None)
            _remove_temp_file(entry["path"])
            return None
        entry["last_used"] = now
        return dict(entry)


def _evict_artifacts_locked(now: float, extra_bytes: int = 0) -> None:
    """清过期条目，再按 LRU 淘汰直到仍能容纳 extra_bytes（调用方需持有 _artifact_lock）

    淘汰时文件可能正被 FileResponse 传输：POSIX 下 unlink 不影响已打开的 fd，
    未打开就被删的极端并发只会让该次下载失败，用户重试即可命中新缓存。
    """
    for key, entry in list(_download_artifacts.items()):
        if now - entry["created"] > _ARTIFACT_TTL_SECONDS:
            _download_artifacts.pop(key, None)
            _remove_temp_file(entry["path"])
    total = sum(entry["size"] for entry in _download_artifacts.values())
    budget = max(0, _ARTIFACT_MAX_BYTES - extra_bytes)
    while total > budget and _download_artifacts:
        oldest = min(_download_artifacts, key=lambda k: _download_artifacts[k]["last_used"])
        entry = _download_artifacts.pop(oldest)
        total -= entry["size"]
        _remove_temp_file(entry["path"])


def _evict_artifacts(extra_bytes: int = 0) -> None:
    """清理过期/超限的缓存文件；准入失败时传入预留大小，尽量腾出空间"""
    with _artifact_lock:
        _evict_artifacts_locked(time.time(), extra_bytes)


def _artifact_register(url: str, format_id: str, filepath: str, filename: str) -> bool:
    """登记完成文件供同链接重试/断点续传复用；超大/空文件不缓存，返回 False"""
    try:
        size = os.path.getsize(filepath)
    except OSError:
        return False
    if size <= 0 or size > _ARTIFACT_MAX_BYTES:
        return False
    key = _artifact_key(url, format_id)
    now = time.time()
    with _artifact_lock:
        # 同链接并发重复下载时旧文件不立即删除：另一请求可能还没打开它，
        # 交给 2 小时残留清理兜底，避免把正在响应的文件删掉导致下载中断
        _download_artifacts[key] = {
            "path": filepath,
            "filename": filename,
            "size": size,
            "created": now,
            "last_used": now,
        }
        _evict_artifacts_locked(now)
        # 新条目 last_used 最新，正常不会被立即淘汰；仍超限说明单个文件超预算
        return key in _download_artifacts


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
