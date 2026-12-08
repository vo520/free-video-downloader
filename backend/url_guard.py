"""入参链接处理：从分享文案中提取链接，并限制仅允许公网 http(s)，防止 SSRF"""

import asyncio
import ipaddress
import re
import socket
from urllib.parse import urlparse

from fastapi import HTTPException

_URL_PATTERN = re.compile(r"https?://[^\s]+", re.IGNORECASE)
# 分享文案里链接后面可能紧跟中文标点或引号
_TRAILING_CHARS = " \t\r\n)。，,；;！!？?\"'`）】》」』“”‘’〈〉《》<>[]（）"


def extract_first_url(text: str) -> str:
    """从分享文案中提取第一个链接；没有链接时返回去空白后的原文"""
    text = (text or "").strip()
    match = _URL_PATTERN.search(text)
    if not match:
        return text
    return match.group(0).rstrip(_TRAILING_CHARS)


def _is_blocked_ip(raw: str) -> bool:
    """判断解析出的地址是否属于不允许访问的内网/保留网段"""
    ip = ipaddress.ip_address(raw.split("%")[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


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
