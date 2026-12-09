"""用户下载/总结历史接口"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from auth import get_current_user
from database import add_history, get_history_summary, list_history
from executors import run_blocking
from url_guard import extract_first_url

router = APIRouter(prefix="/api/history", tags=["history"])
logger = logging.getLogger("history")


class HistoryCreate(BaseModel):
    kind: str = Field(max_length=16)
    url: str = Field(max_length=2048)
    title: str = Field(default="", max_length=200)


@router.get("")
async def get_history(
    user: dict = Depends(get_current_user),
    kind: str = Query("", max_length=16),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    items = await run_blocking(list_history, user["id"], kind, limit, offset)
    return {"success": True, "data": items}


@router.get("/summary")
async def get_saved_summary(
    url: str = Query(min_length=1, max_length=2048),
    user: dict = Depends(get_current_user),
):
    """读取该用户此链接已持久化的总结正文，前端回放时直接展示、不再调用模型"""
    target = extract_first_url(url)
    if not target:
        raise HTTPException(status_code=400, detail="链接不能为空")
    item = await run_blocking(get_history_summary, user["id"], target)
    return {"success": True, "data": item or None}


@router.post("")
async def create_history(req: HistoryCreate, user: dict = Depends(get_current_user)):
    if req.kind not in ("summary", "translate", "download"):
        raise HTTPException(status_code=400, detail="不支持的历史类型")
    url = extract_first_url(req.url)
    if not url:
        raise HTTPException(status_code=400, detail="链接不能为空")
    # 历史记录里的链接会直接渲染成可点击的 href，限制协议避免 javascript: 之类的伪协议
    if not url.lower().startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="仅支持 http/https 链接")
    await run_blocking(add_history, user["id"], req.kind, url, req.title)
    return {"success": True}
