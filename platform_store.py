# Created: 2026-12-06
# Author: gitdotkon
"""平台级数据的本地存储：公司属性 + 本地账号 + Cookie secret。

设计要点（见 docs/superpowers/specs/2026-12-07-sqlite-user-store-design.md）：

* 本模块是**唯一**允许碰 `data/platform/` 的地方；
* 用户存储为 SQLite（stdlib sqlite3，WAL）：`platform.db` 的 users 表，
  org/personal 存 JSON 文本列；对外动词与 JSON 时代逐字一致；
* 所有权分离：`set_org`（管理员动词）与 `set_personal`（用户本人动词）物理分开，
  API 层分别校验角色——组织身份与个人偏好不是一个逻辑；
* 停用用 active=false，不做硬删除（避免会话孤儿）；
* **platform.db 损坏时报错保留原文件，绝不静默重建**——重建会造出默认密码的
  admin，等于认证绕过。只有全新环境才 bootstrap admin；
* company.json / secret.key 仍为文件（原子替换 tmp + os.replace）；
  company.json 损坏可安全重建为空默认（公司属性不是凭据）。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path

#: 用户名只允许小写字母/数字/下划线/连字符：防路径穿越（同 SID_RE 思路）
USERNAME_RE = re.compile(r"^[a-z0-9_-]{3,32}$")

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


# ------------------------------------------------------------------ users（SQLite）

def _empty_org() -> dict:
    return {"display_name": "", "title": "", "department": "", "permissions": []}


def _db_path() -> Path:
    return platform_dir() / "platform.db"


def _connect() -> sqlite3.Connection:
    # isolation_level=None：显式 BEGIN/COMMIT 管理事务——默认模式下 DDL 前会
    # 隐式提交，CREATE TABLE 与 INSERT 会拆成两个事务（崩溃窗口留空表）
    conn = sqlite3.connect(_db_path(), timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def _init_db(conn: sqlite3.Connection) -> None:
    """建表（不提交）：调用方把 CREATE + INSERT 包在同一个事务里。

    PRAGMA 须在事务外执行，由调用方在 BEGIN 前设置。
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS users("
        "username TEXT PRIMARY KEY, password_hash TEXT NOT NULL, role TEXT NOT NULL, "
        "active INTEGER NOT NULL, org TEXT NOT NULL, personal TEXT NOT NULL, "
        "created_at REAL NOT NULL, updated_at REAL NOT NULL)"
    )


def _row_to_user(row: sqlite3.Row) -> dict:
    u = dict(row)
    u["active"] = bool(u["active"])
    u["org"] = json.loads(u["org"])
    u["personal"] = json.loads(u["personal"])
    return u


def _user_values(u: dict) -> tuple:
    return (
        u["username"], u["password_hash"], u["role"], int(u["active"]),
        json.dumps(u["org"], ensure_ascii=False), json.dumps(u["personal"], ensure_ascii=False),
        u["created_at"], u["updated_at"],
    )


_INSERT_USER = (
    "INSERT INTO users(username,password_hash,role,active,org,personal,created_at,updated_at) "
    "VALUES(?,?,?,?,?,?,?,?)"
)
_UPDATE_USER = (
    "UPDATE users SET password_hash=?,role=?,active=?,org=?,personal=?,created_at=?,updated_at=? "
    "WHERE username=?"
)


def _corrupt_error() -> RuntimeError:
    return RuntimeError(
        f"platform.db 损坏（{_db_path()}）：拒绝静默重建以免造出默认密码 admin，请人工修复"
    )


def _open_checked() -> sqlite3.Connection:
    """开 DB；缺失 → 先 bootstrap；损坏 → RuntimeError（绝不删/重建）。"""
    if not _db_path().exists():
        bootstrap()
    conn = None
    try:
        conn = _connect()
        conn.execute("SELECT count(*) FROM users").fetchone()  # 完整性探测
        return conn
    except sqlite3.DatabaseError:
        if conn is not None:
            conn.close()
        raise _corrupt_error() from None


@contextmanager
def _checked_conn():
    """开 DB 并把**查询中途**的 DatabaseError 也翻译成 RuntimeError（契约）。"""
    conn = _open_checked()
    try:
        yield conn
    except sqlite3.DatabaseError:
        raise _corrupt_error() from None
    finally:
        conn.close()


def _db_is_fresh() -> bool:
    """DB 缺失 / 无 users 表 / 空表 → 视为全新（spec）；损坏 → RuntimeError。"""
    if not _db_path().exists():
        return True
    try:
        with closing(_connect()) as conn:
            has = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'"
            ).fetchone()
            if has is None:
                return True
            return conn.execute("SELECT count(*) FROM users").fetchone()[0] == 0
    except sqlite3.DatabaseError:
        raise _corrupt_error() from None


def _load_legacy_users() -> list[dict] | None:
    """读 + 校验旧 users.json；无文件返回 None；损坏 RuntimeError。

    刻意在任何 DB IO 之前调用：sqlite3.connect 会立即建文件，迁移源损坏时
    不能留下空 DB（否则下次启动以为已初始化，永久锁死）。
    """
    legacy = platform_dir() / "users.json"
    if not legacy.exists():
        return None
    try:
        data = json.loads(legacy.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise RuntimeError(
            f"旧 users.json 损坏（{legacy}）：拒绝静默跳过迁移并建默认密码 admin，请人工修复"
        ) from None
    if not isinstance(data, dict) or not isinstance(data.get("users"), list):
        raise RuntimeError(f"旧 users.json 形状非法（{legacy}）：拒绝静默跳过迁移，请人工修复")
    out = []
    seen: set[str] = set()
    for u in data["users"]:
        if not isinstance(u, dict) or not USERNAME_RE.match(u.get("username") or ""):
            raise RuntimeError(f"旧 users.json 含非法用户名记录：{u!r}")
        if u["username"] in seen:
            raise RuntimeError(f"旧 users.json 用户名重复：{u['username']}")
        seen.add(u["username"])
        ph = u.get("password_hash")
        if not isinstance(ph, str) or not ph:
            raise RuntimeError(f"旧 users.json 记录缺 password_hash：{u['username']}")
        if u.get("role", "user") not in ROLES:
            raise RuntimeError(f"旧 users.json 记录 role 非法：{u['username']}")
        for tk in ("created_at", "updated_at"):
            if not isinstance(u.get(tk, 0), (int, float)):
                raise RuntimeError(f"旧 users.json 记录 {tk} 非数值：{u['username']}")
        out.append(u)
    return out


def _migrate_legacy_users(conn: sqlite3.Connection, records: list[dict]) -> int:
    """把已校验的旧记录原样导入（password_hash 绝不重哈希）。

    不提交不改名：调用方在单事务里 commit 后再改名留底。
    """
    for u in records:
        conn.execute(_INSERT_USER, (
            u["username"], u["password_hash"], u.get("role", "user"),
            int(bool(u.get("active", True))),
            json.dumps(u.get("org") or _empty_org(), ensure_ascii=False),
            json.dumps(u.get("personal") or {"preferences": ""}, ensure_ascii=False),
            float(u.get("created_at") or 0), float(u.get("updated_at") or 0),
        ))
    return len(records)


def bootstrap() -> dict:
    """确保 platform.db（全新/空表则迁移旧数据或建 admin）与 secret.key 存在。"""
    with _users_lock:
        created = False
        if _db_is_fresh():
            records = _load_legacy_users()  # 损坏在任何落盘之前抛出
            # 先构造完整 admin 记录（校验失败在任何 DB IO 之前抛出），不留半截 DB
            admin = None if records else _build_user(
                "admin", os.getenv("ADMIN_INITIAL_PASSWORD", "admin123"), role="admin")
            with closing(_connect()) as conn:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=FULL")  # 凭据库：收窄掉电丢提交窗口
                # CREATE TABLE + INSERT 同一事务：崩溃要么全有要么全无，不留空表
                conn.execute("BEGIN IMMEDIATE")
                _init_db(conn)
                if records:
                    _migrate_legacy_users(conn, records)
                else:
                    conn.execute(_INSERT_USER, _user_values(admin))
                    created = True
                conn.commit()
            if records is not None:
                legacy = platform_dir() / "users.json"
                if legacy.exists():
                    os.replace(legacy, legacy.parent / (legacy.name + ".migrated"))
    cookie_secret()
    return {"admin_created": created}


def list_users() -> list[dict]:
    with _users_lock, _checked_conn() as conn:
        return [_row_to_user(r) for r in conn.execute("SELECT * FROM users ORDER BY created_at")]


def get_user(username: str) -> dict | None:
    with _users_lock, _checked_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        return _row_to_user(row) if row else None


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
    with _users_lock, _checked_conn() as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(_INSERT_USER, _user_values(user))
            conn.commit()
        except sqlite3.IntegrityError:
            raise ValueError(f"用户名已存在: {username}") from None
        return dict(user)


def authenticate(username: str, password: str) -> dict | None:
    """active 且密码正确才返回用户；否则 None（不区分原因，防枚举）。"""
    u = get_user(username)
    if u is None or not u.get("active", False):
        return None
    if not verify_password_hash(password, u.get("password_hash") or ""):
        return None
    return u


def _mutate_user(username: str, fn) -> dict:
    """加锁读-改-写单个用户；fn(user) 原地修改。所有写动词共用。"""
    with _users_lock, _checked_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if row is None:
            raise UserNotFound(username)
        u = _row_to_user(row)
        fn(u)
        u["updated_at"] = time.time()
        conn.execute(_UPDATE_USER, (
            u["password_hash"], u["role"], int(u["active"]),
            json.dumps(u["org"], ensure_ascii=False), json.dumps(u["personal"], ensure_ascii=False),
            u["created_at"], u["updated_at"], username,
        ))
        conn.commit()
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
