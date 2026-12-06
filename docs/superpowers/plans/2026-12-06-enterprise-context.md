# 企业级 Context + 用户登录 实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 给平台加本地账号登录、三层 context（企业/组织身份/个人偏好）统一注入管道、会话归属与 admin 只读豁免、本地模式危险命令硬拦截。

**Architecture:** 新增 `platform_store.py`（data/platform/ 唯一文件 IO）、`auth.py`（HMAC 签名 Cookie + FastAPI 依赖）、`context.py`（纯函数拼块）、`policy.py`（execute 包装钩子）；`session_store` meta 加 owner；`web_app` 全 API 过认证 + 归属校验；前端单文件加登录层/个人中心/管理后台。每次 run 按会话 owner 重建 context 注入系统提示词，不落 JSONL。

**Tech Stack:** Python 3.12+ / FastAPI / 标准库 hashlib.scrypt + hmac + secrets（零新增依赖）；前端原生 JS 单文件。

**Spec:** `docs/superpowers/specs/2026-12-06-enterprise-context-design.md`（实现前必读，尤其是 §6 数据模型、§7 注入文案、§9 归属规则）

## Global Constraints

- 零新增依赖：哈希/签名/随机数只用标准库（`hashlib` / `hmac` / `secrets`）。
- 存储哲学："文件只当存储用，不当数据库用"——JSON 文件 + 原子写（tmp + `os.replace`）+ `threading.Lock`，单一模块独占文件 IO（仿 `session_store.py`）。
- 前端保持单文件 `static/index.html`：原生 JS、BEM `c-` 前缀类名、颜色只走 `:root --c-*` 变量（Apple 浅色风），不引入框架/CDN。
- 沙箱 / 本地降级两种模式都必须继续工作。
- **测试风格以项目实际为准**：零依赖脚本 `python tests/xxx.py`（`check(name, cond, detail)` 断言 + 失败退出码非 0），不用 pytest——spec §12 写 pytest 是笔误，项目无 pytest 依赖（见 Agent.md「零依赖自测」）。新测试文件沿用 spec 的命名。
- 测试数据一律写临时目录：`SESSIONS_DIR` / `PLATFORM_DIR` / `LOCAL_WORKSPACE_DIR` 环境变量在 import 被测模块**之前**设置。
- 精确值（逐字来自 spec）：
  - username 正则 `^[a-z0-9_-]{3,32}$`；会话 id 正则沿用 `SID_RE = ^[a-z0-9]{4,32}$`。
  - scrypt 参数 `n=2**14, r=8, p=1`；哈希格式 `scrypt$<salt-hex>$<hash-hex>`。
  - Cookie 名 `aio_session`；HMAC-SHA256；有效期 7 天；`HttpOnly` + `SameSite=Lax`。
  - 初始管理员 `admin`，初始密码取 `ADMIN_INITIAL_PASSWORD`，默认 `admin123`。
  - `PLATFORM_DIR` 默认 `./data/platform`；secret 文件 `secret.key` 权限 0600。
  - 停用用户 `active=false`，不做硬删除；`update_session` 允许字段**不加 owner**。
  - 旧会话（meta 无 owner）一律视为 `admin`，不写迁移脚本。
- Agent.md 维护约定：文档改动随当次 commit 一起提交（Task 13 收口）。
- Commit 风格沿用现有历史（中文 conventional commit），消息结尾加：
  `Co-Authored-By: Claude Code <noreply@anthropic.com>`
- 已知取舍（spec 明示，不要"修复"）：改密不吊销旧令牌；所有用户共享一个沙箱容器与截图画面；个人偏好原文注入（透明无隐藏记忆）。

## Review Focus

spec 隐含、最容易咬到真实用户的五类输入/失效模式（每条已落到对应任务的测试）：

1. **畸形/篡改/过期 Cookie 必须干净地 401，而不是 500**——非法 base64、改签名、过期、secret 轮换后旧令牌。→ Task 2 `test_auth.py`。
2. **users.json 损坏不能静默重建出默认密码 admin**（等于认证绕过）——损坏必须报错保留原文件；只有"文件缺失"才 bootstrap。→ Task 1 `test_platform_store.py`。
3. **文件路径穿越与跨根访问**——`../`、工作区外绝对路径、伪装 sid 形状目录，两种模式都要 400/403。→ Task 8 `test_ownership.py` 文件段。
4. **所有权不变式**——admin 不能在他人会话 run/stop/stream/PATCH/DELETE；admin 不能改任何人的 personal；用户不能改自己的 org/role/active；`run.owner == session.owner` 恒成立。→ Task 6/7。
5. **非法/重复用户名与空密码**——大写、路径字符、过短、重复创建都要 400/ValueError，且不产生半截写入。→ Task 1 + Task 6。

## 文件结构

| 文件 | 动作 | 职责 |
|---|---|---|
| `platform_store.py` | 新建 | data/platform/ 唯一 IO：company.json / users.json / secret.key；账号动词 + scrypt |
| `auth.py` | 新建 | 令牌签名/解析、Cookie 读写、`current_user` / `require_admin` 依赖 |
| `context.py` | 新建 | 纯函数 `build_context_block(user, company)`（独立文件：不拖 deepagents 重依赖，可单测） |
| `policy.py` | 新建 | `check_execute` 黑名单 + `wrap_backend` execute 代理 |
| `agent_core.py` | 修改 | `{CONTEXT}` 插槽；`build_system_prompt` / `create_agent` 加 `context_block`；`open_backend` 加 `user` 并包装 policy |
| `session_store.py` | 修改 | meta 加 owner；create/list 加 owner 参数；读时兜底 admin |
| `web_app.py` | 修改 | 认证/管理 API；全 API 挂依赖；归属校验；run 注入 |
| `main.py` | 修改 | CLI 身份（默认 admin，`CLI_USER` 可换）+ context 注入 |
| `static/index.html` | 修改 | 登录层、apiFetch、用户区、个人中心、管理后台 |
| `tests/test_platform_store.py` 等 5 个 | 新建 | 见各任务 |
| `tests/test_web_sessions.py` / `tests/stub_server.py` | 修改 | 登录 fixture + 假对象签名跟进 |
| `Agent.md` / `README.md` | 修改 | Task 13 文档同步 |

实现顺序即任务编号；Task 6 起浏览器 UI 暂时不可用（API 全部 401），Task 10 恢复——测试全程保持绿。

---

### Task 1: platform_store.py — 平台存储层

**Files:**
- Create: `platform_store.py`
- Test: `tests/test_platform_store.py`

**Interfaces:**
- Consumes: 无（仅标准库）。
- Produces（后续任务全部按这些签名调用）:
  - `platform_dir() -> Path`（env `PLATFORM_DIR`，默认 `./data/platform`，自动 mkdir）
  - `bootstrap() -> dict` → `{"admin_created": bool}`；确保 users.json（缺失则建 admin）与 secret.key 存在
  - `cookie_secret() -> bytes`（32 随机字节，持久化 secret.key，0600）
  - `hash_password(password: str) -> str` / `verify_password_hash(password: str, stored: str) -> bool`
  - `get_company() -> dict` / `set_company(**fields) -> dict`（允许 name/industry/glossary/policies/extra，全 str）
  - `list_users() -> list[dict]` / `get_user(username: str) -> dict | None`
  - `create_user(username: str, password: str, *, role: str = "user", org: dict | None = None) -> dict`
  - `authenticate(username: str, password: str) -> dict | None`（active 且密码正确才返回）
  - `set_org(username: str, **fields) -> dict`（display_name/title/department/permissions）
  - `set_personal(username: str, preferences: str) -> dict`
  - `set_password(username: str, new_password: str) -> dict` / `set_role(username: str, role: str) -> dict` / `set_active(username: str, active: bool) -> dict`
  - 异常：`UserNotFound(Exception)`；非法 username/重复/非法 role/空密码 → `ValueError`；users.json 损坏 → `RuntimeError`
  - user dict 形状（spec §6 users.json 逐字段）：`username / password_hash / role / active / org{display_name,title,department,permissions[]} / personal{preferences} / created_at / updated_at`

- [ ] **Step 1: 写失败测试** `tests/test_platform_store.py`

零依赖脚本风格（头部照抄 `tests/test_session_store.py` 的 sys.path/check/case 骨架），`PLATFORM_DIR` 指向临时目录。用例与断言：

```python
os.environ["PLATFORM_DIR"] = tempfile.mkdtemp(prefix="platform-test-")
os.environ["ADMIN_INITIAL_PASSWORD"] = "init-pass-123"
import platform_store as ps

# bootstrap 与 admin
info = ps.bootstrap()
check("首次 bootstrap 创建 admin", info["admin_created"] is True)
check("admin 初始密码可认证", ps.authenticate("admin", "init-pass-123") is not None)
check("错密码认证失败", ps.authenticate("admin", "wrong") is None)
check("重复 bootstrap 不再建", ps.bootstrap()["admin_created"] is False)

# scrypt 哈希
h = ps.hash_password("s3cret")
check("哈希格式自描述", h.startswith("scrypt$") and h.count("$") == 2, h)
check("同密码两次哈希不同（随机 salt）", ps.hash_password("s3cret") != h)
check("哈希校验通过", ps.verify_password_hash("s3cret", h))
check("错密码校验失败", not ps.verify_password_hash("nope", h))
check("篡改存储串校验失败", not ps.verify_password_hash("s3cret", "scrypt$00$00"))

# 用户 CRUD 与非法输入（Review Focus 5）
u = ps.create_user("alice", "alice-pass", org={"display_name": "张三", "title": "财务经理",
                   "department": "财务部", "permissions": ["查看财务报表", "发起报销"]})
check("org 落进用户", u["org"]["title"] == "财务经理")
for bad in ["ab", "ABC123", "../x", "a b", "", "用户名"]:
    try: ps.create_user(bad, "whatever"); ok = False
    except ValueError: ok = True
    check(f"拒绝非法用户名 {bad!r}", ok)
try: ps.create_user("alice", "x"); ok = False
except ValueError: ok = True
check("重复用户名拒绝", ok)
try: ps.create_user("bob", ""); ok = False
except ValueError: ok = True
check("空密码拒绝", ok)
try: ps.create_user("carol", "x", role="superuser"); ok = False
except ValueError: ok = True
check("非法 role 拒绝", ok)
check("拒绝后无半截写入", ps.get_user("bob") is None and ps.get_user("carol") is None)

# 所有权分离动词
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
ps.set_active("alice", True); ps.set_role("alice", "admin")
check("role 可改", ps.get_user("alice")["role"] == "admin")
try: ps.set_org("ghost", title="x"); ok = False
except ps.UserNotFound: ok = True
check("不存在用户报 UserNotFound", ok)

# company
check("空公司默认值", ps.get_company().get("name", "") == "")
ps.set_company(name="示例科技有限公司", industry="软件/互联网", glossary="黑话→解释")
check("company 读写", ps.get_company()["name"] == "示例科技有限公司")
check("updated_at 已写", ps.get_company()["updated_at"] > 0)

# secret 持久化
s1 = ps.cookie_secret()
check("secret 是 bytes 且够长", isinstance(s1, bytes) and len(s1) >= 32)
check("secret 稳定", ps.cookie_secret() == s1)
mode = (Path(ps.platform_dir()) / "secret.key").stat().st_mode & 0o777
check("secret.key 权限 0600", mode == 0o600, oct(mode))

# 损坏兜底（Review Focus 2）
(Path(ps.platform_dir()) / "company.json").write_text("{ broken", encoding="utf-8")
check("company 损坏重建为空默认", ps.get_company().get("name", "") == "")
users_path = Path(ps.platform_dir()) / "users.json"
users_path.write_text("{ broken", encoding="utf-8")
try: ps.list_users(); ok = False
except RuntimeError: ok = True
check("users 损坏必须报错（不能静默重建 admin）", ok)
check("损坏的 users.json 原样保留", users_path.read_text(encoding="utf-8") == "{ broken")
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/python tests/test_platform_store.py`
Expected: FAIL（`ModuleNotFoundError: platform_store`）

- [ ] **Step 3: 实现 `platform_store.py`**

模块骨架照 `session_store.py`：模块级 `_users_lock` / `_company_lock`，`_atomic_write(path, data)`（tmp + `os.replace`，`json.dumps(ensure_ascii=False, indent=2)`）。要点：

- `_read_users()`：文件缺失 → 调 `_bootstrap_admin()`；JSON 损坏/形状非法 → `raise RuntimeError("users.json 损坏…")`，**绝不重建**（Review Focus 2：静默重建 = 默认密码 admin 认证绕过）。
- `_bootstrap_admin()`：`create_user("admin", os.getenv("ADMIN_INITIAL_PASSWORD", "admin123"), role="admin")`。`bootstrap()` 另确保 `cookie_secret()` 存在，返回 `{"admin_created": …}`。
- scrypt：`hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)`；salt `secrets.token_bytes(16)`；校验用 `hmac.compare_digest`。
- `create_user` 校验顺序：username 正则 → 密码非空 → role ∈ {"user","admin"} → 重名；org 缺省补 `{"display_name":"","title":"","department":"","permissions":[]}`，permissions 必须 list[str]（否则 ValueError）。
- `set_org` 只接受四个 org 字段且只更新传入项；`set_personal` 只写 `personal.preferences`——两个动词物理分离（spec 反目标：所有权混淆）。
- `cookie_secret()`：缺失则 `secrets.token_bytes(32)` 写文件，`os.chmod(path, 0o600)`。
- 所有写动词更新 `updated_at = time.time()`；返回 `dict(user)` 副本。

- [ ] **Step 4: 跑测试确认通过**

Run: `.venv/bin/python tests/test_platform_store.py`
Expected: `全部通过`，退出码 0

- [ ] **Step 5: Commit**

```bash
git add platform_store.py tests/test_platform_store.py
git commit -m "feat(platform): 平台存储层——公司属性/本地账号/scrypt 哈希/secret 持久化"
```

---

### Task 2: auth.py — 签名 Cookie 与认证依赖

**Files:**
- Create: `auth.py`
- Test: `tests/test_auth.py`

**Interfaces:**
- Consumes: Task 1 `platform_store.cookie_secret() / get_user(username)`。
- Produces:
  - `COOKIE_NAME = "aio_session"`；`TOKEN_TTL = 7 * 24 * 3600`
  - `make_token(username: str, *, now: float | None = None) -> str`
  - `parse_token(token: str, *, now: float | None = None) -> str | None`（任何非法输入返回 None，不抛异常）
  - `set_login_cookie(response: Response, username: str) -> None` / `clear_login_cookie(response: Response) -> None`
  - `current_user(request: Request) -> dict`（FastAPI 依赖；无/坏/过期令牌、用户不存在或停用 → `HTTPException(401)`）
  - `require_admin(request: Request) -> dict`（依赖 current_user；非 admin → `HTTPException(403)`）

- [ ] **Step 1: 写失败测试** `tests/test_auth.py`

```python
os.environ["PLATFORM_DIR"] = tempfile.mkdtemp(prefix="auth-test-")
import platform_store as ps, auth
ps.bootstrap()
ps.create_user("alice", "alice-pass")

# 令牌往返与攻击面（Review Focus 1）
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

# 依赖行为：迷你 FastAPI app（不碰 web_app）
from fastapi import FastAPI, Depends
from fastapi.testclient import TestClient
mini = FastAPI()
@mini.get("/me")
def me(user: dict = Depends(auth.current_user)): return {"username": user["username"]}
@mini.get("/admin")
def adm(user: dict = Depends(auth.require_admin)): return {"ok": True}
c = TestClient(mini)
check("无 Cookie 401", c.get("/me").status_code == 401)
resp = c.get("/me"); # 先登录拿 Cookie
from fastapi.responses import JSONResponse
@mini.post("/login")
def login():
    r = JSONResponse({"ok": True}); auth.set_login_cookie(r, "alice"); return r
c.post("/login")
check("带 Cookie 200", c.get("/me").json()["username"] == "alice")
check("非 admin 访问 admin 路由 403", c.get("/admin").status_code == 403)
ps.set_active("alice", False)
check("停用立即生效（每请求查 users）", c.get("/me").status_code == 401)
ps.set_active("alice", True); ps.set_role("alice", "admin")
check("admin 通行", c.get("/admin").status_code == 200)
# Cookie 属性
r = c.post("/login")
sc = r.headers.get("set-cookie", "")
check("Cookie 名正确", auth.COOKIE_NAME + "=" in sc, sc)
check("HttpOnly", "httponly" in sc.lower(), sc)
check("SameSite=Lax", "samesite=lax" in sc.lower(), sc)
auth.clear_login_cookie(r)  # 不抛即可；Max-Age=0 在 web 层测
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/python tests/test_auth.py`
Expected: FAIL（`ModuleNotFoundError: auth`）

- [ ] **Step 3: 实现 `auth.py`**

- 令牌格式：`payload = f"{username}|{int(expiry)}"`；`sig = hmac.new(secret, payload.encode(), hashlib.sha256).hexdigest()`；cookie 值 = `base64.urlsafe_b64encode(f"{payload}|{sig}".encode()).decode()`。
- `parse_token`：整体 try/except（binascii.Error/ValueError/UnicodeDecodeError 全捕获）→ 解出恰好 3 段 → `hmac.compare_digest` 验签 → `expiry > now` → 返回 username；任何一步失败返回 None。
- `set_login_cookie`：`response.set_cookie(COOKIE_NAME, make_token(username), max_age=TOKEN_TTL, httponly=True, samesite="lax", path="/")`；clear 用 `delete_cookie`（同名同 path）。
- `current_user`：`request.cookies.get(COOKIE_NAME)` → parse → `platform_store.get_user` → 不存在或 `not active` → 401（detail 统一「未登录或会话已失效」）；返回 user dict。
- `require_admin`：`user = current_user(request)`；`role != "admin"` → 403。

- [ ] **Step 4: 跑测试确认通过**

Run: `.venv/bin/python tests/test_auth.py`
Expected: `全部通过`

- [ ] **Step 5: Commit**

```bash
git add auth.py tests/test_auth.py
git commit -m "feat(auth): HMAC 签名 Cookie 令牌 + current_user/require_admin 依赖"
```

---

### Task 3: context.py + 系统提示词 {CONTEXT} 插槽

**Files:**
- Create: `context.py`
- Modify: `agent_core.py`（`_SYSTEM_PROMPT` 第 31-34 行区域、`build_system_prompt` 173-183、`create_agent` 356-369）
- Test: `tests/test_context_injection.py`（本任务只写纯函数部分；run/CLI 注入在 Task 9 补进同一文件）

**Interfaces:**
- Consumes: Task 1 的 user/company dict 形状。
- Produces:
  - `context.build_context_block(user: dict | None, company: dict | None) -> str`（纯函数，无 IO）
  - `agent_core.build_system_prompt(working_dir, *, sandbox_mode=True, plan_mode=True, context_block: str = "") -> str`
  - `agent_core.create_agent(backend, *, plan_mode: bool = True, context_block: str = "")`

- [ ] **Step 1: 写失败测试** `tests/test_context_injection.py`

```python
from context import build_context_block
from agent_core import build_system_prompt
COMPANY = {"name": "示例科技有限公司", "industry": "软件/互联网",
           "glossary": "黑话→解释", "policies": "报销需发票", "extra": ""}
USER = {"username": "alice", "org": {"display_name": "张三", "title": "财务经理",
        "department": "财务部", "permissions": ["查看财务报表", "发起报销"]},
        "personal": {"preferences": "报告写简短点；代码用 Python"}}

block = build_context_block(USER, COMPANY)
check("企业段标题", "## 企业上下文（平台注入，无需向用户询问这些事实）" in block)
check("公司行", "公司：示例科技有限公司（软件/互联网）" in block)
check("用户段", "## 当前用户" in block and "alice（张三）｜财务部｜财务经理" in block)
check("权限清单顿号连接", "权限清单：查看财务报表、发起报销" in block)
check("权限约束文案（spec 逐字）",
      "权限约束：以上清单之外的操作不要主动执行；用户要求越权操作时，说明权限不足并建议联系管理员，不要尝试绕过。" in block)
check("个人偏好段", "## 用户个人偏好（平台级，对该用户的所有智能体生效）" in block
      and "报告写简短点；代码用 Python" in block)
check("空公司整段省略", "企业上下文" not in build_context_block(USER, {}))
check("user=None 省略用户段", "当前用户" not in build_context_block(None, COMPANY))
check("空偏好省略个人段", "个人偏好" not in build_context_block({"username": "a", "org": {}, "personal": {"preferences": ""}}, None))
check("全空返回空串", build_context_block(None, None) == "")
check("空 industry 不带括号", "公司：示例科技有限公司\n" in build_context_block(None, {"name": "示例科技有限公司"}) + "\n")

# 提示词插槽
p = build_system_prompt("/home/gem", context_block=block)
check("context 进提示词", block in p)
check("位置在角色描述后、执行协议前",
      p.index("market research analyst") < p.index(block) < p.index("## 执行协议"))
p0 = build_system_prompt("/home/gem")
check("不传 context 与旧行为一致（无占位符残留）", "{CONTEXT}" not in p0)
check("不传时无企业段", "企业上下文" not in p0)
check("无 context 残留占位", "{CONTEXT}" not in p)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/python tests/test_context_injection.py`
Expected: FAIL（`ModuleNotFoundError: context`）

- [ ] **Step 3: 实现**

`context.py` 纯函数，输出文案**逐字**按 spec §7（上面测试已钉死关键行）。拼装规则：

- 企业段：company 任一字段非空才输出；`公司：{name}（{industry}）`（industry 空则不带括号；name 空则整行省略）；`内部术语：` / `规章制度：` / `其他：` 行各自非空才输出。
- 用户段：user 非 None 才输出；`{username}（{display_name}）｜{department}｜{title}`——display_name 空不带括号，department/title 空项跳过（非空项用 ｜ 连接）；permissions 非空才输出清单行；权限约束文案恒在用户段内。
- 个人段：preferences 非空才输出，原文照拼。
- 段间 `\n\n`，整体 strip，全空返回 `""`。

`agent_core.py`：`_SYSTEM_PROMPT` 在 `Write files there.` 与 `{PROTOCOL}` 之间插入 `{CONTEXT}` 占位（前后空行随模板）；`build_system_prompt` 加 keyword-only `context_block: str = ""`，空时把 `"{CONTEXT}\n\n"` 整体替换为 `""`（避免留空段），非空时替换占位；`create_agent` 加同参并透传。不传时输出与现状逐字节一致。

- [ ] **Step 4: 跑测试确认通过 + 回归**

Run: `.venv/bin/python tests/test_context_injection.py && .venv/bin/python tests/test_session_store.py && .venv/bin/python tests/test_web_sessions.py`
Expected: 三个都 `全部通过`（后两个验证 CLI/旧路径兼容）

- [ ] **Step 5: Commit**

```bash
git add context.py agent_core.py tests/test_context_injection.py
git commit -m "feat(context): 三层 context 纯函数拼块 + 系统提示词 {CONTEXT} 插槽"
```

---

### Task 4: session_store 会话归属

**Files:**
- Modify: `session_store.py`（`create_session` 195-215、`list_sessions` 173-186、`get_session` 189-192、`_session_from_file` 87-123）
- Test: `tests/test_session_store.py`（追加用例段）

**Interfaces:**
- Consumes: 无新增。
- Produces:
  - `create_session(title: str = "", *, plan_mode: bool = True, owner: str = "admin") -> dict`（meta 含 `owner`）
  - `list_sessions(include_closed: bool = False, *, owner: str | None = None) -> list[dict]`（owner 非 None 时按**生效 owner** 过滤）
  - `get_session` / `list_sessions` 返回的 meta 恒含 `owner`（缺失兜底 `"admin"`）
  - `update_session` 允许字段不变（owner 不可改）

- [ ] **Step 1: 在 `tests/test_session_store.py` 末尾（删除用例段之前）追加失败测试**

```python
case("会话归属 owner")
sa = ss.create_session(owner="alice")["id"]
sb = ss.create_session(owner="bob")["id"]
check("owner 落进 meta", ss.get_session(sa)["owner"] == "alice")
check("按 owner 过滤", [x["id"] for x in ss.list_sessions(owner="alice")] == [sa])
check("默认 owner 是 admin", ss.create_session()["owner"] == "admin")
ss.update_session(sa, owner="bob")
check("update 改不动 owner（防提权）", ss.get_session(sa)["owner"] == "alice")
# 旧数据兜底：手工抹掉 index 里的 owner
idx = json.loads((Path(tmp) / "index.json").read_text(encoding="utf-8"))
for s in idx["sessions"]:
    if s["id"] == sa: s.pop("owner", None)
(Path(tmp) / "index.json").write_text(json.dumps(idx), encoding="utf-8")
check("无 owner 旧会话视为 admin", ss.get_session(sa)["owner"] == "admin")
check("过滤时旧会话归 admin", any(x["id"] == sa for x in ss.list_sessions(owner="admin")))
# index 整个损坏 → 从 jsonl 重建也补 owner
(Path(tmp) / "index.json").write_text("{ broken", encoding="utf-8")
check("重建后 owner 兜底 admin", ss.get_session(sa)["owner"] == "admin")
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/python tests/test_session_store.py`
Expected: FAIL（`create_session() got an unexpected keyword argument 'owner'`）

- [ ] **Step 3: 实现**

- `create_session` 加 `owner: str = "admin"`，meta 写入 `"owner": owner`。
- 加私有 `_owner(meta: dict) -> str`：`meta.get("owner") or "admin"`。
- `get_session` / `list_sessions` 返回副本时 `item["owner"] = _owner(item)`；`list_sessions(owner=…)` 用生效 owner 比较过滤。
- `_session_from_file` 的 meta 模板加 `"owner": "admin"`。
- `update_session` 的 allowed 集合**不动**。

- [ ] **Step 4: 跑测试确认通过**

Run: `.venv/bin/python tests/test_session_store.py && .venv/bin/python tests/test_web_sessions.py`
Expected: 都 `全部通过`

- [ ] **Step 5: Commit**

```bash
git add session_store.py tests/test_session_store.py
git commit -m "feat(session): 会话 meta 加 owner——按归属过滤、旧数据兜底 admin、归属不可改"
```

---

### Task 5: policy.py — 硬拦截钩子

**Files:**
- Create: `policy.py`
- Modify: `agent_core.py`（`open_backend` 294-330：两个 return 点包装）
- Test: `tests/test_policy.py`

**Interfaces:**
- Consumes: `deepagents.backends.protocol.ExecuteResponse`（已有依赖）。
- Produces:
  - `policy.check_execute(user: dict | None, command: str, mode: str, *, working_dir: str = "") -> str | None`（返回拒绝原因或 None；比 spec 签名多一个 keyword-only `working_dir`，用于判断 rm -rf 目标是否在工作区外——spec §13 留给 builder 的决策）
  - `policy.wrap_backend(backend, user: dict | None)`：返回代理对象，`execute` 先过钩子，其余属性/方法（mode/working_dir/close/ls_info…）全透传
  - `agent_core.open_backend(client=None, session_id=None, *, user: dict | None = None)`：两种模式的返回值都经 `wrap_backend`

- [ ] **Step 1: 写失败测试** `tests/test_policy.py`

```python
import policy
from agent_core import open_backend
U = {"username": "alice", "role": "user", "org": {"permissions": []}}
WD = tempfile.mkdtemp(prefix="policy-wd-")

check("沙箱模式全放行", policy.check_execute(U, "rm -rf /", "sandbox") is None)
check("本地 ls 放行", policy.check_execute(U, "ls -la", "local", working_dir=WD) is None)
check("本地 rm -rf / 拦截", policy.check_execute(U, "rm -rf /", "local", working_dir=WD) is not None)
check("本地 rm -rf 工作区外绝对路径拦截", policy.check_execute(U, "rm -rf /tmp/x", "local", working_dir=WD) is not None)
check("本地 rm -rf ../ 越界拦截", policy.check_execute(U, "rm -rf ../outside", "local", working_dir=WD) is not None)
check("本地 rm -rf 工作区内放行", policy.check_execute(U, "rm -rf ./sub", "local", working_dir=WD) is None)
check("本地 rm -rf 工作区内绝对路径放行", policy.check_execute(U, f"rm -rf {WD}/sub", "local", working_dir=WD) is None)
check("普通 rm（无 -rf）放行", policy.check_execute(U, "rm file.txt", "local", working_dir=WD) is None)
check("mkfs 拦截", policy.check_execute(U, "mkfs.ext4 /dev/sda1", "local", working_dir=WD) is not None)
check("dd 写设备拦截", policy.check_execute(U, "dd if=/dev/zero of=/dev/sda", "local", working_dir=WD) is not None)
check("dd 写普通文件放行", policy.check_execute(U, "dd if=/dev/zero of=./img bs=1M count=1", "local", working_dir=WD) is None)
check("user=None 也过钩子", policy.check_execute(None, "mkfs /dev/sda", "local", working_dir=WD) is not None)

# 代理包装
class _Inner:
    mode = "local"; working_dir = WD
    def __init__(self): self.calls = []
    def execute(self, command, *, timeout=None):
        self.calls.append(command)
        from deepagents.backends.protocol import ExecuteResponse
        return ExecuteResponse(output="ran", exit_code=0)
    def close(self): self.closed = True
inner = _Inner(); wrapped = policy.wrap_backend(inner, U)
r = wrapped.execute("rm -rf /")
check("拦截以工具结果返回", r.exit_code == 1 and "平台策略拦截" in r.output, r.output)
check("拦截不触达内层", inner.calls == [])
check("安全命令透传", wrapped.execute("ls").output == "ran" and inner.calls == ["ls"])
check("属性透传", wrapped.mode == "local" and wrapped.working_dir == WD)
wrapped.close(); check("close 透传", inner.closed)

# open_backend 本地路径已包装（LOCAL_WORKSPACE_DIR 指临时目录）
os.environ["LOCAL_WORKSPACE_DIR"] = WD
import agent_core
agent_core.sandbox_reachable = lambda url=None, force=False: False
b = open_backend(user=U)
check("open_backend 本地返回已包装", b.execute("rm -rf /").exit_code == 1)
check("open_backend 不传 user 也包装", open_backend().execute("mkfs /dev/sda").exit_code == 1)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/python tests/test_policy.py`
Expected: FAIL（`ModuleNotFoundError: policy`）

- [ ] **Step 3: 实现**

`policy.py`：

- `check_execute`：`mode == "sandbox"` 直接 None。本地三条规则（刻意小，spec §8）：
  1. mkfs：`re.search(r"(?:^|[;&|]\s*)mkfs(?:\.\w+)?\b", command)`；
  2. dd 写设备：`re.search(r"\bdd\b[^;&|]*\bof=/dev/", command)`；
  3. rm -rf 越界：`shlex.split(command, posix=True)`（解析失败则放行——宁漏勿误杀，黑名单不是沙箱）找 `rm`  token，旗标同时含 r 与 f（`-rf`/`-fr`/`-r -f` 均算）时，每个非旗标操作数按 `working_dir` 解析（相对路径 join working_dir），`os.path.realpath` 后不在 working_dir  realpath 子树内 → 拒绝。
- 拒绝原因文案（钉死）：`"本地模式禁止 rm -rf 指向工作区之外的路径"` / `"本地模式禁止 mkfs 类命令"` / `"本地模式禁止 dd 写入 /dev/ 设备"`。
- `wrap_backend` 返回 `_PolicyBackend` 实例：`__getattr__` 委托内层；`execute(self, command, **kwargs)` 先 `check_execute(self._user, command, inner.mode, working_dir=getattr(inner, "working_dir", ""))`，拒绝时返回 `ExecuteResponse(output="平台策略拦截：" + reason, exit_code=1)`，否则透传。
- 已知边界（写进模块 docstring）：内层继承方法（如 grep_raw）内部自调 execute 不过代理——v1 只拦直接 execute，黑名单本就刻意小。
- `open_backend`：加 keyword-only `user=None`；两个 return 点改为 `return wrap_backend(backend, user)`（mkdir 兜底在包装前执行，不受影响）。

- [ ] **Step 4: 跑测试确认通过 + 回归**

Run: `.venv/bin/python tests/test_policy.py && .venv/bin/python tests/test_web_sessions.py`
Expected: 都 `全部通过`

- [ ] **Step 5: Commit**

```bash
git add policy.py agent_core.py tests/test_policy.py
git commit -m "feat(policy): 本地模式危险命令硬拦截钩子——execute 代理包装，沙箱全放行"
```

---

### Task 6: web_app 认证/管理 API + 全站挂认证

**Files:**
- Modify: `web_app.py`（imports、lifespan 75-92、全部现有端点加依赖、新增 auth/me/admin 端点）
- Modify: `tests/test_web_sessions.py`（登录 fixture）、`tests/stub_server.py`（PLATFORM_DIR 隔离 + 凭据提示）
- Test: `tests/test_web_sessions.py`（追加认证段；归属测试在 Task 7 独立文件）

**Interfaces:**
- Consumes: Task 1 全部动词、Task 2 `current_user / require_admin / set_login_cookie / clear_login_cookie / COOKIE_NAME`。
- Produces（Task 7/8/9/前端依赖的路由与形状）:
  - `POST /api/auth/login` `{username, password}` → 200 `{"user": {username, role, org, personal}}` + Set-Cookie；失败 401 detail「用户名或密码错误」（不存在/停用/错密码同一文案，防枚举）
  - `POST /api/auth/logout` → `{"ok": true}` + 清 Cookie（**不挂认证**，过期令牌也能登出）
  - `GET /api/auth/me` → `{username, role, org, personal, company}`
  - `POST /api/auth/password` `{old_password, new_password}` → `{"ok": true}`；旧密码错 400
  - `GET /api/me/personal` → `{"preferences": str}`；`PUT /api/me/personal` `{preferences}` → `{"personal": {...}}`（仅本人）
  - `GET /api/admin/users` → `{"users": [...]}`（**剥 password_hash**）；`POST /api/admin/users` `{username, password, role?, org?}` → `{"user": {...}}`（ValueError → 400）
  - `PATCH /api/admin/users/{u}` `{org?, role?, active?, password?}` → `{"user": {...}}`（模型不含 personal 字段——admin 禁改个人偏好；UserNotFound → 404）
  - `GET /api/admin/company` → company dict；`PUT /api/admin/company`（五字段皆可选 str）→ `{"company": {...}}`
  - 除 login/logout/`GET /` 外**所有** `/api/*`（含 `/api/config`、`/api/screenshot`）挂 `current_user`
  - lifespan 调 `platform_store.bootstrap()`，`admin_created` 为 True 时打印醒目警告（初始密码来自 ADMIN_INITIAL_PASSWORD/默认 admin123，提示尽快改密）
  - 所有返回 user 的地方一律剥 `password_hash`（helper `_public_user(u: dict) -> dict`）

- [ ] **Step 1: 给 `tests/test_web_sessions.py` 加登录 fixture 并追加失败测试**

头部 env 段追加（import web_app 之前）：

```python
os.environ["PLATFORM_DIR"] = tempfile.mkdtemp(prefix="web-platform-")
os.environ["ADMIN_INITIAL_PASSWORD"] = "test-admin-pass"
```

`with TestClient(web_app.app) as client:` 之后第一件事：

```python
login = client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass"})
check("admin 登录 200", login.status_code == 200, login.text)
check("登录返回无 password_hash", "password_hash" not in login.text)
```

文件末尾追加认证段（新 case）：

```python
# 未登录全站 401（Review Focus：认证覆盖面）
anon = TestClient(web_app.app)  # 独立 client，无 Cookie；不进 with 也行（lifespan 已跑过）
for url in ["/api/config", "/api/sessions", "/api/runs", "/api/screenshot"]:
    check(f"未登录 {url} 401", anon.get(url).status_code == 401)
check("未登录发 run 401", anon.post("/api/runs", json={"message": "x", "session_id": sid}).status_code == 401)
check("错密码 401", anon.post("/api/auth/login", json={"username": "admin", "password": "no"}).status_code == 401)
check("不存在用户同一文案", anon.post("/api/auth/login", json={"username": "ghost", "password": "x"}).json()["detail"] == "用户名或密码错误")

# me / personal / password
me = client.get("/api/auth/me").json()
check("me 形状", set(me) == {"username", "role", "org", "personal", "company"}, str(list(me)))
check("PUT personal 生效", client.put("/api/me/personal", json={"preferences": "简短报告"}).status_code == 200)
check("GET personal 读回", client.get("/api/me/personal").json()["preferences"] == "简短报告")
check("错旧密码改密 400", client.post("/api/auth/password", json={"old_password": "no", "new_password": "x"}).status_code == 400)
check("改密 200", client.post("/api/auth/password", json={"old_password": "test-admin-pass", "new_password": "admin-new-pass"}).status_code == 200)
check("新密码可登录", anon.post("/api/auth/login", json={"username": "admin", "password": "admin-new-pass"}).status_code == 200)
check("改密不吊销旧令牌（spec 明示取舍）", client.get("/api/auth/me").status_code == 200)

# admin 用户管理
r = client.post("/api/admin/users", json={"username": "alice", "password": "alice-pass",
    "org": {"display_name": "张三", "title": "财务经理", "department": "财务部", "permissions": ["查看财务报表"]}})
check("建用户 200", r.status_code == 200, r.text)
check("重复建用户 400", client.post("/api/admin/users", json={"username": "alice", "password": "x"}).status_code == 400)
check("非法用户名 400", client.post("/api/admin/users", json={"username": "BAD!", "password": "x"}).status_code == 400)
users = client.get("/api/admin/users").json()["users"]
check("用户列表剥 password_hash", all("password_hash" not in u for u in users))
check("PATCH org 生效", client.patch("/api/admin/users/alice", json={"org": {"title": "财务总监"}}).json()["user"]["org"]["title"] == "财务总监")
check("PATCH 停用生效", client.patch("/api/admin/users/alice", json={"active": False}).json()["user"]["active"] is False)
check("停用用户登录 401", anon.post("/api/auth/login", json={"username": "alice", "password": "alice-pass"}).status_code == 401)
client.patch("/api/admin/users/alice", json={"active": True, "password": "alice-new"})
check("重置密码后可登录", anon.post("/api/auth/login", json={"username": "alice", "password": "alice-new"}).status_code == 200)
check("PATCH 未知用户 404", client.patch("/api/admin/users/ghost", json={"active": True}).status_code == 404)
check("PATCH 塞 personal 被忽略（admin 禁改）",
      client.patch("/api/admin/users/alice", json={"personal": {"preferences": "黑客注入"}}).json()["user"]["personal"]["preferences"] != "黑客注入")

# 非 admin 越权（Review Focus 4）
alice = TestClient(web_app.app)
alice.post("/api/auth/login", json={"username": "alice", "password": "alice-new"})
check("非 admin 列用户 403", alice.get("/api/admin/users").status_code == 403)
check("非 admin 建用户 403", alice.post("/api/admin/users", json={"username": "bob2", "password": "x"}).status_code == 403)
check("非 admin 改公司 403", alice.put("/api/admin/company", json={"name": "x"}).status_code == 403)
check("非 admin 读公司属性 403", alice.get("/api/admin/company").status_code == 403)
check("用户可写自己的 personal", alice.put("/api/me/personal", json={"preferences": "我的偏好"}).status_code == 200)

# company
check("PUT company 生效", client.put("/api/admin/company", json={"name": "示例科技有限公司", "industry": "软件/互联网"}).json()["company"]["name"] == "示例科技有限公司")
check("me 带 company", client.get("/api/auth/me").json()["company"]["name"] == "示例科技有限公司")

# 登出与重启不掉线
cookie_val = client.cookies.get(auth.COOKIE_NAME)
check("登出 200", client.post("/api/auth/logout").status_code == 200)
check("登出后 401", client.get("/api/auth/me").status_code == 401)
client.cookies.set(auth.COOKIE_NAME, cookie_val)
check("令牌重启后仍有效（secret 持久化）", client.get("/api/auth/me").status_code == 200)
client.post("/api/auth/login", json={"username": "admin", "password": "admin-new-pass"})  # 恢复后续用例的登录态
```

注意：追加段放在现有用例**之后**（现有用例依赖 admin 登录态；改密用例之后要重新登录恢复）。文件顶部 import 补 `import auth`。

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/python tests/test_web_sessions.py`
Expected: FAIL（login 404 / 未登录用例拿到 200）

- [ ] **Step 3: 实现 web_app 认证层**

- imports：`from fastapi import Depends, Request, Response`；`import auth, platform_store`；`from auth import current_user, require_admin`。
- lifespan 开头：`info = await asyncio.to_thread(platform_store.bootstrap)`；`admin_created` 时 print 醒目警告（含「默认密码 admin123 / ADMIN_INITIAL_PASSWORD，请立即修改」）。
- Pydantic 模型：`LoginRequest{username:str, password:str}`、`PasswordChange{old_password:str, new_password:str}`、`PersonalUpdate{preferences:str}`、`UserCreate{username:str, password:str, role:str="user", org:dict|None=None}`、`UserPatch{org:dict|None=None, role:str|None=None, active:bool|None=None, password:str|None=None}`、`CompanyUpdate{name/industry/glossary/policies/extra: str|None=None}`。
- 新端点按 Interfaces 形状实现；store 调用一律 `asyncio.to_thread`；`ValueError → HTTPException(400, str(exc))`、`UserNotFound → 404`。login 用 `platform_store.authenticate`，成功 `set_login_cookie`。
- 现有端点全部加 `user: dict = Depends(current_user)`（本任务先只挂认证，归属校验 Task 7 做）；`/api/auth/logout` 与 `GET /` 除外。
- `_public_user(u)`：`{k: v for k, v in u.items() if k != "password_hash"}`。

同步改 `tests/stub_server.py`：env 段加 `os.environ["PLATFORM_DIR"] = tempfile.mkdtemp(prefix="stub-platform-")`；启动 print 里加一行登录提示（admin / ADMIN_INITIAL_PASSWORD 或 admin123）。

- [ ] **Step 4: 跑测试确认通过 + 回归**

Run: `.venv/bin/python tests/test_web_sessions.py && .venv/bin/python tests/test_session_store.py && .venv/bin/python tests/test_auth.py`
Expected: 全部 `全部通过`

- [ ] **Step 5: Commit**

```bash
git add web_app.py tests/test_web_sessions.py tests/stub_server.py
git commit -m "feat(auth): 登录/个人中心/管理后台 API + 全站挂认证（未登录 401）"
```

---

### Task 7: 会话/Run 归属与 admin 只读豁免

**Files:**
- Modify: `web_app.py`（`_require_session` 197-204、`_Run` 119-146、sessions/runs 端点）
- Test: `tests/test_ownership.py`（新建；文件 API 段 Task 8 追加）

**Interfaces:**
- Consumes: Task 4 `store_list(owner=…)` / `store_create(owner=…)`；Task 6 认证依赖。
- Produces:
  - `async _require_session(sid: str, user: dict, *, write: bool = False) -> dict`：
    - owner == user.username → 放行；
    - owner 不符且 user 是 admin 且 `write=False` → 放行（只读豁免）；
    - owner 不符且 admin `write=True` → **403** detail「admin 对他人会话只读」；
    - owner 不符且非 admin → **404**（不泄露存在性）。
  - `_Run` 加 `owner` slot 与构造参数（keyword-only `owner: str`）；`POST /api/runs` 里 `run.owner = meta["owner"]`（write 校验保证 == 当前用户）——不变式 `run.owner == session.owner`。
  - `GET /api/sessions`：默认只返回本人会话；admin 可 `?all=true` 看全部（非 admin 传 all=true 静默忽略）。
  - `POST /api/runs`、`PATCH/DELETE /api/sessions/{sid}` 用 `write=True`；`GET /api/sessions/{sid}` 用默认只读。
  - `GET /api/runs/{id}/stream`、`POST /api/runs/{id}/stop`：`run.owner != user.username` → 404（**admin 无豁免**，spec 明示不能打断/续流他人 run）。
  - `GET /api/runs`：只列 `r.owner == user.username` 的 run。
  - `POST /api/sessions`：`store_create(..., owner=user.username)`。

- [ ] **Step 1: 写失败测试** `tests/test_ownership.py`

骨架照 `test_web_sessions.py`（假 backend/假 agent/SESSIONS_DIR+PLATFORM_DIR 临时目录、`web_app.sandbox_reachable = lambda: False`）。fixture：bootstrap 后 admin 登录，经 `POST /api/admin/users` 建 alice/bob（密码各自），三个 TestClient 各自登录。

```python
# 会话归属
sa = alice.post("/api/sessions", json={"title": "alice 的会话"}).json()["session"]["id"]
check("会话 owner 是创建者", alice.get(f"/api/sessions/{sa}").json()["session"]["owner"] == "alice")
check("bob 列表看不到 alice 会话", all(s["id"] != sa for s in bob.get("/api/sessions").json()["sessions"]))
check("bob 读 alice 会话 404", bob.get(f"/api/sessions/{sa}").status_code == 404)
check("bob 改 alice 会话 404", bob.patch(f"/api/sessions/{sa}", json={"title": "x"}).status_code == 404)
check("bob 删 alice 会话 404", bob.delete(f"/api/sessions/{sa}").status_code == 404)
check("bob 在 alice 会话发 run 404", bob.post("/api/runs", json={"message": "x", "session_id": sa}).status_code == 404)
check("admin 默认列表也不含他人会话", all(s["id"] != sa for s in admin.get("/api/sessions").json()["sessions"]))
check("admin all=true 看全部", any(s["id"] == sa for s in admin.get("/api/sessions?all=true").json()["sessions"]))
check("非 admin all=true 被忽略", all(s["id"] != sa for s in alice.get("/api/sessions?all=true").json()["sessions"] if s["owner"] != "alice"))

# admin 只读豁免（Review Focus 4）
check("admin 可看他人会话", admin.get(f"/api/sessions/{sa}").status_code == 200)
check("admin 不能在他人会话发 run（403）", admin.post("/api/runs", json={"message": "x", "session_id": sa}).status_code == 403)
check("admin 不能改他人会话（403）", admin.patch(f"/api/sessions/{sa}", json={"title": "x"}).status_code == 403)
check("admin 不能删他人会话（403）", admin.delete(f"/api/sessions/{sa}").status_code == 403)

# run 归属与不变式
rid = alice.post("/api/runs", json={"message": "调研任务", "session_id": sa}).json()["run_id"]
check("alice 能流自己的 run", stream_body(alice, f"/api/runs/{rid}/stream").count("event: end") == 1)
check("bob 流他人 run 404", bob.get(f"/api/runs/{rid}/stream").status_code == 404)
check("admin 流他人 run 404（无豁免）", admin.get(f"/api/runs/{rid}/stream").status_code == 404)
check("bob 停他人 run 404", bob.post(f"/api/runs/{rid}/stop").status_code == 404)
check("admin 停他人 run 404（无豁免）", admin.post(f"/api/runs/{rid}/stop").status_code == 404)
check("run 列表只含本人", all(r["session_id"] == sa for r in alice.get("/api/runs").json()["runs"]))
check("admin run 列表为空（没跑过自己的）", admin.get("/api/runs").json()["runs"] == [])
wait_done(alice, rid)
check("run.owner == session.owner 不变式", web_app.RUNS[rid].owner == "alice")

# 旧会话归 admin
legacy = ss.create_session()["id"]  # 不传 owner → admin
check("旧会话 admin 可读", admin.get(f"/api/sessions/{legacy}").status_code == 200)
check("旧会话 alice 404", alice.get(f"/api/sessions/{legacy}").status_code == 404)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/python tests/test_ownership.py`
Expected: FAIL（bob 读 alice 会话拿到 200）

- [ ] **Step 3: 实现**

按 Interfaces 逐条改 web_app：`_require_session` 加 user/write 参数与三分支判定；所有调用点传 user（GET 只读、PATCH/DELETE/runs write=True）；`_Run.__slots__` 与 `__init__` 加 owner；stream/stop/list_runs 加 owner 校验；list_sessions_api 加 `all: bool = False` 查询参数与 owner 过滤；create_session_api 传 owner。

- [ ] **Step 4: 跑测试确认通过 + 回归**

Run: `.venv/bin/python tests/test_ownership.py && .venv/bin/python tests/test_web_sessions.py`
Expected: 都 `全部通过`

- [ ] **Step 5: Commit**

```bash
git add web_app.py tests/test_ownership.py
git commit -m "feat(ownership): 会话/run 归属校验 + admin 只读豁免（run.owner==session.owner 不变式）"
```

---

### Task 8: 文件 API 三层归属兜底

**Files:**
- Modify: `web_app.py`（`/api/files` 544-614、`/api/file` 617-643、`/api/open` 646-690）
- Test: `tests/test_ownership.py`（追加文件段）

**Interfaces:**
- Consumes: Task 7 认证后的 user dict；`session_store.get_session` / `valid_session_id`。
- Produces:
  - `async _check_file_access(path: str, user: dict) -> None`：
    1. 根校验：local 模式 `Path(path).resolve()` 必须在 `local_workspace()` 子树内；sandbox 模式 path 必须 == `/home/gem` 或以 `/home/gem/` 开头——违反 → **400**；
    2. 取根下第一层路径段 seg：`valid_session_id(seg)` 为真时——会话存在 → owner 或 admin 放行，否则 **403**；会话不存在（孤儿目录）→ 仅 admin，否则 **403**；
    3. seg 非 sid 形状（根目录散文件）→ 所有登录用户放行。
  - `/api/files`、`/api/file`、`/api/open` 三个端点两种模式都先过 `_check_file_access`（local 原有根校验保留，被 helper 统一覆盖）。
  - `/api/files` 根目录列表（target == 工作区根）：非 admin 隐藏**孤儿 sid 目录**（第 2 类）；他人会话目录按 spec 仍可见但进入时 403。
  - `open_backend` 根目录兜底行为不变。

- [ ] **Step 1: 在 `tests/test_ownership.py` 追加失败测试**

local 模式段（`LOCAL_WORKSPACE_DIR` 指临时目录，fixture 已设 sandbox_reachable=False）：

```python
case("文件三层兜底（local 模式）")
ROOT = Path(os.environ["LOCAL_WORKSPACE_DIR"])
# 第 1 类：alice 现存会话子目录
(ROOT / sa).mkdir(parents=True, exist_ok=True)
(ROOT / sa / "report.md").write_text("alice 的报告", encoding="utf-8")
check("本人读自己会话产物 200", alice.get("/api/file", params={"path": str(ROOT / sa / "report.md")}).status_code == 200)
check("bob 读他人会话产物 403", bob.get("/api/file", params={"path": str(ROOT / sa / "report.md")}).status_code == 403)
check("admin 读他人会话产物 200（只读豁免）", admin.get("/api/file", params={"path": str(ROOT / sa / "report.md")}).status_code == 200)
check("bob 列他人会话目录 403", bob.get("/api/files", params={"path": str(ROOT / sa)}).status_code == 403)
check("bob 带 session_id 列他人目录 403", bob.get("/api/files", params={"session_id": sa}).status_code == 403)
check("bob open 他人产物 403", bob.post("/api/open", json={"path": str(ROOT / sa / "report.md")}).status_code == 403)
# 第 2 类：孤儿 sid 目录（会话已删）
orphan = ss.create_session(owner="alice")["id"]
(ROOT / orphan).mkdir(parents=True, exist_ok=True)
(ROOT / orphan / "left.md").write_text("遗留", encoding="utf-8")
ss.delete_session(orphan)
check("孤儿目录仅 admin 可读", admin.get("/api/file", params={"path": str(ROOT / orphan / "left.md")}).status_code == 200)
check("孤儿目录 alice 也 403（会话已不存在）", alice.get("/api/file", params={"path": str(ROOT / orphan / "left.md")}).status_code == 403)
# 第 3 类：根目录散文件
(ROOT / "shared.md").write_text("散文件", encoding="utf-8")
for name, c in [("alice", alice), ("bob", bob), ("admin", admin)]:
    check(f"根散文件 {name} 可读", c.get("/api/file", params={"path": str(ROOT / "shared.md")}).status_code == 200)
# 根列表隐藏孤儿目录
names_bob = [f["name"] for f in bob.get("/api/files", params={"path": str(ROOT)}).json()["files"]]
check("非 admin 根列表隐藏孤儿目录", orphan not in names_bob, str(names_bob))
names_admin = [f["name"] for f in admin.get("/api/files", params={"path": str(ROOT)}).json()["files"]]
check("admin 根列表可见孤儿目录", orphan in names_admin)
# 路径穿越（Review Focus 3）
check("../ 穿越 400", alice.get("/api/file", params={"path": str(ROOT / ".." / "outside.txt")}).status_code == 400)
check("工作区外绝对路径 400", alice.get("/api/file", params={"path": "/etc/passwd"}).status_code == 400)
check("open 穿越 400", alice.post("/api/open", json={"path": str(ROOT / ".." / "x")}).status_code == 400)
```

sandbox 模式段（`web_app.sandbox_reachable = lambda: True`，`web_app.app.state.client` 换假 client：`.file.read_file(file=…, start_line=…, end_line=…)` 返回 `SimpleNamespace(data=SimpleNamespace(content="沙箱内容"))`，`.file.list_path` 返回空 files；测完恢复）：

```python
check("sandbox 根外路径 400", alice.get("/api/file", params={"path": "/etc/passwd"}).status_code == 400)
check("sandbox 他人会话目录 403", bob.get("/api/file", params={"path": f"/home/gem/{sa}/report.md"}).status_code == 403)
check("sandbox 本人会话 200", alice.get("/api/file", params={"path": f"/home/gem/{sa}/report.md"}).status_code == 200)
check("sandbox 根散文件全员可读", bob.get("/api/file", params={"path": "/home/gem/shared.md"}).status_code == 200)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/python tests/test_ownership.py`
Expected: FAIL（bob 读 alice 产物拿到 200）

- [ ] **Step 3: 实现**

`_check_file_access` 按 Interfaces 三步；`store_get` 走 `asyncio.to_thread`。三个端点在各自模式分支的根校验处统一先调 helper（local 分支原 `is_relative_to` 校验可保留也可由 helper 覆盖，行为以测试为准）。根列表过滤：local `_ls_local` 与 sandbox `_ls` 的结果在 `target == 根` 且非 admin 时，剔掉 `is_dir and valid_session_id(name) and store_get(name) is None` 的项。

- [ ] **Step 4: 跑测试确认通过 + 回归**

Run: `.venv/bin/python tests/test_ownership.py && .venv/bin/python tests/test_web_sessions.py`
Expected: 都 `全部通过`

- [ ] **Step 5: Commit**

```bash
git add web_app.py tests/test_ownership.py
git commit -m "feat(files): 文件 API 三层归属兜底——会话子目录/孤儿目录仅 admin/根散文件全员"
```

---

### Task 9: run 注入管道 + CLI 身份

**Files:**
- Modify: `web_app.py`（`_execute_run` 275-339）、`main.py`
- Modify: `tests/test_web_sessions.py` / `tests/stub_server.py`（假 create_agent/open_backend 签名跟进）
- Test: `tests/test_context_injection.py`（追加 run/CLI 段）

**Interfaces:**
- Consumes: Task 3 `build_context_block` / `create_agent(context_block=…)`；Task 5 `open_backend(user=…)`；Task 1 `get_user/get_company`；Task 7 `run.owner`。
- Produces:
  - `_execute_run`：每次 run 按 `run.owner` 取 user + company → `build_context_block` → `create_agent(backend, plan_mode=…, context_block=block)`；backend 经 `open_backend(client, run.session_id, user=user)` 包装。**每次 run 重建，无缓存**；context 不落 JSONL。
  - `main.load_cli_user() -> dict`：`platform_store.bootstrap()` 后按 `CLI_USER`（默认 `admin`）取用户；不存在 → print 错误 + `sys.exit(1)`。
  - CLI `main()`：`open_backend(user=user)` + `create_agent(backend, context_block=build_context_block(user, get_company()))`。

- [ ] **Step 1: 追加失败测试到 `tests/test_context_injection.py`**

run 注入段（假 agent 骨架照 test_web_sessions：临时 SESSIONS_DIR/PLATFORM_DIR，admin 登录，建 alice 并录 org/personal，设 company）：

```python
captured = {}
def fake_create_agent(backend, *, plan_mode, context_block=""):
    captured["block"] = context_block
    captured["backend"] = backend
    return _FakeAgent()
web_app.create_agent = fake_create_agent
# alice 会话发 run，等 done 后：
check("run 注入企业 context", "示例科技有限公司" in captured["block"])
check("run 注入组织身份", "财务经理" in captured["block"])
check("run 注入个人偏好", "报告写简短点" in captured["block"])
raw = (Path(SESSIONS_TMP) / f"{sid}.jsonl").read_text(encoding="utf-8")
check("企业 context 不落 JSONL", "示例科技有限公司" not in raw)
check("个人偏好不落 JSONL", "报告写简短点" not in raw)
# admin 改 company 后下一次 run 即生效（无缓存）
ps.set_company(name="改名后的公司")
# 再发一个 run：
check("改 company 下一 run 即生效", "改名后的公司" in captured["block"])
# backend 已过 policy 钩子（local 模式）
check("run 的 backend 带硬拦截", captured["backend"].execute("rm -rf /").exit_code == 1)

# CLI 身份
import main
check("CLI 默认 admin", main.load_cli_user()["username"] == "admin")
os.environ["CLI_USER"] = "alice"
check("CLI_USER 指定用户", main.load_cli_user()["username"] == "alice")
os.environ["CLI_USER"] = "ghost"
try: main.load_cli_user(); ok = False
except SystemExit: ok = True
check("CLI_USER 不存在报错退出", ok)
del os.environ["CLI_USER"]
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/python tests/test_context_injection.py`
Expected: FAIL（`fake_create_agent` 收不到 context_block / `main.load_cli_user` 不存在）

- [ ] **Step 3: 实现**

- `_execute_run`：在 `open_backend` 调用前 `user = await asyncio.to_thread(platform_store.get_user, run.owner)`、`company = await asyncio.to_thread(platform_store.get_company)`；`open_backend` 传 `user=user`（to_thread 支持 kwargs）；`create_agent` 传 `context_block=build_context_block(user, company)`。
- `main.py`：加 `load_cli_user()`；`main()` 里 backend/agent 构造按 Interfaces 改。
- **同步跟进假对象签名**（否则现有测试 TypeError）：`tests/test_web_sessions.py` 与 `tests/stub_server.py` 的 `create_agent` lambda 改为 `lambda backend, *, plan_mode, context_block="": …`，`open_backend` lambda 改为 `lambda client=None, session_id=None, *, user=None: …`。

- [ ] **Step 4: 跑全部测试确认通过**

Run: `.venv/bin/python tests/test_context_injection.py && .venv/bin/python tests/test_web_sessions.py && .venv/bin/python tests/test_ownership.py && .venv/bin/python tests/test_session_store.py && .venv/bin/python tests/test_platform_store.py && .venv/bin/python tests/test_auth.py && .venv/bin/python tests/test_policy.py`
Expected: 全部 `全部通过`

- [ ] **Step 5: Commit**

```bash
git add web_app.py main.py tests/test_context_injection.py tests/test_web_sessions.py tests/stub_server.py
git commit -m "feat(context): 每次 run 按会话 owner 注入三层 context + CLI 身份（CLI_USER）"
```

---

### Task 10: 前端——登录层 + apiFetch + 顶栏用户区

**Files:**
- Modify: `static/index.html`（CSS 段、header 645-654、IIFE 启动段 760-787 / 1580-1585、全部 fetch 调用点）

**Interfaces:**
- Consumes: Task 6 auth API（login/logout/me）。
- Produces（Task 11/12 挂菜单与弹窗的基础）:
  - `apiFetch(url, opts)`：包装 fetch，401 → `showLogin()` 并 throw；除登录请求与启动 me 探测外全部 fetch 调用点换用它
  - `showLogin()` / `hideLogin()`、`setUser(me)`（存 `let ME = null`，渲染顶栏）、`boot()`（原 CONFIG_READY + loadSessions 启动链整体移入，只跑一次）
  - DOM：`#loginOverlay`（`.c-login` 全屏遮罩）内 `#loginForm / #loginUser / #loginPass / #loginError`；顶栏 `#userBtn`（用户名+职位）与 `#userMenu` 下拉（`#menuPersonal` / `#menuAdmin`（仅 admin 显示）/ `#menuLogout`）
  - 页面加载：`fetch("/api/auth/me")` → ok 则 `setUser + boot()`，401 则 `showLogin()`；登录成功 → `hideLogin + setUser + boot()`；登出 → `POST /api/auth/logout` 后 `location.reload()`

- [ ] **Step 1: 实现前确认现状基线**

Run: `.venv/bin/python tests/stub_server.py`（后台）+ 浏览器开 `http://127.0.0.1:7861`
Expected: 页面弹登录遮罩前会先看到旧 UI 一闪（当前未登录全 401）——记录基线，改完对比。

- [ ] **Step 2: 实现**

- CSS：`.c-login`（fixed 全屏、`--c-bg` 半透明 + backdrop blur、居中 `.c-login__card` 大圆角微阴影）、`.c-usermenu`（顶栏右侧胶囊按钮 + 绝对定位下拉卡）、`.c-modal`（Task 11/12 复用的遮罩+卡片基类）。全部走 `--c-*` 令牌，BEM `c-` 前缀。
- HTML：header 内 viewswitch 之后加用户区；body 末尾加登录遮罩（初始 hidden，由启动探测决定）。
- JS：`apiFetch` 统一 401 处理；把现有 `CONFIG_READY` 常量改为 `let CONFIG_READY` 并将 769-787 的 fetch 链与 1581-1585 的启动链包进 `boot()`（加 `booted` 守卫）；文件里所有业务 `fetch(` 换 `apiFetch(`（登录提交与启动 me 探测除外）；EventSource 无法带自定义处理——`es.onerror` 里不额外处理（Cookie 自动携带，401 场景由后续 fetch 兜底弹登录）。
- 登录表单提交：`fetch("/api/auth/login", …)`，失败把 detail 写进 `#loginError`；成功 `hideLogin(); setUser(me); boot()`。
- `setUser`：`#userBtn` 文案 = username（org.display_name 或 title 非空时附「· 职位」）；`#menuAdmin.hidden = ME.role !== "admin"`。
- 菜单开合：点击 `#userBtn` 切换，点击页面其他处关闭；`#menuPersonal` / `#menuAdmin` 本任务先占位（Task 11/12 接线），`#menuLogout` 接登出。

- [ ] **Step 3: 浏览器冒烟验证**

Run: 重启 stub_server，浏览器（chrome-devtools 工具或人工）依次验证：
1. 打开页面 → 登录遮罩出现，背后无业务请求成功（network 里业务 API 全 401 或尚未发出）；
2. 错密码 → `#loginError` 显示「用户名或密码错误」，遮罩不消失；
3. admin / admin123（或 stub 打印的初始密码）登录 → 遮罩消失、会话标签栏加载、顶栏显示 admin；
4. 用户菜单 → 退出登录 → 页面回到登录遮罩；
5. 登录后刷新页面 → 不再弹登录（Cookie 7 天）；
6. 发一条消息跑假 agent → 计划卡/执行细节正常（确认 apiFetch 替换没破坏现有链路）。
Expected: 六项全过；`node tests/test_plan_steps.js` 仍通过（计划卡纯函数未被波及）。

- [ ] **Step 4: Commit**

```bash
git add static/index.html
git commit -m "feat(ui): 登录层 + apiFetch 统一 401 处理 + 顶栏用户区/登出"
```

---

### Task 11: 前端——个人中心

**Files:**
- Modify: `static/index.html`（`.c-modal` 弹窗 + `#menuPersonal` 接线）

**Interfaces:**
- Consumes: Task 10 `ME / apiFetch / .c-modal`；Task 6 `GET/PUT /api/me/personal`、`POST /api/auth/password`、`GET /api/auth/me`。
- Produces: `#personalModal`：只读组织身份区（姓名/职位/部门/权限清单，注明「由管理员维护」）、个人偏好 textarea + 保存、改密码表单（旧/新/确认）。

- [ ] **Step 1: 实现**

- `#menuPersonal` 点击 → 打开 `#personalModal`，先 `apiFetch("/api/auth/me")` 刷新数据再填充（org 只读展示；preferences 进 textarea）。
- 保存偏好：`PUT /api/me/personal`，成功 toast/行内提示「已保存」，更新 `ME.personal`。
- 改密：前端校验新密码两次一致且非空 → `POST /api/auth/password`；400 显示「旧密码错误」；成功后清空表单并提示（旧令牌仍有效是 spec 明示取舍，不强制登出）。
- 弹窗关闭：✕ 按钮 / 点遮罩空白处 / Esc。

- [ ] **Step 2: 浏览器冒烟验证**

Run: stub_server + 浏览器：
1. admin 打开个人中心 → 组织身份只读展示；
2. 写偏好「报告写简短点」保存 → 刷新页面重开弹窗仍在（持久化）；
3. 错旧密码改密 → 行内报错；正确改密 → 成功提示，退出后用新密码可登录；
4. 用 alice（stub 里经管理 API 或临时脚本建）登录 → 偏好与 admin 互不相同（平台级按用户隔离）。
Expected: 四项全过。

- [ ] **Step 3: Commit**

```bash
git add static/index.html
git commit -m "feat(ui): 个人中心——组织身份只读展示 + 个人偏好编辑 + 改密码"
```

---

### Task 12: 前端——管理后台（仅 admin）

**Files:**
- Modify: `static/index.html`（`#adminModal` + `#menuAdmin` 接线）

**Interfaces:**
- Consumes: Task 10 `ME / apiFetch / .c-modal`；Task 6 admin users/company API。
- Produces: `#adminModal` 两块：公司属性表单（name/industry/glossary/policies/extra，GET 填充 / PUT 保存）；用户表格（列表 + 新建表单 + 每行「编辑组织身份 / 重置密码 / 停用|启用」）。

- [ ] **Step 1: 实现**

- `#menuAdmin` 点击（非 admin 时菜单项本就隐藏）→ 打开 `#adminModal`，并行拉 `GET /api/admin/company` 与 `GET /api/admin/users`。
- 公司表单保存 → `PUT /api/admin/company`，行内成功提示。
- 用户表格：每行 username / 姓名 / 职位 / 部门 / role / 状态；新建表单（username/password/role 选择/姓名/职位/部门/权限清单逗号分隔）→ `POST /api/admin/users`，400 把 detail 显示在表单旁。
- 编辑组织身份：行内展开小表单 → `PATCH /api/admin/users/{u}` `{org}`；重置密码：prompt 输入新密码 → PATCH `{password}`；停用/启用 → PATCH `{active}`。**没有任何编辑 personal 的入口**（spec 反目标）。
- 权限清单输入按逗号/顿号拆成数组；展示用顿号连接。

- [ ] **Step 2: 浏览器冒烟验证**

Run: stub_server + 浏览器：
1. admin 打开管理后台 → 公司表单/用户表格渲染；
2. 改公司名保存 → 重开弹窗仍在；
3. 新建用户 alice（财务经理/财务部/权限「查看财务报表,发起报销」）→ 表格出现；
4. 编辑 alice 职位为财务总监 → 生效；停用 → 状态变化且 alice 登录被拒；启用 + 重置密码 → 新密码可登录；
5. alice 登录 → 顶栏菜单无「管理后台」；
6. alice 会话发一条消息 → 回复正常（后端注入链路在真 UI 下走通）。
Expected: 六项全过。

- [ ] **Step 3: Commit**

```bash
git add static/index.html
git commit -m "feat(ui): 管理后台——公司属性维护 + 用户/组织身份管理（admin 专属）"
```

---

### Task 13: 文档同步 + 全量回归

**Files:**
- Modify: `Agent.md`（文件地图、API 一览、执行链路、前端约定、本地运行速查）
- Modify: `README.md`（如有 UI 使用说明则补登录流程）

**Interfaces:**
- Consumes: 全部前置任务的最终形态。
- Produces: 文档与实现一致（Agent.md 维护约定）。

- [ ] **Step 1: 更新 Agent.md**

- 文件地图加 `platform_store.py / auth.py / context.py / policy.py` 四行（职责一句话，含「users.json 损坏报错不静默重建」「admin 只读豁免」「三层 context 不落 JSONL」等关键约定）。
- API 一览加 auth/me/admin 端点行；现有行注明「全部需登录（login/logout 除外）」「会话/文件按归属校验」。
- 执行链路补：run 按 owner 注入三层 context、backend 过 policy 钩子。
- 前端约定补：登录层/apiFetch/ME 状态、个人中心与管理后台。
- 本地运行速查补：首次启动 admin/admin123（ADMIN_INITIAL_PASSWORD 可改）、CLI_USER 用法；测试清单补 5 个新测试文件。
- README 相应补登录说明。

- [ ] **Step 2: 全量回归**

Run:
```bash
for t in tests/test_*.py; do .venv/bin/python "$t" || exit 1; done
node tests/test_plan_steps.js
```
Expected: 全部 `全部通过` / 退出码 0。再手工起一次真 `uvicorn web_app:app`（连真沙箱或本地降级均可），确认启动日志有 bootstrap 警告（首次）且登录页可用。

- [ ] **Step 3: Commit**

```bash
git add Agent.md README.md
git commit -m "docs: Agent.md/README 同步登录体系与三层 context 注入管道"
```

---

## Self-Review 记录

- **Spec 覆盖**：§6 存储→T1/T2；§7 注入→T3/T9；§8 权限→T5；§9 归属/API→T4/T6/T7/T8；§10 前端→T10-12；§11 CLI→T9；§12 测试→各任务（pytest 笔误已按项目实际风格修正并在 Global Constraints 注明）；§13 builder 决策已定：context 独立文件、policy 包装在 open_backend 返回点、check_execute 增加 working_dir kwarg、测试沿用零依赖脚本。
- **类型一致性**：`create_agent(backend, *, plan_mode, context_block="")` 在 T3 定义、T9 调用与假对象签名一致；`open_backend(client, session_id, *, user=None)` T5 定义、T9 调用一致；`_require_session(sid, user, *, write=False)` T7 定义并在 T8 文件段复用 user 形状。
- **Review Focus**：五条分别钉在 T2（畸形令牌）、T1（损坏不静默重建）、T8（路径穿越）、T6/T7（所有权不变式）、T1/T6（非法/重复用户名）。
- **已知取舍不修**：改密不吊销旧令牌（T6 有测试钉住）、共享沙箱/截图、个人偏好原文注入。