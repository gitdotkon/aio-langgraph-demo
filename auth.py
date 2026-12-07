# Created: 2026-12-06
# Author: gitdotkon
"""认证：无状态 HMAC 签名 Cookie + FastAPI 依赖注入。

设计（spec §6）：
* 令牌 `aio_session = base64url(username|expiry|hmac-sha256-hex)`，secret 来自
  platform_store.cookie_secret()（持久化，重启不掉线）；有效期 7 天；
* 已知取舍：到期前无法服务端吊销（改密不吊销旧令牌）；缓解是 current_user
  每次请求都查 users.json 确认 active，停用立即生效；
* parse_token 对任何非法输入返回 None 而不抛异常——畸形 Cookie 必须干净地
  401，不是 500。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import time

from fastapi import HTTPException, Request, Response

import platform_store

COOKIE_NAME = "aio_session"
TOKEN_TTL = 7 * 24 * 3600  # 7 天


def make_token(username: str, *, now: float | None = None) -> str:
    now = time.time() if now is None else now
    payload = f"{username}|{int(now + TOKEN_TTL)}"
    sig = hmac.new(platform_store.cookie_secret(), payload.encode(), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{payload}|{sig}".encode()).decode()


def parse_token(token: str, *, now: float | None = None) -> str | None:
    """验签 + 验期，返回 username；任何非法输入一律 None。"""
    now = time.time() if now is None else now
    try:
        decoded = base64.urlsafe_b64decode((token or "").encode()).decode()
        username, expiry, sig = decoded.split("|")
        payload = f"{username}|{expiry}"
        expected = hmac.new(platform_store.cookie_secret(), payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        if int(expiry) <= now:
            return None
        return username
    except (binascii.Error, ValueError, UnicodeDecodeError, TypeError):
        return None


def set_login_cookie(response: Response, username: str) -> None:
    response.set_cookie(
        COOKIE_NAME, make_token(username),
        max_age=TOKEN_TTL, httponly=True, samesite="lax", path="/",
    )


def clear_login_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/")


def current_user(request: Request) -> dict:
    """FastAPI 依赖：解析 Cookie → 查用户（每请求确认 active）→ 否则 401。"""
    username = parse_token(request.cookies.get(COOKIE_NAME, ""))
    user = platform_store.get_user(username) if username else None
    if user is None or not user.get("active", False):
        raise HTTPException(status_code=401, detail="未登录或会话已失效")
    return user


def require_admin(request: Request) -> dict:
    user = current_user(request)
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return user
