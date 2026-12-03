# -*- coding: utf-8 -*-
from __future__ import annotations
import os
from typing import Any
from itsdangerous import BadSignature, URLSafeSerializer

SECRET = os.environ.get("DYEFAST_SECRET", "dyefast-dev-secret-key-32bytes!!")
COOKIE = "dyefast_session"
# 本仓染厂台以明文 HTTP 发布（compose 13407->13400，无 TLS 终结）；
# Falcon 3.1 默认 secure_cookies_by_default=True 会给会话 Cookie 加 Secure，
# 导致明文 HTTP 下 urllib/curl/远端浏览器不回传。默认关闭，HTTPS 部署可置 1。
COOKIE_SECURE = os.environ.get("DYEFAST_COOKIE_SECURE", "0") == "1"
_ser = URLSafeSerializer(SECRET, salt="cc-dyefast-session")

def read_session(req) -> dict[str, Any]:
    raw = req.cookies.get(COOKIE)
    if not raw:
        return {}
    try:
        data = _ser.loads(raw)
        return data if isinstance(data, dict) else {}
    except BadSignature:
        return {}

def set_cookie(resp, data: dict[str, Any]) -> None:
    resp.set_cookie(
        COOKIE,
        _ser.dumps(data),
        path="/",
        http_only=True,
        same_site="Lax",
        secure=COOKIE_SECURE,
    )

def clear_cookie(resp) -> None:
    resp.unset_cookie(COOKIE, path="/")
