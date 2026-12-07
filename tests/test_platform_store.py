# Created: 2026-12-06
# Author: gitdotkon
"""platform_store 的零依赖自测：`python tests/test_platform_store.py`

所有用例跑在临时目录里（PLATFORM_DIR 指过去），不碰项目 data/。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ["PLATFORM_DIR"] = tempfile.mkdtemp(prefix="platform-test-")
os.environ["ADMIN_INITIAL_PASSWORD"] = "init-pass-123"

import platform_store as ps  # noqa: E402

FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (f"  <- {detail}" if not cond and detail else ""))
    if not cond:
        FAILURES.append(name)


def case(title: str) -> None:
    print(f"\n[{title}]")


# ------------------------------------------------------------ bootstrap 与 admin
case("bootstrap 与 admin")
info = ps.bootstrap()
check("首次 bootstrap 创建 admin", info["admin_created"] is True)
check("admin 初始密码可认证", ps.authenticate("admin", "init-pass-123") is not None)
check("错密码认证失败", ps.authenticate("admin", "wrong") is None)
check("重复 bootstrap 不再建", ps.bootstrap()["admin_created"] is False)

# ------------------------------------------------------------------ scrypt 哈希
case("scrypt 哈希")
h = ps.hash_password("s3cret")
check("哈希格式自描述", h.startswith("scrypt$") and h.count("$") == 2, h)
check("同密码两次哈希不同（随机 salt）", ps.hash_password("s3cret") != h)
check("哈希校验通过", ps.verify_password_hash("s3cret", h))
check("错密码校验失败", not ps.verify_password_hash("nope", h))
check("篡改存储串校验失败", not ps.verify_password_hash("s3cret", "scrypt$00$00"))

# ------------------------------------------------------- 用户 CRUD 与非法输入
case("用户 CRUD 与非法输入")
u = ps.create_user("alice", "alice-pass", org={"display_name": "张三", "title": "财务经理",
                   "department": "财务部", "permissions": ["查看财务报表", "发起报销"]})
check("org 落进用户", u["org"]["title"] == "财务经理")
for bad in ["ab", "ABC123", "../x", "a b", "", "用户名"]:
    try:
        ps.create_user(bad, "whatever")
        ok = False
    except ValueError:
        ok = True
    check(f"拒绝非法用户名 {bad!r}", ok)
try:
    ps.create_user("alice", "x")
    ok = False
except ValueError:
    ok = True
check("重复用户名拒绝", ok)
try:
    ps.create_user("bob", "")
    ok = False
except ValueError:
    ok = True
check("空密码拒绝", ok)
try:
    ps.create_user("carol", "x", role="superuser")
    ok = False
except ValueError:
    ok = True
check("非法 role 拒绝", ok)
check("拒绝后无半截写入", ps.get_user("bob") is None and ps.get_user("carol") is None)

# ---------------------------------------------------------------- 所有权分离动词
case("所有权分离动词")
ps.set_personal("alice", "报告写简短点；代码用 Python")
check("personal 生效", ps.get_user("alice")["personal"]["preferences"] == "报告写简短点；代码用 Python")
ps.set_org("alice", title="财务总监")
check("set_org 只动 org", ps.get_user("alice")["org"]["title"] == "财务总监"
      and ps.get_user("alice")["personal"]["preferences"] == "报告写简短点；代码用 Python")
ps.set_password("alice", "new-pass")
check("改密后新密码可认证", ps.authenticate("alice", "new-pass") is not None)
check("改密后旧密码失效", ps.authenticate("alice", "alice-pass") is None)
ps.set_active("alice", False)
check("停用后认证失败", ps.authenticate("alice", "new-pass") is None)
check("停用不删除（get 仍在）", ps.get_user("alice") is not None)
ps.set_active("alice", True)
ps.set_role("alice", "admin")
check("role 可改", ps.get_user("alice")["role"] == "admin")
try:
    ps.set_org("ghost", title="x")
    ok = False
except ps.UserNotFound:
    ok = True
check("不存在用户报 UserNotFound", ok)

# --------------------------------------------------------------------- company
case("company")
check("空公司默认值", ps.get_company().get("name", "") == "")
ps.set_company(name="示例科技有限公司", industry="软件/互联网", glossary="黑话→解释")
check("company 读写", ps.get_company()["name"] == "示例科技有限公司")
check("updated_at 已写", ps.get_company()["updated_at"] > 0)

# --------------------------------------------------------------- secret 持久化
case("secret 持久化")
s1 = ps.cookie_secret()
check("secret 是 bytes 且够长", isinstance(s1, bytes) and len(s1) >= 32)
check("secret 稳定", ps.cookie_secret() == s1)
mode = (Path(ps.platform_dir()) / "secret.key").stat().st_mode & 0o777
check("secret.key 权限 0600", mode == 0o600, oct(mode))

# ------------------------------------------------------------------ 损坏兜底
case("损坏兜底")
(Path(ps.platform_dir()) / "company.json").write_text("{ broken", encoding="utf-8")
check("company 损坏重建为空默认", ps.get_company().get("name", "") == "")
db_path = Path(ps.platform_dir()) / "platform.db"
db_path.write_bytes(b"this is not a sqlite database at all" * 40)
try:
    ps.list_users()
    ok = False
except RuntimeError:
    ok = True
check("DB 损坏必须报错（不能静默重建 admin）", ok)
check("损坏的 platform.db 原样保留", db_path.read_bytes().startswith(b"this is not"))
try:
    ps.get_user("admin")
    ok = False
except RuntimeError:
    ok = True
check("DB 损坏时 get_user 同样 fail-closed", ok)

# ------------------------------------------- bootstrap 失败不留半截存储
case("bootstrap 失败不留半截存储")
fresh = tempfile.mkdtemp(prefix="platform-bootstrap-")
os.environ["PLATFORM_DIR"] = fresh
os.environ["ADMIN_INITIAL_PASSWORD"] = ""
try:
    ps.bootstrap()
    ok = False
except ValueError:
    ok = True
check("空初始密码 bootstrap 报错", ok)
check("不留半截 DB（否则永久锁死）", not (Path(fresh) / "platform.db").exists())
os.environ["ADMIN_INITIAL_PASSWORD"] = "recover-pass"
check("修正后重试成功", ps.bootstrap()["admin_created"] is True)
check("恢复后 admin 可用", ps.authenticate("admin", "recover-pass") is not None)

# ------------------------------------------------------------- bootstrap 幂等
case("bootstrap 幂等")
fresh2 = tempfile.mkdtemp(prefix="platform-idemp-")
os.environ["PLATFORM_DIR"] = fresh2
os.environ["ADMIN_INITIAL_PASSWORD"] = "idem-pass"
check("首次建 admin", ps.bootstrap()["admin_created"] is True)
check("二次不重建", ps.bootstrap()["admin_created"] is False)
check("admin 仍在且可认证", ps.authenticate("admin", "idem-pass") is not None)
check("用户数不翻倍", len(ps.list_users()) == 1)

# ------------------------------------------------------- 旧 users.json 自动迁移
case("旧 users.json 自动迁移")
mig = tempfile.mkdtemp(prefix="platform-mig-")
os.environ["PLATFORM_DIR"] = mig
legacy = {"version": 1, "users": [
    {"username": "admin", "password_hash": ps.hash_password("old-admin-pw"), "role": "admin",
     "active": True, "org": {"display_name": "", "title": "", "department": "", "permissions": []},
     "personal": {"preferences": ""}, "created_at": 1.0, "updated_at": 1.0},
    {"username": "alice", "password_hash": ps.hash_password("old-alice-pw"), "role": "user",
     "active": True, "org": {"display_name": "张三", "title": "财务经理", "department": "财务部",
                             "permissions": ["查看财务报表"]},
     "personal": {"preferences": "旧偏好"}, "created_at": 1.0, "updated_at": 1.0},
]}
(Path(mig) / "users.json").write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
info = ps.bootstrap()
check("迁移不新建 admin", info["admin_created"] is False)
check("旧密码原样可认证（无重哈希）", ps.authenticate("admin", "old-admin-pw") is not None)
check("alice 旧密码可认证", ps.authenticate("alice", "old-alice-pw") is not None)
check("org/personal 完整迁入", ps.get_user("alice")["org"]["title"] == "财务经理"
      and ps.get_user("alice")["personal"]["preferences"] == "旧偏好")
check("旧文件改名留底", (Path(mig) / "users.json.migrated").exists()
      and not (Path(mig) / "users.json").exists())
check("二次 bootstrap 不重复迁移", ps.bootstrap()["admin_created"] is False)
check("用户数不变", len(ps.list_users()) == 2)

case("迁移源损坏不得静默跳过")
bad = tempfile.mkdtemp(prefix="platform-migbad-")
os.environ["PLATFORM_DIR"] = bad
(Path(bad) / "users.json").write_text("{ broken", encoding="utf-8")
try:
    ps.bootstrap()
    ok = False
except RuntimeError:
    ok = True
check("旧文件损坏 bootstrap 报错", ok)
check("不静默建默认 admin（DB 根本没建）", not (Path(bad) / "platform.db").exists())

# --------------------------------------------- 空表/半截 DB 恢复（终审 C1）
case("空表 DB 恢复")
import sqlite3 as _sqlite3  # noqa: E402

half = tempfile.mkdtemp(prefix="platform-half-")
os.environ["PLATFORM_DIR"] = half
os.environ["ADMIN_INITIAL_PASSWORD"] = "recover2-pass"
# 模拟 _init_db 提交后、INSERT 前崩溃的残留：有表无用户
_c = _sqlite3.connect(str(Path(half) / "platform.db"))
_c.execute("CREATE TABLE users(username TEXT PRIMARY KEY, password_hash TEXT NOT NULL, "
           "role TEXT NOT NULL, active INTEGER NOT NULL, org TEXT NOT NULL, personal TEXT NOT NULL, "
           "created_at REAL NOT NULL, updated_at REAL NOT NULL)")
_c.commit()
_c.close()
check("空表 bootstrap 重建 admin", ps.bootstrap()["admin_created"] is True)
check("恢复后 admin 可用", ps.authenticate("admin", "recover2-pass") is not None)

case("畸形迁移源记录（终审 I1）")


def _legacy_rec(**over):
    rec = {"username": "admin", "password_hash": ps.hash_password("legacy-pw"), "role": "admin",
           "active": True, "org": {"display_name": "", "title": "", "department": "", "permissions": []},
           "personal": {"preferences": ""}, "created_at": 1.0, "updated_at": 1.0}
    rec.update(over)
    return rec


for label, records in [
    ("缺 password_hash", [{k: v for k, v in _legacy_rec().items() if k != "password_hash"}]),
    ("时间戳非数值", [_legacy_rec(created_at="not-a-number")]),
    ("重复用户名", [_legacy_rec(), _legacy_rec()]),
    ("非法 role", [_legacy_rec(role="superuser")]),
]:
    d = tempfile.mkdtemp(prefix="platform-badrec-")
    os.environ["PLATFORM_DIR"] = d
    (Path(d) / "users.json").write_text(json.dumps({"version": 1, "users": records}, ensure_ascii=False), encoding="utf-8")
    try:
        ps.bootstrap()
        ok = False
    except RuntimeError:
        ok = True
    check(f"{label} → RuntimeError", ok)
    check(f"{label} 不留半截 DB", not (Path(d) / "platform.db").exists())

# --------------------------------------------- 查询中途损坏也须 RuntimeError（终审 I2）
case("查询中途损坏 fail-closed")
ovf = tempfile.mkdtemp(prefix="platform-ovf-")
os.environ["PLATFORM_DIR"] = ovf
os.environ["ADMIN_INITIAL_PASSWORD"] = "ovf-pass"
ps.bootstrap()
ps.create_user("biguser", "big-pw")
ps.set_personal("biguser", "x" * 200_000)  # 撑出 overflow 页
dbp = Path(ovf) / "platform.db"
raw = bytearray(dbp.read_bytes())
idx = raw.find(b"x" * 100)
check("找到 overflow 数据区", idx > 0)
raw[idx + 50] ^= 0xFF  # 破坏 overflow 页（count(*) 探测读不到这里）
dbp.write_bytes(raw)
try:
    ps.get_user("biguser")
    ok = False
except RuntimeError:
    ok = True
check("查询中途损坏抛 RuntimeError 而非 sqlite3 异常", ok)

print("\n" + ("全部通过" if not FAILURES else f"{len(FAILURES)} 条失败: {FAILURES}"))
sys.exit(1 if FAILURES else 0)
