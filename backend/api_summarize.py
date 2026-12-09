"""AI 视频总结相关 API 路由（独立模块，通过 include_router 挂载）"""

import asyncio
import json
import logging
import os
import threading
import time
from collections import OrderedDict
from collections.abc import AsyncIterable

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, Field

from asr import is_configured as asr_configured, transcribe_audio
from auth import get_optional_user
from bilibili import bili_parser, is_bilibili_url
from database import (
    add_history,
    is_vip_active,
    reserve_summary_usage,
    release_summary_usage,
    get_summary_remaining,
    FREE_DAILY_SUMMARY_LIMIT,
)
from executors import run_blocking, run_media, run_net
from summarizer import SUMMARY_MAX_INPUT_CHARS
from url_guard import extract_first_url, is_public_http_url

router = APIRouter(prefix="/api", tags=["AI 总结"])
logger = logging.getLogger("summarize")


class _StreamFinished(Exception):
    """内部信号：已向用户返回错误事件，提前结束但需继续发送最终额度事件"""


# ---- 结果缓存：同一 URL + 语言在 TTL 内复用，刷新页面或换用户都不重复消耗额度 ----
# 内容来自公开视频字幕，与用户无关，因此跨用户共享以降低上游调用成本
_CACHE_TTL_SECONDS = 6 * 60 * 60
_CACHE_MAX_ENTRIES = 200
# 单条字幕超限时截断后缓存，总量超限时按 LRU 淘汰，避免长视频把内存吃满
_CACHE_MAX_SUBTITLE_CHARS = 120_000
_CACHE_MAX_TOTAL_CHARS = 8_000_000
_summary_cache: OrderedDict = OrderedDict()
_cache_lock = threading.Lock()


def _cache_entry_chars(item: dict) -> int:
    subtitle = item.get("subtitle") or {}
    # 分段文本与 full_text 可能存在重复，按上界估算，宁可提前淘汰也不低估内存占用
    segment_chars = sum(len(seg.get("text") or "") for seg in subtitle.get("segments") or [])
    return (
        segment_chars
        + len(subtitle.get("full_text") or "")
        + len(item.get("summary") or "")
        + len(item.get("mindmap") or "")
    )


def _cache_get(url: str, language: str):
    key = (url, language)
    now = time.time()
    with _cache_lock:
        item = _summary_cache.get(key)
        # 只有字幕、没有总结的条目是问答回填的缓存，不能当作完整结果回放
        if not item or not item.get("summary"):
            return None
        if now - item["ts"] > _CACHE_TTL_SECONDS:
            _summary_cache.pop(key, None)
            return None
        # 命中即刷新为最近使用，配合容量上限做 LRU 淘汰
        _summary_cache.move_to_end(key)
        return item


def get_cached_summary(url: str) -> dict | None:
    """公开分享用：取该 URL 最近一份已完成的总结缓存（不区分语言）"""
    now = time.time()
    best = None
    with _cache_lock:
        for key, item in _summary_cache.items():
            if key[0] != url or not item.get("summary"):
                continue
            if now - item["ts"] > _CACHE_TTL_SECONDS:
                continue
            if best is None or item["ts"] > best["ts"]:
                best = item
    return best


def _cache_get_subtitle(url: str) -> str:
    """问答取字幕的唯一来源：该 URL 在服务端缓存中的字幕文本。"""
    now = time.time()
    best_key, best = None, None
    with _cache_lock:
        for key, item in _summary_cache.items():
            if key[0] != url:
                continue
            if now - item["ts"] > _CACHE_TTL_SECONDS:
                continue
            if best is None or item["ts"] > best["ts"]:
                best_key, best = key, item
        # 命中即刷新为最近使用（遍历结束后再移动，避免边迭代边改 dict）
        if best_key is not None:
            _summary_cache.move_to_end(best_key)
    if not best:
        return ""
    return (best.get("subtitle") or {}).get("full_text") or ""


def _trim_subtitle_for_cache(subtitle: dict) -> dict:
    """字幕超长时按预算裁剪分段，避免整条结果无法缓存、刷新后重复消耗额度"""
    full_text = subtitle.get("full_text") or ""
    if len(full_text) <= _CACHE_MAX_SUBTITLE_CHARS:
        return subtitle
    segments = []
    used = 0
    for seg in subtitle.get("segments") or []:
        text = seg.get("text") or ""
        if used + len(text) > _CACHE_MAX_SUBTITLE_CHARS:
            break
        used += len(text)
        segments.append(seg)
    trimmed = dict(subtitle)
    trimmed["segments"] = segments
    trimmed["full_text"] = full_text[:_CACHE_MAX_SUBTITLE_CHARS]
    return trimmed


def _cache_store(key: tuple, subtitle: dict, summary: str, mindmap: str) -> None:
    with _cache_lock:
        _summary_cache.pop(key, None)
        _summary_cache[key] = {
            "ts": time.time(),
            "subtitle": subtitle,
            "summary": summary,
            "mindmap": mindmap,
        }
        total = sum(_cache_entry_chars(item) for item in _summary_cache.values())
        while len(_summary_cache) > 1 and (
            len(_summary_cache) > _CACHE_MAX_ENTRIES or total > _CACHE_MAX_TOTAL_CHARS
        ):
            _, oldest = _summary_cache.popitem(last=False)
            total -= _cache_entry_chars(oldest)


def _cache_set(url: str, language: str, subtitle: dict, summary: str, mindmap: str) -> None:
    _cache_store((url, language), _trim_subtitle_for_cache(subtitle), summary, mindmap)


def _cache_set_subtitle(url: str, subtitle: dict) -> None:
    """问答兜底抓取到字幕后回填，后续同一视频的提问无需重复抓取"""
    _cache_store((url, ""), _trim_subtitle_for_cache(subtitle), "", "")


# 断开连接后仍需跑完的后台任务（如思维导图），集中保留强引用避免被提前回收
_background_tasks: set[asyncio.Task] = set()


def _cache_backfill_mindmap(url: str, language: str, summary: str, mindmap: str) -> None:
    """思维导图在断连后才完成时回填缓存：仅当总结内容仍匹配，避免覆盖更新的结果"""
    if not mindmap:
        return
    with _cache_lock:
        item = _summary_cache.get((url, language))
        if not item or item.get("summary") != summary:
            return
        item["mindmap"] = mindmap


# ---- 问答答案缓存：同一视频 + 相同首次提问直接回放，避免重复调用模型 ----
_ANSWER_CACHE_TTL_SECONDS = 6 * 60 * 60
_ANSWER_CACHE_MAX_ENTRIES = 500
_answer_cache: OrderedDict = OrderedDict()


def _answer_key(url: str, question: str) -> tuple:
    """归一化空白与大小写，让同一问题的不同写法命中同一条缓存"""
    return (url, " ".join(question.split()).lower())


def _answer_cache_get(url: str, question: str) -> str:
    key = _answer_key(url, question)
    now = time.time()
    with _cache_lock:
        item = _answer_cache.get(key)
        if not item:
            return ""
        if now - item["ts"] > _ANSWER_CACHE_TTL_SECONDS:
            _answer_cache.pop(key, None)
            return ""
        _answer_cache.move_to_end(key)
        return item["answer"]


def _answer_cache_set(url: str, question: str, answer: str) -> None:
    if not answer.strip():
        return
    key = _answer_key(url, question)
    with _cache_lock:
        _answer_cache.pop(key, None)
        _answer_cache[key] = {"ts": time.time(), "answer": answer}
        while len(_answer_cache) > _ANSWER_CACHE_MAX_ENTRIES:
            _answer_cache.popitem(last=False)


# ---- 翻译结果缓存：同一视频 + 目标语言直接回放，避免重复逐条调用模型 ----
_TRANSLATION_CACHE_TTL_SECONDS = 6 * 60 * 60
_TRANSLATION_CACHE_MAX_ENTRIES = 200
# 超长字幕不缓存：避免回放时截断译文导致时间轴与内容不完整
_TRANSLATION_CACHE_MAX_CHARS = 120_000
_translation_cache: OrderedDict = OrderedDict()


def _translation_cache_get(url: str, target: str) -> list:
    key = (url, target)
    now = time.time()
    with _cache_lock:
        item = _translation_cache.get(key)
        if not item:
            return []
        if now - item["ts"] > _TRANSLATION_CACHE_TTL_SECONDS:
            _translation_cache.pop(key, None)
            return []
        _translation_cache.move_to_end(key)
        return item["segments"]


def _translation_cache_set(url: str, target: str, segments: list) -> None:
    if not segments:
        return
    if sum(len(seg.get("text") or "") for seg in segments) > _TRANSLATION_CACHE_MAX_CHARS:
        return
    key = (url, target)
    with _cache_lock:
        _translation_cache.pop(key, None)
        _translation_cache[key] = {"ts": time.time(), "segments": segments}
        while len(_translation_cache) > _TRANSLATION_CACHE_MAX_ENTRIES:
            _translation_cache.popitem(last=False)


# ---- 按用户滑动窗口限频：防止 VIP 的无限配额被拿来刷上游模型 ----
_AI_RATE_MAX_REQUESTS = 8
_AI_RATE_WINDOW_SECONDS = 60
_ai_request_log: dict[int, list[float]] = {}
_ai_rate_lock = threading.Lock()

# 全局限制同时进行的模型流式生成数，避免大量并发把上游配额与线程数打满
_LLM_STREAM_SEMAPHORE = asyncio.Semaphore(8)

# 非流式批量调用（分段提炼/思维导图）独立限流：每个分段提炼内部再并发 3 路，
# 这里限 3 个操作，使非流式上游并发与流式量级相当，避免触发上游限频
_LLM_BULK_SEMAPHORE = asyncio.Semaphore(3)

# 音频转写单次最长可达数分钟，且同时占用 net（转写）与 media（下载音频）线程：
# 限制同时转写数，避免无字幕视频扎堆时把线程池占满、拖慢其它视频的字幕抓取与模型调用
_ASR_SEMAPHORE = asyncio.Semaphore(3)


def _check_ai_rate(user_id: int) -> bool:
    """返回 False 表示该用户本分钟调用次数已超限"""
    now = time.monotonic()
    with _ai_rate_lock:
        stamps = [t for t in _ai_request_log.get(user_id, []) if now - t < _AI_RATE_WINDOW_SECONDS]
        if len(stamps) >= _AI_RATE_MAX_REQUESTS:
            _ai_request_log[user_id] = stamps
            return False
        stamps.append(now)
        _ai_request_log[user_id] = stamps
        if len(_ai_request_log) > 5000:
            stale = [k for k, v in _ai_request_log.items() if not v or now - v[-1] >= _AI_RATE_WINDOW_SECONDS]
            for k in stale:
                _ai_request_log.pop(k, None)
    return True


def _release_ai_rate(user_id: int) -> None:
    """退还最近一次限频占用：仅在未真正调用模型时调用，避免失败请求也计入限频"""
    with _ai_rate_lock:
        stamps = _ai_request_log.get(user_id)
        if not stamps:
            return
        stamps.pop()
        if not stamps:
            _ai_request_log.pop(user_id, None)


def _emit_cached(cached: dict, remaining: int):
    """按与实时生成一致的事件顺序回放缓存结果"""
    yield ServerSentEvent(
        raw_data=json.dumps(cached["subtitle"], ensure_ascii=False),
        event="subtitle",
    )
    yield ServerSentEvent(
        raw_data=json.dumps(cached["summary"], ensure_ascii=False),
        event="summary",
    )
    if cached.get("mindmap"):
        yield ServerSentEvent(
            raw_data=json.dumps({"markdown": cached["mindmap"]}, ensure_ascii=False),
            event="mindmap",
        )
    yield ServerSentEvent(
        raw_data=json.dumps(
            {"remaining": remaining, "limit": FREE_DAILY_SUMMARY_LIMIT},
            ensure_ascii=False,
        ),
        event="quota",
    )
    yield ServerSentEvent(raw_data="[DONE]", event="done")


class SummarizeRequest(BaseModel):
    url: str = Field(max_length=2048)
    language: str = Field(default="zh", max_length=16)
    # 仅用于历史记录展示，不参与模型调用
    title: str = Field(default="", max_length=200)


_ALLOWED_LANGUAGES = {"zh", "en"}


def _normalize_language(language: str) -> str:
    """仅接受受支持的语言，其余一律回落到中文，避免把任意串拼进提示词"""
    lang = (language or "").strip().lower()
    return lang if lang in _ALLOWED_LANGUAGES else "zh"


class ChatTurn(BaseModel):
    question: str = Field(max_length=500)
    answer: str = Field(max_length=2000)


class ChatRequest(BaseModel):
    url: str = Field(max_length=2048)
    question: str = Field(max_length=2000)
    # 多轮上下文：只带最近几轮，且有长度上限，避免请求体与 token 成本失控
    history: list[ChatTurn] = Field(default_factory=list, max_length=6)


async def _reserve_ai_quota(user: dict | None):
    """
    原子预占一次 AI 使用额度（总结与问答共用）。
    未登录用户：不允许使用。
    免费用户：每日限制次数。
    VIP 用户：无限制。
    返回 (allowed, remaining, message)
    """
    if not user:
        return False, 0, "请先登录后使用 AI 功能"

    # SQLite 写可能因锁竞争阻塞，放线程池执行，避免卡住事件循环
    allowed, remaining = await run_blocking(reserve_summary_usage, user["id"])
    if not allowed:
        return False, 0, f"今日免费 AI 次数已用完（每日 {FREE_DAILY_SUMMARY_LIMIT} 次），开通 VIP 可无限使用"

    return True, remaining, None


def _get_summarizer():
    """延迟初始化 VideoSummarizer（仅在首次调用时创建）"""
    from summarizer import VideoSummarizer
    if not hasattr(_get_summarizer, "_instance"):
        try:
            _get_summarizer._instance = VideoSummarizer()
        except ValueError as e:
            raise HTTPException(status_code=500, detail=str(e))
    return _get_summarizer._instance


def _get_extractor():
    """延迟初始化 SubtitleExtractor"""
    from summarizer import SubtitleExtractor
    if not hasattr(_get_extractor, "_instance"):
        _get_extractor._instance = SubtitleExtractor()
    return _get_extractor._instance


def _get_downloader():
    """延迟初始化 VideoDownloader（仅 ASR 转写需要下载音频）"""
    from downloader import VideoDownloader
    if not hasattr(_get_downloader, "_instance"):
        _get_downloader._instance = VideoDownloader()
    return _get_downloader._instance


async def _record_history(
    user_id: int,
    kind: str,
    url: str,
    title: str = "",
    summary: str = "",
    mindmap: str = "",
    language: str = "",
) -> None:
    """写入历史记录；失败只记日志，不影响总结/翻译主流程"""
    try:
        await run_blocking(add_history, user_id, kind, url, title, summary, mindmap, language)
    except Exception:
        logger.debug("写入历史记录失败", exc_info=True)


async def _transcribe_as_subtitle(url: str) -> dict:
    """下载音频并转写为统一字幕结构，临时音频无论成败都会删除"""
    if is_bilibili_url(url):
        # B 站走专用解析器（open API），yt-dlp 下载音频会被 412 风控拦截
        audio_path = await run_media(bili_parser.download_audio, url)
    else:
        downloader = _get_downloader()
        audio_path = await run_media(downloader.download_audio, url)
    try:
        return await run_net(transcribe_audio, audio_path)
    finally:
        try:
            os.remove(audio_path)
        except OSError:
            pass


async def _iter_in_thread(gen_factory, *args) -> AsyncIterable[str]:
    """在工作线程中执行同步流式生成器，避免阻塞事件循环"""
    async with _LLM_STREAM_SEMAPHORE:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        cancelled = threading.Event()
        sentinel = object()

        def push(item):
            if cancelled.is_set():
                return
            try:
                loop.call_soon_threadsafe(queue.put_nowait, item)
            except RuntimeError:
                # 事件循环已关闭（客户端断开或服务退出）
                pass

        def worker():
            gen = None
            try:
                gen = gen_factory(*args)
                for item in gen:
                    if cancelled.is_set():
                        # 客户端已断开：停止继续向模型索取 token，并及时关闭底层流
                        break
                    push(item)
            except Exception as e:
                if not cancelled.is_set():
                    push(e)
            finally:
                if gen is not None:
                    close = getattr(gen, "close", None)
                    if close:
                        try:
                            close()
                        except Exception:
                            pass
                push(sentinel)

        threading.Thread(target=worker, daemon=True).start()

        try:
            while True:
                item = await queue.get()
                if item is sentinel:
                    return
                if isinstance(item, Exception):
                    raise item
                yield item
        finally:
            cancelled.set()


async def _refund_ai_quota(user_id: int) -> None:
    """生成失败时归还已预占的额度"""
    await run_blocking(release_summary_usage, user_id)


async def _safe_refund(user_id: int) -> None:
    """在 finally 中退款：客户端断开导致任务被取消时，shield 保证退款协程继续跑完"""
    try:
        await asyncio.shield(_refund_ai_quota(user_id))
    except Exception:
        pass


@router.post("/summarize", response_class=EventSourceResponse)
async def summarize_video(req: SummarizeRequest, request: Request, user: dict | None = Depends(get_optional_user)) -> AsyncIterable[ServerSentEvent]:
    """
    AI 视频总结（SSE 流式）
    事件类型: subtitle / summary / mindmap / done / error / quota
    """
    req.language = _normalize_language(req.language)
    if not user:
        yield ServerSentEvent(
            raw_data=json.dumps({"message": "请先登录后使用 AI 功能", "need_login": True}, ensure_ascii=False),
            event="error",
        )
        return

    url = extract_first_url(req.url)
    if not await is_public_http_url(url):
        yield ServerSentEvent(
            raw_data=json.dumps({"message": "仅支持公网 http/https 链接"}, ensure_ascii=False),
            event="error",
        )
        return

    # 命中缓存直接回放，不消耗额度
    cached = _cache_get(url, req.language)
    if cached:
        # 顺带把正文与导图落库，供之后跨进程/过期后回放时直接展示
        await _record_history(
            user["id"],
            "summary",
            url,
            req.title,
            summary=cached.get("summary", ""),
            mindmap=cached.get("mindmap", ""),
            language=req.language,
        )
        remaining = await run_blocking(get_summary_remaining, user["id"])
        for event in _emit_cached(cached, remaining):
            yield event
        return

    if not _check_ai_rate(user["id"]):
        yield ServerSentEvent(
            raw_data=json.dumps({"message": "AI 请求过于频繁，请稍后再试"}, ensure_ascii=False),
            event="error",
        )
        return
    rate_reserved = True

    allowed, remaining, message = await _reserve_ai_quota(user)
    if not allowed:
        # 未真正调用模型，退还刚才占用的限频额度
        _release_ai_rate(user["id"])
        yield ServerSentEvent(
            raw_data=json.dumps({"message": message, "need_login": False, "need_vip": True}, ensure_ascii=False),
            event="error",
        )
        return

    quota_reserved = True
    summary_started = False
    summary_completed = False
    # 标记「带导图的历史」是否已落库：正常路径写过后，finally 里不再重复写一次
    mindmap_history_saved = False
    mindmap_task = None
    try:
        extractor = _get_extractor()
        # 客户端已断开时不再抓字幕，避免白耗算力与额度
        if await request.is_disconnected():
            return
        subtitle_data = await run_media(extractor.extract, url)
        if await request.is_disconnected():
            # 已抓到的字幕回填缓存，下次同一视频的问答不用重复抓取
            if subtitle_data.get("has_subtitle"):
                _cache_set_subtitle(url, subtitle_data)
            return

        # 无字幕兜底：VIP 可通过 ASR 转写音频后继续总结
        if not subtitle_data.get("has_subtitle"):
            # 先判断 ASR 是否可用：未配置时对所有人都是能力缺失，不应推销 VIP 功能
            if not asr_configured():
                yield ServerSentEvent(
                    raw_data=json.dumps(
                        {"message": "该视频没有可用的字幕，暂无法生成总结"},
                        ensure_ascii=False,
                    ),
                    event="error",
                )
                raise _StreamFinished
            if not is_vip_active(user):
                yield ServerSentEvent(
                    raw_data=json.dumps(
                        {"message": "无字幕视频可使用 VIP 的 AI 音频转写功能", "need_vip": True},
                        ensure_ascii=False,
                    ),
                    event="error",
                )
                raise _StreamFinished

            yield ServerSentEvent(
                raw_data=json.dumps(
                    {"message": "未找到字幕，正在转写音频，视视频时长约需 1-3 分钟..."},
                    ensure_ascii=False,
                ),
                event="status",
            )
            try:
                async with _ASR_SEMAPHORE:
                    subtitle_data = await _transcribe_as_subtitle(url)
            except Exception:
                logger.exception("[ASR] 转写失败")
                yield ServerSentEvent(
                    raw_data=json.dumps(
                        {"message": "音频转写失败，请稍后重试或更换视频"},
                        ensure_ascii=False,
                    ),
                    event="error",
                )
                raise _StreamFinished

            # 转写成本远高于普通抓取：即使客户端已断开也回填字幕缓存，
            # 供后续同一视频的问答/翻译复用，避免已付费的转写结果被丢弃
            _cache_set_subtitle(url, subtitle_data)
            if await request.is_disconnected():
                return

        yield ServerSentEvent(
            raw_data=json.dumps(subtitle_data, ensure_ascii=False),
            event="subtitle",
        )

        if not subtitle_data["has_subtitle"]:
            yield ServerSentEvent(
                raw_data=json.dumps({"message": "该视频没有可用的字幕，无法生成总结"}, ensure_ascii=False),
                event="error",
            )
            raise _StreamFinished

        full_text = subtitle_data["full_text"]
        if not full_text.strip():
            yield ServerSentEvent(
                raw_data=json.dumps({"message": "该视频字幕内容为空，无法生成总结"}, ensure_ascii=False),
                event="error",
            )
            raise _StreamFinished

        summarizer = _get_summarizer()

        # 超长字幕先分块提炼要点：直接截断会丢掉视频中段内容，影响总结与导图质量
        summary_source = full_text
        if len(full_text) > SUMMARY_MAX_INPUT_CHARS:
            yield ServerSentEvent(
                raw_data=json.dumps(
                    {"message": "视频字幕较长，正在分段梳理内容，请稍候..."},
                    ensure_ascii=False,
                ),
                event="status",
            )
            condensed = ""
            try:
                async with _LLM_BULK_SEMAPHORE:
                    condensed = await run_net(summarizer.summarize_long, full_text, req.language)
            except Exception:
                # 分段提炼失败时回退到原有截断逻辑，不阻断总结
                logger.exception("[Summarize] 分段提炼失败，回退到截断总结")
            if await request.is_disconnected():
                return
            if condensed.strip():
                summary_source = condensed

        # 思维导图与总结互不依赖：提前并发启动，省掉串行等待的 1~2 秒
        async def _generate_mindmap():
            async with _LLM_BULK_SEMAPHORE:
                return await run_net(summarizer.generate_mindmap, summary_source, req.language)

        mindmap_task = asyncio.create_task(_generate_mindmap())

        summary_parts = []
        async for token in _iter_in_thread(summarizer.summarize_stream, summary_source, req.language):
            summary_started = True
            summary_parts.append(token)
            yield ServerSentEvent(raw_data=json.dumps(token, ensure_ascii=False), event="summary")

        if not "".join(summary_parts).strip():
            # 上游网关可能返回空内容，此时按失败处理并退还额度
            summary_started = False
            yield ServerSentEvent(
                raw_data=json.dumps({"message": "AI 未返回有效内容，请稍后再试"}, ensure_ascii=False),
                event="error",
            )
            raise _StreamFinished

        # 总结已完整产出：此后即使客户端断开，导图也不用丢弃，
        # 可转后台跑完并回填缓存，避免已发生的上游调用成本白白浪费
        summary_completed = True

        def _backfill_mindmap(markdown: str) -> None:
            """确保总结已入库，并把导图回填到对应缓存条目"""
            full_summary = "".join(summary_parts)
            if not full_summary:
                return
            if _cache_get(url, req.language) is None:
                _cache_set(url, req.language, subtitle_data, full_summary, "")
            _cache_backfill_mindmap(url, req.language, full_summary, markdown)

        def _persist_mindmap_history(markdown: str) -> None:
            """断连后导图才生成：补写历史，换设备或服务重启后回放仍能带出导图"""
            if not markdown:
                return
            full_summary = "".join(summary_parts)
            cached = _cache_get(url, req.language)
            # 仅当缓存仍是本次总结时才补写：期间若已生成新一版，不能用旧内容覆盖历史
            if not cached or cached.get("summary") != full_summary:
                return

            async def _save() -> None:
                await _record_history(
                    user["id"],
                    "summary",
                    url,
                    req.title,
                    summary=full_summary,
                    mindmap=markdown,
                    language=req.language,
                )

            try:
                task = asyncio.create_task(_save())
            except RuntimeError:
                # 事件循环已关闭（服务退出）：放弃补写，不能影响后续的额度退款
                return
            _background_tasks.add(task)
            task.add_done_callback(_background_tasks.discard)

        # 正文已完整产出：立即落库，即使随后等待导图时客户端断开也能回放；
        # 导图在正常路径结束时再补写。必须放在上面两个函数定义之后——
        # 此处是取消点，若在定义前 await，finally 里 summary_completed 为 True
        # 却引用到未定义的 _backfill_mindmap 会抛 NameError。
        await _record_history(
            user["id"],
            "summary",
            url,
            req.title,
            summary="".join(summary_parts),
            language=req.language,
        )

        mindmap_md = ""
        # 还在连接时同步等导图，随本次响应一起下发；
        # shield 让外层被取消（断开）时不连带取消后台导图任务
        if not await request.is_disconnected():
            try:
                mindmap_md = await asyncio.shield(mindmap_task)
            except Exception:
                # 思维导图失败不影响已生成的总结
                mindmap_md = ""

        if mindmap_md:
            yield ServerSentEvent(
                raw_data=json.dumps({"markdown": mindmap_md}, ensure_ascii=False),
                event="mindmap",
            )

        # 成功产出后写入缓存：之后同一视频直接回放，不再消耗额度
        if summary_parts:
            _cache_set(url, req.language, subtitle_data, "".join(summary_parts), mindmap_md)
            # 正文在产出时已落库；仅当导图成功生成时才补写一条带导图的记录，
            # 避免导图失败时做一次完全相同的 DELETE+INSERT
            if mindmap_md:
                await _record_history(
                    user["id"],
                    "summary",
                    url,
                    req.title,
                    summary="".join(summary_parts),
                    mindmap=mindmap_md,
                    language=req.language,
                )
                mindmap_history_saved = True

    except _StreamFinished:
        pass
    except Exception:
        # 原始异常只写日志，SSE 只回通用文案，避免把内部错误细节暴露给前端
        logger.exception("[Summarize] 用户 %s 处理 %s 失败", user["id"], url)
        yield ServerSentEvent(
            raw_data=json.dumps({"message": "总结失败，请稍后再试"}, ensure_ascii=False),
            event="error",
        )
    finally:
        if mindmap_task is not None:
            if mindmap_task.done():
                # 已完成的任务顺带取回异常，避免「Task exception was never retrieved」告警
                if not mindmap_task.cancelled():
                    exc = mindmap_task.exception()
                    # 断开时导图可能刚好已完成：结果直接回填缓存与历史，别白白丢弃
                    if summary_completed and exc is None:
                        markdown = mindmap_task.result()
                        _backfill_mindmap(markdown)
                        # 正常路径已带着导图落库时不重复写（同内容 DELETE+INSERT）
                        if not mindmap_history_saved:
                            _persist_mindmap_history(markdown)
            elif summary_completed:
                # 总结已产出、客户端只是断开不再需要本次连接：
                # 先回填缓存与历史（取消发生在等待导图时，正常写库路径还没执行到），
                # 再保留强引用让导图在后台跑完，完成后回填供下次直接命中
                _backfill_mindmap("")
                _background_tasks.add(mindmap_task)
                mindmap_task.add_done_callback(_background_tasks.discard)

                def _on_mindmap_done(task):
                    try:
                        markdown = task.result()
                    except (asyncio.CancelledError, Exception):
                        # 生成失败或服务退出时任务被取消：没有导图可回填
                        return
                    _backfill_mindmap(markdown)
                    _persist_mindmap_history(markdown)

                mindmap_task.add_done_callback(_on_mindmap_done)
            else:
                # 总结未产出：导图没有使用价值，直接取消
                mindmap_task.cancel()
        # 客户端断开（GeneratorExit / CancelledError）同样会走到这里；
        # 未产出任何总结内容时归还已预占的额度与限频占用
        if not summary_started:
            if rate_reserved:
                _release_ai_rate(user["id"])
            if quota_reserved:
                await _safe_refund(user["id"])

    # 额度事件放在 finally 之后：未产出任何内容时退款已完成，前端拿到的余额才是真实值
    final_remaining = await run_blocking(get_summary_remaining, user["id"])
    yield ServerSentEvent(
        raw_data=json.dumps(
            {"remaining": final_remaining, "limit": FREE_DAILY_SUMMARY_LIMIT},
            ensure_ascii=False,
        ),
        event="quota",
    )
    yield ServerSentEvent(raw_data="[DONE]", event="done")


@router.post("/chat", response_class=EventSourceResponse)
async def chat_with_video(
    req: ChatRequest,
    request: Request,
    user: dict | None = Depends(get_optional_user),
) -> AsyncIterable[ServerSentEvent]:
    """AI 视频问答（SSE 流式）"""
    if not user:
        yield ServerSentEvent(
            raw_data=json.dumps({"message": "请先登录后使用 AI 问答功能", "need_login": True}, ensure_ascii=False),
            event="error",
        )
        return

    # 先做入参校验，非法链接不占用限频与额度
    url = extract_first_url(req.url)
    if not await is_public_http_url(url):
        yield ServerSentEvent(
            raw_data=json.dumps({"message": "仅支持公网 http/https 链接"}, ensure_ascii=False),
            event="error",
        )
        return

    question = req.question.strip()
    if not question:
        yield ServerSentEvent(
            raw_data=json.dumps({"message": "请输入要问的问题"}, ensure_ascii=False),
            event="error",
        )
        return

    # 只有首次提问（不带多轮上下文）的答案才与问题一一对应，可以跨会话复用
    if not req.history:
        cached_answer = _answer_cache_get(url, question)
        if cached_answer:
            remaining = await run_blocking(get_summary_remaining, user["id"])
            yield ServerSentEvent(
                raw_data=json.dumps(cached_answer, ensure_ascii=False),
                event="answer",
            )
            yield ServerSentEvent(
                raw_data=json.dumps(
                    {"remaining": remaining, "limit": FREE_DAILY_SUMMARY_LIMIT},
                    ensure_ascii=False,
                ),
                event="quota",
            )
            yield ServerSentEvent(raw_data="[DONE]", event="done")
            return

    if not _check_ai_rate(user["id"]):
        yield ServerSentEvent(
            raw_data=json.dumps({"message": "AI 请求过于频繁，请稍后再试"}, ensure_ascii=False),
            event="error",
        )
        return
    rate_reserved = True

    allowed, remaining, message = await _reserve_ai_quota(user)
    if not allowed:
        # 未真正调用模型，退还刚才占用的限频额度
        _release_ai_rate(user["id"])
        yield ServerSentEvent(
            raw_data=json.dumps({"message": message, "need_vip": True}, ensure_ascii=False),
            event="error",
        )
        return

    quota_reserved = True
    answer_started = False
    answer_parts = []
    try:
        if await request.is_disconnected():
            return

        # 字幕只取自服务端缓存或服务端抓取，不接受客户端上传的任意文本，
        # 否则登录用户可把问答接口当作通用大模型代理使用
        subtitle_text = _cache_get_subtitle(url)
        if not subtitle_text.strip():
            extractor = _get_extractor()
            subtitle_data = await run_media(extractor.extract, url)
            if await request.is_disconnected():
                # 与总结一致：已抓到的字幕回填缓存，后续同一视频的问答/翻译无需重复抓取
                if subtitle_data.get("has_subtitle"):
                    _cache_set_subtitle(url, subtitle_data)
                return
            if not subtitle_data["has_subtitle"]:
                yield ServerSentEvent(
                    raw_data=json.dumps({"message": "该视频没有可用的字幕，无法回答问题"}, ensure_ascii=False),
                    event="error",
                )
                raise _StreamFinished
            subtitle_text = subtitle_data["full_text"]
            if not subtitle_text.strip():
                yield ServerSentEvent(
                    raw_data=json.dumps({"message": "该视频字幕内容为空，无法回答问题"}, ensure_ascii=False),
                    event="error",
                )
                raise _StreamFinished
            # 回填字幕缓存，后续针对同一视频的提问无需重复抓取
            _cache_set_subtitle(url, subtitle_data)

        summarizer = _get_summarizer()
        history = [
            msg for turn in req.history
            if turn.question.strip() and turn.answer.strip()
            for msg in (
                {"role": "user", "content": turn.question.strip()[:500]},
                {"role": "assistant", "content": turn.answer.strip()[:1200]},
            )
        ]
        async for token in _iter_in_thread(summarizer.chat_stream, subtitle_text, question, history):
            answer_started = True
            answer_parts.append(token)
            yield ServerSentEvent(raw_data=json.dumps(token, ensure_ascii=False), event="answer")

        if not "".join(answer_parts).strip():
            answer_started = False
            yield ServerSentEvent(
                raw_data=json.dumps({"message": "AI 未返回有效内容，请稍后再试"}, ensure_ascii=False),
                event="error",
            )
            raise _StreamFinished

        # 仅缓存首次提问的答案：多轮追问依赖上文，复用到别的会话会答非所问
        if not req.history:
            _answer_cache_set(url, question, "".join(answer_parts))

    except _StreamFinished:
        pass
    except Exception:
        # 原始异常只写日志，SSE 只回通用文案，避免把内部错误细节暴露给前端
        logger.exception("[Chat] 用户 %s 处理 %s 失败", user["id"], url)
        yield ServerSentEvent(
            raw_data=json.dumps({"message": "回答失败，请稍后再试"}, ensure_ascii=False),
            event="error",
        )
    finally:
        # 未产出任何回答内容（含客户端断开）时归还已预占额度与限频占用
        if not answer_started:
            if rate_reserved:
                _release_ai_rate(user["id"])
            if quota_reserved:
                await _safe_refund(user["id"])

    # 额度事件放在 finally 之后：未产出任何回答时退款已完成，前端拿到的余额才是真实值
    final_remaining = await run_blocking(get_summary_remaining, user["id"])
    yield ServerSentEvent(
        raw_data=json.dumps(
            {"remaining": final_remaining, "limit": FREE_DAILY_SUMMARY_LIMIT},
            ensure_ascii=False,
        ),
        event="quota",
    )
    yield ServerSentEvent(raw_data="[DONE]", event="done")


class TranslateRequest(BaseModel):
    url: str = Field(max_length=2048)
    target_language: str = Field(default="zh", max_length=16)
    title: str = Field(default="", max_length=200)


@router.post("/translate")
async def translate_subtitle(req: TranslateRequest, user: dict | None = Depends(get_optional_user)):
    """字幕翻译：抓取字幕后逐条翻译，返回带时间轴的译文字幕（与总结共用额度）"""
    if not user:
        raise HTTPException(status_code=401, detail="请先登录后使用字幕翻译")

    target = _normalize_language(req.target_language)
    url = extract_first_url(req.url)
    if not await is_public_http_url(url):
        raise HTTPException(status_code=400, detail="仅支持公网 http/https 链接")

    # 同一视频 + 目标语言的译文可直接复用，命中时不占用限频与额度
    cached_translation = _translation_cache_get(url, target)
    if cached_translation:
        return {
            "success": True,
            "data": {
                "target_language": target,
                "segments": cached_translation,
                "remaining": await run_blocking(get_summary_remaining, user["id"]),
                "limit": FREE_DAILY_SUMMARY_LIMIT,
            },
        }

    if not _check_ai_rate(user["id"]):
        raise HTTPException(status_code=429, detail="AI 请求过于频繁，请稍后再试")

    allowed, remaining, message = await _reserve_ai_quota(user)
    if not allowed:
        _release_ai_rate(user["id"])
        raise HTTPException(status_code=403, detail={"message": message, "need_vip": True})

    succeeded = False
    try:
        extractor = _get_extractor()
        subtitle_data = await run_media(extractor.extract, url)
        if not subtitle_data.get("has_subtitle"):
            # 先判断 ASR 是否可用：未配置时对所有人都是能力缺失，不应推销 VIP 功能
            if not asr_configured():
                raise HTTPException(status_code=400, detail="该视频没有可用的字幕，无法翻译")
            if not is_vip_active(user):
                raise HTTPException(
                    status_code=403,
                    detail={"message": "无字幕视频可使用 VIP 的 AI 音频转写功能", "need_vip": True},
                )
            try:
                async with _ASR_SEMAPHORE:
                    subtitle_data = await _transcribe_as_subtitle(url)
            except Exception:
                logger.exception("[ASR] 翻译前转写失败")
                raise HTTPException(status_code=500, detail="音频转写失败，请稍后重试")

        segments = subtitle_data.get("segments") or []
        if not segments:
            raise HTTPException(status_code=400, detail="该视频字幕内容为空，无法翻译")

        # 回填字幕缓存，后续总结/问答无需重复抓取
        _cache_set_subtitle(url, subtitle_data)

        summarizer = _get_summarizer()
        translated = await run_net(summarizer.translate_segments, segments, target)
        _translation_cache_set(url, target, translated)
        await _record_history(user["id"], "translate", url, req.title)

        # 余额查询先完成再置成功位：若在此处被取消，仍应走退款分支
        remaining_now = await run_blocking(get_summary_remaining, user["id"])
        succeeded = True
        return {
            "success": True,
            "data": {
                "target_language": target,
                "segments": translated,
                "remaining": remaining_now,
                "limit": FREE_DAILY_SUMMARY_LIMIT,
            },
        }
    except HTTPException:
        raise
    except Exception:
        logger.exception("字幕翻译失败")
        raise HTTPException(status_code=500, detail="翻译失败，请稍后重试")
    finally:
        # 未产出翻译结果时归还额度与限频；客户端断开走取消路径（CancelledError 不是
        # Exception），只有 finally 才能覆盖，_safe_refund 保证退款不被取消打断
        if not succeeded:
            _release_ai_rate(user["id"])
            await _safe_refund(user["id"])
