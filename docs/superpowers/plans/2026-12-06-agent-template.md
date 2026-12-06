# Agent 定位分离 + 平台模板注册 实现计划

> **For agentic workers:** 按任务顺序 TDD 实施(先失败测试→实现→绿→commit)。Steps 用 checkbox(`- [ ]`)跟踪。

**Goal:** 把市场分析师定位从 agent_core 剥出为注册模板实例;agent_core 成为平台模板(骨架+插槽);新增 agent_templates 注册表;runs/templates API 支持 template_id;前端零改动、现有测试全绿。

**Architecture:** 新模块 `agent_templates.py`(AgentTemplate dataclass + REGISTRY);`agent_core._PLATFORM_PROMPT` 插槽 `{ROLE}/{WORKDIR}/{CONTEXT}/{PROTOCOL}/A2UI/{CAPABILITIES}/{WORKFLOW}/{ARTIFACTS}`;`session_store.group_runs` 显式透传 template_id;`web_app` ChatRequest.template_id + GET /api/templates。

**Tech Stack:** Python 3.12+ / 标准库 dataclasses / re;零新增依赖;测试零依赖脚本(`python tests/xxx.py`,无 pytest)。

**Spec:** `docs/superpowers/specs/2026-12-06-agent-template-design.md`(实施前必读,尤其 §5 插槽顺序、§6 签名、§8 自决)

## Global Constraints

- 在独立分支 `agent-template` 实施,基于 `enterprise-context` 分支 tip(该分支已含 {CONTEXT}/context_block/user 参数);合并排在登录 T13 之后。
- 零新增依赖;测试数据写临时目录;环境变量在 import 被测模块之前设置。
- 现有全部测试(含登录 5 个新测试)继续绿;fake `create_agent` 签名跟进 `template_id` kwarg 属 fixture 更新。
- 平台 core 不得残留定位文本;新增 Agent 不改 agent_core(反目标)。
- 精确值(逐字来自 spec):模板 id 正则 `^[a-z0-9-]{3,32}$`;`DEFAULT_TEMPLATE_ID = "market-research"`;插槽顺序 {ROLE}→{WORKDIR}→{CONTEXT}→{PROTOCOL}→A2UI→{CAPABILITIES}→{WORKFLOW}→{ARTIFACTS}。
- A2UI 示例泛化两处:「开始调研」→「开始执行」、「目标市场」→ 中性示例(如「目标范围」);**逐字快照的期望文本 = 旧 _SYSTEM_PROMPT 经同样两处替换后的结果**(化解「逐字」与「泛化」的表面冲突)。
- Commit 风格:中文 conventional commit,结尾 `Co-Authored-By: Claude Code <noreply@anthropic.com>`;Agent.md 随当次 commit 同步(Task 4 收口)。

## Review Focus

1. **搬运漂移**——定位文本搬错/漏段:逐字快照测试(Task 2)兜底。
2. **平台残留**——core 源码仍含 "market research analyst"/调研 workflow/report 契约:测试断言 agent_core 模块源码不含这些串(Task 2)。
3. **旧调用兼容**——不传 template 的 build_system_prompt/create_agent/default_task 行为与现状一致:现有测试 + 显式断言(Task 2)。
4. **未知 template_id 干净 400**——不是 500/KeyError 漏出;run_start 与 group_runs(含缺 run_start 兜底分支)都带 template_id(Task 3)。
5. **fixture 签名跟进不破坏断言**——四个测试文件的 fake create_agent 加 kwarg 后原断言仍绿(Task 4)。

## 文件结构

| 文件 | 动作 | 职责 |
|---|---|---|
| `agent_templates.py` | 新建 | AgentTemplate + REGISTRY + get/list/DEFAULT;定位文本自 agent_core 搬入 |
| `agent_core.py` | 修改 | _PLATFORM_PROMPT 骨架;build_system_prompt/create_agent/default_task 加模板参数;删除定位常量 |
| `session_store.py` | 修改 | group_runs 两分支显式加 template_id(仅这一处) |
| `web_app.py` | 修改 | ChatRequest.template_id 校验/记录/透传;GET /api/templates |
| `tests/test_agent_templates.py` | 新建 | 注册表/组装/快照/透传断言 |
| `tests/test_context_injection.py` 等 4 个 | 修改 | fake create_agent 签名跟进 |
| `Agent.md` | 修改 | 文件地图/提示词段/API 表同步 |

---

### Task 0: 开分支

- [x] **Step 1:** `git worktree add .claude/worktrees/agent-template -b agent-template enterprise-context`(若 shell 环境不可用,请用户在本机执行或待环境恢复;后续任务都在该 worktree 内)
- [x] **Step 2:** 确认基线测试绿:`python tests/test_session_store.py && python tests/test_web_sessions.py && node tests/test_plan_steps.js` 及登录分支 5 个新测试

### Task 1: agent_templates.py — 注册表与定位搬运

**Files:** Create `agent_templates.py`、`tests/test_agent_templates.py`

**Interfaces(后续任务按此调用):**
- `AgentTemplate(id, name, description, role, workflow, artifacts, default_task)` 全 str 字段(dataclass)
- `DEFAULT_TEMPLATE_ID = "market-research"`;`REGISTRY: dict[str, AgentTemplate]`
- `get_template(id) -> AgentTemplate`(未知抛 KeyError;id 不合法抛 ValueError)
- `list_templates() -> list[dict]`(id/name/description)
- `TEMPLATE_ID_RE = ^[a-z0-9-]{3,32}$`

- [x] **Step 1: 写失败测试**(注册表默认存在/按 id 取/未知 KeyError/非法 id ValueError/字段非空/list 形状)
- [x] **Step 2: 跑确认失败**
- [x] **Step 3: 实现**——market-research 实例的 role/workflow/artifacts/default_task 文本**原样**自 agent_core `_SYSTEM_PROMPT`/`_DEFAULT_TASK` 搬入(此步先不删 core 旧常量,Task 2 删)
- [x] **Step 4: 跑绿**
- [x] **Step 5: Commit**

### Task 2: agent_core 平台骨架 + 插槽

**Files:** Modify `agent_core.py`;Extend `tests/test_agent_templates.py`

- [x] **Step 1: 追加失败测试**:
  - 组装含模板 role/workflow/artifacts 与平台段(A2UI/执行协议/Method 1/2);`sandbox_mode=False` 无 Method 3;`plan_mode=False` 无编号计划协议;`context_block` 注入位置不变
  - **逐字快照**:market-research 组装 == 旧 _SYSTEM_PROMPT 经两处 A2UI 示例替换后的期望文本
  - **平台残留**:agent_core 源码不含 "market research analyst" 与 report.md 契约串
  - **旧调用兼容**:不传 template 时与传默认模板结果一致
- [x] **Step 2: 跑确认失败**
- [x] **Step 3: 实现**——_PLATFORM_PROMPT 按 spec 插槽顺序;`build_system_prompt(..., template=None→get_template(DEFAULT))`;`create_agent(..., template_id=DEFAULT)`;`default_task(workdir, template_id=DEFAULT)`;删除 _SYSTEM_PROMPT/_DEFAULT_TASK/_PROTOCOL 之外的定位常量;A2UI 示例泛化两处
- [x] **Step 4: 跑绿 + 全量回归**
- [x] **Step 5: Commit**

### Task 3: group_runs 透传 + web_app API

**Files:** Modify `session_store.py`、`web_app.py`;Extend `tests/test_agent_templates.py`(或新 web 段)

- [x] **Step 1: 追加失败测试**:group_runs 对含/不含 template_id 记录透传(含缺 run_start 兜底);POST /api/runs 带 template_id 落 run_start 且 sessions 详情可见;未知 template_id → 400;GET /api/templates 形状与认证(未登录 401)
- [x] **Step 2: 跑确认失败**
- [x] **Step 3: 实现**——group_runs 两分支加 `"template_id": r.get("template_id")`;ChatRequest.template_id 默认 market-research、注册表校验转 400;_Run.template_id;run_start 记录加字段;create_agent 透传;GET /api/templates
- [x] **Step 4: 跑绿 + 全量回归**
- [x] **Step 5: Commit**

### Task 4: fixture 跟进 + Agent.md 同步 + 全量回归

**Files:** Modify `tests/test_context_injection.py`、`tests/test_web_sessions.py`、`tests/test_ownership.py`、`tests/stub_server.py`、`Agent.md`

- [x] **Step 1:** 四个文件 fake `create_agent` 签名加 `template_id=...` kwarg(默认值兼容旧调用);确认 main.py 走默认模板无需改动
- [x] **Step 2:** Agent.md 更新:文件地图加 agent_templates.py;agent_core 职责改「平台模板」;API 表加 /api/templates 与 runs.template_id;提示词段说明插槽体系
- [x] **Step 3:** 全量测试绿(含 node 前端测试)
- [x] **Step 4: Commit**(文档与代码同 commit)