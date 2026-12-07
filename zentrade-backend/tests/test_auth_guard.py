"""后端鉴权：/api/* 业务路由无有效会话一律 401，登录 / 注册与 /health 保持公开。"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.routing import WebSocketRoute
from starlette.websockets import WebSocketDisconnect

from app.main import app
from app.security import SESSION_COOKIE

SECRET = "unit-test-secret-key-at-least-32-chars!!"
PUBLIC_PATHS = {"/api/auth/login", "/api/auth/register"}


def _token(secret: str = SECRET, days: int = 1) -> str:
    exp = datetime.now(timezone.utc) + timedelta(days=days)
    return jwt.encode({"sub": "tester", "exp": exp}, secret, algorithm="HS256")


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("AUTH_JWT_SECRET", SECRET)
    # 不进 with：不触发 lifespan，不启动轮询器、不联网
    return TestClient(app)


def _protected_http_routes():
    for route in app.routes:
        if isinstance(route, APIRoute) and route.path.startswith("/api/") and route.path not in PUBLIC_PATHS:
            for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
                yield method, re.sub(r"\{[^}]+\}", "x", route.path)


def test_every_business_route_rejects_anonymous(client):
    """遍历全部已注册路由：新加的路由忘了挂鉴权时这里会失败。"""
    routes = list(_protected_http_routes())
    assert len(routes) > 30
    for method, path in routes:
        res = client.request(method, path)
        assert res.status_code == 401, f"{method} {path} -> {res.status_code}"


def test_status_without_token_is_401(client):
    res = client.get("/api/xmonitor/status")
    assert res.status_code == 401
    assert res.json() == {"detail": "Not authenticated"}


def test_status_with_bearer_token_is_200(client):
    res = client.get("/api/xmonitor/status", headers={"Authorization": f"Bearer {_token()}"})
    assert res.status_code == 200


def test_status_with_session_cookie_is_200(client):
    client.cookies.set(SESSION_COOKIE, _token())
    assert client.get("/api/xmonitor/status").status_code == 200


@pytest.mark.parametrize(
    "token",
    [
        "garbage",
        _token(secret="another-secret-key-at-least-32-chars-long"),
        _token(days=-1),
    ],
    ids=["malformed", "wrong-secret", "expired"],
)
def test_invalid_tokens_are_401(client, token):
    res = client.get("/api/xmonitor/status", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 401


def test_unconfigured_secret_fails_closed(client, monkeypatch):
    # 密钥缺失时不能因为“无法校验”而放行
    monkeypatch.setenv("AUTH_JWT_SECRET", "")
    res = client.get("/api/xmonitor/status", headers={"Authorization": f"Bearer {_token()}"})
    assert res.status_code == 401


def test_public_routes_stay_open(client):
    assert client.get("/health").status_code == 200
    # 登录路由不经过 require_session：无论它自己返回什么，都不是鉴权依赖的 "Not authenticated"
    res = client.post("/api/auth/login", json={"username": "", "password": ""})
    assert res.json() != {"detail": "Not authenticated"}


def test_registration_is_disabled_by_default(client, monkeypatch):
    monkeypatch.delenv("AUTH_ALLOW_REGISTRATION", raising=False)
    res = client.post("/api/auth/register", json={"username": "newuser", "password": "passw0rd123"})
    assert res.status_code == 403
    assert res.json() == {"detail": "Registration is disabled"}


def test_registration_opens_with_flag(client, monkeypatch):
    monkeypatch.setenv("AUTH_ALLOW_REGISTRATION", "1")
    # 用户名不合法：过了开关、在查库前被 422 拦下，不碰数据库
    res = client.post("/api/auth/register", json={"username": "x", "password": "passw0rd123"})
    assert res.status_code != 403


def test_cors_preflight_not_blocked(client):
    res = client.options(
        "/api/xmonitor/status",
        headers={"Origin": "http://localhost:5175", "Access-Control-Request-Method": "GET"},
    )
    assert res.status_code == 200


def test_websocket_requires_session(client):
    ws_paths = [r.path for r in app.routes if isinstance(r, WebSocketRoute)]
    assert ws_paths == ["/api/xmonitor/ws"]
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/api/xmonitor/ws"):
            pass
    assert exc.value.code == 1008


def test_websocket_accepts_session_cookie(client):
    client.cookies.set(SESSION_COOKIE, _token())
    with client.websocket_connect("/api/xmonitor/ws"):
        pass
