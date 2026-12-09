import logging
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from executors import run_blocking

logger = logging.getLogger("auth")


def _load_jwt_secret() -> str:
    """
    优先使用 JWT_SECRET；未配置时把生成的密钥持久化到 data/.jwt_secret。
    这样多 worker 与重启后仍使用同一密钥，避免出现随机 401。
    """
    env_secret = os.getenv("JWT_SECRET")
    if env_secret:
        return env_secret

    secret_path = os.path.join(os.path.dirname(__file__), "data", ".jwt_secret")
    try:
        os.makedirs(os.path.dirname(secret_path), exist_ok=True)
        for _ in range(5):
            try:
                fd = os.open(secret_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                with open(secret_path, "r", encoding="utf-8") as f:
                    saved = f.read().strip()
                if saved:
                    logger.warning(
                        "未配置 JWT_SECRET，使用 data/.jwt_secret 中的持久密钥；生产环境请显式配置"
                    )
                    return saved
                # 其他进程刚创建文件但尚未写入，稍后重试
                time.sleep(0.05)
                continue
            generated = secrets.token_urlsafe(32)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(generated)
            logger.warning(
                "未配置 JWT_SECRET，已生成密钥并保存到 data/.jwt_secret；生产环境请显式配置"
            )
            return generated
    except OSError as exc:
        logger.warning("未配置 JWT_SECRET 且无法持久化密钥（%s）", exc)

    logger.warning("未配置 JWT_SECRET，已生成临时随机密钥；重启后所有登录 Token 将失效")
    return secrets.token_urlsafe(32)


JWT_SECRET = _load_jwt_secret()
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_HOURS = 72

security = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), hashed.encode())
    except (ValueError, TypeError):
        # bcrypt 4.x 对超过 72 字节的密码会直接抛 ValueError，按验证失败处理
        return False


def create_token(user_id: int, email: str) -> str:
    payload = {
        "sub": str(user_id),
        "email": email,
        "exp": datetime.now(timezone.utc) + timedelta(hours=JWT_EXPIRE_HOURS),
        "iat": datetime.now(timezone.utc),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_token(token: str) -> dict:
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = int(payload["sub"])
        if user_id <= 0:
            raise ValueError("invalid sub")
        payload["sub"] = user_id
        return payload
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token 已过期，请重新登录")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="无效的 Token")
    except (KeyError, TypeError, ValueError):
        # 签名合法但 payload 结构异常（缺少 sub 或 sub 不是正整数）
        raise HTTPException(status_code=401, detail="无效的 Token")


def validate_email(email: str) -> bool:
    return bool(re.match(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$", email))


def validate_password(password: str) -> str | None:
    """返回 None 表示校验通过，否则返回错误信息"""
    if len(password) < 6:
        return "密码长度不能少于 6 位"
    if len(password) > 50:
        return "密码长度不能超过 50 位"
    # bcrypt 只处理前 72 字节，超出部分会被静默截断
    if len(password.encode("utf-8")) > 72:
        return "密码长度超出限制（最多 72 字节，约 24 个汉字）"
    return None


async def get_current_user(credentials: HTTPAuthorizationCredentials = Depends(security)) -> dict:
    """必须登录"""
    if not credentials:
        raise HTTPException(status_code=401, detail="请先登录")
    payload = decode_token(credentials.credentials)
    from database import get_user_by_id
    # 数据库读取放到阻塞线程池，避免 SQLite 锁等待阻塞事件循环里的 SSE 流
    user = await run_blocking(get_user_by_id, payload["sub"])
    if not user:
        raise HTTPException(status_code=401, detail="用户不存在")
    return user


async def get_optional_user(credentials: HTTPAuthorizationCredentials = Depends(security)) -> dict | None:
    """可选登录：未携带凭证返回 None；携带了无效/过期凭证则 401，避免前端误判为未登录"""
    if not credentials:
        return None
    payload = decode_token(credentials.credentials)
    from database import get_user_by_id
    user = await run_blocking(get_user_by_id, payload["sub"])
    if not user:
        raise HTTPException(status_code=401, detail="用户不存在")
    return user
