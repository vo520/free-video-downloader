"""B 站专用解析：网页端对服务器 IP 风控（412 验证码页），yt-dlp 必经的网页抓取必然失败

与 douyin.py 相同的模式：改走 open API（view + wbi playurl）拿到元数据与 MP4 直链，
由 main.py 按 URL 分发；summarizer 的字幕抓取也复用这里的请求头与 view 解析。
"""

import hashlib
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from downloader import ASR_MAX_BYTES, DOWNLOAD_MAX_BYTES, VideoDownloader

logger = logging.getLogger("bilibili")

API_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
          "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# wbi 签名 mixin key（B 站前端算法，长期稳定）
_WBI_MIXIN = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]

# 清晰度 qn -> 竖屏高度（B 站标准档位）
_QN_HEIGHT = {16: 360, 32: 480, 64: 720, 80: 1080, 112: 1080,
              116: 1080, 120: 2160, 125: 1080, 126: 1080, 127: 4320}

# buvid 与 wbi key 缓存：避免每次解析多两次往返；失败时回退静态值
_STATIC_COOKIE = "buvid3=abc%2C00000%2Cbl"
_cache = {"cookie": _STATIC_COOKIE, "cookie_ts": 0.0, "wbi": None, "wbi_ts": 0.0}
_cache_lock = threading.Lock()
_CACHE_TTL = 1800


def is_bilibili_url(url: str) -> bool:
    """判断是否 B 站链接（含 b23.tv 短链），供 main/summarizer 分发"""
    try:
        host = (urllib.parse.urlparse((url or "").strip()).hostname or "").lower()
    except ValueError:
        return False
    if host == "b23.tv" or host.endswith(".b23.tv"):
        return True
    return host == "bilibili.com" or host.endswith(".bilibili.com")


def api_headers(referer: str = "https://www.bilibili.com/") -> dict:
    """B 站 open API 请求头：view/dm 等接口对无 Cookie 的请求返回 412"""
    # buvid 过期后沿用静态值的请求更容易被机房 IP 直接判定为异常并返回 412。
    # 解析、下载、字幕等所有路径都经此取 Cookie，统一在这里续期，
    # 不能只依赖 parse() 首次调用去刷新，否则冷启动首次下载仍会带旧 Cookie。
    with _cache_lock:
        stale = time.time() - _cache["cookie_ts"] > _CACHE_TTL
    if stale:
        _refresh_cookie()
    with _cache_lock:
        cookie = _cache["cookie"]
    return {
        "User-Agent": API_UA,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Referer": referer,
        "Cookie": cookie,
    }


def _refresh_cookie() -> None:
    """通过 spi 接口取真实 buvid；失败保持静态值（view 接口实测任意 Cookie 头即可通过）"""
    try:
        req = urllib.request.Request(
            "https://api.bilibili.com/x/frontend/finger/spi",
            headers={"User-Agent": API_UA, "Referer": "https://www.bilibili.com/"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode())
        data = payload.get("data") or {}
        if data.get("b_3"):
            cookie = f"buvid3={data['b_3']}"
            if data.get("b_4"):
                cookie += f"; buvid4={data['b_4']}"
            with _cache_lock:
                _cache["cookie"] = cookie
    except Exception:
        logger.debug("获取 buvid 失败，沿用已有 Cookie", exc_info=True)
    finally:
        # 无论成败都记录时间戳做退避：静态 Cookie 对 view 接口仍可用，
        # 失败时不更新会让每次解析都阻塞在一次 10s 超时上
        with _cache_lock:
            _cache["cookie_ts"] = time.time()


def _wbi_keys() -> str:
    """取 wbi mixin key（img/sub 拼接后截取），30 分钟缓存"""
    with _cache_lock:
        if _cache["wbi"] and time.time() - _cache["wbi_ts"] < _CACHE_TTL:
            return _cache["wbi"]
    # nav 匿名访问会返回 code=-101，但 data.wbi_img 仍可用；走统一请求封装，
    # 机房 IP 偶发 412/567 时同样会退避重试
    payload = _api_get("https://api.bilibili.com/x/web-interface/nav")
    imgs = (payload.get("data") or {}).get("wbi_img") or {}
    img_key = (imgs.get("img_url") or "").rsplit("/", 1)[-1].split(".")[0]
    sub_key = (imgs.get("sub_url") or "").rsplit("/", 1)[-1].split(".")[0]
    if not img_key or not sub_key:
        raise ValueError("B 站接口暂不可用")
    raw = img_key + sub_key
    mixin = "".join(raw[i] for i in _WBI_MIXIN)[:32]
    with _cache_lock:
        _cache["wbi"] = mixin
        _cache["wbi_ts"] = time.time()
    return mixin


def _wbi_sign(params: dict) -> str:
    """wbi 签名：按 key 升序 urlencode 后拼 mixin key 取 md5"""
    mixin = _wbi_keys()
    params = dict(params)
    params["wts"] = int(time.time())
    query = urllib.parse.urlencode(dict(sorted(params.items())))
    params["w_rid"] = hashlib.md5((query + mixin).encode()).hexdigest()
    return urllib.parse.urlencode(params)


def _api_get(url: str, timeout: int = 15) -> dict:
    """GET 并解析 JSON；机房 IP 偶发 412/429/567 或风控 -352 时退避重试

    view/pagelist 之前只请求一次：机房 IP 一旦被 B 站短时频控，
    整次解析会直接失败（用户看到的就是「解析失败」），因此与 playurl 一样重试。
    统一由 api_headers() 取 Cookie，保证重试换 buvid 后真正生效。
    """
    last_err = None
    need_refresh = False
    for attempt in range(3):
        if attempt:
            time.sleep(2 * attempt)
            if need_refresh:
                # 只有 Cookie 被判异常（412/429/567/-352）才换 buvid；
                # 纯网络超时再换 Cookie 只会多一次可能同样超时的请求
                _refresh_cookie()
                need_refresh = False
        try:
            req = urllib.request.Request(url, headers=api_headers())
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            if e.code in (412, 429, 567):
                last_err = e
                need_refresh = True
                continue
            raise
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as e:
            # 网络抖动或响应被截断（JSON 解析失败）同样重试，
            # 避免一次瞬时错误直接判定视频不可用
            last_err = e
            continue
        if payload.get("code") == -352:
            # -352「风控校验失败」：刷新 Cookie 后重试
            last_err = ValueError("B 站风控校验失败")
            need_refresh = True
            continue
        return payload
    raise ValueError(f"B 站接口请求失败：{last_err}")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """禁止自动跟随重定向：b23.tv 会 302 到被风控的视频网页，自动跟随必然 412"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _follow_short_url(url: str) -> str:
    """手动跟随 b23.tv 短链重定向，只读 Location 不抓取网页正文"""
    opener = urllib.request.build_opener(_NoRedirect)
    for _ in range(5):
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        if not (host == "b23.tv" or host.endswith(".b23.tv")):
            return url
        req = urllib.request.Request(url, headers={"User-Agent": API_UA})
        try:
            with opener.open(req, timeout=15) as resp:
                # 少数短链返回 200 页面，尝试从页面里提取 canonical 链接
                html = resp.read(64_000).decode("utf-8", "ignore")
                found = re.search(
                    r"https?://(?:www\.)?bilibili\.com/video/BV[0-9A-Za-z]{10}", html
                )
                if not found:
                    raise ValueError("B 站短链解析失败")
                return found.group(0)
        except urllib.error.HTTPError as e:
            location = e.headers.get("Location") if e.headers else None
            if e.code in (301, 302, 303, 307, 308) and location:
                url = urllib.parse.urljoin(url, location)
                continue
            raise ValueError("B 站短链解析失败") from e
    raise ValueError("B 站短链重定向次数过多")


class BilibiliUnavailableError(ValueError):
    """视频在服务器所在地区不可用（B 站区域限制），用于返回明确的用户提示"""


def _id_params(view: dict) -> dict:
    """playurl/pagelist 的稿件标识：优先 bvid，仅 av 号可用时退回 avid"""
    if view.get("bvid"):
        return {"bvid": view["bvid"]}
    return {"avid": view.get("aid")}


def _resolve_restricted(url: str, bvid: str | None, aid: str | None) -> tuple:
    """view 返回 -404 时的降级解析：用 pagelist 取 cid/标题，播放地址仍取自 playurl

    区域限制视频的 view 接口固定返回 -404，但 pagelist 与 playurl 正常，
    因此可继续解析/下载；代价是拿不到封面、UP 主、简介等完整元数据。
    """
    params = {"bvid": bvid} if bvid else {"aid": aid}
    try:
        payload = _api_get(
            "https://api.bilibili.com/x/player/pagelist?"
            + urllib.parse.urlencode(params)
        )
    except Exception as e:
        raise ValueError(f"B 站接口返回：{e}") from e
    # pagelist 也查不到说明视频确实不存在/已失效，而非区域限制
    if payload.get("code") != 0:
        raise ValueError("视频不存在或已失效")
    pages = payload.get("data") or []
    if not pages:
        raise ValueError("视频不存在或已失效")

    page_no = 1
    m = re.search(r"[?&]p=(\d+)", url)
    if m:
        page_no = int(m.group(1))
    if not 1 <= page_no <= len(pages):
        raise ValueError(f"分P序号超出范围（共 {len(pages)} P）")
    page = pages[page_no - 1]
    cid = page.get("cid")
    if not cid:
        raise ValueError("B 站接口未返回视频 cid")

    part = (page.get("part") or "").strip()
    if len(pages) > 1:
        title = f"P{page_no} {part}".strip()
    else:
        title = part
    data = {
        "bvid": bvid or "",
        "aid": int(aid) if aid else None,
        "title": title or "未知标题",
        "cid": cid,
        "pages": pages,
        "duration": page.get("duration") or 0,
        # 以下字段 view 才提供，降级解析时留空
        "pic": "",
        "owner": {},
        "stat": {},
        "pubdate": 0,
        "desc": "",
    }
    return data, cid


def resolve_view(url: str) -> tuple:
    """解析 B 站链接（含 b23.tv 短链 / av 号 / ?p= 分P）→ (view 数据, 该分P的 cid)

    供本模块与 summarizer 的字幕抓取共用；失败抛 ValueError/urllib.error.URLError
    """
    url = (url or "").strip()
    if not url:
        raise ValueError("链接不能为空")
    # 短链先手动跟重定向（不能自动跟，否则会抓取 412 风控页）
    url = _follow_short_url(url)

    bvid = re.search(r"(BV[0-9A-Za-z]{10})", url)
    aid = re.search(r"/av(\d+)", url) if not bvid else None
    if not bvid and not aid:
        raise ValueError("暂不支持该类型的 B 站链接（如番剧/直播间）")

    params = {"bvid": bvid.group(1)} if bvid else {"aid": aid.group(1)}
    payload = _api_get(
        "https://api.bilibili.com/x/web-interface/view?"
        + urllib.parse.urlencode(params)
    )
    if payload.get("code") != 0:
        # -404「啥都木有」：区域限制视频的 view 固定返回，降级走 pagelist + playurl
        if payload.get("code") == -404:
            return _resolve_restricted(
                url,
                bvid.group(1) if bvid else None,
                aid.group(1) if aid else None,
            )
        raise ValueError(f"B 站接口返回：{payload.get('message') or '未知错误'}")
    data = payload["data"]

    cid = data.get("cid")
    pages = data.get("pages") or []
    if len(pages) > 1:
        m = re.search(r"[?&]p=(\d+)", url)
        page_no = int(m.group(1)) if m else 1
        if not 1 <= page_no <= len(pages):
            raise ValueError(f"分P序号超出范围（共 {len(pages)} P）")
        cid = pages[page_no - 1].get("cid")
    if not cid:
        raise ValueError("B 站接口未返回视频 cid")
    return data, cid


def _playurl(params: dict) -> dict:
    """带 wbi 签名请求 playurl，返回 data 字段；失败抛 ValueError

    412/429/567 与风控 -352 的退避重试已统一在 _api_get 内处理（含换 buvid），
    这里不再重复重试，避免最坏情况把请求放大到 9 次。
    """
    payload = _api_get(
        "https://api.bilibili.com/x/player/wbi/playurl?" + _wbi_sign(params)
    )
    if payload.get("code") == 0:
        return payload.get("data") or {}
    if payload.get("code") == -10403:
        # 地区限制是确定性失败，重试无意义；main 会把它透传给用户
        raise BilibiliUnavailableError("该视频在服务器所在地区不可观看，请换一个视频试试")
    raise ValueError(f"B 站播放接口返回：{payload.get('message') or '未知错误'}")


def _first_playurl(base: dict) -> dict:
    """首次 playurl 请求（qn=80）；被 v_voucher 拦截（data 无 durl）时退避重试一次"""
    data = _playurl({**base, "qn": 80})
    if not data.get("durl"):
        time.sleep(2)
        data = _playurl({**base, "qn": 80})
    return data


# CDN 对大区间请求偶发 403/567，按有限区间分块请求（实测 bytes=0-1023 稳定 206）
_RANGE_CHUNK = 8 * 1024 * 1024
_CONTENT_RANGE_RE = re.compile(r"bytes\s+(\d+)-(\d+)/(\d+|\*)")


def _stream_download(url: str, referer: str, filepath: str,
                     max_bytes: int, progress_cb=None) -> int:
    """分块 Range 下载单个直链到 filepath（追加写），返回已写入字节数

    音频/视频 CDN 不带 Range 会返回 567，开放式 Range（bytes=0-）也会随机 403，
    因此按固定大小的有限区间逐块拉取；每个块请求独立重试。
    """
    headers = {"User-Agent": API_UA, "Referer": referer, "Cookie": api_headers()["Cookie"]}
    written = 0
    while True:
        last_err = None
        for attempt in range(3):
            if attempt:
                time.sleep(2 * attempt)
            # 区间按当前已写入长度现算：200 分支会边读边落盘，
            # 若沿用循环外的 start，重试会从旧偏移取数据导致成品内容重复
            start = written
            end = start + _RANGE_CHUNK - 1
            want = end - start + 1
            req = urllib.request.Request(
                url, headers={**headers, "Range": f"bytes={start}-{end}"}
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    final_block = False
                    if resp.status == 206:
                        chunk = resp.read(want)
                        m = _CONTENT_RANGE_RE.match(resp.headers.get("Content-Range", ""))
                        if m:
                            seg_end = int(m.group(2))
                            total = None if m.group(3) == "*" else int(m.group(3))
                            expected = seg_end - int(m.group(1)) + 1
                            if len(chunk) < expected:
                                # 连接中途断开导致读取不完整，重试当前区间（尚未写盘，安全）
                                last_err = ValueError(
                                    f"读取中断：{len(chunk)}/{expected} 字节"
                                )
                                continue
                            final_block = total is not None and seg_end + 1 >= total
                        else:
                            final_block = len(chunk) < want
                    else:
                        # 200：服务端忽略 Range 一次性返回整文件。响应从文件头开始，
                        # 必须先丢弃此前已写入的前缀再追加，否则重试会让成品头部重复
                        skip = written
                        while skip > 0:
                            discarded = resp.read(min(skip, 1024 * 1024))
                            if not discarded:
                                break
                            skip -= len(discarded)
                        if skip > 0:
                            last_err = ValueError("服务端提前结束响应")
                            continue
                        # Content-Length 用于识别 200 响应被截断：此时已写入部分
                        # 会在重试时被当成前缀丢弃，从断点继续追加
                        length_header = resp.headers.get("Content-Length") or ""
                        expected_total = int(length_header) if length_header.isdigit() else None
                        # 边读边落盘：单文件上限 2GB，整段 read 进内存会把进程打满
                        with open(filepath, "ab") as out:
                            while True:
                                buf = resp.read(min(1024 * 1024, max_bytes - written + 1))
                                if not buf:
                                    break
                                written += len(buf)
                                if written > max_bytes:
                                    raise ValueError("文件超过允许的大小上限")
                                out.write(buf)
                                if progress_cb is not None:
                                    progress_cb(written)
                        if expected_total is not None and written < expected_total:
                            last_err = ValueError(
                                f"响应不完整：{written}/{expected_total} 字节"
                            )
                            continue
                        return written
                break
            except urllib.error.HTTPError as e:
                # 416：已越过文件末尾，说明拉取完成
                if e.code == 416:
                    return written
                if e.code in (403, 412, 429, 567):
                    last_err = e
                    continue
                raise
            except (urllib.error.URLError, OSError) as e:
                # 网络抖动/读取中断纳入重试，避免长文件因瞬时错误整体失败
                last_err = e
                continue
        else:
            raise ValueError(f"直链下载失败：{last_err}")

        if not chunk:
            return written
        written += len(chunk)
        if written > max_bytes:
            raise ValueError("文件超过允许的大小上限")
        with open(filepath, "ab") as out:
            out.write(chunk)
        if progress_cb is not None:
            progress_cb(written)
        if final_block:
            return written


class BilibiliParser:
    """B 站解析/下载：元数据与直链全部来自 open API，不依赖被风控的网页端"""

    def __init__(self, download_dir: str = None):
        self.download_dir = download_dir or VideoDownloader.DOWNLOAD_DIR
        os.makedirs(self.download_dir, exist_ok=True)

    @staticmethod
    def _pick_qn(data: dict, format_id: str) -> int:
        """按 format_id 选 qn（bili_<qn>），非法/缺省取播放器实际返回的最高档"""
        actual = data.get("quality") or 0
        m = re.match(r"bili_(\d+)$", format_id or "")
        if m:
            requested = int(m.group(1))
            # 实际可用档位在 accept_quality 内才按请求档位，否则用实际档位
            accept = data.get("accept_quality") or []
            if requested in accept:
                return requested
        return actual

    @staticmethod
    def _fetch_formats(view: dict, cid: int) -> list:
        """按 accept_quality 逐档请求 playurl 取体积，构造与 yt-dlp 一致的格式结构"""
        base = {**_id_params(view), "cid": cid, "fnval": 1,
                "fourk": 1, "platform": "html5", "high_quality": 1}
        first = _first_playurl(base)
        accept = first.get("accept_quality") or [first.get("quality") or 80]
        formats = []
        seen_qn = set()
        for qn in accept:
            if qn == (first.get("quality") or 0):
                data = first
            else:
                try:
                    data = _playurl({**base, "qn": qn})
                except Exception:
                    # 单个清晰度探测失败不应拖垮整次解析，跳过该档位，
                    # 至少保留首次请求成功拿到的默认档位
                    logger.debug("B 站清晰度 %s 探测失败", qn, exc_info=True)
                    continue
            durl = data.get("durl") or []
            if not durl:
                continue
            actual = data.get("quality") or qn
            if actual in seen_qn:
                continue
            seen_qn.add(actual)
            size = sum(seg.get("size") or 0 for seg in durl)
            height = _QN_HEIGHT.get(actual) or _QN_HEIGHT.get(qn) or 0
            width = round(height * 16 / 9 / 2) * 2 if height else 0
            codec = "avc"
            formats.append({
                "format_id": f"bili_{qn}",
                "ext": "mp4",
                "resolution": f"{width}x{height}" if height else "未知",
                "height": height,
                "filesize": size or None,
                "filesize_approx": size or None,
                "vcodec": codec,
                "acodec": "mp4a",
                "has_audio": True,
                "label": (
                    f"{height}p MP4 ({VideoDownloader._format_filesize(size)})"
                    if height else f"MP4 ({VideoDownloader._format_filesize(size)})"
                ),
            })
        if not formats:
            raise ValueError("该视频暂无可用播放地址")
        formats.sort(key=lambda x: x["height"], reverse=True)
        # 音频选项放在末尾：默认选中项仍是最佳视频；B 站 DASH 音频为 M4A，可直接下载
        formats.append({
            "format_id": "bili_audio",
            "ext": "m4a",
            "resolution": "音频",
            "height": 0,
            "filesize": None,
            "filesize_approx": None,
            "vcodec": "none",
            "acodec": "mp4a",
            "has_audio": True,
            "label": "仅音频 M4A",
        })
        return formats

    def parse(self, url: str) -> dict:
        """解析视频信息，不下载文件"""
        view, cid = resolve_view(url)
        formats = self._fetch_formats(view, cid)
        stat = view.get("stat") or {}
        owner = view.get("owner") or {}
        pubdate = view.get("pubdate") or 0

        return {
            "id": view.get("bvid", ""),
            "title": view.get("title") or "未知标题",
            "thumbnail": view.get("pic") or "",
            "duration": view.get("duration"),
            "duration_string": VideoDownloader._format_duration(view.get("duration")),
            "uploader": owner.get("name") or "未知",
            "platform": "Bilibili",
            "view_count": stat.get("view"),
            "upload_date": time.strftime("%Y%m%d", time.localtime(pubdate)) if pubdate else "",
            "description": (view.get("desc") or "")[:200],
            "formats": formats,
            "subtitles": [],
            "automatic_captions": [],
        }

    def parse_playlist(self, url: str, limit: int = 20) -> dict:
        """解析 B 站合集：多P 视频与 up 主合集（ugc_season），返回条目供批量下载

        只复用 view 接口（resolve_view）拿条目元数据，不逐条请求 playurl，成本可控。
        入口链接可以是合集内任意一个视频，view 数据会带出整个多P/合集结构。
        """
        # 合集解析只需要完整 view，入口链接的 ?p= 越界时不应导致整体失败：
        # 先去掉 p 参数，统一按第 1 P 对应的完整数据展开
        clean_url = re.sub(r"([?&])p=\d+&?", r"\1", (url or "").strip()).rstrip("?&")
        view, _cid = resolve_view(clean_url)
        owner = view.get("owner") or {}
        uploader = owner.get("name") or ""
        cover = view.get("pic") or ""
        bvid = view.get("bvid") or ""
        # 区域限制降级解析时输入可能是 av 号，此时 view 没有 bvid，用 aid 兜底，
        # 否则多P 分支会拼出 https://www.bilibili.com/video/?p=N 这种无效链接
        aid = view.get("aid")
        video_id = bvid or (f"av{aid}" if aid else "")
        season = view.get("ugc_season") or {}

        items = []
        seen = set()
        # 合集真实条目总数（可能与 items 不一致：items 受 limit 截断）
        total_available = 0

        # 多P 视频：每个分P 作为一个条目，链接带 ?p=N（bili_parser.parse 已支持分P）
        pages = view.get("pages") or []
        if len(pages) > 1 and video_id:
            total_available = len(pages)
            for idx, page in enumerate(pages, start=1):
                item_url = f"https://www.bilibili.com/video/{video_id}?p={idx}"
                if item_url in seen:
                    continue
                seen.add(item_url)
                duration = page.get("duration")
                items.append({
                    "url": item_url,
                    "id": f"{video_id}_p{idx}",
                    "title": page.get("part") or f"P{idx}",
                    "thumbnail": cover,
                    "duration": duration,
                    "duration_string": VideoDownloader._format_duration(duration),
                    "uploader": uploader,
                })
                if len(items) >= limit:
                    break

        # up 主合集（ugc_season）：sections[].episodes[] 每条含 bvid 与时长/封面
        if not items:
            sections = season.get("sections") or []
            # 合集总数按「唯一有效 bvid」计，与下方生成 items 的去重规则保持一致
            valid_ids = {
                ep.get("bvid") or (ep.get("arc") or {}).get("bvid") or ""
                for section in sections
                for ep in section.get("episodes") or []
            }
            total_available = len(valid_ids - {""})
            for section in sections:
                for ep in section.get("episodes") or []:
                    arc = ep.get("arc") or {}
                    ep_bvid = ep.get("bvid") or arc.get("bvid") or ""
                    if not ep_bvid:
                        continue
                    item_url = f"https://www.bilibili.com/video/{ep_bvid}"
                    if item_url in seen:
                        continue
                    seen.add(item_url)
                    duration = arc.get("duration") or (ep.get("page") or {}).get("duration")
                    items.append({
                        "url": item_url,
                        "id": ep_bvid,
                        "title": ep.get("title") or arc.get("title") or "未知标题",
                        "thumbnail": arc.get("pic") or cover,
                        "duration": duration,
                        "duration_string": VideoDownloader._format_duration(duration),
                        "uploader": uploader,
                    })
                    if len(items) >= limit:
                        break
                if len(items) >= limit:
                    break

        return {
            "id": str(season.get("id") or video_id or ""),
            "title": season.get("title") or view.get("title") or "B 站合集",
            "platform": "Bilibili",
            # 真实合集总数；无法确定时退回实际条目数（字段名与通用平台保持一致）
            "total": total_available or len(items),
            "truncated": total_available > len(items),
            "items": items,
        }

    def _resolve_qn(self, url: str, format_id: str) -> tuple:
        """解析链接并按 format_id 取该档 playurl → (view, cid, play数据)"""
        view, cid = resolve_view(url)
        base = {**_id_params(view), "cid": cid, "fnval": 1,
                "fourk": 1, "platform": "html5", "high_quality": 1}
        first = _first_playurl(base)
        qn = self._pick_qn(first, format_id)
        data = first if qn == (first.get("quality") or 0) else _playurl({**base, "qn": qn})
        durl = data.get("durl") or []
        if not durl:
            raise ValueError("该视频暂无可用播放地址")
        return view, cid, data

    def download(self, url: str, format_id: str, progress_cb=None, token: str | None = None) -> dict:
        """下载视频到服务器临时目录，返回文件路径和元数据

        durl 可能多段（长视频分段 mp4），按序追加写入同一文件。
        """
        if format_id == "bili_audio":
            return self.download_audio_file(url, progress_cb, token)
        view, cid, data = self._resolve_qn(url, format_id)
        durl = data["durl"]
        # 区域限制降级解析时 view 无 bvid，用 av 号兜底，
        # 保证 Referer 指向真实稿件而非 …/video/ 空路径
        video_id = view.get("bvid") or (f"av{view['aid']}" if view.get("aid") else "bili")
        referer = f"https://www.bilibili.com/video/{video_id}"

        total = sum(seg.get("size") or 0 for seg in durl)
        if total > DOWNLOAD_MAX_BYTES:
            raise ValueError("文件超过 2GB 大小上限")

        # token 由调用方传入时复用，用于容量统计识别“仍在写入”的文件
        token = token or uuid.uuid4().hex[:8]
        title = VideoDownloader._sanitize_filename(view.get("title") or "video")[:80]
        filepath = os.path.join(
            self.download_dir,
            f"{title}-{video_id}-{token}.mp4",
        )
        try:
            done = 0
            for seg in durl:
                seg_url = seg.get("url") or ""
                if not seg_url:
                    raise ValueError("B 站播放地址缺失")
                base = done

                def _seg_progress(written: int, _base: int = base) -> None:
                    # 分段内按已写字节推进，避免长视频整段下载期间进度不动
                    progress_cb("downloading", min(99, int((_base + written) * 100 / total)))

                done += _stream_download(
                    seg_url, referer, filepath,
                    DOWNLOAD_MAX_BYTES - done,
                    _seg_progress if progress_cb is not None and total else None,
                )
                if progress_cb is not None and total:
                    progress_cb("downloading", min(99, int(done * 100 / total)))
        except Exception:
            try:
                os.remove(filepath)
            except OSError:
                pass
            raise

        height = _QN_HEIGHT.get(data.get("quality") or 0, 0)
        quality = f"_{height}p" if height else ""
        return {
            "filepath": filepath,
            "filename": f"{title}{quality}.mp4",
            "title": view.get("title") or "video",
            "ext": "mp4",
        }

    def get_direct_url(self, url: str, format_id: str) -> dict:
        """获取直链下载地址（含文件名），供前端下载/复制直链

        B 站 CDN 强制校验 Referer：非 bilibili.com 来源一律 403，
        浏览器直接打开复制到的 CDN 地址必然失败。因此返回本站下载接口的
        绝对地址，由服务端带 Referer 拉取后再回传给浏览器。
        """
        if format_id == "bili_audio":
            # 音频直链同样校验 Referer，与视频一致返回本站下载接口地址
            view, _cid = resolve_view(url)
            title = VideoDownloader._sanitize_filename(view.get("title") or "audio")[:80]
            query = urllib.parse.urlencode({"url": url, "format_id": "bili_audio"})
            base = (os.getenv("PUBLIC_BASE_URL") or "https://video.ytn520.top").strip().rstrip("/")
            return {
                "filename": f"{title}.m4a",
                "direct_url": f"{base}/api/download?{query}",
                "ext": "m4a",
                "filesize": None,
                "title": view.get("title") or "audio",
            }
        view, cid, data = self._resolve_qn(url, format_id)
        durl = data["durl"]
        if len(durl) != 1:
            raise ValueError("该视频为分段流，请直接下载")
        title = VideoDownloader._sanitize_filename(view.get("title") or "video")[:80]
        quality = data.get("quality") or 0
        height = _QN_HEIGHT.get(quality, 0)
        suffix = f"_{height}p" if height else ""
        # 用实际返回的清晰度回填 format_id，保证复制出的链接下载到同一档
        download_format = f"bili_{quality}" if quality else format_id
        query = urllib.parse.urlencode({"url": url, "format_id": download_format})
        base = (os.getenv("PUBLIC_BASE_URL") or "https://video.ytn520.top").strip().rstrip("/")
        return {
            "filename": f"{title}{suffix}.mp4",
            "direct_url": f"{base}/api/download?{query}",
            "ext": "mp4",
            "filesize": durl[0].get("size"),
            "title": view.get("title") or "video",
        }

    def _resolve_audio_stream(self, url: str) -> tuple:
        """解析并返回 (view, 最高码率音频直链, 字节数)"""
        view, cid = resolve_view(url)
        base = {**_id_params(view), "cid": cid, "fourk": 1}
        # 首次 dash 请求常被 v_voucher 拦截（data 无 dash 字段），
        # 换参数组合退避重试；fnval=16 需带 fnver=0 才稳定返回 audio
        audios = []
        for params in (
            {**base, "fnval": 16, "fnver": 0},
            {**base, "fnval": 4048},
            {**base, "fnval": 16, "fnver": 0},
        ):
            data = _playurl(params)
            audios = (data.get("dash") or {}).get("audio") or []
            if audios:
                break
            time.sleep(1)
        if not audios:
            raise ValueError("该视频无可用音频流")
        audio = max(audios, key=lambda a: a.get("bandwidth") or 0)
        audio_url = audio.get("baseUrl") or audio.get("base_url") or ""
        if not audio_url:
            raise ValueError("音频地址缺失")
        return view, audio_url, int(audio.get("size") or 0)

    def download_audio(self, url: str) -> str:
        """下载 B 站 DASH 音频流用于 ASR 转写，调用方负责删除返回的文件"""
        view, audio_url, _total = self._resolve_audio_stream(url)

        token = uuid.uuid4().hex[:8]
        filepath = os.path.join(self.download_dir, f"asr-bili-{token}.m4a")
        video_id = view.get("bvid") or (f"av{view['aid']}" if view.get("aid") else "bili")
        referer = f"https://www.bilibili.com/video/{video_id}"
        try:
            _stream_download(audio_url, referer, filepath, ASR_MAX_BYTES, None)
        except Exception:
            try:
                os.remove(filepath)
            except OSError:
                pass
            raise
        return filepath

    def download_audio_file(self, url: str, progress_cb=None, token: str | None = None) -> dict:
        """下载最高码率音频（M4A）供用户保存，无需转码"""
        view, audio_url, total = self._resolve_audio_stream(url)

        token = token or uuid.uuid4().hex[:8]
        title = VideoDownloader._sanitize_filename(view.get("title") or "audio")[:80]
        video_id = view.get("bvid") or (f"av{view['aid']}" if view.get("aid") else "bili")
        filepath = os.path.join(self.download_dir, f"{title}-{video_id}-{token}.m4a")
        referer = f"https://www.bilibili.com/video/{video_id}"

        def _on_progress(written: int) -> None:
            # 音频流不一定带 size，缺失时退化为不确定进度
            if total > 0:
                progress_cb("downloading", min(99, int(written * 100 / total)))
            else:
                progress_cb("downloading", None)

        try:
            _stream_download(
                audio_url, referer, filepath, DOWNLOAD_MAX_BYTES,
                _on_progress if progress_cb is not None else None,
            )
        except Exception:
            try:
                os.remove(filepath)
            except OSError:
                pass
            raise

        return {
            "filepath": filepath,
            "filename": f"{title}.m4a",
            "title": view.get("title") or "audio",
            "ext": "m4a",
        }


bili_parser = BilibiliParser()
