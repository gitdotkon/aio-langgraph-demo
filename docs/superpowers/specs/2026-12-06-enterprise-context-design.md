# 企业级 Context + 用户登录 设计文档

日期：2026-12-06
状态：待评审
前置阅读：`Agent.md`、`docs/superpowers/specs/2026-10-05-session-management-design.md`

## 1. 背景与意图（为什么做）

平台的方向是**多智能体平台**：现在只有一个 DeepAgent，将来用户会与多个专职
Agent 对话（或由主 Agent 派生子 Agent）。用户跟任何智能体沟通时，平台都需要
知道"他在企业里是谁"——职位、部门、权限，以及公司特有的属性（名称、行业、
术语、制度）。这些事实不属于任何一次会话，也不属于任何一个 Agent，必须由
**平台统一维护、统一注入**。

现状（改造前）：

- context 只有两层：系统提示词（`agent_core.build_system_prompt`）+ 会话历史
  （`session_store.rebuild_message_dicts` 从 JSONL 重建）。
- 没有用户概念：任何人打开页面就能看到/操作所有会话；会话无归属。
- 没有任何企业数据接入；Agent 不知道为谁服务。

## 2. 目标 / 非目标 / 反目标

### 目标

1. **登录体系**：本地账号（用户名+密码），Cookie 会话；管理员角色负责建用户、
   维护企业级 context。
2. **企业级 context**（平台维护）：
   - 公司属性：名称、行业、内部术语、规章制度等，全员共享；
   - 组织身份：职位、部门、权限清单，挂在用户账号上，管理员录入。
3. **个人 context（薄版）**：用户自己可编辑的偏好（自由文本），**平台级、
   挂在用户账号上**——用户访问任何 Agent 注入的都是同一份，不是 Agent 内部
   记忆。与企业级 context 分开存、分开管（所有权不同：管理员管组织身份，
   用户管个人偏好）。
4. **三层注入管道**：每次 run 把「企业级 → 用户组织身份 → 个人偏好」拼进
   系统提示词；Agent 只是消费者。将来新增 Agent 复用同一管道。
5. **会话归属**：会话加 owner；每个用户只见自己的会话；旧会话归管理员。
6. **权限先软后硬**：第一版权限写进 context 由 Agent 自我约束（软）；对少数
   危险操作留一个平台级硬拦截钩子（硬），完整策略引擎以后再说。

### 非目标（这次不做，但架构留位）

- SSO / OIDC / 飞书、钉钉、AD 同步（数据来源先本地维护，存储与 API 预留
  以后接同步适配器的位置）。
- Agent 自动记忆（`remember` 工具、自动沉淀偏好）——个人 context 的"厚版"，
  等多智能体真落地、用户频繁开新会话的需求被验证后再加。
- 完整策略引擎（RBAC/ABAC、按工具/数据的细粒度授权）。
- 多租户（多家公司）：第一版只有一家公司。

### 反目标（做出来就算失败）

- 个人 context 变成某个 Agent 的私有记忆（用户换一个 Agent 就丢）。
- 管理员能改用户的个人偏好，或用户能改自己的组织身份/权限（所有权混淆）。
- 企业级 context 被写进会话 JSONL（它不是会话事实，会话删了它必须还在）。
- 为了登录把现有单文件前端拆成框架工程，或引入数据库。

## 3. 约束

- Python 3.12+，FastAPI + 单进程 uvicorn；**尽量零新增依赖**（哈希/签名用
  标准库）。
- 存储延续项目哲学："文件只当存储用，不当数据库用"（见 session_store.py）：
  JSON 文件 + 原子替换 + threading 锁，单一模块独占文件 IO。
- 前端保持单文件 `static/index.html`（原生 JS，无框架）。
- 沙箱/本地降级两种运行模式都必须继续工作；现有测试必须继续通过。
- 所有用户共享同一个沙箱容器（demo 现状，见 §8 已知边界）。

## 4. 考虑过的方案（Approaches）

| 决策点 | 备选 | 选择与理由 |
|---|---|---|
| 权限形态 | A. 纯软（prompt 注入） B. 纯硬（策略引擎） C. 先软后硬 | **C**（用户拍板）：软注入覆盖绝大多数场景、成本低；硬钩子守住少数危险操作；完整引擎等需求验证 |
| 个人 context | A. 用户自填资料卡 B. Agent 自动记忆 C. 两者都要 | **A 薄版**（用户拍板）：登录体系建好后资料卡几乎免费，且立住"三层分存分注"架构；B 贵（记错/过期/管理 UI）且需求未验证，留位后补 |
| 登录形态 | A. 本地账号+密码 B. OIDC/SSO C. 仅选用户名（无认证） | **A**（用户拍板"要登录功能"）：demo 无真实 IdP 可连；C 不算登录；B 预留接口 |
| 存储 | A. JSON 文件 B. SQLite | **A**（我的判断）：与 session_store 同哲学，规模小（几十用户），零依赖；用户量上来再换 |
| 会话令牌 | A. 服务端会话表 B. HMAC 签名 Cookie（无状态） | **B**（我的判断）：零存储、重启不掉线；代价是到期前无法服务端吊销——demo 可接受，文档明示 |

## 5. 架构总览

```
┌────────────────────────────────────────────────────────┐
│ 平台层（新增，所有 Agent 共享）                          │
│  data/platform/company.json   公司属性（管理员维护）     │
│  data/platform/users.json     账号+组织身份（管理员）    │
│                               +个人偏好（用户自己）      │
│  platform_store.py            唯一文件 IO 入口           │
│  auth.py                      认证/签名 Cookie/依赖注入  │
│  policy.py                    硬拦截钩子（先软后硬）     │
├────────────────────────────────────────────────────────┤
│ 注入管道                                                │
│  context_block(user, company) → 文本段                  │
│  build_system_prompt(..., context=...) → 系统提示词      │
│  （每次 run 重建；任何未来 Agent 复用同一函数）          │
├────────────────────────────────────────────────────────┤
│ 会话层（现有，加归属）                                   │
│  session_store：meta 加 owner 字段                      │
│  web_app：所有 API 过认证 + 归属校验                    │
└────────────────────────────────────────────────────────┘
```

三层 context 的分工（所有权 / 生命周期不同，这是分层的实质）：

| 层 | 回答什么 | 谁维护 | 存哪 | 变化频率 |
|---|---|---|---|---|
| 企业级 | 公司是谁、有什么规矩；用户是什么职位/部门/权限 | 管理员 | data/platform/ | 很少变 |
| 个人 | 用户个人偏好习惯 | 用户本人 | data/platform/（独立字段+独立写入口） | 慢慢积累 |
| 会话 | 这次聊到哪了 | 自动 | data/sessions/（现有 JSONL） | 每条消息 |

## 6. 数据模型与存储（platform_store.py）

新模块 `platform_store.py`，仿 session_store：独占 `data/platform/` 的文件
IO，原子写（tmp+rename），threading 锁，损坏时兜底重建。目录可用
`PLATFORM_DIR` 环境变量覆盖（默认 `./data/platform`）。

### company.json

```json
{
  "version": 1,
  "name": "示例科技有限公司",
  "industry": "软件/互联网",
  "glossary": "内部术语，自由文本（黑话→解释）",
  "policies": "规章制度，自由文本",
  "extra": "其他公司属性，自由文本",
  "updated_at": 0
}
```

字段全部可选（空公司 = 注入时整段省略）。第一版用自由文本而非结构化条目：
录入成本低，注入就是拼文本；将来要结构化再演进。

### users.json

```json
{
  "version": 1,
  "users": [
    {
      "username": "alice",
      "password_hash": "scrypt$<salt-hex>$<hash-hex>",
      "role": "user",
      "active": true,
      "org": {
        "display_name": "张三",
        "title": "财务经理",
        "department": "财务部",
        "permissions": ["查看财务报表", "发起报销"]
      },
      "personal": { "preferences": "报告写简短点；代码用 Python" },
      "created_at": 0,
      "updated_at": 0
    }
  ]
}
```

- `username`：`^[a-z0-9_-]{3,32}$`（防路径穿越，同 SID_RE 思路）。
- `org` 只能管理员写；`personal` 只能用户本人写（管理员也不行）——两个
  独立动词 `set_org(username, ...)` / `set_personal(username, ...)`，API 层
  分别校验角色。这是"不是一个逻辑"在代码上的落点。
- 停用用 `active=false`，**不做硬删除**（避免会话孤儿；我的判断）。
- 密码哈希：标准库 `hashlib.scrypt`（n=2**14, r=8, p=1），随机 salt，
  格式自描述便于以后换算法。
- 首次启动无 users.json → 自动创建 `admin`（初始密码取
  `ADMIN_INITIAL_PASSWORD`，默认 `admin123`），启动日志打印醒目警告提示
  改密（我的判断：demo 要开箱即用）。

### 会话令牌（auth.py）

- 无状态 HMAC 签名 Cookie：`aio_session = base64(username|expiry|sig)`，
  `hmac.new(secret, ...)` sha256；secret 首次启动随机生成持久化到
  `data/platform/secret.key`（0600）。
- 有效期 7 天；HttpOnly + SameSite=Lax；登出=清 Cookie。
- **已知取舍**：到期前无法服务端吊销（改密/停用后旧令牌仍有效至到期）。
  缓解：`current_user` 每次请求都查 users.json 确认 `active`，停用立即生效；
  改密不吊销旧令牌这点文档明示，demo 可接受。
- FastAPI 依赖 `current_user(request) -> dict`：解析 Cookie → 查用户 →
  不存在/停用返回 401。`require_admin` 在其上再查 role。

## 7. 注入管道

新函数（放 agent_core.py 或独立 context.py，builder 定）：

```python
def build_context_block(user: dict | None, company: dict | None) -> str
```

纯函数，输出形如（空层整段省略）：

```
## 企业上下文（平台注入，无需向用户询问这些事实）
公司：示例科技有限公司（软件/互联网）
内部术语：…
规章制度：…

## 当前用户
alice（张三）｜财务部｜财务经理
权限清单：查看财务报表、发起报销
权限约束：以上清单之外的操作不要主动执行；用户要求越权操作时，
说明权限不足并建议联系管理员，不要尝试绕过。

## 用户个人偏好（平台级，对该用户的所有智能体生效）
报告写简短点；代码用 Python
```

- `build_system_prompt` 增加 `{CONTEXT}` 插槽，位置在任务角色描述之后、
  执行协议之前；`create_agent(backend, *, plan_mode, context_block="")`
  透传。不传时行为与现在完全一致（CLI/测试兼容）。
- **每次 run 重建**：`_execute_run` 里按 run 的 owner 取 user+company 拼块。
  管理员改了企业 context，下一次 run 即生效，无需失效缓存。
- 企业/个人 context **不落会话 JSONL**：JSONL 仍只存会话事实；重建历史
  （rebuild_message_dicts）完全不动。
- 个人偏好对用户可见可改（个人中心），注入内容=用户所写，透明无隐藏记忆。

## 8. 权限：先软后硬

- **软**：§7 的权限清单+约束文案，Agent 自我把握。
- **硬钩子（policy.py）**：`check_execute(user, command, mode) -> str|None`
  （返回拒绝原因或 None）。在 backend.execute 外包一层（web_app 构造
  backend 后包装，或 AIOSandboxBackend/LocalShellBackend 的调用点——
  实现位置 builder 定，但必须两种模式都过钩子）。
- 第一版规则（我的判断，刻意小）：
  - 沙箱模式：全部放行（容器已隔离，硬拦没有保护对象）；
  - 本地降级模式：拒绝明显破坏性命令（`rm -rf` 指向工作区之外、`mkfs`、
    `dd of=/dev/…` 等小黑名单，正则匹配），拒绝时以工具结果形式告知
    Agent"平台策略拦截"。
- 钩子签名带 user，将来长策略引擎（按权限清单拦工具/数据）不改调用方。
- **已知边界（demo 现状，明示不解决）**：所有用户共享一个沙箱容器与
  `/home/gem`；截图接口人人可看同一块屏幕。文件 API 的归属校验（§9）
  是第一版能做到的边界，容器级隔离属于将来多智能体平台化的工作。

## 9. 会话归属与 API 改造

### session_store 改动（最小侵入）

- `create_session(..., owner: str)`：meta 加 `owner`。
- `list_sessions(..., owner: str|None)`：按 owner 过滤。
- 读时兜底：meta 无 owner 一律视为 `admin`（旧数据免迁移脚本，我的判断）；
  `_session_from_file` 重建时同样补 owner=admin。
- `update_session` 允许字段**不加 owner**（归属不可改，防提权）。

### web_app 认证与归属

- 除 `POST /api/auth/login`、`GET /`（静态页）外，所有 `/api/*` 挂
  `current_user`；未登录 401，前端据此弹登录层。
- 会话类 API（get/patch/delete/runs/stream/stop）：校验
  `session.owner == user.username`，否则 404（不泄露存在性）。
  `_require_session(sid, user)` 统一收口。
- **admin 只读豁免（用户拍板）**：admin 可*查看*任何人的会话与产物
  （运维/审计），但**不能**在别人的会话里发起任务，也不打断/续流别人的
  run。不变式：`run.owner == session.owner` 恒成立——注入身份永远是会话
  主人，不存在身份混入别人历史的问题，也不存在会话主人被锁死的问题。
  admin 想干活就开自己的会话。
- `GET /api/sessions` 只返回本人会话（admin 可选 `all=true` 看全部）。
- **文件类 API（files/file/open）分层兜底（用户拍板）**，按路径解析归属：
  1. 路径落在某个**现存会话**的子目录内 → 会话主人 + admin 可访问；
  2. 路径落在某个 sid 形状的子目录、但会话元数据已不存在（删会话遗留
     产物）→ 仅 admin；
  3. 根目录散文件（不属于任何会话子目录：mkdir 兜底产物、Agent 越界
     写入、历史遗留）→ 所有登录用户可访问（demo 共享工作区，明示接受）。
  本地模式保留现有 workspace 根校验。`/api/files` 不带 session_id 的根
  列表对非 admin 隐藏第 2 类孤儿目录。`open_backend` 的根目录兜底保留
  不改（落到第 3 类，用户仍能打开自己的产物）。
- `POST /api/runs`：校验会话归属（admin 也不能代跑，见上）；run 记录
  owner（内存 `_Run` 加字段），stream/stop 校验 run 归属。

### 新增 API

```
POST /api/auth/login        {username, password} → Set-Cookie + 用户信息
POST /api/auth/logout       清 Cookie
GET  /api/auth/me           {username, role, org, personal, company}
POST /api/auth/password     {old_password, new_password}（本人改密）
GET  /api/me/personal       读个人偏好
PUT  /api/me/personal       {preferences}（仅本人）
GET  /api/admin/users       用户列表（admin）
POST /api/admin/users       {username, password, role, org}（admin）
PATCH /api/admin/users/{u}  org/role/active/重置密码（admin；禁改 personal）
GET  /api/admin/company     公司属性（admin）
PUT  /api/admin/company     更新公司属性（admin）
```

`GET /api/config` 保持免认证可用会泄露工作目录等信息——改为需登录（我的
判断）；前端启动流程先 `/api/auth/me`，401 则渲染登录层，登录后再拉
config/会话列表。

## 10. 前端改动（static/index.html，保持单文件）

- **登录层**：全屏遮罩，用户名+密码表单；401 时出现，登录成功移除。
  所有 fetch 封装统一处理 401 → 弹登录层。
- **顶栏用户区**：显示用户名/职位；菜单含「个人中心」「管理后台（仅
  admin 可见）」「退出登录」。
- **个人中心**：改密码 + 编辑个人偏好（一个 textarea，保存即
  PUT /api/me/personal）；展示本人组织身份（只读，注明"由管理员维护"）。
- **管理后台**（admin）：
  - 公司属性表单（名称/行业/术语/制度/其他）；
  - 用户表格：新建用户、编辑组织身份（姓名/职位/部门/权限清单）、
    重置密码、停用/启用。
- 会话标签栏/聊天区/文件面板逻辑不变，只是数据变成"本人的"。

## 11. CLI 兼容（main.py）

CLI 无登录交互：默认以 `admin` 身份注入 context，`CLI_USER` 环境变量可
指定其他用户（不存在则报错退出）。`--no-context` 之类开关不加（保持简单，
我的判断）。

## 12. 测试策略

沿用现有 tests/ 风格（pytest + FastAPI TestClient，见 test_web_sessions.py）：

- `test_platform_store.py`：users/company 读写、原子性、损坏兜底、
  scrypt 哈希校验、bootstrap admin。
- `test_auth.py`：登录/错密码/停用用户/过期令牌/签名篡改；
  current_user 依赖的 401 行为。
- `test_context_injection.py`：三层拼装、空层省略、个人偏好只进
  system prompt 不进 JSONL、CLI 默认身份。
- `test_ownership.py`：会话列表过滤、跨用户访问 404、旧会话归 admin、
  admin 只读豁免（可看别人会话、不能在别人会话发起 run/stop/stream）、
  `run.owner == session.owner` 不变式、文件三层兜底（本人会话子目录 /
  孤儿目录仅 admin / 根目录散文件全员可读）。
- `test_policy.py`：本地模式黑名单拦截、沙箱模式放行。
- 现有测试全部继续通过（未登录的旧测试需补登录 fixture——builder 在
  计划里安排）。

## 13. 留给 builder 的决策

- 新模块的具体文件划分（context 拼装放 agent_core 还是独立文件；
  policy 钩子的包装位置）。
- 前端登录层/管理后台的具体 DOM 结构与样式（与现有视觉一致即可）。
- 硬拦截黑名单的具体正则与误报处理。
- 测试 fixture 的组织方式。
- 实现顺序与任务拆分（走 writing-plans）。