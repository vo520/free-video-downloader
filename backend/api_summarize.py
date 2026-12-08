"""AI 视频总结相关 API 路由（独立模块，通过 include_router 挂载）"""

import asyncio
import json
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import AsyncIterable

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, Field

from auth import get_optional_user
from database import (
    reserve_summary_usage,
    release_summary_usage,
    get_summary_remaining,
    FREE_DAILY_SUMMARY_LIMIT,
)
from executors import run_blocking, run_media, run_net
from url_guard import extract_first_url, is_public_http_url

router = APIRouter(prefix="/api", tags=["AI 总结"])
logger = logging.getLogger("summarize")


# ---- 结果缓存：同一用户 + URL + 语言在 TTL 内复用，刷新页面不重复消耗额度 ----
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


def _cache_get(user_id: int, url: str, language: str):
    key = (user_id, url, language)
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


def _cache_get_subtitle(user_id: int, url: str) -> str:
    """问答取字幕的唯一来源：该用户该 URL 在服务端缓存中的字幕文本。"""
    now = time.time()
    best_key, best = None, None
    with _cache_lock:
        for key, item in _summary_cache.items():
            if key[0] != user_id or key[1] != url:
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


def _cache_set(user_id: int, url: str, language: str, subtitle: dict, summary: str, mindmap: str) -> None:
    _cache_store((user_id, url, language), _trim_subtitle_for_cache(subtitle), summary, mindmap)


def _cache_set_subtitle(user_id: int, url: str, subtitle: dict) -> None:
    """问答兜底抓取到字幕后回填，后续同一视频的提问无需重复抓取"""
    _cache_store((user_id, url, ""), _trim_subtitle_for_cache(subtitle), "", "")


# ---- 按用户滑动窗口限频：防止 VIP 的无限配额被拿来刷上游模型 ----
_AI_RATE_MAX_REQUESTS = 8
_AI_RATE_WINDOW_SECONDS = 60
_ai_request_log: dict[int, list[float]] = {}
_ai_rate_lock = threading.Lock()

# 全局限制同时进行的模型流式生成数，避免大量并发把上游配额与线程数打满
_LLM_STREAM_SEMAPHORE = asyncio.Semaphore(8)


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


_ALLOWED_LANGUAGES = {"zh", "en"}


def _normalize_language(language: str) -> str:
    """仅接受受支持的语言，其余一律回落到中文，避免把任意串拼进提示词"""
    lang = (language or "").strip().lower()
    return lang if lang in _ALLOWED_LANGUAGES else "zh"


class ChatRequest(BaseModel):
    url: str = Field(max_length=2048)
    question: str = Field(max_length=2000)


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
    cached = _cache_get(user["id"], url, req.language)
    if cached:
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
    try:
        extractor = _get_extractor()
        # 客户端已断开时不再抓字幕，避免白耗算力与额度
        if await request.is_disconnected():
            return
        subtitle_data = await run_media(extractor.extract, url)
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
            return

        full_text = subtitle_data["full_text"]
        if not full_text.strip():
            yield ServerSentEvent(
                raw_data=json.dumps({"message": "该视频字幕内容为空，无法生成总结"}, ensure_ascii=False),
                event="error",
            )
            return

        summarizer = _get_summarizer()

        summary_parts = []
        async for token in _iter_in_thread(summarizer.summarize_stream, full_text, req.language):
            summary_started = True
            summary_parts.append(token)
            yield ServerSentEvent(raw_data=json.dumps(token, ensure_ascii=False), event="summary")

        mindmap_md = ""
        # 客户端已断开时不再跑耗时的思维导图生成，避免白耗算力
        if not await request.is_disconnected():
            try:
                mindmap_md = await run_net(
                    summarizer.generate_mindmap, full_text, req.language
                )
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
            _cache_set(user["id"], url, req.language, subtitle_data, "".join(summary_parts), mindmap_md)

    except Exception:
        # 原始异常只写日志，SSE 只回通用文案，避免把内部错误细节暴露给前端
        logger.exception("[Summarize] 用户 %s 处理 %s 失败", user["id"], url)
        yield ServerSentEvent(
            raw_data=json.dumps({"message": "总结失败，请稍后再试"}, ensure_ascii=False),
            event="error",
        )
    finally:
        # 客户端断开（GeneratorExit / CancelledError）同样会走到这里；
        # 未产出任何总结内容时归还已预占的额度与限频占用
        if not summary_started:
            if rate_reserved:
                _release_ai_rate(user["id"])
            if quota_reserved:
                try:
                    await _refund_ai_quota(user["id"])
                except Exception:
                    pass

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
    try:
        if await request.is_disconnected():
            return

        # 字幕只取自服务端缓存或服务端抓取，不接受客户端上传的任意文本，
        # 否则登录用户可把问答接口当作通用大模型代理使用
        subtitle_text = _cache_get_subtitle(user["id"], url)
        if not subtitle_text.strip():
            extractor = _get_extractor()
            subtitle_data = await run_media(extractor.extract, url)
            if await request.is_disconnected():
                return
            if not subtitle_data["has_subtitle"]:
                yield ServerSentEvent(
                    raw_data=json.dumps({"message": "该视频没有可用的字幕，无法回答问题"}, ensure_ascii=False),
                    event="error",
                )
                return
            subtitle_text = subtitle_data["full_text"]
            if not subtitle_text.strip():
                yield ServerSentEvent(
                    raw_data=json.dumps({"message": "该视频字幕内容为空，无法回答问题"}, ensure_ascii=False),
                    event="error",
                )
                return
            # 回填字幕缓存，后续针对同一视频的提问无需重复抓取
            _cache_set_subtitle(user["id"], url, subtitle_data)

        summarizer = _get_summarizer()
        async for token in _iter_in_thread(summarizer.chat_stream, subtitle_text, req.question):
            answer_started = True
            yield ServerSentEvent(raw_data=json.dumps(token, ensure_ascii=False), event="answer")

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
                try:
                    await _refund_ai_quota(user["id"])
                except Exception:
                    pass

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
