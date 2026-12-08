"""AI 视频总结模块：字幕提取 + DeepSeek 大模型总结"""

import json
import os
import re
import tempfile
from typing import Optional
from urllib.parse import urljoin, urlparse

import httpx
import yt_dlp
from openai import OpenAI

from url_guard import is_public_http_url_sync


def _is_bilibili_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return (
        host == "bilibili.com"
        or host.endswith(".bilibili.com")
        or host == "b23.tv"
        or host.endswith(".b23.tv")
    )


def _truncate_subtitle(text: str, limit: int) -> str:
    """长字幕保留开头与结尾：避免只分析前段导致长视频后半段信息完全丢失"""
    if len(text) <= limit:
        return text
    head = int(limit * 0.75)
    tail = limit - head
    return f"{text[:head]}\n...（中间内容过长已省略）...\n{text[-tail:]}"


class SubtitleExtractor:
    """从视频 URL 提取平台字幕（人工字幕 > 自动字幕）"""

    PREFERRED_LANGS = ["zh-Hans", "zh", "zh-CN", "en", "ja", "ko"]
    SUBTITLE_FORMAT = "json3"

    def extract(self, url: str) -> dict:
        """
        提取视频字幕，返回:
        {
            "has_subtitle": bool,
            "language": str,
            "subtitle_type": "manual" | "auto" | "none",
            "segments": [{"start": float, "end": float, "text": str}, ...],
            "full_text": str
        }
        """
        if _is_bilibili_url(url):
            result = self._extract_bilibili(url)
            if result["has_subtitle"]:
                return result

        info = self._get_video_info(url)

        manual_subs = info.get("subtitles") or {}
        auto_subs = info.get("automatic_captions") or {}

        manual_subs = {k: v for k, v in manual_subs.items() if k != "danmaku"}

        lang, sub_url, sub_type = self._pick_best_subtitle(manual_subs, auto_subs)
        if not sub_url:
            return {
                "has_subtitle": False,
                "language": "",
                "subtitle_type": "none",
                "segments": [],
                "full_text": "",
            }

        try:
            segments = self._fetch_subtitle(sub_url)
        except Exception:
            segments = []
        if not segments:
            # 直接下载失败或不支持的格式时，退回 yt-dlp 下载字幕
            segments = self._download_and_parse(url, lang, sub_type)
        if not segments:
            return {
                "has_subtitle": False,
                "language": "",
                "subtitle_type": "none",
                "segments": [],
                "full_text": "",
            }

        full_text = " ".join(seg["text"] for seg in segments)

        return {
            "has_subtitle": True,
            "language": lang,
            "subtitle_type": sub_type,
            "segments": segments,
            "full_text": full_text,
        }

    def _extract_bilibili(self, url: str) -> dict:
        """B 站专用字幕提取（通过 dm/view API 获取 CC 字幕和 AI 字幕）"""
        empty = {
            "has_subtitle": False, "language": "", "subtitle_type": "none",
            "segments": [], "full_text": "",
        }
        try:
            bvid = self._parse_bvid(url)
            if not bvid:
                return empty

            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Referer": f"https://www.bilibili.com/video/{bvid}",
            }

            view_resp = httpx.get(
                f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}",
                headers=headers, timeout=15,
            )
            view_data = view_resp.json().get("data", {})
            cid = view_data.get("cid")
            aid = view_data.get("aid")
            if not cid or not aid:
                return empty

            dm_resp = httpx.get(
                f"https://api.bilibili.com/x/v2/dm/view?aid={aid}&oid={cid}&type=1",
                headers=headers, timeout=15,
            )
            dm_data = dm_resp.json().get("data", {})
            subtitle_list = dm_data.get("subtitle", {}).get("subtitles", [])

            if not subtitle_list:
                return empty

            best = subtitle_list[0]
            # 优先人工中文字幕，其次 AI 中文字幕（lan 形如 ai-zh）；
            # 只认 zh/zh-Hans/zh-CN 会把 AI 中文漏掉，列表首项是外语时选错语言
            for s in subtitle_list:
                lang = s.get("lan", "")
                if lang in ("zh", "zh-Hans", "zh-CN"):
                    best = s
                    break
            else:
                for s in subtitle_list:
                    if s.get("lan", "").startswith("ai-zh"):
                        best = s
                        break

            sub_type = "auto" if best.get("lan", "").startswith("ai-") else "manual"

            sub_url = best.get("subtitle_url", "")
            if sub_url.startswith("//"):
                sub_url = "https:" + sub_url
            if sub_url.startswith("http://"):
                sub_url = "https://" + sub_url[7:]

            if not sub_url:
                return empty

            raw = self._fetch_guarded_text(sub_url, headers=headers)
            if not raw:
                return empty
            body = json.loads(raw).get("body", [])

            segments = []
            for item in body:
                content = item.get("content", "").strip()
                if not content:
                    continue
                segments.append({
                    "start": round(item.get("from", 0), 2),
                    "end": round(item.get("to", 0), 2),
                    "text": content,
                })

            full_text = " ".join(seg["text"] for seg in segments)
            return {
                "has_subtitle": True,
                "language": best.get("lan", "zh"),
                "subtitle_type": sub_type,
                "segments": segments,
                "full_text": full_text,
            }
        except Exception:
            return empty

    @staticmethod
    def _parse_bvid(url: str) -> Optional[str]:
        m = re.search(r"(BV[a-zA-Z0-9]+)", url)
        return m.group(1) if m else None

    def _get_video_info(self, url: str) -> dict:
        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "extract_flat": False,
            "writesubtitles": True,
            "writeautomaticsub": True,
            "skip_download": True,
            "socket_timeout": 20,
            "retries": 2,
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
        if not info:
            raise ValueError("无法解析该视频链接")
        return info

    def _pick_best_subtitle(
        self, manual_subs: dict, auto_subs: dict
    ) -> tuple[str, Optional[str], str]:
        """按优先级选择最佳字幕，返回 (lang, url, type)"""
        for lang in self.PREFERRED_LANGS:
            if lang in manual_subs:
                formats = manual_subs[lang]
                url = self._get_format_url(formats)
                if url:
                    return lang, url, "manual"

        for lang in self.PREFERRED_LANGS:
            if lang in auto_subs:
                formats = auto_subs[lang]
                url = self._get_format_url(formats)
                if url:
                    return lang, url, "auto"

        if manual_subs:
            first_lang = next(iter(manual_subs))
            url = self._get_format_url(manual_subs[first_lang])
            if url:
                return first_lang, url, "manual"

        if auto_subs:
            first_lang = next(iter(auto_subs))
            url = self._get_format_url(auto_subs[first_lang])
            if url:
                return first_lang, url, "auto"

        return "", None, "none"

    @staticmethod
    def _get_format_url(formats: list) -> Optional[str]:
        preferred = ["json3", "srv3", "vtt", "ttml"]
        for pref in preferred:
            for fmt in formats:
                if fmt.get("ext") == pref:
                    return fmt.get("url")
        return formats[0].get("url") if formats else None

    _MAX_SUBTITLE_BYTES = 5 * 1024 * 1024
    _MAX_SUBTITLE_REDIRECTS = 4

    @classmethod
    def _fetch_guarded_text(cls, url: str, headers: Optional[dict] = None) -> Optional[str]:
        """逐跳校验公网地址并限制响应大小，避免构造地址触发 SSRF"""
        current = url
        for _ in range(cls._MAX_SUBTITLE_REDIRECTS + 1):
            if not is_public_http_url_sync(current):
                return None
            with httpx.stream(
                "GET", current, timeout=20, follow_redirects=False, headers=headers
            ) as resp:
                if resp.is_redirect:
                    location = resp.headers.get("location")
                    if not location:
                        return None
                    current = urljoin(current, location)
                    continue
                resp.raise_for_status()
                buf = bytearray()
                for chunk in resp.iter_bytes():
                    if len(buf) + len(chunk) > cls._MAX_SUBTITLE_BYTES:
                        return None
                    buf.extend(chunk)
                return buf.decode(resp.encoding or "utf-8", errors="replace")
        return None

    def _fetch_subtitle(self, sub_url: str) -> list[dict]:
        """直接下载字幕地址并解析，避免为拿字幕再跑一次 yt-dlp 完整解析"""
        text = self._fetch_guarded_text(sub_url)
        if not text:
            return []
        head = text.lstrip("\ufeff \t\r\n")
        if head.startswith("{"):
            suffix, parser = ".json3", self._parse_json3
        elif head.startswith("WEBVTT"):
            suffix, parser = ".vtt", self._parse_vtt
        else:
            # srv3/ttml 等格式暂不直接解析，交给 yt-dlp 兜底
            return []

        with tempfile.TemporaryDirectory() as tmp_dir:
            path = os.path.join(tmp_dir, f"subtitle{suffix}")
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            return parser(path)

    def _download_and_parse(self, url: str, lang: str, sub_type: str) -> list[dict]:
        """通过 yt-dlp 下载字幕文件并解析为分段列表"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            ydl_opts = {
                "quiet": True,
                "no_warnings": True,
                "noplaylist": True,
                "skip_download": True,
                "writesubtitles": sub_type == "manual",
                "writeautomaticsub": sub_type == "auto",
                "subtitleslangs": [lang],
                "subtitlesformat": "vtt/srt/json3/best",
                "outtmpl": os.path.join(tmp_dir, "subtitle"),
                "socket_timeout": 20,
                "retries": 2,
            }
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.download([url])

            files = [
                f for f in os.listdir(tmp_dir) if f.startswith("subtitle")
            ]
            # 按解析质量优先分派：json3（带完整时间轴）> vtt > srt
            dispatch = (
                (".json3", self._parse_json3),
                (".vtt", self._parse_vtt),
                (".srt", self._parse_srt),
            )
            for ext, parser in dispatch:
                for name in sorted(files):
                    if name.lower().endswith(ext):
                        return parser(os.path.join(tmp_dir, name))
            return []

    @staticmethod
    def _parse_json3(filepath: str) -> list[dict]:
        """解析 YouTube json3 字幕为结构化分段"""
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)

        segments = []
        for event in data.get("events", []):
            text = "".join(
                seg.get("utf8", "") for seg in (event.get("segs") or [])
            ).strip()
            if not text:
                continue
            start = (event.get("tStartMs") or 0) / 1000
            end = start + (event.get("dDurationMs") or 0) / 1000
            segments.append({
                "start": round(start, 2),
                "end": round(end, 2),
                "text": text.replace("\n", " "),
            })
        return segments

    @staticmethod
    def _parse_srt(filepath: str) -> list[dict]:
        """解析 SRT 字幕为结构化分段"""
        with open(filepath, "r", encoding="utf-8") as f:
            content = f.read()

        segments = []
        time_pattern = re.compile(
            r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*"
            r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})"
        )

        def _to_seconds(h, m, s, ms):
            return int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000

        for block in re.split(r"\n\s*\n+", content):
            time_match = None
            text_lines = []
            for line in block.strip().split("\n"):
                m = time_pattern.search(line)
                if m:
                    time_match = m
                elif time_match and line.strip() and not line.strip().isdigit():
                    clean = re.sub(r"<[^>]+>", "", line.strip())
                    if clean:
                        text_lines.append(clean)

            if time_match and text_lines:
                segments.append({
                    "start": round(_to_seconds(*time_match.groups()[:4]), 2),
                    "end": round(_to_seconds(*time_match.groups()[4:]), 2),
                    "text": " ".join(text_lines),
                })

        # 去掉相邻完全重复的 cue（重叠字幕格式常见）；
        # 仅在时间紧接（含重叠）时合并，避免把前后相隔较远、内容恰好相同的独立台词并成一条
        deduped = []
        for seg in segments:
            if (
                deduped
                and deduped[-1]["text"] == seg["text"]
                and seg["start"] <= deduped[-1]["end"] + 0.5
            ):
                deduped[-1]["end"] = seg["end"]
                continue
            deduped.append(seg)
        return deduped

    @staticmethod
    def _parse_vtt(filepath: str) -> list[dict]:
        """解析 VTT 字幕文件为结构化分段"""
        with open(filepath, "r", encoding="utf-8") as f:
            content = f.read()

        segments = []
        blocks = re.split(r"\n\s*\n+", content)
        time_pattern = re.compile(
            r"((?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})\s*-->\s*((?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})"
        )

        last_text = None
        for block in blocks:
            stripped = block.strip()
            if not stripped:
                continue
            # NOTE/STYLE/REGION 为 VTT 元数据块，不含字幕正文
            first_line = stripped.split("\n", 1)[0].strip()
            if first_line.startswith(("NOTE", "STYLE", "REGION")):
                continue

            time_match = None
            text_lines = []
            for line in stripped.split("\n"):
                m = time_pattern.search(line)
                if m:
                    time_match = m
                elif time_match and line.strip() and not line.strip().isdigit():
                    clean = re.sub(r"<[^>]+>", "", line.strip())
                    if clean:
                        text_lines.append(clean)

            if time_match and text_lines:
                text = " ".join(text_lines)
                start = _time_to_seconds(time_match.group(1))
                end = _time_to_seconds(time_match.group(2))

                # 滚动字幕相邻块常重复上一行或整体包含上一条：先做重叠合并，再决定是否丢弃
                if last_text is not None:
                    if text == last_text or last_text.endswith(text):
                        continue
                    if text.startswith(last_text):
                        # 后一块是前一块的延长版，直接替换上一条并延长时间
                        if segments:
                            segments[-1]["text"] = text
                            segments[-1]["end"] = round(end, 2)
                        last_text = text
                        continue
                    # 中日韩等无空格字幕：按字符级后缀/前缀重叠合并滚动窗口
                    if " " not in last_text and " " not in text:
                        max_k = min(len(last_text), len(text)) - 1
                        char_overlap = 0
                        # 至少重叠 3 个字才视为滚动重复，避免 2 字巧合被误合并
                        for k in range(max_k, 2, -1):
                            if last_text.endswith(text[:k]):
                                char_overlap = k
                                break
                        if char_overlap:
                            merged = last_text + text[char_overlap:]
                            if segments:
                                segments[-1]["text"] = merged
                                segments[-1]["end"] = round(end, 2)
                            last_text = merged
                            continue
                    prev_words = last_text.split()
                    cur_words = text.split()
                    overlap = 0
                    for k in range(min(len(prev_words), len(cur_words)), 1, -1):
                        if prev_words[-k:] == cur_words[:k]:
                            overlap = k
                            break
                    if overlap:
                        # 词级重叠：把新出现的内容并到上一条
                        text = f"{last_text} {' '.join(cur_words[overlap:])}"
                        if segments:
                            segments[-1]["text"] = text
                            segments[-1]["end"] = round(end, 2)
                        last_text = text
                        continue

                last_text = text
                segments.append({
                    "start": round(start, 2),
                    "end": round(end, 2),
                    "text": text,
                })

        return segments


class VideoSummarizer:
    """使用 DeepSeek API 生成视频总结、思维导图、问答"""

    def __init__(self):
        api_key = os.getenv("DEEPSEEK_API_KEY", "")
        if not api_key:
            raise ValueError("DEEPSEEK_API_KEY 环境变量未设置")
        self.client = OpenAI(
            api_key=api_key,
            base_url="https://api.deepseek.com",
            # 显式超时：默认 600s 会让客户端断开后的线程长时间占住线程池
            timeout=120.0,
            max_retries=1,
        )
        self.model = "deepseek-chat"

    def summarize_stream(self, subtitle_text: str, language: str = "zh"):
        """流式生成视频总结，yield 每个 token"""
        prompt = self._build_summary_prompt(subtitle_text, language)
        response = self.client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": "你是一个专业的视频内容分析助手，擅长提取关键信息并生成结构化的总结。"},
                {"role": "user", "content": prompt},
            ],
            stream=True,
            temperature=0.7,
            max_tokens=4096,
        )
        try:
            for chunk in response:
                # 部分 OpenAI 兼容网关会在末尾发送 choices 为空的心跳块
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if delta.content:
                    yield delta.content
        finally:
            close = getattr(response, "close", None)
            if close:
                close()

    def generate_mindmap(self, subtitle_text: str, language: str = "zh") -> str:
        """生成思维导图 Markdown（非流式，一次性返回）"""
        prompt = self._build_mindmap_prompt(subtitle_text, language)
        response = self.client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": "你是一个专业的思维导图生成助手，擅长将内容组织为清晰的层级结构。"},
                {"role": "user", "content": prompt},
            ],
            stream=False,
            temperature=0.5,
            max_tokens=4096,
        )
        return response.choices[0].message.content

    def chat_stream(self, subtitle_text: str, question: str):
        """基于视频内容的 AI 问答，流式返回"""
        prompt = self._build_chat_prompt(subtitle_text, question)
        response = self.client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": "你是一个视频内容问答助手。根据提供的视频字幕内容来回答用户的问题。如果问题超出视频内容范围，请诚实告知。"},
                {"role": "user", "content": prompt},
            ],
            stream=True,
            temperature=0.7,
            max_tokens=2048,
        )
        try:
            for chunk in response:
                # 部分 OpenAI 兼容网关会在末尾发送 choices 为空的心跳块
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if delta.content:
                    yield delta.content
        finally:
            close = getattr(response, "close", None)
            if close:
                close()

    @staticmethod
    def _build_summary_prompt(subtitle_text: str, language: str) -> str:
        truncated = _truncate_subtitle(subtitle_text, 15000)
        lang_hint = "中文" if language.startswith("zh") else "与原文相同的语言"
        return f"""请对以下视频字幕内容进行深度总结分析，使用{lang_hint}输出。

要求输出格式：
## 视频概述
（用2-3句话概括视频的主题和核心内容）

## 内容大纲
（按视频内容的逻辑顺序，列出主要章节/段落，每个章节包含要点）

## 核心知识要点
（提取视频中最重要的知识点、观点或结论，用编号列表形式）

## 总结
（用1-2句话给出整体评价或一句话总结）

---
视频字幕内容：
{truncated}"""

    @staticmethod
    def _build_mindmap_prompt(subtitle_text: str, language: str) -> str:
        truncated = _truncate_subtitle(subtitle_text, 15000)
        lang_hint = "中文" if language.startswith("zh") else "与原文相同的语言"
        return f"""请将以下视频字幕内容整理为思维导图结构，使用{lang_hint}输出。

要求：
1. 使用 Markdown 标题层级格式（# 一级标题，## 二级标题，### 三级标题）
2. 最外层是视频主题
3. 第二层是主要章节/模块
4. 第三层是各章节的要点
5. 可以有第四层做更细的展开
6. 每个节点的文字要简洁精炼
7. 只输出 Markdown 内容，不要其他说明文字

---
视频字幕内容：
{truncated}"""

    @staticmethod
    def _build_chat_prompt(subtitle_text: str, question: str) -> str:
        truncated = _truncate_subtitle(subtitle_text, 12000)
        return f"""以下是一个视频的字幕内容，请根据这些内容回答用户的问题。

视频字幕内容：
{truncated}

---
用户问题：{question}

请基于视频内容给出准确、详细的回答。如果视频内容中没有相关信息，请诚实说明。"""


def _time_to_seconds(time_str: str) -> float:
    """将 HH:MM:SS.mmm / MM:SS.mmm / SS.mmm 转为秒数"""
    parts = time_str.strip().split(":")
    try:
        numbers = [float(p.replace(",", ".")) for p in parts]
    except ValueError:
        return 0.0

    if len(numbers) == 3:
        hours, minutes, seconds = numbers
    elif len(numbers) == 2:
        hours, minutes, seconds = 0.0, numbers[0], numbers[1]
    elif len(numbers) == 1:
        hours, minutes, seconds = 0.0, 0.0, numbers[0]
    else:
        return 0.0
    return hours * 3600 + minutes * 60 + seconds
