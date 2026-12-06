# 用户存储迁移 SQLite 设计文档（短）

日期：2026-12-07
状态：已批准（用户拍板「用 SQLite」「可以，开工」）
取代：`2026-12-06-enterprise-context-design.md` §4 存储决策（JSON 文件）中**用户存储**部分；company.json 与 secret.key 仍为文件。

## 意图与为什么

用户要求用户密码存到数据库。现状密码已是 scrypt 加盐哈希（存 users.json），换库不改变安全属性；用户拍板用 SQLite 作为用户存储底座（为后续用户量/并发增长留位，原 spec 注明「用户量上来再换」）。

## 目标 / 非目标 / 反目标

- 目标：用户记录（凭据+组织身份+个人偏好）整体迁入 SQLite；对外动词签名与行为不变；旧数据自动迁移；零新增依赖。
- 非目标：company.json / secret.key / 会话 JSONL 不动；不引入 ORM；不做密码明文→哈希的转换（本来就是哈希）。
- 反目标：凭据与用户档案拆两个存储（双写一致性）；DB 损坏静默重建出默认密码 admin；上层（web_app/auth/前端/CLI）因换底座而改动。

## 约束

- stdlib `sqlite3`，零新增依赖；Python 3.12+。
- 安全语义保持：scrypt 哈希格式 `scrypt$salt$hash` 不变；损坏 fail-closed；仅全新环境 bootstrap admin（`ADMIN_INITIAL_PASSWORD`，默认 admin123）。
- `PLATFORM_DIR` 环境变量语义不变（DB 文件落在该目录）。

## 方案（Approaches）

| 备选 | 取舍 | 结论 |
|---|---|---|
| A. 整个用户表进 SQLite | 用户是一条记录，单存储无一致性问题 | **选 A（用户批准）** |
| B. 仅密码进 SQLite，档案留 JSON | 双写一致性、两套损坏语义 | 否 |
| C. 外部数据库（Postgres 等） | 违背零依赖与 demo 规模 | 否 |

## 设计

- `data/platform/platform.db`，WAL 模式；模块级 `threading.Lock` 串行写；连接按调用开关（`sqlite3.connect` context manager），不持长连接。
- 表：`users(username TEXT PRIMARY KEY, password_hash TEXT NOT NULL, role TEXT NOT NULL, active INTEGER NOT NULL, org TEXT NOT NULL, personal TEXT NOT NULL, created_at REAL, updated_at REAL)`；org/personal 为 JSON 文本（`json.dumps/loads`）。
- `platform_store.py` 对外动词不变：`platform_dir/bootstrap/cookie_secret/hash_password/verify_password_hash/get_company/set_company/list_users/get_user/create_user/authenticate/set_org/set_personal/set_password/set_role/set_active`；异常语义不变（`UserNotFound`/`ValueError`/损坏 `RuntimeError`）。
- 迁移：`bootstrap()`/首次读时若 `platform.db` 不存在且 `users.json` 存在 → 整表导入（含 password_hash 原样），成功后旧文件改名 `users.json.migrated` 留底。users.json 损坏 → 迁移报错，不静默跳过。
- bootstrap admin：仅当 DB 全新（无 users 表/空表且无迁移来源）时创建；`_build_user` 先校验后落盘的原子性保持（单条 INSERT）。
- 损坏语义：`sqlite3.DatabaseError`/打不开 → `RuntimeError`，不删不重建。

## 测试

- `tests/test_platform_store.py` 改写到 SQLite 语义：CRUD/哈希/所有权动词/损坏（破坏 DB 文件字节 → RuntimeError 且文件保留）/迁移（造旧 users.json → 导入 → .migrated 留底）/bootstrap 半截防护。
- 其余 6 个 Python 测试 + JS 测试原样绿（动词未变，fixture 仍设 PLATFORM_DIR 临时目录）。

## 留给 builder

- 连接/锁的具体组织；迁移函数的触发点（bootstrap 内或惰性读时）；测试里旧 users.json 的构造方式。