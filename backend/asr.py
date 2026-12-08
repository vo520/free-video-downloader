"""云端语音转写（OpenAI 兼容 /audio/transcriptions），无字幕视频的兜底方案"""

import logging
import mimetypes
import os

import httpx

logger = logging.getLogger("asr")

ASR_TIMEOUT = 300


def is_configured() -> bool:
    """未配置 ASR 服务时自动降级为原有“无字幕”提示"""
    return bool(os.getenv("ASR_BASE_URL", "").strip() and os.getenv("ASR_API_KEY", "").strip())


def transcribe_audio(filepath: str) -> dict:
    """
    调用 OpenAI 兼容的转写接口，返回统一字幕结构：
    {has_subtitle, language, segments: [{start, end, text}], full_text, source}
    """
    base_url = os.getenv("ASR_BASE_URL", "").strip().rstrip("/")
    api_key = os.getenv("ASR_API_KEY", "").strip()
    model = os.getenv("ASR_MODEL", "whisper-1").strip()
    if not base_url or not api_key:
        raise RuntimeError("ASR 服务未配置")

    # 无 ffmpeg 时可能是 m4a/webm，按实际扩展名给出 MIME，避免严格网关拒收
    mime = mimetypes.guess_type(filepath)[0] or "application/octet-stream"
    with open(filepath, "rb") as audio:
        response = httpx.post(
            f"{base_url}/audio/transcriptions",
            headers={"Authorization": f"Bearer {api_key}"},
            data={"model": model, "response_format": "verbose_json"},
            files={"file": (os.path.basename(filepath), audio, mime)},
            timeout=ASR_TIMEOUT,
        )
    response.raise_for_status()
    payload = response.json()

    segments = []
    for item in payload.get("segments") or []:
        text = (item.get("text") or "").strip()
        if not text:
            continue
        segments.append({
            "start": float(item.get("start") or 0),
            "end": float(item.get("end") or 0),
            "text": text,
        })

    # 部分网关只返回整段 text，没有时间轴，按单条字幕处理
    if not segments and (payload.get("text") or "").strip():
        segments = [{"start": 0, "end": 0, "text": payload["text"].strip()}]

    if not segments:
        raise ValueError("转写结果为空")

    return {
        "has_subtitle": True,
        "language": payload.get("language") or "",
        "segments": segments,
        "full_text": "\n".join(seg["text"] for seg in segments),
        "source": "asr",
        "subtitle_type": "asr",
    }
