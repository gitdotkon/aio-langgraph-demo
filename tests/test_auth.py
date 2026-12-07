# Created: 2026-12-06
# Author: gitdotkon
"""auth 的零依赖自测：`python tests/test_auth.py`

令牌签名/解析 + FastAPI 依赖行为（迷你 app，不碰 web_app）。
PLATFORM_DIR 指临时目录，不碰项目 data/。
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ["PLATFORM_DIR"] = tempfile.mkdtemp(prefix="auth-test-")

import platform_store as ps  # noqa: E402
import auth  # noqa: E402

FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (f"  <- {detail}" if not cond and detail else ""))
    if not cond:
        FAILURES.append(name)


def case(title: str) -> None:
    print(f"\n[{title}]")


ps.bootstrap()
ps.create_user("alice", "alice-pass")

# ------------------------------------------------- 令牌往返与攻击面
case("令牌往返与攻击面")
tok = auth.make_token("alice")
check("令牌往返", auth.parse_token(tok) == "alice")
check("过期令牌拒绝", auth.parse_token(tok, now=time.time() + auth.TOKEN_TTL + 1) is None)
check("篡改签名拒绝", auth.parse_token(tok[:-4] + ("0000" if tok[-4:] != "0000" else "1111")) is None)
for garbage in ["", "not-base64!!", "eHx8", "a|b"]:
    check(f"畸形令牌 {garbage!r} 返回 None 不抛", auth.parse_token(garbage) is None)
# secret 轮换后旧令牌失效
(Path(ps.platform_dir()) / "secret.key").unlink()
ps.cookie_secret()
check("secret 轮换后旧令牌失效", auth.parse_token(tok) is None)

# ------------------------------------------------- 依赖行为（迷你 FastAPI app）
case("依赖行为")
from fastapi import Depends, FastAPI  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

mini = FastAPI()


@mini.get("/me")
def me(user: dict = Depends(auth.current_user)):
    return {"username": user["username"]}


@mini.get("/admin")
def adm(user: dict = Depends(auth.require_admin)):
    return {"ok": True}


@mini.post("/login")
def login():
    r = JSONResponse({"ok": True})
    auth.set_login_cookie(r, "alice")
    return r


c = TestClient(mini)
check("无 Cookie 401", c.get("/me").status_code == 401)
c.post("/login")
check("带 Cookie 200", c.get("/me").json()["username"] == "alice")
check("非 admin 访问 admin 路由 403", c.get("/admin").status_code == 403)
ps.set_active("alice", False)
check("停用立即生效（每请求查 users）", c.get("/me").status_code == 401)
ps.set_active("alice", True)
ps.set_role("alice", "admin")
check("admin 通行", c.get("/admin").status_code == 200)

# Cookie 属性
r = c.post("/login")
sc = r.headers.get("set-cookie", "")
check("Cookie 名正确", auth.COOKIE_NAME + "=" in sc, sc)
check("HttpOnly", "httponly" in sc.lower(), sc)
check("SameSite=Lax", "samesite=lax" in sc.lower(), sc)
from starlette.responses import Response as StarletteResponse  # noqa: E402

sr = StarletteResponse()
auth.clear_login_cookie(sr)  # 不抛即可；Max-Age=0 在 web 层测
check("清 Cookie 写 Max-Age=0", "max-age=0" in sr.headers.get("set-cookie", "").lower(),
      sr.headers.get("set-cookie", ""))

print("\n" + ("全部通过" if not FAILURES else f"{len(FAILURES)} 条失败: {FAILURES}"))
sys.exit(1 if FAILURES else 0)
