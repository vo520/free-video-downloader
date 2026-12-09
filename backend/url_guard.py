"""入参链接处理：从分享文案中提取链接，并限制仅允许公网 http(s)，防止 SSRF"""

import asyncio
import ipaddress
import re
import socket
from urllib.parse import urlparse

from fastapi import HTTPException

_URL_PATTERN = re.compile(r"https?://[^\s]+", re.IGNORECASE)
# 分享文案里链接后面可能紧跟中文标点或引号（不含括号，括号按配对规则处理）
_TRAILING_CHARS_NO_BRACKET = " \t\r\n。，,；;！!？?\"'`“”‘’"
# 右括号 -> (左括号, 右括号)：仅当 URL 内左括号不足以配对时才剥掉末尾右括号
_BRACKET_PAIRS = {
    ")": ("(", ")"),
    "）": ("（", "）"),
    "]": ("[", "]"),
    "】": ("【", "】"),
    ">": ("<", ">"),
    "》": ("《", "》"),
    "〉": ("〈", "〉"),
    "」": ("「", "」"),
    "』": ("『", "』"),
}
# 中文/日文/韩文正文常紧贴在链接后（如“看这个https://x.com/a真的好看”），
# 没有空白分隔时按首个 CJK 字符截断，避免把后面的文案并入链接
_CJK_PATTERN = re.compile(r"[\u3000-\u303f\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af\uff00-\uffef]")


def extract_first_url(text: str) -> str:
    """从分享文案中提取第一个链接；没有链接时返回去空白后的原文"""
    text = (text or "").strip()
    match = _URL_PATTERN.search(text)
    if not match:
        return text
    url = _CJK_PATTERN.split(match.group(0), maxsplit=1)[0]
    # 先剥非括号的标点/空白
    url = url.rstrip(_TRAILING_CHARS_NO_BRACKET)
    # 括号只在不配对时剥离：URL 本身可能含合法括号（如 path_(a)），
    # 而文案后缀如“（见 https://x.com/a）”需要去掉多余的右括号
    while url and url[-1] in _BRACKET_PAIRS:
        open_, close = _BRACKET_PAIRS[url[-1]]
        if url.count(open_) >= url.count(close):
            break
        url = url[:-1]
    return url.rstrip(_TRAILING_CHARS_NO_BRACKET)


def _is_blocked_ip(raw: str) -> bool:
    """判断解析出的地址是否属于不允许访问的内网/保留网段"""
    ip = ipaddress.ip_address(raw.split("%")[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    # is_global 覆盖私网、回环、链路本地、保留网段以及 CGNAT(100.64/10)；
    # 多播地址在 ipaddress 中仍被判定为 global，需单独拦截
    return (not ip.is_global) or ip.is_multicast


def _all_public(infos) -> bool:
    """解析结果全部为公网地址才放行；解析结果为空视为失败"""
    if not infos:
        return False
    return not any(_is_blocked_ip(info[4][0]) for info in infos)


async def is_public_http_url(url: str) -> bool:
    """仅允许指向公网地址的 http(s) URL，防止 SSRF"""
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return False
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        infos = await asyncio.get_running_loop().getaddrinfo(
            parsed.hostname, port, type=socket.SOCK_STREAM
        )
    except (ValueError, OSError):
        return False
    return _all_public(infos)


def is_public_http_url_sync(url: str) -> bool:
    """is_public_http_url 的同步版本，供工作线程中的抓取逻辑复用"""
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return False
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        infos = socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)
    except (ValueError, OSError):
        return False
    return _all_public(infos)


async def require_public_url(url: str):
    """校验入参为公网 http(s) 链接，否则抛出 400"""
    if not await is_public_http_url(url):
        raise HTTPException(status_code=400, detail={
            "success": False,
            "error": "仅支持公网 http/https 链接",
        })
