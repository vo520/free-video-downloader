import os
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from auth import (
    create_token,
    get_current_user,
    hash_password,
    validate_email,
    validate_password,
    verify_password,
)
from database import (
    FREE_DAILY_SUMMARY_LIMIT,
    create_user,
    get_summary_remaining,
    get_user_by_email,
    parse_iso_datetime,
)
from executors import run_blocking

router = APIRouter(prefix="/api/auth", tags=["auth"])


# ---- 简易内存限流：登录失败 / 注册尝试 ----
_LOGIN_MAX_FAILURES = 10
# IP 维度阈值单独放宽：反向代理/CDN 或 NAT 下多用户共用同一出口 IP，
# 阈值过低时少量失败尝试就能锁死全站登录（部署时仍应正确设置 TRUSTED_PROXY_HOPS）
_LOGIN_MAX_IP_FAILURES = 50
_LOGIN_WINDOW = 15 * 60
_REGISTER_MAX_ATTEMPTS = 10
_REGISTER_WINDOW = 60 * 60

_counters: dict[str, list[float]] = {}
_lock = threading.Lock()

# 邮箱不存在时也跑一次 bcrypt 校验，避免用响应耗时（快/慢）枚举已注册邮箱
_DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(16))


def _recent(key: str, window: float) -> list[float]:
    now = time.monotonic()
    with _lock:
        stamps = [t for t in _counters.get(key, []) if now - t < window]
        if stamps:
            _counters[key] = stamps
        else:
            _counters.pop(key, None)
        # 防止随机 key 无限堆积
        if len(_counters) > 2000:
            for k in [k for k, v in _counters.items() if now - v[-1] >= _REGISTER_WINDOW]:
                del _counters[k]
    return stamps


def _record(key: str):
    with _lock:
        _counters.setdefault(key, []).append(time.monotonic())
        # 硬上限：即使大量随机 key 也保证内存有界
        if len(_counters) > 3000:
            oldest = min(_counters, key=lambda k: _counters[k][-1] if _counters[k] else 0)
            _counters.pop(oldest, None)


def _clear(key: str):
    with _lock:
        _counters.pop(key, None)


def _client_ip(request: Request) -> str:
    """反代场景下按受信层数取 X-Forwarded-For；TRUSTED_PROXY_HOPS=0 时忽略该头。"""
    try:
        hops = int(os.getenv("TRUSTED_PROXY_HOPS", "0") or 0)
    except ValueError:
        hops = 0
    if hops > 0:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            parts = [p.strip() for p in forwarded.split(",") if p.strip()]
            if parts:
                idx = max(0, len(parts) - hops)
                return parts[idx]
    return request.client.host if request.client else "unknown"


class RegisterRequest(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=128)


class LoginRequest(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=128)


def _build_user_response(user: dict) -> dict:
    is_vip = False
    vip_expire_at = None
    if user.get("is_vip") and user.get("vip_expire_at"):
        expire = parse_iso_datetime(user["vip_expire_at"])
        # 已过期的 VIP 不再回传到期时间，避免前端把过期时间当成有效权益展示
        if expire is not None and expire > datetime.now(timezone.utc):
            is_vip = True
            vip_expire_at = user["vip_expire_at"]

    return {
        "id": user["id"],
        "email": user["email"],
        "is_vip": is_vip,
        "vip_expire_at": vip_expire_at,
    }


@router.post("/register")
def register(req: RegisterRequest, request: Request):
    reg_key = f"register:{_client_ip(request)}"
    if len(_recent(reg_key, _REGISTER_WINDOW)) >= _REGISTER_MAX_ATTEMPTS:
        raise HTTPException(status_code=429, detail="注册过于频繁，请稍后再试")

    email = req.email.strip().lower()
    # 失败尝试也计入限流，避免被用于无限探测
    _record(reg_key)

    if not validate_email(email):
        raise HTTPException(status_code=400, detail="邮箱格式不正确")

    err = validate_password(req.password)
    if err:
        raise HTTPException(status_code=400, detail=err)

    if get_user_by_email(email):
        raise HTTPException(status_code=400, detail="该邮箱已注册")

    hashed = hash_password(req.password)
    try:
        user = create_user(email, hashed)
    except sqlite3.IntegrityError:
        # 并发注册同一邮箱时，唯一约束兜底
        raise HTTPException(status_code=400, detail="该邮箱已注册")
    token = create_token(user["id"], email)

    return {
        "success": True,
        "data": {
            "token": token,
            "user": {"id": user["id"], "email": email, "is_vip": False, "vip_expire_at": None},
        },
    }


@router.post("/login")
def login(req: LoginRequest, request: Request):
    email = req.email.strip().lower()
    # 双维度限流：IP 维度防批量扫号，邮箱维度防针对单账号爆破
    ip_key = f"login:ip:{_client_ip(request)}"
    email_key = f"login:email:{email}"
    if len(_recent(ip_key, _LOGIN_WINDOW)) >= _LOGIN_MAX_IP_FAILURES:
        raise HTTPException(status_code=429, detail="尝试次数过多，请 15 分钟后再试")

    user = get_user_by_email(email)
    # 不论邮箱是否存在都执行一次 bcrypt，避免通过响应耗时判断账号是否注册
    password_ok = verify_password(
        req.password,
        user["password_hash"] if user else _DUMMY_PASSWORD_HASH,
    )
    email_locked = len(_recent(email_key, _LOGIN_WINDOW)) >= _LOGIN_MAX_FAILURES
    if email_locked:
        # 邮箱维度锁定只拦截密码错误的请求：密码正确仍放行，
        # 避免他人用错误密码把真实用户锁死在 429
        if not password_ok:
            raise HTTPException(status_code=429, detail="该账号尝试次数过多，请 15 分钟后再试")
    elif not user or not password_ok:
        _record(ip_key)
        _record(email_key)
        raise HTTPException(status_code=400, detail="邮箱或密码错误")

    # 只清该邮箱的失败计数；不清 IP 计数，避免用自有账号把 IP 计数清零后继续爆破他人
    _clear(email_key)
    token = create_token(user["id"], user["email"])
    return {
        "success": True,
        "data": {
            "token": token,
            "user": _build_user_response(user),
        },
    }


@router.get("/me")
async def get_me(user: dict = Depends(get_current_user)):
    data = _build_user_response(user)
    # 用户中心需要展示当日剩余 AI 次数；SQLite 读取放线程池，避免阻塞事件循环
    data["summary_remaining"] = await run_blocking(get_summary_remaining, user["id"])
    data["daily_limit"] = FREE_DAILY_SUMMARY_LIMIT
    return {
        "success": True,
        "data": data,
    }
