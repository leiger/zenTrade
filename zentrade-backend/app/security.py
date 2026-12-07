"""共享鉴权依赖：校验登录时签发的 JWT，业务路由统一挂它。"""

from __future__ import annotations

import os
from typing import Optional

import jwt
from fastapi import HTTPException, WebSocketException, status
from starlette.requests import HTTPConnection

# 必须与前端 src/lib/auth-session.ts 的 ZENTRADE_SESSION_COOKIE 一致
SESSION_COOKIE = "zentrade_session"
JWT_ALG = "HS256"
_MIN_SECRET_LEN = 32


def _extract_token(conn: HTTPConnection) -> Optional[str]:
    """优先 Authorization: Bearer（脚本 / curl），其次浏览器同源请求自带的会话 cookie。"""
    header = conn.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip()
    return conn.cookies.get(SESSION_COOKIE) or None


def _verify(token: Optional[str]) -> Optional[str]:
    """返回 JWT 的 sub（用户名）；密钥未配置、token 缺失 / 无效 / 过期一律返回 None（fail closed）。"""
    # 每次调用时读环境变量，测试可用 monkeypatch 覆盖
    secret = os.getenv("AUTH_JWT_SECRET", "")
    if not token or len(secret) < _MIN_SECRET_LEN:
        return None
    try:
        payload = jwt.decode(
            token, secret, algorithms=[JWT_ALG], options={"require": ["exp", "sub"]}
        )
    except jwt.PyJWTError:
        return None
    sub = payload.get("sub")
    return sub if isinstance(sub, str) and sub else None


async def require_session(conn: HTTPConnection) -> str:
    """HTTP 与 WebSocket 通用：HTTP 无有效会话返回 401，WebSocket 在握手阶段以 1008 拒绝。"""
    username = _verify(_extract_token(conn))
    if username:
        return username
    if conn.scope["type"] == "websocket":
        raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION, reason="Not authenticated")
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated",
        headers={"WWW-Authenticate": "Bearer"},
    )
