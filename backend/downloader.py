import os
import re
import shutil
import uuid
import yt_dlp
from typing import Optional


def _find_ffmpeg_path() -> Optional[str]:
    """查找 ffmpeg 可执行文件路径"""
    if shutil.which("ffmpeg"):
        return os.path.dirname(shutil.which("ffmpeg"))
    try:
        import static_ffmpeg
        paths = static_ffmpeg.run.get_or_fetch_platform_executables_else_raise()
        return os.path.dirname(paths[0])
    except Exception:
        return None


DOWNLOAD_SOCKET_TIMEOUT = 20
DOWNLOAD_MAX_BYTES = 2 * 1024 ** 3  # 单文件上限 2GB，避免被用作大文件代理
ASR_MAX_BYTES = 24 * 1024 ** 2  # ASR 音频上限：多数转写接口限制 25MB

# 所有 yt-dlp 调用共用的基础选项：限制网络等待，避免上游挂起长期占用线程
_COMMON_YDL_OPTS = {
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "socket_timeout": DOWNLOAD_SOCKET_TIMEOUT,
    "retries": 2,
    "fragment_retries": 2,
}


def _hook_percent(d: dict) -> Optional[int]:
    """由 yt-dlp 进度信息换算百分比；总大小未知时返回 None（前端显示不确定进度）"""
    total = d.get("total_bytes") or d.get("total_bytes_estimate")
    if not total or total <= 0:
        return None
    done = d.get("downloaded_bytes") or 0
    # 封顶 99：100% 留给 sending/done 终态
    return min(99, int(done * 100 / total))


class VideoDownloader:
    """yt-dlp 封装层，提供视频解析、下载、直链获取能力"""

    DOWNLOAD_DIR = os.path.join(os.path.dirname(__file__), "downloads")

    def __init__(self):
        os.makedirs(self.DOWNLOAD_DIR, exist_ok=True)
        self.ffmpeg_path = _find_ffmpeg_path()
        self.has_ffmpeg = self.ffmpeg_path is not None

    @staticmethod
    def _sanitize_filename(name: str) -> str:
        # 控制字符（含换行）会破坏 Content-Disposition 头，统一替换为下划线
        cleaned = re.sub(r'[\\/*?:"<>|\x00-\x1f\x7f]', "_", name or "")
        return re.sub(r"\s+", " ", cleaned).strip(" .") or "video"

    @staticmethod
    def _format_filesize(size: Optional[int]) -> str:
        if not size:
            return "未知大小"
        if size < 1024 * 1024:
            return f"{size / 1024:.0f}KB"
        if size < 1024 * 1024 * 1024:
            return f"{size / (1024 * 1024):.1f}MB"
        return f"{size / (1024 * 1024 * 1024):.2f}GB"

    @staticmethod
    def _format_duration(seconds: Optional[int]) -> str:
        if not seconds:
            return "00:00"
        hours, remainder = divmod(int(seconds), 3600)
        minutes, secs = divmod(remainder, 60)
        if hours:
            return f"{hours}:{minutes:02d}:{secs:02d}"
        return f"{minutes}:{secs:02d}"

    def _cleanup_partial(self, token: str) -> None:
        """下载失败时清理该次任务残留的临时文件（含 .part）"""
        try:
            for name in os.listdir(self.DOWNLOAD_DIR):
                if f"-{token}." in name:
                    try:
                        os.remove(os.path.join(self.DOWNLOAD_DIR, name))
                    except OSError:
                        pass
        except OSError:
            pass

    def parse_video(self, url: str) -> dict:
        """解析视频信息，不下载文件"""
        ydl_opts = {
            **_COMMON_YDL_OPTS,
            "extract_flat": False,
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)

        if not info:
            raise ValueError("无法解析该链接")

        formats = self._extract_formats(info)
        platform = info.get("extractor", info.get("extractor_key", "Unknown"))

        return {
            "id": info.get("id", ""),
            "title": info.get("title", "未知标题"),
            "thumbnail": info.get("thumbnail", ""),
            "duration": info.get("duration"),
            "duration_string": self._format_duration(info.get("duration")),
            "uploader": info.get("uploader", info.get("channel", "未知")),
            "platform": platform,
            "view_count": info.get("view_count"),
            "upload_date": info.get("upload_date", ""),
            "description": (info.get("description") or "")[:200],
            "formats": formats,
            "subtitles": list(info.get("subtitles", {}).keys()),
            "automatic_captions": list(info.get("automatic_captions", {}).keys())[:5],
        }

    def parse_playlist(self, url: str, limit: int = 20) -> dict:
        """轻量解析播放列表/合集，只取条目元数据，不逐条深度解析"""
        ydl_opts = {
            **_COMMON_YDL_OPTS,
            # 合集解析必须关闭 noplaylist，否则只会返回第一个视频
            "noplaylist": False,
            "extract_flat": "in_playlist",
            "playlistend": limit,
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)

        if not info:
            raise ValueError("无法解析该链接")

        entries = info.get("entries") or []
        items = []
        seen_urls = set()
        for entry in entries:
            if not entry:
                continue
            item_url = entry.get("url") or entry.get("webpage_url") or ""
            # 只接受 http(s) 链接；下载与单条解析时仍会做公网地址校验
            if not item_url.startswith(("http://", "https://")):
                continue
            # 合集内偶有重复条目，去重避免前端预填重复行
            if item_url in seen_urls:
                continue
            seen_urls.add(item_url)
            items.append({
                "url": item_url,
                "id": entry.get("id", ""),
                "title": entry.get("title") or "未知标题",
                "thumbnail": entry.get("thumbnail") or "",
                "duration": entry.get("duration"),
                "duration_string": self._format_duration(entry.get("duration")),
                "uploader": entry.get("uploader") or entry.get("channel") or "",
            })

        # playlist_count 由外部提取器提供，可能缺失或为字符串，统一转 int 兜底
        try:
            total = int(info.get("playlist_count") or 0)
        except (TypeError, ValueError):
            total = 0
        if total <= 0:
            total = len(items)
        return {
            "id": info.get("id", ""),
            "title": info.get("title") or "播放列表",
            "platform": info.get("extractor", info.get("extractor_key", "Unknown")),
            "total": total,
            "truncated": total > len(items),
            "items": items,
        }

    def _extract_formats(self, info: dict) -> list:
        """从 yt-dlp info 中提取并整理可用格式"""
        raw_formats = info.get("formats", [])
        if not raw_formats:
            return []

        seen = {}
        results = []

        for f in raw_formats:
            vcodec = f.get("vcodec", "none")
            acodec = f.get("acodec", "none")
            height = f.get("height")
            ext = f.get("ext", "mp4")

            has_video = vcodec and vcodec != "none"
            has_audio = acodec and acodec != "none"

            if not has_video:
                continue

            resolution = f"{f.get('width', '?')}x{height}" if height else "未知"
            height_label = f"{height}p" if height else "未知画质"
            filesize = f.get("filesize") or f.get("filesize_approx")
            size_label = self._format_filesize(filesize)
            codec = (vcodec or "").split(".")[0]

            if has_audio:
                label = f"{height_label} {ext.upper()} ({size_label})"
                key = (height, ext, "av", codec)
            else:
                label = f"{height_label} {ext.upper()} (仅视频, {size_label})"
                key = (height, ext, "v", codec)

            candidate = {
                "format_id": f.get("format_id", ""),
                "ext": ext,
                "resolution": resolution,
                "height": height or 0,
                "filesize": filesize,
                "filesize_approx": filesize,
                "vcodec": vcodec,
                "acodec": acodec if has_audio else None,
                "has_audio": has_audio,
                "label": label,
            }

            if key in seen:
                # 同分辨率同编码只保留体积更大的版本，避免默认落到最低码率
                idx = seen[key]
                if (filesize or 0) > (results[idx]["filesize"] or 0):
                    results[idx] = candidate
                continue
            seen[key] = len(results)
            results.append(candidate)

        results.sort(key=lambda x: x["height"], reverse=True)

        # 存在仅视频的分离流时提供合并项：YouTube 等平台高清画质必须合并音频才能播放
        video_only = [r for r in results if not r["has_audio"]]
        best_muxed_height = max((r["height"] for r in results if r["has_audio"]), default=0)
        # 纯视频流不如已有混流格式高时，合并项并不是真正的"最佳"，不额外插入避免误导
        if self.has_ffmpeg and video_only and video_only[0]["height"] >= best_muxed_height:
            # 按最高画质的纯视频流标注，避免用混流格式的高度导致画质描述与实际下载不符
            best_video = video_only[0]
            merged = {
                **best_video,
                "format_id": "bestvideo+bestaudio/best",
                "label": f"{best_video['height']}p 最佳 (视频+音频合并)" if best_video['height'] else "最佳画质 (视频+音频合并)",
                "has_audio": True,
                "acodec": "merged",
            }
            results.insert(0, merged)

        results = results[:15]
        # 音频选项追加在末尾：默认选中项仍是最佳视频，不改变现有交互；
        # 转码依赖 ffmpeg，缺失时不提供，避免选了才报错
        if self.has_ffmpeg:
            results.append({
                "format_id": "audio_mp3",
                "ext": "mp3",
                "resolution": "音频",
                "height": 0,
                "filesize": None,
                "filesize_approx": None,
                "vcodec": "none",
                "acodec": "mp3",
                "has_audio": True,
                "label": "仅音频 MP3",
            })
        return results

    def download_video(self, url: str, format_id: str, progress_cb=None, token: str | None = None) -> dict:
        """下载视频到服务器临时目录，返回文件路径和元数据"""
        if not self.has_ffmpeg and "+" in format_id:
            format_id = "best"

        # 每次下载使用唯一文件名，避免并发同名冲突，也便于响应结束后安全删除；
        # token 由调用方传入时复用，用于容量统计识别“仍在写入”的文件
        token = token or uuid.uuid4().hex[:8]

        # 分离流（bestvideo+bestaudio）会被 yt-dlp 拆成两段先后下载，
        # 逐段独立换算会让进度从 99% 掉回 0；这里按段索引映射为整体进度
        expected_segments = 2 if "+" in format_id else 1
        segment_index = 0
        segment_name = ""
        last_percent = 0

        def _report(d):
            nonlocal segment_index, segment_name, last_percent
            _check_size(d)
            if progress_cb is None:
                return
            name = d.get("filename") or ""
            if name and name != segment_name:
                if segment_name:
                    segment_index += 1
                segment_name = name
            seg_percent = _hook_percent(d)
            if seg_percent is None:
                progress_cb("downloading", None)
                return
            index = min(segment_index, expected_segments - 1)
            percent = (index + seg_percent / 100) / expected_segments * 100
            # 单调不回退：分片切换与总大小估算抖动都不允许进度倒退
            last_percent = max(last_percent, min(99, int(percent)))
            progress_cb("downloading", last_percent)

        def _check_size(d):
            if (d.get("downloaded_bytes") or 0) > DOWNLOAD_MAX_BYTES:
                raise ValueError("文件超过 2GB 大小上限")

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

        if self.has_ffmpeg:
            ydl_opts["ffmpeg_location"] = self.ffmpeg_path
            ydl_opts["merge_output_format"] = "mp4"

        prepared = ""
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=True)
                # prepare_filename 依赖 ydl 内部状态，必须在 with 内调用
                if info:
                    prepared = ydl.prepare_filename(info)
        except Exception:
            self._cleanup_partial(token)
            raise

        if not info:
            self._cleanup_partial(token)
            raise ValueError("下载失败")

        # 过长的标题在部分系统上会把扩展名截掉，限制长度
        title = self._sanitize_filename(info.get("title", "video"))[:120]
        ext = info.get("ext", "mp4")
        filepath = ""

        # 只认本次 token 生成的成品文件，排除 .part/.ytdl/.temp 等中间文件
        candidates = [
            os.path.join(self.DOWNLOAD_DIR, f)
            for f in os.listdir(self.DOWNLOAD_DIR)
            if f"-{token}." in f and not f.endswith((".part", ".ytdl", ".temp"))
        ]
        if candidates:
            # 合流时可能同时残留视频/音频分片，取体积最大的成品
            filepath = max(candidates, key=os.path.getsize)
        elif prepared and os.path.exists(prepared):
            filepath = prepared
        else:
            # 不按标题猜路径：成品名带随机 token，猜出来的路径可能命中其他并发下载的文件
            self._cleanup_partial(token)
            raise ValueError("下载失败：未生成文件")

        # 以实际落盘文件后缀为准（合流后可能变为 mp4）
        actual_ext = os.path.splitext(filepath)[1].lstrip(".") or ext

        # 文件名带上画质，批量下载多个清晰度时可以直接区分文件
        height = info.get("height")
        if not height:
            requested = info.get("requested_formats") or []
            height = max((f.get("height") or 0 for f in requested), default=0)
        quality = f"_{height}p" if height else ""

        return {
            "filepath": filepath,
            "filename": f"{title}{quality}.{actual_ext}",
            "title": info.get("title", "video"),
            "ext": actual_ext,
        }

    def download_audio_file(self, url: str, progress_cb=None, token: str | None = None) -> dict:
        """下载最佳音频并转码为 MP3，返回文件路径与下载文件名"""
        if not self.has_ffmpeg:
            raise ValueError("服务器缺少音频转码组件，暂不支持音频下载")

        token = token or uuid.uuid4().hex[:8]
        last_percent = 0

        def _report(d):
            nonlocal last_percent
            if (d.get("downloaded_bytes") or 0) > DOWNLOAD_MAX_BYTES:
                raise ValueError("文件超过 2GB 大小上限")
            if progress_cb is None:
                return
            pct = _hook_percent(d)
            if pct is None:
                progress_cb("downloading", None)
                return
            # 单调不回退，100% 留给 done 终态
            last_percent = max(last_percent, min(99, pct))
            progress_cb("downloading", last_percent)

        def _pp(d):
            # 转码开始时进入处理阶段，避免进度停在 99% 没有任何反馈
            if progress_cb is not None and d.get("status") == "started":
                progress_cb("muxing", None)

        ydl_opts = {
            **_COMMON_YDL_OPTS,
            "format": "bestaudio/best",
            "outtmpl": os.path.join(self.DOWNLOAD_DIR, f"%(title).80s-%(id)s-{token}.%(ext)s"),
            "max_filesize": DOWNLOAD_MAX_BYTES,
            "progress_hooks": [_report],
            "ffmpeg_location": self.ffmpeg_path,
            "postprocessors": [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }],
        }
        if progress_cb is not None:
            ydl_opts["postprocessor_hooks"] = [_pp]

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=True)
        except Exception:
            self._cleanup_partial(token)
            raise

        if not info:
            self._cleanup_partial(token)
            raise ValueError("音频下载失败")

        # 只认本次 token 生成的成品，优先转码后的 mp3，兜底取体积最大的文件
        candidates = [
            os.path.join(self.DOWNLOAD_DIR, f)
            for f in os.listdir(self.DOWNLOAD_DIR)
            if f"-{token}." in f and not f.endswith((".part", ".ytdl", ".temp"))
        ]
        mp3_files = [p for p in candidates if p.lower().endswith(".mp3")]
        chosen = max(mp3_files or candidates, key=os.path.getsize, default=None)
        if not chosen:
            self._cleanup_partial(token)
            raise ValueError("音频下载失败：未生成文件")

        title = self._sanitize_filename(info.get("title", "audio"))[:120]
        return {
            "filepath": chosen,
            "filename": f"{title}.mp3",
            "title": info.get("title", "audio"),
            "ext": "mp3",
        }

    def download_audio(self, url: str) -> str:
        """下载最小音频用于 ASR 转写，调用方负责删除返回的文件"""
        token = uuid.uuid4().hex[:8]

        def _check_size(d):
            if (d.get("downloaded_bytes") or 0) > ASR_MAX_BYTES:
                raise ValueError("音频超过转写大小上限")

        ydl_opts = {
            **_COMMON_YDL_OPTS,
            "format": "bestaudio/best",
            "outtmpl": os.path.join(self.DOWNLOAD_DIR, f"asr-%(id)s-{token}.%(ext)s"),
            "max_filesize": ASR_MAX_BYTES,
            "progress_hooks": [_check_size],
        }
        if self.has_ffmpeg:
            ydl_opts["ffmpeg_location"] = self.ffmpeg_path
            ydl_opts["postprocessors"] = [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "48",
            }]

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.extract_info(url, download=True)
        except Exception:
            self._cleanup_partial(token)
            raise

        candidates = [
            os.path.join(self.DOWNLOAD_DIR, f)
            for f in os.listdir(self.DOWNLOAD_DIR)
            if f"-{token}." in f and not f.endswith((".part", ".ytdl", ".temp"))
        ]
        if not candidates:
            self._cleanup_partial(token)
            raise ValueError("音频下载失败")
        return max(candidates, key=os.path.getsize)

    def get_direct_url(self, url: str, format_id: str) -> dict:
        """获取视频直链"""
        # 虚拟音频选项映射到最佳音频流，保证复制直链也拿到纯音频地址
        if format_id == "audio_mp3":
            format_id = "bestaudio/best"
        ydl_opts = {
            **_COMMON_YDL_OPTS,
            "format": format_id,
        }

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)

        if not info:
            raise ValueError("无法获取直链")

        direct_url = info.get("url")
        ext = info.get("ext", "mp4")
        if not direct_url:
            requested = info.get("requested_formats") or []
            # 只有同时包含音视频的单一格式才能直接播放；分离流会导致无声或无法播放
            muxed = [
                f for f in requested
                if (f.get("vcodec") or "none") != "none"
                and (f.get("acodec") or "none") != "none"
                and f.get("url")
            ]
            if muxed:
                direct_url = muxed[0].get("url")
                ext = muxed[0].get("ext", ext)

        if not direct_url:
            raise ValueError("该清晰度为视频/音频分离流，直链无法直接播放，请使用服务端下载")

        return {
            "direct_url": direct_url,
            "ext": ext,
            "filesize": info.get("filesize") or info.get("filesize_approx"),
            "title": info.get("title", "video"),
        }
