# 用户存储迁移 SQLite 实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把用户记录（凭据+组织身份+个人偏好）从 users.json 迁入 stdlib sqlite3，对外动词与安全语义不变，旧数据自动迁移。

**Architecture:** 只改 `platform_store.py` 存储底座：`data/platform/platform.db`（WAL），org/personal 存 JSON 文本列；web_app/auth/前端/CLI 零改动。bootstrap 时若 DB 全新且存在旧 users.json 则整表导入并改名留底。

**Tech Stack:** Python 3.12+ stdlib `sqlite3` / `json`；零新增依赖。

**Spec:** `docs/superpowers/specs/2026-12-07-sqlite-user-store-design.md`

## Global Constraints

- 零新增依赖（stdlib sqlite3）；`PLATFORM_DIR` 语义不变。
- 对外动词签名/异常语义**逐字不变**：`platform_dir/bootstrap/cookie_secret/hash_password/verify_password_hash/get_company/set_company/list_users/get_user/create_user/authenticate/set_org/set_personal/set_password/set_role/set_active`；`UserNotFound` / `ValueError` / 损坏 `RuntimeError`。
- scrypt 哈希格式 `scrypt$<salt-hex>$<hash-hex>` 不变（迁移原样搬运 password_hash，绝不重哈希）。
- 损坏 fail-closed：DB 打不开/查询抛 `sqlite3.DatabaseError` → `RuntimeError`，文件保留，**绝不静默重建 admin**；仅全新环境 bootstrap admin（`ADMIN_INITIAL_PASSWORD`，默认 admin123）。
- company.json / secret.key / 会话 JSONL 不动。
- 测试零依赖脚本风格（`python tests/xxx.py`，check() 断言）；临时目录经 `PLATFORM_DIR`。
- Commit 中文 conventional 风格，结尾 `Co-Authored-By: Claude Code <noreply@anthropic.com>`。
- Agent.md 随当次 commit 同步。

## Review Focus

1. **DB 损坏必须 fail-closed**——破坏 platform.db 字节后任何用户读取抛 RuntimeError 且文件保留，不出现默认密码 admin。→ Task 1。
2. **迁移原样保留 password_hash**——旧 users.json 的哈希导入后旧密码直接可认证，无重哈希/明文。→ Task 2。
3. **迁移源损坏不得静默跳过**——旧 users.json 损坏且无 DB → bootstrap 报错，不建默认 admin。→ Task 2。
4. **重复用户名映射不变**——INSERT 主键冲突 → ValueError（API 层 400），无半截写入。→ Task 1。
5. **bootstrap 幂等**——二次 bootstrap 不重建 admin、不重复迁移（.migrated 已存在时不再读旧文件）。→ Task 1/2。

## 文件结构

| 文件 | 动作 | 职责 |
|---|---|---|
| `platform_store.py` | 修改 | 用户存储底座换 SQLite；迁移；company/secret 不动 |
| `tests/test_platform_store.py` | 修改 | 损坏用例改 DB 语义；新增迁移/幂等用例；其余断言不变 |
| `Agent.md` | 修改 | platform_store 行与速查同步 |

---

### Task 1: SQLite 存储底座（动词不变）

**Files:**
- Modify: `platform_store.py`（`_users_path/_read_users/_bootstrap_admin/bootstrap/_find_user/list_users/get_user/create_user/_mutate_user` 及 set_* 的底层读写）
- Test: `tests/test_platform_store.py`

**Interfaces:**
- Consumes: 现有 `_build_user/_validate_org/hash_password/verify_password_hash`（保留不动）。
- Produces: 与现状完全相同的对外动词（见 Global Constraints）；内部新增 `_db_path() -> Path`、`_connect() -> sqlite3.Connection`、`_row_to_user(row) -> dict`、`_init_db(conn)`（建表+WAL）。

- [ ] **Step 1: 改写测试到 SQLite 语义**

`tests/test_platform_store.py` 大部分断言**原样保留**（bootstrap/admin/scrypt/CRUD/非法输入/所有权动词/company/secret/bootstrap 半截防护——动词没变）。只改两处、加一处：

```python
# 改：损坏兜底段——破坏 DB 文件而非 users.json
case("损坏兜底")
(Path(ps.platform_dir()) / "company.json").write_text("{ broken", encoding="utf-8")
check("company 损坏重建为空默认", ps.get_company().get("name", "") == "")
db_path = Path(ps.platform_dir()) / "platform.db"
db_path.write_bytes(b"this is not a sqlite database at all" * 40)
try:
    ps.list_users(); ok = False
except RuntimeError:
    ok = True
check("DB 损坏必须报错（不能静默重建 admin）", ok)
check("损坏的 platform.db 原样保留", db_path.read_bytes().startswith(b"this is not"))
try:
    ps.get_user("admin"); ok = False
except RuntimeError:
    ok = True
check("DB 损坏时 get_user 同样 fail-closed", ok)

# 加：bootstrap 幂等（Review Focus 5）
case("bootstrap 幂等")
# 注意：上一段已破坏 DB，此段用全新临时目录
fresh2 = tempfile.mkdtemp(prefix="platform-idemp-")
os.environ["PLATFORM_DIR"] = fresh2
os.environ["ADMIN_INITIAL_PASSWORD"] = "idem-pass"
check("首次建 admin", ps.bootstrap()["admin_created"] is True)
check("二次不重建", ps.bootstrap()["admin_created"] is False)
check("admin 仍在且可认证", ps.authenticate("admin", "idem-pass") is not None)
check("用户数不翻倍", len(ps.list_users()) == 1)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/python tests/test_platform_store.py`
Expected: FAIL（损坏段：list_users 读的是 users.json 而非 DB，不抛 RuntimeError；幂等段可能因旧实现路径差异失败）

- [ ] **Step 3: 实现 SQLite 底座**

`platform_store.py` 改造（company/secret/hash/_build_user/_validate_org 不动）：

- `import sqlite3`；`_db_path() -> platform_dir() / "platform.db"`。
- `_connect()`：`sqlite3.connect(_db_path(), timeout=10)`；`row_factory = sqlite3.Row`；调用方用 `with closing(...)` 或 context manager 按操作开关。
- `_init_db(conn)`：`PRAGMA journal_mode=WAL`；`CREATE TABLE IF NOT EXISTS users(username TEXT PRIMARY KEY, password_hash TEXT NOT NULL, role TEXT NOT NULL, active INTEGER NOT NULL, org TEXT NOT NULL, personal TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL)`。
- `_row_to_user(row)`：dict(row)，`active=bool(...)`，`org=json.loads(...)`，`personal=json.loads(...)`。
- 读路径（`get_user/list_users/authenticate`）：`_open_checked()` helper——DB 文件不存在 → 调 `bootstrap()` 后重开；`sqlite3.DatabaseError`（含 file is not a database）→ `RuntimeError("platform.db 损坏…拒绝静默重建…")`，不删不重建。
- `create_user`：`_build_user` 先校验；`with _users_lock, _connect() as conn: INSERT`；`sqlite3.IntegrityError → ValueError(f"用户名已存在: {username}")`。org/personal 列存 `json.dumps(..., ensure_ascii=False)`。
- `_mutate_user(username, fn)`：锁内 SELECT → `_row_to_user` → fn(u) → UPDATE 全列 + updated_at；无行 → `UserNotFound`。set_org/set_personal/set_password/set_role/set_active 逻辑不变。
- `bootstrap()`：锁内——DB 不存在 → `_init_db` + （Task 2 迁移钩子）+ 无用户则 `_build_user("admin", …)` 单条 INSERT；返回 `{"admin_created": …}`（迁移来的不算 created）。`cookie_secret()` 照旧。
- 删除 `_users_path/_read_users/_find_user/_bootstrap_admin` 的 JSON 实现（`_atomic_write` 保留给 company）。

- [ ] **Step 4: 跑测试确认通过 + 回归**

Run: `.venv/bin/python tests/test_platform_store.py && .venv/bin/python tests/test_auth.py && .venv/bin/python tests/test_web_sessions.py && .venv/bin/python tests/test_ownership.py && .venv/bin/python tests/test_context_injection.py`
Expected: 全部 `全部通过`（上层动词未变，应原样绿）

- [ ] **Step 5: Commit**

```bash
git add platform_store.py tests/test_platform_store.py
git commit -m "feat(platform): 用户存储底座迁移 SQLite——动词不变/损坏 fail-closed/WAL"
```

---

### Task 2: 旧 users.json 自动迁移

**Files:**
- Modify: `platform_store.py`（bootstrap 内迁移钩子）
- Test: `tests/test_platform_store.py`（追加迁移段）

**Interfaces:**
- Consumes: Task 1 `_init_db/_connect/_db_path`。
- Produces: `_migrate_legacy_users(conn) -> int`（导入条数；无旧文件返回 0）；bootstrap 在 DB 全新时调用；成功后 `users.json` → `users.json.migrated`。

- [ ] **Step 1: 追加失败测试**

```python
case("旧 users.json 自动迁移")
mig = tempfile.mkdtemp(prefix="platform-mig-")
os.environ["PLATFORM_DIR"] = mig
# 造旧格式 users.json（哈希用现成函数，验证原样搬运）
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
    ps.bootstrap(); ok = False
except RuntimeError:
    ok = True
check("旧文件损坏 bootstrap 报错", ok)
check("不静默建默认 admin", ps.get_user("admin") is None)
```

（测试文件头部需 `import json`。）

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/python tests/test_platform_store.py`
Expected: FAIL（迁移段：bootstrap 无视旧 users.json 直接建新 admin）

- [ ] **Step 3: 实现迁移**

`_migrate_legacy_users(conn) -> int`：旧 `users.json` 不存在 → 0；存在 → `json.loads`（损坏/形状非法 → `RuntimeError`，不建 admin）；逐条校验 username 后 INSERT（password_hash/org/personal 原样，org/personal `json.dumps`）；全部成功后 `os.replace(users.json, users.json.migrated)`。bootstrap 在 `_init_db` 后、建 admin 前调用；导入条数 > 0 则跳过建 admin。

- [ ] **Step 4: 跑测试确认通过 + 回归**

Run: `.venv/bin/python tests/test_platform_store.py && .venv/bin/python tests/test_auth.py && .venv/bin/python tests/test_web_sessions.py`
Expected: 全部 `全部通过`

- [ ] **Step 5: Commit**

```bash
git add platform_store.py tests/test_platform_store.py
git commit -m "feat(platform): 旧 users.json 自动迁移 SQLite——哈希原样搬运/损坏报错/留底 .migrated"
```

---

### Task 3: 文档同步 + 全量回归

**Files:**
- Modify: `Agent.md`（platform_store 行、本地运行速查数据目录说明）

- [ ] **Step 1: 更新 Agent.md**

platform_store 行改为：用户存储 `platform.db`（stdlib sqlite3，WAL；org/personal JSON 文本列）；旧 users.json 首次启动自动迁移并改名 `.migrated` 留底；损坏 fail-closed 语义不变；company.json/secret.key 仍为文件。速查段数据目录说明同步。

- [ ] **Step 2: 全量回归**

Run: `for t in tests/test_*.py; do .venv/bin/python "$t" || exit 1; done; node tests/test_plan_steps.js`
Expected: 全部 `全部通过`。

- [ ] **Step 3: Commit**

```bash
git add Agent.md
git commit -m "docs: Agent.md 同步用户存储 SQLite 迁移"
```

---

## Self-Review 记录

- Spec 覆盖：整表迁移/动词不变→T1；迁移留底/哈希原样→T2；fail-closed→T1/T2；零依赖/WAL/锁→T1；文档→T3。
- 类型一致：对外动词与异常逐字沿用现状；`_row_to_user` 输出形状与旧 user dict 一致（active bool、org/personal dict）。
- Review Focus 五条均钉在 T1/T2 测试。
- 比例：计划约为 spec 1.5 倍，主体是测试断言与签名，无实现正文转录。