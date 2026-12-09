"""公开分享页：把已生成的 AI 总结固化为可索引的静态 HTML 页面"""

import html
import logging
import os
import re

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from api_summarize import get_cached_summary
from auth import get_current_user
from database import create_share, get_history_summary, get_share
from executors import run_blocking
from url_guard import extract_first_url, is_public_http_url

router = APIRouter(tags=["分享"])
logger = logging.getLogger("share")

_SHARE_ID_RE = re.compile(r"^[0-9a-f]{12}$")
# canonical 必须用固定站点域名：Host / X-Forwarded-Proto 可被任意伪造，
# 若据此生成 canonical，攻击者可让搜索引擎把分享页收录到自己的域名（重复内容 / SEO 劫持）
_PUBLIC_BASE_URL = (os.getenv("PUBLIC_BASE_URL") or "https://video.ytn520.top").strip().rstrip("/")


class ShareRequest(BaseModel):
    url: str = Field(max_length=2048)
    title: str = Field(default="", max_length=200)


@router.post("/api/share")
async def create_summary_share(req: ShareRequest, user: dict = Depends(get_current_user)):
    """基于服务端缓存的总结结果创建分享，避免客户端上传可被篡改的内容"""
    url = extract_first_url(req.url)
    if not await is_public_http_url(url):
        raise HTTPException(status_code=400, detail="仅支持公网 http/https 链接")
    entry = get_cached_summary(url)
    if not entry or not (entry.get("summary") or "").strip():
        # 内存缓存过期（或服务重启）后，历史存档仍可直接回放展示；
        # 分享同样回退到该用户已持久化的正文，避免「能看却不能分享」的不一致
        saved = await run_blocking(get_history_summary, user["id"], url)
        if not saved or not (saved.get("summary") or "").strip():
            raise HTTPException(status_code=400, detail="请先生成 AI 总结后再分享")
        entry = saved
    share_id = await run_blocking(
        create_share,
        user["id"],
        url,
        req.title,
        entry["summary"],
        entry.get("mindmap") or "",
    )
    # /api 前缀在现有 Nginx 反代下可直接访问；/s 前缀为更短的展示路径（需反代支持）
    return {"success": True, "data": {"id": share_id, "path": f"/api/s/{share_id}"}}


# ===== Markdown 渲染 =====
# 输出内容来自模型与字幕，必须先转义再套用有限语法，杜绝 HTML 注入
def _render_inline(text: str) -> str:
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", text)
    text = re.sub(
        r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
        r'<a href="\2" target="_blank" rel="noopener nofollow">\1</a>',
        text,
    )
    return text


def _render_markdown(markdown_text: str) -> str:
    lines = (markdown_text or "").replace("\r\n", "\n").split("\n")
    out: list[str] = []
    list_tag = None

    def close_list():
        nonlocal list_tag
        if list_tag:
            out.append(f"</{list_tag}>")
            list_tag = None

    for raw in lines:
        # 必须同时转义引号：链接 URL 会被放进 href 属性，未转义的双引号可逃逸出属性造成注入
        stripped = html.escape(raw.strip(), quote=True)
        if not stripped:
            close_list()
            continue

        m = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if m:
            close_list()
            level = len(m.group(1))
            out.append(f"<h{level}>{_render_inline(m.group(2))}</h{level}>")
            continue

        if re.match(r"^(-{3,}|\*{3,})$", stripped):
            close_list()
            out.append("<hr>")
            continue

        m = re.match(r"^[-*+]\s+(.*)$", stripped)
        if m:
            if list_tag != "ul":
                close_list()
                out.append("<ul>")
                list_tag = "ul"
            out.append(f"<li>{_render_inline(m.group(1))}</li>")
            continue

        m = re.match(r"^\d+[.)]\s+(.*)$", stripped)
        if m:
            if list_tag != "ol":
                close_list()
                out.append("<ol>")
                list_tag = "ol"
            out.append(f"<li>{_render_inline(m.group(1))}</li>")
            continue

        close_list()
        out.append(f"<p>{_render_inline(stripped)}</p>")

    close_list()
    return "\n".join(out)


def _plain_text(markdown_text: str, limit: int = 120) -> str:
    text = re.sub(r"\[(.*?)\]\(.*?\)", r"\1", markdown_text or "")
    text = re.sub(r"[#>*`_~\-]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


_PAGE_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>@@TITLE@@</title>
<meta name="description" content="@@DESCRIPTION@@">
<meta property="og:type" content="article">
<meta property="og:title" content="@@TITLE@@">
<meta property="og:description" content="@@DESCRIPTION@@">
<meta property="og:url" content="@@CANONICAL@@">
<link rel="canonical" href="@@CANONICAL@@">
<style>
  :root { color-scheme: light; }
  * { box-sizing: border-box; }
  body {
    margin: 0; background: #f5f7fb; color: #1f2937;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC",
      "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
    line-height: 1.75;
  }
  .wrap { max-width: 760px; margin: 0 auto; padding: 24px 20px 56px; }
  .topbar { display: flex; align-items: center; justify-content: space-between; padding: 8px 0 20px; }
  .brand { font-size: 15px; font-weight: 600; color: #2563eb; text-decoration: none; }
  .brand:hover { text-decoration: underline; }
  .card {
    background: #fff; border: 1px solid #e5e7eb; border-radius: 16px;
    padding: 28px 26px; box-shadow: 0 8px 24px rgba(15, 23, 42, 0.06);
  }
  h1.page-title { margin: 0 0 10px; font-size: 24px; line-height: 1.4; color: #111827; }
  .meta { font-size: 13px; color: #6b7280; display: flex; flex-wrap: wrap; gap: 6px 16px; }
  .meta a { color: #2563eb; text-decoration: none; }
  .meta a:hover { text-decoration: underline; }
  article { margin-top: 24px; }
  article h2 { margin: 28px 0 10px; font-size: 19px; color: #111827; border-left: 4px solid #2563eb; padding-left: 10px; }
  article h3 { margin: 22px 0 8px; font-size: 16px; color: #1f2937; }
  article p { margin: 10px 0; }
  article ul, article ol { margin: 10px 0; padding-left: 22px; }
  article li { margin: 4px 0; }
  article hr { border: none; border-top: 1px solid #e5e7eb; margin: 24px 0; }
  article strong { color: #111827; }
  article code {
    background: #f3f4f6; padding: 1px 5px; border-radius: 5px;
    font-size: 0.9em; font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  }
  details { margin-top: 24px; border-top: 1px dashed #e5e7eb; padding-top: 18px; }
  details summary { cursor: pointer; font-weight: 600; color: #374151; }
  details article { margin-top: 12px; }
  .footer { margin-top: 22px; font-size: 12px; color: #9ca3af; text-align: center; }
  .footer a { color: #6b7280; }
  @media (max-width: 640px) {
    .card { padding: 20px 16px; }
    h1.page-title { font-size: 20px; }
  }
</style>
</head>
<body>
  <div class="wrap">
    <div class="topbar">
      <a class="brand" href="/">免费在线视频下载器</a>
      <a class="brand" href="/" style="font-weight:400;color:#6b7280">AI 视频总结</a>
    </div>
    <main class="card">
      <h1 class="page-title">@@HEADING@@</h1>
      <div class="meta">
        <span>分享于 @@DATE@@</span>
        <span>原视频：<a href="@@SOURCE_URL@@" target="_blank" rel="noopener nofollow">@@SOURCE_LABEL@@</a></span>
      </div>
      <article>@@SUMMARY_HTML@@</article>
      @@MINDMAP_BLOCK@@
    </main>
    <p class="footer">本页面由 AI 根据视频字幕自动生成，内容仅供参考。<a href="/">也来试试</a></p>
  </div>
</body>
</html>
"""

_NOT_FOUND_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>分享不存在 - AI 视频总结</title>
<style>
  body { margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
    background: #f5f7fb; color: #1f2937;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", sans-serif; }
  .box { text-align: center; padding: 32px; }
  .box a { color: #2563eb; text-decoration: none; }
</style>
</head>
<body>
  <div class="box">
    <h1>分享内容不存在或已删除</h1>
    <p><a href="/">返回首页，生成自己的 AI 视频总结</a></p>
  </div>
</body>
</html>
"""


@router.get("/api/s/{share_id}", response_class=HTMLResponse)
@router.get("/s/{share_id}", response_class=HTMLResponse, include_in_schema=False)
async def share_page(share_id: str):
    if not _SHARE_ID_RE.match(share_id or ""):
        return HTMLResponse(_NOT_FOUND_PAGE, status_code=404)
    share = await run_blocking(get_share, share_id)
    if not share:
        return HTMLResponse(_NOT_FOUND_PAGE, status_code=404)

    summary_html = _render_markdown(share.get("summary"))
    mindmap_block = ""
    mindmap = (share.get("mindmap") or "").strip()
    if mindmap:
        mindmap_block = (
            "<details><summary>思维导图大纲</summary>"
            f"<article>{_render_markdown(mindmap)}</article></details>"
        )

    raw_title = (share.get("title") or "").strip()
    heading = raw_title or "AI 视频总结"
    description = _plain_text(share.get("summary")) or "AI 生成的视频内容总结"
    # 固定站点域名，不受请求头影响，避免 canonical 被伪造为第三方域名
    canonical = f"{_PUBLIC_BASE_URL}/api/s/{share_id}"

    # 单次扫描替换所有占位符：链式 replace 会二次扫描已注入内容，
    # 若总结正文里恰好包含 @@MINDMAP_BLOCK@@ 这类字面量会被重复替换导致内容错位
    tokens = {
        "@@TITLE@@": html.escape(f"{heading} - AI 视频总结", quote=True),
        "@@DESCRIPTION@@": html.escape(description, quote=True),
        "@@CANONICAL@@": html.escape(canonical, quote=True),
        "@@HEADING@@": html.escape(heading, quote=False),
        "@@DATE@@": html.escape((share.get("created_at") or "")[:10], quote=False),
        "@@SOURCE_URL@@": html.escape(share.get("url") or "#", quote=True),
        "@@SOURCE_LABEL@@": "打开原视频",
        "@@SUMMARY_HTML@@": summary_html,
        "@@MINDMAP_BLOCK@@": mindmap_block,
    }
    # 页面本身无外部依赖，便于搜索引擎抓取
    page = re.sub(r"@@[A-Z_]+@@", lambda m: tokens.get(m.group(0), m.group(0)), _PAGE_TEMPLATE)
    return HTMLResponse(page, headers={"Cache-Control": "public, max-age=600"})
