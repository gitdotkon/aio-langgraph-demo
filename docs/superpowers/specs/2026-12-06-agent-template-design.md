# Agent 定位分离 + 平台模板注册 设计文档

日期:2026-12-06
状态:待评审(v2,已含 builder 审查修正)
前置阅读:`Agent.md`、`docs/superpowers/specs/2026-12-06-enterprise-context-design.md`
实施分支:**独立新分支**(建议名 `agent-template`,基于 `enterprise-context` 分支 tip——该分支后端已完成,不阻塞本任务;合并排在登录 T13 之后)。本 spec 存主线 `docs/superpowers/specs/`,与登录任务各自独立 commit 系列。

## 1. 背景与意图(为什么做)

平台方向是多智能体(enterprise-context spec §1):现在只有一个 DeepAgent,将来用户会与多个专职 Agent 对话。但当前 `agent_core.py` 把**平台通用机制**和**市场调研分析师的角色定位**混在同一份提示词里——角色描述、调研 workflow、`report.md/html` 产物契约、默认任务全部硬编码在 `_SYSTEM_PROMPT` / `_DEFAULT_TASK`。将来加第二个 Agent 只能复制整个 core。

意图:把「定位」从 core 剥出去,core 成为**平台模板**(骨架 + 插槽),任何 Agent 复用;定位变成可注册的模板实例。用户拍板范围:**拆层 + 模板注册**(多个 Agent 定义可共存、按 id 取用),UI 仍只用市场分析师。

后续已排队的平台功能(Skill Center / MCP / Agent 生成,见 §10)都以本注册表为地基。

## 2. 目标 / 非目标 / 反目标

### 目标

1. `agent_core.py` 只留平台机制:探测/降级、模型接入、消息重建、会话子目录、提示词骨架与插槽组装。
2. 新模块 `agent_templates.py`:`AgentTemplate` dataclass + 注册表;市场分析师 = 第一个实例 `market-research`(默认)。
3. 边界:**模板内容** = 角色描述 / 领域 workflow / 产物契约 / 默认任务;**平台内容** = 执行协议(plan/直接)、A2UI 协议、沙箱能力段(Method 1/2/3)、`{WORKDIR}` / `{CONTEXT}`。
4. `create_agent` / `build_system_prompt` / `default_task` 接受模板(id);不传时行为与现状完全一致。
5. API:`POST /api/runs` 接受可选 `template_id`(校验、记入 run_start、经 sessions API 可见);`GET /api/templates` 返回注册表列表。**前端零改动**。

### 非目标(这次不做,架构留位)

- 会话级 Agent 选择(UI 下拉 / 会话 meta 记 last_template_id)。
- 运行期可编辑模板(管理后台改提示词)。
- 模板落盘 / 数据库持久化。
- 多 Agent 并行调度 / 主 Agent 派生子 Agent。
- Skill Center / MCP 接入 / Agent 生成(独立后续项目,§10;本 spec 只留接口位)。

### 反目标(做出来就算失败)

- 平台 core 里残留任何定位文本(角色、调研流程、report 契约)。
- 新增一个 Agent 需要改 `agent_core.py`。
- 现有 CLI / Web / 测试行为发生变化。
- 为注册表引入新依赖。

## 3. 约束

- 零新增依赖;Python 3.12+;存储/代码哲学沿用项目现状。
- 独立分支实施,不与登录任务混在同一串 commit;避免主线与登录分支两次改同一批函数。
- 现有全部测试(含登录改造的 5 个新测试)继续绿;测试风格为零依赖脚本(`python tests/xxx.py`,无 pytest)。
- Agent.md 随当次 commit 同步(与登录分支 T13 合并收口)。
- 插槽命名沿用 `{UPPER}` 风格;提示词段落顺序与现状一致。

## 4. 考虑过的方案(Approaches)

| 决策点 | 备选 | 选择与理由 |
|---|---|---|
| 范围 | A. 纯重构 B. 拆层+注册 C. 多 Agent 可选 | **B**(用户拍板):地基打完,选择功能以后再加 |
| 模板载体 | A. Python dataclass + dict 注册表 B. JSON/YAML 声明式配置 C. ABC 基类继承 | **A**(我的判断):提示词是长结构化文本,代码定义有重构安全与类型检查、零依赖;B 需要 loader/校验且运行期编辑尚不需要;C 对「只是几段文本不同」过度设计 |
| 平台 vs 定位边界 | 执行协议/A2UI/能力段归平台还是归模板 | **平台**(我的判断,已向用户提出未遭反对):交互协议与沙箱能力是所有 Agent 共用;定位 = 角色 + workflow + 产物契约 + 默认任务 |
| template_id 持久化 | 只记 run_start vs 会话 meta 也加 last_template_id | **只记 run_start**(我的判断):最小侵入,UI 尚不消费;选择功能落地时再加 meta |
| 分支策略 | A. 混入登录分支 B. 主线独立分支 C. 基于登录 tip 的独立分支 | **C**(我的判断,用户要求与进行中任务分离):登录分支已改过 agent_core({CONTEXT}),基于其 tip 可避免同函数双改冲突;后端已完成故不阻塞 |

## 5. 架构总览

```
agent_templates.py(新)
  AgentTemplate(id, name, description, role, workflow, artifacts, default_task)
  REGISTRY = {"market-research": AgentTemplate(...)}  # 定位文本自 agent_core 原样搬入
  get_template(id) / list_templates() / DEFAULT_TEMPLATE_ID = "market-research"

agent_core.py(改 → 平台模板)
  _PLATFORM_PROMPT 插槽顺序:
    {ROLE} → {WORKDIR} → {CONTEXT} → {PROTOCOL} → A2UI 段 → {CAPABILITIES} → {WORKFLOW} → {ARTIFACTS}
  build_system_prompt(..., template=None → 默认模板)
  create_agent(..., template_id=DEFAULT_TEMPLATE_ID)
  default_task(workdir, template_id=DEFAULT_TEMPLATE_ID)

session_store.py(改,最小)
  group_runs 的两个分支(正常 run_start / 缺 run_start 兜底)显式加
  "template_id": r.get("template_id") —— 它是固定白名单 dict,不是自动透传

web_app.py(改)
  ChatRequest.template_id 可选 → 注册表校验(未知 400)→ _Run.template_id
  → run_start 记录加 template_id → create_agent(template_id=...)
  GET /api/templates → {"templates":[{id,name,description}]}

main.py:默认模板,不加新参数
```

`{CAPABILITIES}` = 现 Method 1(httpx)/ Method 2(curl)网页抓取段 + `{METHOD3}`(沙箱专属浏览器截图,本地降级移除)。market-research 实例组装结果应与改造前 `_SYSTEM_PROMPT` 逐字一致(A2UI 示例措辞泛化除外,见 §8)。

## 6. 接口(后续任务按这些签名调用)

- `AgentTemplate` 字段全 str;`default_task` 含 `{WORKDIR}` 占位;`description` 一句话供未来 UI 展示。
- 模板 id 正则 `^[a-z0-9-]{3,32}$`(我的判断);`get_template` 未知 id 抛 `KeyError`,API 层转 400。
- `build_system_prompt(working_dir, *, sandbox_mode=True, plan_mode=True, context_block="", template: AgentTemplate | None = None)`
- `create_agent(backend, *, plan_mode=True, context_block="", template_id=DEFAULT_TEMPLATE_ID)`
- `default_task(working_dir, template_id=DEFAULT_TEMPLATE_ID)`
- `GET /api/templates`:需登录(沿用登录分支认证现状),返回 `{"templates":[{"id","name","description"}]}`。
- `POST /api/runs`:`template_id` 可选,默认 `market-research`;`run_start` 记录加 `template_id`;`group_runs` 显式透传后 `GET /api/sessions/{sid}` 的每个 run 带 `template_id`(前端忽略未知字段,零改动)。

## 7. 测试策略

新增 `tests/test_agent_templates.py`(零依赖脚本风格):

- 注册表:默认 id 存在、按 id 取用、未知 id 抛错、id 正则校验。
- 模板字段非空;`default_task` 按模板替换 `{WORKDIR}`。
- 组装:prompt 含模板 role/workflow/artifacts 与平台段(A2UI/执行协议/能力段);`sandbox_mode=False` 无 Method 3;`plan_mode` 分叉不受模板影响;`context_block` 注入位置不变。
- **逐字快照**:market-research 组装结果 vs 改造前 `_SYSTEM_PROMPT` 快照,防搬运漂移。
- 不传 template 的旧调用路径行为不变。
- `group_runs` 对含/不含 template_id 的记录都正确透传(含缺 run_start 兜底分支)。

回归:现有全部测试绿;`test_context_injection.py` / `test_web_sessions.py` / `test_ownership.py` / `stub_server.py` 的 fake `create_agent` 签名跟进 `template_id` kwarg(fixture 更新,非行为变化)。

## 8. 我的判断(builder 可直接执行,用户可否决)

- A2UI 示例措辞泛化:「开始调研」→「开始执行」、「目标市场」→ 中性示例,去掉平台段里的定位残留。
- Method 1/2 网页抓取能力段归平台(`{CAPABILITIES}`),不归模板。
- CLI 不加 `--template` 参数;`/api/config.default_task` 用默认模板。
- 注册表为代码级静态,不落盘。
- **group_runs 显式加 template_id 字段**(builder 审查发现:原稿「自动透传」假设错误,group_runs 是固定白名单);session_store.py 因此进入改动清单,仅这一处。

## 9. 留给 builder 的决策

- 插槽常量的具体切分与命名;`_PLATFORM_PROMPT` 的组织方式。
- 逐字快照测试的写法(内联旧文本 vs 读旧文件)。
- commit 拆分(建议:① 搬运+注册表+core 改造 ② session_store/API/runs/templates ③ 测试+Agent.md 同步;或单 commit)。
- 分支创建与合并顺序的执行细节(基于登录 tip 开 `agent-template`;登录 T13 完成后先合登录再合本分支)。

## 10. 后续项目排队与留位(用户 2026-12-06 提出)

平台功能路线(建议顺序,逐个 brainstorm):

1. **本 spec**:拆层 + 模板注册(地基)。
2. **Skill Center**:技能的管理/浏览/挂载(形态待 brainstorm:指令包 vs 可执行工具 vs 两者)。
3. **MCP 接入**:Agent 可连接 MCP server 获取工具。
4. **Agent 生成**:用户创建 Agent = agent core(平台模板)+ skill + 自身定义;消费 2/3 的注册表。

留位约定:`AgentTemplate` 未来可扩 `skill_ids` / `mcp_servers` 字段;运行期用户定义的 Agent 走**同一注册表接口**(届时注册表从代码级静态演进为可持久化,本次不做)。本 spec 的接口签名不为此预埋参数,只保证「新增 Agent 不改 core」这一不变式。