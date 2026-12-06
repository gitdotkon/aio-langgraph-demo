"""平台级数据的本地文件存储：公司属性 + 本地账号 + Cookie secret。

设计要点（见 docs/superpowers/specs/2026-12-06-enterprise-context-design.md §6）：

* 本模块是**唯一**允许碰 `data/platform/` 的地方（仿 session_store 哲学）：
  JSON 文件 + 原子替换（tmp + os.replace）+ threading 锁；
* 所有权分离：`set_org`（管理员动词）与 `set_personal`（用户本人动词）物理分开，
  API 层分别校验角色——组织身份与个人偏好不是一个逻辑；
* 停用用 active=false，不做硬删除（避免会话孤儿）；
* **users.json 损坏时报错保留原文件，绝不静默重建**——重建会造出默认密码的
  admin，等于认证绕过。只有"文件缺失"才 bootstrap admin；
* company.json 损坏可安全重建为空默认（公司属性不是凭据）。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

#: 用户名只允许小写字母/数字/下划线/连字符：防路径穿越（同 SID_RE 思路）
USERNAME_RE = re.compile(r"^[a-z0-9_-]{3,32}$")

USERS_VERSION = 1
COMPANY_VERSION = 1
ROLES = {"user", "admin"}
COMPANY_FIELDS = ("name", "industry", "glossary", "policies", "extra")
ORG_FIELDS = ("display_name", "title", "department", "permissions")

# RLock：bootstrap() 持锁期间会经 create_user() 再次进锁（可重入）
_users_lock = threading.RLock()
_company_lock = threading.Lock()


class UserNotFound(Exception):
    """用户不存在。"""


def platform_dir() -> Path:
    """平台数据目录（默认项目下 ./data/platform，可用 PLATFORM_DIR 覆盖）。"""
    dir_ = os.getenv("PLATFORM_DIR") or str(Path(__file__).parent / "data" / "platform")
    root = Path(dir_).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _atomic_write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(f".json.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


# ------------------------------------------------------------------ 密码哈希

def hash_password(password: str) -> str:
    """scrypt$<salt-hex>$<hash-hex>，格式自描述便于以后换算法。"""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password_hash(password: str, stored: str) -> bool:
    try:
        algo, salt_hex, hash_hex = stored.split("$")
        if algo != "scrypt":
            return False
        digest = hashlib.scrypt(
            password.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1, dklen=32
        )
        return hmac.compare_digest(digest.hex(), hash_hex)
    except (ValueError, TypeError):
        return False


# ------------------------------------------------------------------ users.json

def _empty_org() -> dict:
    return {"display_name": "", "title": "", "department": "", "permissions": []}


def _users_path() -> Path:
    return platform_dir() / "users.json"


def _read_users() -> dict:
    """读 users.json；缺失 → bootstrap admin；损坏 → RuntimeError（绝不重建）。"""
    path = _users_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        _bootstrap_admin()
        return _read_users()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise RuntimeError(f"users.json 损坏（{path}）：拒绝静默重建以免造出默认密码 admin，请人工修复") from None
    if not isinstance(data, dict) or not isinstance(data.get("users"), list):
        raise RuntimeError(f"users.json 形状非法（{path}）：拒绝静默重建，请人工修复")
    return data


def _bootstrap_admin() -> None:
    # 先构造完整 admin 记录（校验失败在任何落盘之前抛出），再一次性原子写——
    # 不能先写空文件再 create_user：失败会留下半截 users.json，下次启动
    # 以为已 bootstrap，永久静默锁死（无 admin 可登录）
    user = _build_user("admin", os.getenv("ADMIN_INITIAL_PASSWORD", "admin123"), role="admin")
    _atomic_write(_users_path(), {"version": USERS_VERSION, "users": [user]})


def bootstrap() -> dict:
    """确保 users.json（缺失则建 admin）与 secret.key 存在。返回启动信息。"""
    with _users_lock:
        existed = _users_path().exists()
        if not existed:
            _bootstrap_admin()
    cookie_secret()
    return {"admin_created": not existed}


def _find_user(data: dict, username: str) -> dict | None:
    for u in data["users"]:
        if isinstance(u, dict) and u.get("username") == username:
            return u
    return None


def list_users() -> list[dict]:
    return [dict(u) for u in _read_users()["users"] if isinstance(u, dict)]


def get_user(username: str) -> dict | None:
    u = _find_user(_read_users(), username)
    return dict(u) if u else None


def _validate_org(org: dict) -> dict:
    out = _empty_org()
    for k, v in org.items():
        if k not in ORG_FIELDS:
            continue
        if k == "permissions":
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise ValueError("permissions 必须是字符串列表")
            out[k] = list(v)
        else:
            out[k] = str(v or "")
    return out


def _build_user(username: str, password: str, *, role: str = "user", org: dict | None = None) -> dict:
    """校验 + 构造完整用户记录（纯函数，无 IO）；create_user 与 bootstrap 共用。"""
    if not USERNAME_RE.match(username or ""):
        raise ValueError(f"非法用户名 {username!r}：需匹配 ^[a-z0-9_-]{{3,32}}$")
    if not password:
        raise ValueError("密码不能为空")
    if role not in ROLES:
        raise ValueError(f"非法 role {role!r}：只允许 user / admin")
    org_clean = _validate_org(org or {})
    now = time.time()
    return {
        "username": username,
        "password_hash": hash_password(password),
        "role": role,
        "active": True,
        "org": org_clean,
        "personal": {"preferences": ""},
        "created_at": now,
        "updated_at": now,
    }


def create_user(username: str, password: str, *, role: str = "user", org: dict | None = None) -> dict:
    user = _build_user(username, password, role=role, org=org)
    with _users_lock:
        data = _read_users()
        if _find_user(data, username) is not None:
            raise ValueError(f"用户名已存在: {username}")
        data["users"].append(user)
        _atomic_write(_users_path(), data)
        return dict(user)


def authenticate(username: str, password: str) -> dict | None:
    """active 且密码正确才返回用户；否则 None（不区分原因，防枚举）。"""
    u = _find_user(_read_users(), username)
    if u is None or not u.get("active", False):
        return None
    if not verify_password_hash(password, u.get("password_hash") or ""):
        return None
    return dict(u)


def _mutate_user(username: str, fn) -> dict:
    """加锁读-改-写单个用户；fn(user) 原地修改。所有写动词共用。"""
    with _users_lock:
        data = _read_users()
        u = _find_user(data, username)
        if u is None:
            raise UserNotFound(username)
        fn(u)
        u["updated_at"] = time.time()
        _atomic_write(_users_path(), data)
        return dict(u)


def set_org(username: str, **fields) -> dict:
    """管理员动词：只更新传入的 org 字段（display_name/title/department/permissions）。"""
    patch = {k: v for k, v in fields.items() if k in ORG_FIELDS}
    if "permissions" in patch:
        v = patch["permissions"]
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise ValueError("permissions 必须是字符串列表")

    def apply(u: dict) -> None:
        org = u.setdefault("org", _empty_org())
        org.update(patch)

    return _mutate_user(username, apply)


def set_personal(username: str, preferences: str) -> dict:
    """用户本人动词：只写 personal.preferences（管理员也不得调用此路径改他人）。"""
    return _mutate_user(username, lambda u: u.setdefault("personal", {"preferences": ""}).update(
        {"preferences": str(preferences or "")}))


def set_password(username: str, new_password: str) -> dict:
    if not new_password:
        raise ValueError("密码不能为空")
    return _mutate_user(username, lambda u: u.update({"password_hash": hash_password(new_password)}))


def set_role(username: str, role: str) -> dict:
    if role not in ROLES:
        raise ValueError(f"非法 role {role!r}：只允许 user / admin")
    return _mutate_user(username, lambda u: u.update({"role": role}))


def set_active(username: str, active: bool) -> dict:
    return _mutate_user(username, lambda u: u.update({"active": bool(active)}))


# ---------------------------------------------------------------- company.json

def _empty_company() -> dict:
    return {"version": COMPANY_VERSION, **{k: "" for k in COMPANY_FIELDS}, "updated_at": 0}


def get_company() -> dict:
    path = platform_dir() / "company.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _empty_company()
    if not isinstance(data, dict):
        return _empty_company()
    out = _empty_company()
    for k in COMPANY_FIELDS:
        out[k] = str(data.get(k) or "")
    out["updated_at"] = data.get("updated_at") or 0
    return out


def set_company(**fields) -> dict:
    patch = {k: str(v or "") for k, v in fields.items() if k in COMPANY_FIELDS}
    with _company_lock:
        data = get_company()
        data.update(patch)
        data["updated_at"] = time.time()
        _atomic_write(platform_dir() / "company.json", data)
        return dict(data)


# ------------------------------------------------------------------ secret.key

def cookie_secret() -> bytes:
    """HMAC 签名密钥：首次随机生成持久化（0600），重启不掉线。"""
    path = platform_dir() / "secret.key"
    try:
        secret = path.read_bytes()
        if secret:
            return secret
    except OSError:
        pass
    secret = secrets.token_bytes(32)
    path.write_bytes(secret)
    os.chmod(path, 0o600)
    return secret
