# Agent.md — AIO LangGraph Demo 项目说明

面向 AI 编码助手与开发者的项目上下文文档。使用说明见 [README.md](README.md)。

> **维护约定**：本文件的每次修改都必须随当次改动一起提交 git（独立 commit 或与代码同 commit 均可），保证项目上下文与实现同步、可追溯。

## 项目是什么

LangGraph/DeepAgents 智能体 + AIO Sandbox（Docker 容器，**当前跑在本机 OrbStack 里**，容器名 `aio-sandbox`，HTTP API 为 `http://localhost:8080`；曾改用局域网机器 `konmini.local`，本机进程访问该域名会被系统网络过滤拦截）的集成演示。
Agent 角色：**市场调研分析师**，在沙箱内调研并产出报告；提供 CLI 与 Web UI 两种形态，共享同一套构建逻辑。
**运行时选择：默认沙箱；`open_backend()` 先 HTTP 探测 `SANDBOX_URL`，连不通自动降级到本地 runtime（`LocalShellBackend`）。**

## 文件地图

| 文件 | 职责 |
|------|------|
| `agent_core.py` | **平台提示词骨架**（定位文本已剥到 agent_templates）：`_PLATFORM_PROMPT` 只留平台机制（执行协议/A2UI/Method 1-3/沙箱能力段），插槽顺序 `{ROLE}→{WORKDIR}→{CONTEXT}→{SKILLS}→{PROTOCOL}→A2UI→能力段→{WORKFLOW}→{ARTIFACTS}`；`build_system_prompt(workdir, plan_mode=True, context_block="", skills_block="", sandbox_mode=True, template=None→默认模板)`、`default_task(workdir, template_id=DEFAULT)`、`create_agent(backend, plan_mode=True, context_block="", skills_block="", template_id=DEFAULT)`；含**先 Plan 后执行协议**（`{PROTOCOL}` 按 `plan_mode` 分叉）、`{CONTEXT}` 注入三层企业上下文、`{SKILLS}` 注入会话技能拼块（两者空则整段移除）；组装结果与改造前逐字一致（快照 fixture 防漂移，仅 A2UI 两处泛化）。另有 `sandbox_reachable(force=)` 探测、`startup_check()`、`open_backend(client=None, session_id=None, *, user=None)` 运行时选择器（沙箱优先降级 `LocalShellBackend`；带 `session_id` 时产物落会话子目录；**返回值一律经 policy.wrap_backend 包装**）、`build_model()`、`messages_from_dicts()` —— CLI 与 Web 共用的唯一事实源。**新增 Agent 不改本文件（反目标）** |
| `agent_templates.py` | **Agent 定位模板注册表**（平台路线第 1 站）：`AgentTemplate` dataclass（id/name/description/role/workflow/artifacts/default_task，全 str，default_task 含 `{WORKDIR}` 占位）+ 代码级静态 `REGISTRY`（不落盘）；首个实例 `market-research`（市场分析师，定位文本自 core 原样搬入）。`TEMPLATE_ID_RE=^[a-z0-9-]{3,32}$`；`get_template` 非法形状抛 ValueError/未知抛 KeyError（API 层转 400）；`list_templates()` 供 GET /api/templates。新增 Agent 只往 REGISTRY 加一条 |
| `platform_store.py` | **平台数据的唯一 IO 入口**（`data/platform/`，`PLATFORM_DIR` 可覆盖）：用户存储 `platform.db`（stdlib sqlite3，WAL；users 表，org/personal 为 JSON 文本列）+ `company.json`（公司属性，管理员维护）+ `secret.key`（Cookie 签名密钥，0600）。旧 `users.json` 首次启动自动迁移（哈希原样搬运）并改名 `.migrated` 留底。scrypt 哈希（n=2^14,r=8,p=1，格式 `scrypt$salt$hash`）；`set_org`（管理员动词）与 `set_personal`（用户本人动词）物理分离；停用 `active=false` 不硬删；首次启动 bootstrap admin（`ADMIN_INITIAL_PASSWORD`，默认 admin123）。⚠️ **platform.db 损坏报错保留原文件，绝不静默重建**（重建=默认密码 admin 认证绕过）；迁移源损坏同样报错不建库；company.json 损坏可安全重建为空 |
| `auth.py` | 无状态 HMAC-SHA256 签名 Cookie（`aio_session`，7 天，HttpOnly+SameSite=Lax）；`current_user`/`require_admin` FastAPI 依赖，每请求查 users 确认 active（停用立即生效）。已知取舍：改密不吊销旧令牌（到期前仍有效） |
| `context.py` | 纯函数 `build_context_block(user, company)`：三层拼块（企业上下文→当前用户组织身份+权限约束→个人偏好），空层整段省略；`build_skills_block(skills)` 技能拼块（顺序=挂载顺序，空列表返回 ""）；任何未来 Agent 复用同一套函数 |
| `policy.py` | 硬拦截钩子（先软后硬）：`check_execute(user, command, mode, *, working_dir)` 沙箱全放行；本地模式小黑名单（rm -rf 越界/mkfs/dd 写 /dev/）。`wrap_backend` 代理只拦直接 execute（继承方法内部自调不过代理，v1 已知边界） |
| `session_store.py` | **会话数据的唯一真源（文件层）**：每会话一个 `<sid>.jsonl`（append-only：`run_start`/`event`/`run_end` 三类记录）+ `index.json`（原子替换 tmp+os.replace）。`SID_RE=^[a-z0-9]{4,32}$` 防路径穿越；坏行跳过并计数、index 损坏时从 jsonl 重建、按整个 run 裁剪（`MAX_RUNS_PER_SESSION=50`）。**meta 含 owner**：`create_session(owner=)`/`list_sessions(owner=)` 按归属过滤，旧数据无 owner 一律视为 admin（免迁移），`update_session` 改不动 owner（防提权）。**meta 含 `skill_ids`**（会话级技能挂载，去重保序，旧数据视为 `[]`；run_start 记录透传快照）。对外动词不变，所有磁盘 IO 收在这一层 |
| `skill_store.py` | **技能库的唯一文件 IO 入口**（`data/skills/`，`SKILLS_DIR` 可覆盖）：每技能一个 `<id>/SKILL.md`（frontmatter name/description + markdown 正文），目录扫描即索引、不做 index.json；原子写（tmp+os.replace）+threading 锁。**宽容 frontmatter**：额外键 tolerated、update 保留未知键（注释不保留）、引号值去引号；updated_at=文件 mtime。损坏（缺 frontmatter/缺必填/空正文/非法目录名）：列表不隐藏返 `{id,corrupted:true}`、get 抛 `SkillCorrupted`（API 409）、PUT 三字段全给可整体覆写修复、DELETE 可删。列表健康项含 `size`（body UTF-8 字节数，供挂载预算预检）。id 正则 `^[a-z0-9-]{3,32}$`；单文件 ≤64KB；异常 `SkillNotFound`/`ValueError`/`FileExistsError`（重复 id） |
| `sandbox_backend.py` | `AIOSandboxBackend`：实现 DeepAgents `BaseSandbox` 协议，把 execute/读写文件转发到沙箱；构造时打开持久 shell 会话（阻塞网络调用），用完必须 `close()` |
| `main.py` | CLI 入口：流式打印 agent 执行过程；`load_cli_user()` 默认以 admin 身份注入 context，`CLI_USER` 可指定其他用户（不存在报错退出）；`--skills id1,id2` 可选挂载技能（`_split_skills_arg` 拆参；技能不存在/损坏 **fail-fast 退出**，与 web 跳过兜底区分） |
| `web_app.py` | FastAPI 后端（端口 7860）：多会话 SESSIONS + 后台任务 runs + SSE + 会话/沙箱代理接口 + **认证/个人中心/管理后台 API**；除 login/logout/静态页外全部 `/api/*` 挂 `current_user`；会话/run 按归属校验（admin 对他人会话**只读豁免**：可看不可 run/stop/stream/改/删）；每次 run 从 jsonl 重建历史显式传给 agent；默认只监听 127.0.0.1，局域网访问需 `--host 0.0.0.0` |
| `static/index.html` | 单文件自包含前端：登录层 + 顶栏用户区（个人中心/技能中心/管理后台/登出）+ 会话标签栏 + 聊天 + 三标签面板（浏览器/文件系统/日志追踪），无外部依赖 |
| `tests/` | 零依赖自测（`python tests/xxx.py`，无 pytest）：`test_session_store.py`（文件层+owner）、`test_web_sessions.py`（假 agent 跑真 web_app 路径+认证/管理 API）、`test_platform_store.py`（存储/哈希/损坏兜底）、`test_auth.py`（令牌攻击面/依赖 401）、`test_context_injection.py`（三层拼块/run 注入不落 JSONL/CLI 身份）、`test_ownership.py`（归属/admin 只读豁免/文件三层兜底/路径穿越）、`test_policy.py`（黑名单/代理包装）、`test_agent_templates.py`（注册表/插槽组装/逐字快照防搬运漂移）、`test_templates_api.py`（templates API 认证/runs 透传/未知 400/group_runs 两分支）、`test_skill_store.py`（技能 CRUD/原子写/损坏兜底/未知键 round-trip）、`test_skills_api.py`（skills API 401/403/409/损坏生命周期）、`test_skill_mount.py`（挂载校验/run 注入/失效跳过/预算/CLI 拆参，假 agent 捕获 skills_block）、`test_plan_steps.js`（前端计划推导）、`test_skill_picker.js`（预算纯函数）、`stub_server.py`（假 agent HTTP 服务，7861 端口，0 额度验证 UI 运行态） |

## Agent 执行链路

```
POST /api/runs {message, session_id(必填), plan_mode, template_id(默认 market-research)} → 认证+归属校验(write)+注册表校验(未知/非法 400) → 同会话已在跑则 409 → asyncio.create_task(_execute_run)
  落 run_start(含 template_id, skill_ids 挂载快照) → 按 run.owner 取 user+company → build_context_block（每次 run 重建，无缓存）→ 逐个重读挂载技能 build_skills_block
  → to_thread(open_backend, session_id, user=user)（返回值过 policy 硬拦截钩子）
  → 读 jsonl 重建历史 messages_from_dicts → create_agent(plan_mode, context_block, skills_block, template_id)
  → agent.astream(stream_mode="values") → 每条新事件 _emit（进内存缓冲 + append 进 <sid>.jsonl）
  → SSE 回放给任意连接者 → finally 落 run_end
```

- **三层 context 注入（平台级）**：企业属性（company.json）→ 用户组织身份（org：职位/部门/权限清单+软约束文案）→ 个人偏好（personal.preferences），拼进系统提示词 `{CONTEXT}` 插槽（角色描述后、执行协议前）。**不落会话 JSONL**（不是会话事实，会话删了它必须还在）；管理员改企业 context 下一次 run 即生效。不变式 `run.owner == session.owner`：注入身份永远是会话主人。
- **技能注入（会话级）**：meta.skill_ids 每 run 重读，全文拼进 `{SKILLS}` 插槽（{CONTEXT} 后 {PROTOCOL} 前；≤5 个、正文总量 ≤128KB=131072 字节，挂载时 PATCH 校验）；run 时损坏/被删/超预算按序跳过 + `role=system` 提示（措辞含技能 id 不含正文），任务照常跑；**正文不落 JSONL**；admin 改库下一 run 即生效；run_start 记启动时挂载快照（非实际注入结果）。
- **权限先软后硬**：软=权限清单+约束文案由 Agent 自我把握；硬=policy 钩子在本地模式拦明显破坏性命令（拒绝以工具结果「平台策略拦截」告知 Agent），沙箱模式全放行。所有用户共享一个沙箱容器与截图画面（demo 已知边界）。

- 运行与 HTTP 连接解耦：断线不停止任务；`GET /api/runs/{id}/stream?skip=N` 先回放（可跳过前 N 条）后跟新，可多端接入。
- **会话是唯一真源：多会话并存，每会话独立历史**。不再用 LangGraph checkpointer/`thread_id`：每次 run 前从 `<sid>.jsonl` 用 `rebuild_message_dicts` 重建消息（assistant 的 `tool_calls[].id` 与 tool 的 `tool_call_id` 是配对依据，缺失只渲染不进模型历史），显式传给 agent。刷新/重启服务后能从磁盘接回原会话继续问。内存里的 `SESSIONS`/`RUNS` 只是磁盘之上的激活缓存（LRU，剔缓存不碰磁盘）。⚠️ `stream_mode="values"` 的首个 chunk 含传入的整段历史，`_execute_run` 里 `seen = len(messages)`，否则上一轮消息会被当新事件重复落盘。
- **先 Plan 后执行 / 直接执行（可开关）**：`plan_mode` 每个 run 传入并记到会话元数据，控制 `{PROTOCOL}` 提示词分叉——规划模式下第一条回复只输出编号执行计划（不发工具消息），随后不等确认自动执行到底，每步最多一行「✅ 步骤 N 完成」，最后简短总结+产物路径；直接执行模式不出计划。前端配套：发送区「🗒 先规划后执行 / ⚡ 直接执行」开关（`#planToggle`）；聊天流里工具调用/返回合并进单张可折叠「🛠 执行细节」卡；规划模式额外渲染**计划清单卡**（`.c-plan`），状态全由前端纯函数 `derivePlanSteps(events,status)` 从事件流推导（不新增协议、不额外持久化字段）：「✅ 步骤 N」划删除线、当前执行条高亮、done 收尾只把 running 标 done；渲染与历史重建走同一条路，天然幂等。
- **多会话标签栏与输入三态锁**：页内会话标签栏（非真浏览器 tab）：`#sessionTabs` 每会话一标签（标题截断 + 运行中闪烁小圆点 + 关闭）、「＋」新建、可重开最近关闭的。切换标签不打断运行中的任务。发送区三态：`idle`（可写）/`running`（当前会话有任务在跑 → textarea 只读保留草稿，只能「打断」或转「后台执行」）/`background`（已转后台 → 可写 + 状态条「回到前台」）；其他会话照常可发。
- **A2UI 子集（声明式生成式 UI，双向闭环）**：需要用户选择/填表/确认时，agent 在回复中输出 ```a2ui 围栏块（纯 JSON `{"components":[...]}`，白名单 7 组件：heading/text/status/list/table/button/form，禁 HTML/JS），协议定义在系统提示词「A2UI」节。后端零改动；前端 addAssistant → splitA2UI 拆文本/块 → buildA2UI 用 DOM API 白名单渲染（无 innerHTML，未知组件降级为提示，JSON 解析失败原样显示代码块）。交互回传：button/form 提交 → submitA2UI 组装「[A2UI 交互] action=…；字段=值」走 startRun 同 session 新 run，卡片加 `.c-a2ui--submitted` 置灰防重复提交。样式前缀 `.c-a2ui*`，复用胶囊按钮/表格设计令牌。
- 降级发生时 run 事件流开头会插入一条 `role=system` 提示，前端以提示样式渲染。
- 停止 = `task.cancel()` → `CancelledError` → status `cancelled`；`finally` 中 `shield(backend.close)`（LocalShellBackend 无 close，用 getattr 保护）。
- 状态机：`running → done | error | cancelled`（`cancelling` 为过渡态）。另有一个只读派生态 `interrupted`：磁盘上记为 running 但进程内存里没这个 run（服务重启丢了任务），`GET /api/sessions/{sid}` 调和时报出，不会阻塞新任务。

## web_app.py API 一览

**除 `POST /api/auth/login`、`POST /api/auth/logout`、`GET /`（静态页）外，所有 `/api/*` 需登录（未登录 401）。** 会话类 API 按归属校验：本人全权；admin 对他人会话只读（GET 放行，run/PATCH/DELETE 403）；其他用户 404（不泄露存在性）。run 的 stream/stop 仅本人（admin 无豁免）。文件类 API 三层兜底：现存会话子目录→主人+admin；孤儿 sid 目录（会话已删）→仅 admin（根列表对非 admin 隐藏）；根目录散文件→全员。

| 端点 | 沙箱模式 | 本地降级模式 |
|------|----------|--------------|
| `POST /api/auth/login` / `logout` / `GET /api/auth/me` / `POST /api/auth/password` | 登录（Set-Cookie）/登出（清 Cookie）/本人信息（username/role/org/personal/company）/改密（验旧密码；不吊销旧令牌） | 同左 |
| `GET/PUT /api/me/personal` | 个人偏好读写（仅本人；平台级，对该用户所有智能体生效） | 同左 |
| `GET/POST /api/admin/users`、`PATCH /api/admin/users/{u}` | 用户管理（仅 admin）：列表（剥 password_hash）/新建/PATCH org/role/active/重置密码；**模型不含 personal——admin 禁改个人偏好** | 同左 |
| `GET/PUT /api/admin/company` | 公司属性读写（仅 admin；全员共享注入） | 同左 |
| `GET/POST /api/sessions`、`GET/PATCH/DELETE /api/sessions/{sid}` | 会话 CRUD（方案 C：文件层 session_store）。`GET /api/sessions` 列表（默认不含 closed）；`POST {title?,plan_mode?}` 建会话；`GET /{sid}` 返回 meta + runs（按 run 分组）+ running_run + corrupted_lines，并做 **interrupted 调和**（磁盘 status=running 但进程内存无此 run → 报 interrupted，不阻塞新任务）；`PATCH` 改名/切 plan_mode/开关（closed）/挂载技能（`skill_ids`，校验 400：形状/存在/损坏/超数量>5/超总量>128KB，去重保序）；`DELETE` 删会话（磁盘文件也删） | 同左 |
| `POST /api/runs {message,session_id,plan_mode,template_id?}` / `GET /api/runs/{id}/stream?skip=` / `POST /api/runs/{id}/stop` / `GET /api/runs?session_id=` | 后台任务生命周期（两种模式相同）。**`session_id` 必填**（不属于任何会话的任务无处落盘）；同一会话已在跑时再发 → **409**（别的会话不受影响）；plan_mode 控制提示词分叉；`template_id` 可选默认 market-research，未知/非法形状 → **400**，记入 run_start 并经 sessions 详情可见（group_runs 显式透传，含缺 run_start 兜底分支）；run_start 另记会话挂载的 `skill_ids` 快照 | 同左，事件流开头多一条 system 降级提示 |
| `GET /api/templates` | Agent 定位模板注册表 `{templates:[{id,name,description}]}`（代码级静态不落盘；需登录；前端暂不消费零改动） | 同左 |
| `GET /api/skills`、`GET /api/skills/{id}` | 技能库全员浏览：列表 `{skills:[{id,name,description,updated_at,size} 或 {id,corrupted:true}]}`（损坏项不隐藏；size=body 字节数）；详情全文（不存在 404、损坏 **409+原因**、非法 id 400） | 同左 |
| `POST /api/skills`、`PUT/DELETE /api/skills/{id}` | **仅 admin**（非 admin 403）：新建 `{id,name,description,body}`（重复 id 409、校验 400）；PUT 部分更新保留未知 frontmatter 键，三字段全给可整体覆写修复损坏项（损坏项部分 PUT → 409）；DELETE 真删目录（含损坏项） | 同左 |
| `GET /api/screenshot` | 沙箱桌面 PNG（`client.browser.screenshot()` 是 `Iterator[bytes]`，需聚合；`to_thread` 包装） | 直接 503（无沙箱画面） |
| `GET /api/files?path=&session_id=` | 列目录（`list_path`），**过滤隐藏项**，目录在前按名排序；默认根为会话子目录；目录不存在（新会话）时返回空列表而非 503 | `os.scandir(会话子目录)`，同构 JSON，path 限制在工作区内 |
| `GET /api/file?path=` | 读文件（`read_file`，0–6000 行） | `Path.read_text`（限工作区内） |
| `POST /api/open {path}` | 沙箱内 Chrome 打开：`DISPLAY=:99.0 nohup /opt/browser/chrome …`；path 须在 `/home/gem/` 下 | 宿主机默认浏览器打开 `file://`（`webbrowser.open`） |
| `GET /api/config` | `{sandbox_url, sandbox_reachable, mode, working_dir, default_task, sessions_root, default_plan_mode, sandbox_error}`（已去全局 session_id） | mode=`local`，working_dir=本地工作区，sandbox_error=启动探测失败原因 |

## 运行时选择与本地降级（实测约定）

- 探测：`sandbox_reachable()` 用 httpx GET `SANDBOX_URL` 根路径，收到任意 HTTP 响应即视为可达；超时/连接失败视为不可达。结果缓存 15s（`SANDBOX_PROBE_TIMEOUT` 控制探测超时）；`force=True` 跳过缓存。
- 启动检查：`startup_check()`（CLI 与 web_app lifespan 均调用）启动时强制真实探测，打印模式与失败原因（如 `ConnectError: no route to host`）；最近一次不可达原因存在 `_probe_error`，经 `/api/config` 的 `sandbox_error` 字段透出到前端徽标。
- 降级后端：`deepagents.backends.LocalShellBackend(root_dir=./local_workspace, virtual_mode=False, inherit_env=True)`，并挂 `mode="local"` / `working_dir` 属性；`AIOSandboxBackend` 对应 `mode="sandbox"`。
- 提示词随之变：系统提示词中工作目录用 `{WORKDIR}` 占位，沙箱专属的浏览器截图段（Method 3）仅沙箱模式注入。
- 安全提示：本地模式**无隔离**，agent 以本机用户权限执行任意 shell 命令并能读写工作区文件，仅在可信任务/可信模型下使用。

## 沙箱环境事实（实测，本机容器实例）

- 镜像：`enterprise-public-cn-beijing.cr.volces.com/vefaas-public/all-in-one-sandbox:latest`（本地已有，镜像 ~9.3GB），Ubuntu 22.04 aarch64，容器内 Python **3.10.12**。
- shell API（`client.shell.create_session(exec_dir="/home/gem")`）以用户 `gem` 运行，工作目录 `/home/gem`；`docker exec` 进去则是 root，两者别混用。（旧 `konmini.local` 实例记录为 v1.0.0.156）
- **SDK HTTP 读超时 ≠ shell 超时**：`agent_sandbox.Sandbox` 默认 httpx 读超时仅 **60s**，而 `AIOSandboxBackend.execute` 给 shell 的预算是 `timeout=120 / hard_timeout=600`。慢命令（curl 慢站点）跑过 60s 时 HTTP 层会先抛 `ReadTimeout: timed out`（shell 其实还没到上限）。`create_client()` 已显式传 `timeout=SANDBOX_HTTP_TIMEOUT`（默认 660 = hard_timeout+余量），把切断权交还 shell 自己的超时。实测 `sleep 70` 命令修复后正常返回。
- **外网出口可用**（实测容器内 `curl https://example.com` → 200 / ~2.6s），调研任务能真抓网页。⚠️ 旧 `konmini.local` 实例**无外网出口**（httpx Errno 101），Agent 会退化为凭模型知识写报告——换环境后要重新确认这一点。
- 桌面 `DISPLAY=:99.0`（Xvnc:5900/noVNC:6080）；Chrome 在 `/opt/browser/chrome`（CDP 9222 默认未启动）；编辑器只有 `code-server`（:8200）+ vim/nano，**无 xdg-open**。
- `client.browser_page.*` 高层 API 返回 404，只有 `browser.execute_action`（低层键鼠）和 `browser.screenshot` 可用。
- 端口占用：5900,6080,8080,8088,8091,8100,8200,8888（改端口/换沙箱前先看 `sandbox.get_context()`）；宿主机侧只映射 `127.0.0.1:8080`。
- 容器带 `--rm` 启动：**停掉即丢 `/home/gem` 里的产物**，需要长期保留产物时先 `docker cp` 或去掉 `--rm`。

## 前端约定（改 static/index.html 前必读）

- BEM + `c-` 前缀类名；主题走 `:root --c-*` 变量；单文件、无 CDN、内联 SVG 图标（与个人技能 `html-ui-snippets`/`web-page-generator` 同一套规范）。
- **当前主题为 Apple 浅色风（参考 apple.com.cn）**：背景 `--c-bg:#fff` / 面板 `--c-surface:#f5f5f7`、正文 `--c-fg:#1d1d1f`、次要 `#6e6e73`、边框 `#d2d2d7`、苹果蓝 `--c-primary:#0071e3`。特征：顶栏毛玻璃吸顶（`backdrop-filter:saturate(180%) blur(20px)`）、按钮/胶囊统一 `border-radius:980px`、卡片大圆角 + 微阴影（`0 2px 10px rgba(0,0,0,.05)`）取代重边框、tabs 为分段控件（segmented control）风格、用户气泡蓝底白字、代码高亮走 GitHub Light。改色只动 `:root` 变量，勿散写硬编码色值。
- 布局高度链已修平：`.c-app__body` 用 `minmax(0,1fr)` 行 + 各滚动容器 `min-height:0`，底部输入区/状态条 `flex:none`；新增区块滚动容器时要沿用此模式，`overscroll-behavior:contain`。
- 左右栏宽度可拖拽：右栏宽度 = `--panel-w` CSS 变量（`#splitter` 指针拖拽，localStorage 记忆，≤900px 退化为上下堆叠）。
- JS 全部在一个 IIFE 内，无全局污染；markdown 渲染、代码高亮、目录树均为手写零依赖实现。
- **会话前端状态模型**（改多会话前先理解）：`SESSIONS`/`CURRENT`/`PLAN_MODE{sid:bool}` 为客户端真相，**登录确认后 `boot()` 才启动**（`CONFIG_READY → loadSessions → switchSession`，booted 守卫只跑一次）；`setInputState(idle|running|background)` 统一控三态锁（readonly/placeholder/按钮可用性/statebar）；`attach(runId,{skip})` 接 SSE，历史重建走 `renderRun`（逐 run 回放）；`pollRuns`（按会话过滤，2.5s）+ `loadSessions`（8s）保持后台态刷新。计划卡靠 `derivePlanSteps`/`extractPlan` 纯函数推导，与 `tests/test_plan_steps.js` 共用同一抠出的代码（防测试与页面漂移）。
- **认证前端**：启动先探测 `GET /api/auth/me`，401 弹登录层（`#loginOverlay`）；所有业务 fetch 走 `apiFetch`（401 → showLogin 兜底）；`ME` 存当前用户，顶栏 `#userBtn`/`#userMenu`（个人中心/管理后台仅 admin 可见/登出=清 Cookie 后 reload）。弹窗复用 `.c-modal` 基类：`#personalModal`（组织身份只读+偏好 textarea+改密）、`#adminModal`（公司表单+用户表格+新建/编辑身份/重置密码/停用启用，**无编辑 personal 入口**）、`#skillsModal`（技能中心）。Esc/点遮罩关闭。
- **技能中心前端**（`#skillsModal`，用户菜单「📚 技能中心」全员可见）：列表卡片（`.c-skillcard`，损坏项 `--corrupt` 虚线红边）+ 详情（复用 `mdToHtml` 渲染正文）+ 编辑器（id/名称/描述/正文 textarea；编辑/修复时 id 禁用）；新建/编辑/删除按钮仅 `ME.role==="admin"` 可见（后端 require_admin 双保险）；损坏项详情展示 409 原因，admin 可一键进修复编辑器。库与消费分离：挂载入口在发送区选择器。
- **技能选择器**（`#skillPickerBtn`/`#skillPickerModal`，发送区「📚 技能」+数量徽标 `#skillBadge`）：会话级挂载，勾选保存后下一 run 生效；`SKILL_IDS{sid}` 客户端镜像（loadSessions/createSession/closeSession/switchSession 四处同步）；预算纯函数 `skillSelectionBudget(ids,skills)`（≤5 个/≤128KB，损坏项不计字节）与 `tests/test_skill_picker.js` 共用同一抠出代码（防漂移）；running 禁改（三态锁一致）；Esc/点遮罩关闭走既有 `.c-modal` 全局处理器。
- ⚠️ **[hidden] 全局兜底**：作者样式（如 `.c-btn{display:inline-flex}`）会覆盖 UA 的 `[hidden]{display:none}`，导致 hidden 属性失效（曾致 admin 按钮对普通用户泄露）。`:root` 后已加全局 `[hidden]{display:none!important}`，新增组件勿再单独补 `[hidden]` 规则。

## 产物契约

产物契约是**模板级**的：`market-research` 模板的 `artifacts` 字段要求每次调研任务产出 `report.md`（结构化报告）和 `report.html`（单文件精排报告），经 `{ARTIFACTS}` 插槽注入系统提示词；新增 Agent 自带自己的产物契约，平台不预设。目录随模式变：沙箱为 `/home/gem/`，本地降级为 `./local_workspace/`（带会话 id 时落子目录）。Web UI 的文件树可直接预览二者，双击则用沙箱 Chrome（或本地模式下宿主机浏览器）打开。

## 本地运行速查

```bash
# 1) 起 Docker 引擎（OrbStack 不随开机会自启，未起时 docker.sock 不存在）
open -a OrbStack; until docker info >/dev/null 2>&1; do sleep 2; done
# 2) 起沙箱容器（后台常驻，健康检查约数秒变 healthy）
docker start aio-sandbox 2>/dev/null || docker run -d --name aio-sandbox --rm \
  --security-opt seccomp=unconfined -p 127.0.0.1:8080:8080 \
  enterprise-public-cn-beijing.cr.volces.com/vefaas-public/all-in-one-sandbox:latest
curl -s -m 10 -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/   # 期望 200
# 3) 依赖 + Web UI（env -u 清掉 shell 里残留的同名变量，让 .env 生效）
uv sync && env -u OPENAI_MODEL_ID -u OPENAI_API_KEY -u OPENAI_BASEURL -u SANDBOX_URL \
  .venv/bin/uvicorn web_app:app --host 0.0.0.0 --port 7860   # http://localhost:7860
# CLI（默认以 admin 身份注入 context；CLI_USER=alice 可换身份，用户不存在报错退出）
uv run main.py "你的问题"
```

**首次启动自动创建管理员 `admin`**（初始密码取 `ADMIN_INITIAL_PASSWORD`，默认 `admin123`，启动日志有醒目警告）——登录后请立即在「个人中心」改密；用户/公司属性在「管理后台」维护。

密钥在 `.env`（勿提交）：`OPENAI_BASEURL` / `OPENAI_API_KEY` / `OPENAI_MODEL_ID`；沙箱地址与降级配置：`SANDBOX_URL` / `SANDBOX_PROBE_TIMEOUT` / `LOCAL_WORKSPACE_DIR`（`local_workspace/` 已加入 .gitignore）。会话数据默认写 `./data/sessions/`（`<sid>.jsonl` + `index.json`，可用 `SESSIONS_DIR` 覆盖）；平台数据写 `./data/platform/`（platform.db 用户库/company.json/secret.key，可用 `PLATFORM_DIR` 覆盖；旧 users.json 自动迁移为 `.migrated` 留底）；技能库写 `./data/skills/`（每技能 `<id>/SKILL.md`，可用 `SKILLS_DIR` 覆盖）；`data/` 已整目录加入 .gitignore，属运行期产物不入库。
