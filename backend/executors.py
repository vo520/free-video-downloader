"""专用线程池：按任务类型隔离阻塞调用，避免默认线程池被 yt-dlp 长任务占满"""

import asyncio
import functools
from concurrent.futures import ThreadPoolExecutor

# 媒体解析 / 下载 / 字幕抓取：耗时长且可能长时间阻塞在网络等待上
_MEDIA_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="media")
# 数据库与文件系统等短小阻塞操作，单独成池，避免被媒体任务挤占
_BLOCKING_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="blocking")
# 大模型与 Stripe 等外部网络调用
_NET_EXECUTOR = ThreadPoolExecutor(max_workers=16, thread_name_prefix="net")


async def _run(pool: ThreadPoolExecutor, func, *args):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(pool, functools.partial(func, *args))


async def run_media(func, *args):
    return await _run(_MEDIA_EXECUTOR, func, *args)


async def run_blocking(func, *args):
    return await _run(_BLOCKING_EXECUTOR, func, *args)


async def run_net(func, *args):
    return await _run(_NET_EXECUTOR, func, *args)


def shutdown_executors() -> None:
    """进程退出时回收线程池，避免残留线程拖住退出"""
    for pool in (_MEDIA_EXECUTOR, _BLOCKING_EXECUTOR, _NET_EXECUTOR):
        pool.shutdown(wait=False, cancel_futures=True)
