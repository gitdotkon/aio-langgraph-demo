# Skill 消费/注入设计文档（会话级挂载 + 全文进提示词）

日期:2026-12-20
状态:已与用户逐节确认
前置阅读:`Agent.md`、`2026-12-06-skill-center-design.md`(尤其第 9 节消费接口)、`2026-12-06-agent-template-design.md`
实施分支:独立分支(建议 `skill-injection`,基于 main tip)
平台路线:拆分 → Skill Center ✅ → **Skill 消费/注入(本 spec,提前做项目 4 的注入管道)** → MCP → Agent 生成

## 1. 背景与意图(为什么做)

Skill Center v1 只做了库(存储/API/管理界面),技能还没有被 Agent 真正用上。用户拍板提前做消费:原 skill-center spec 第 9 节预留的消费接口(`list_skills`/`get_skill`)现在落地为注入管道。项目 4(Agent 生成)将来可在会话级之上叠加定义级 `skill_ids`,两者不冲突。

用户已确认的三个关键决策:
1. **挂载粒度 = 会话级**:会话 meta 存 `skill_ids`(仿 `plan_mode` 模式),每次 run 从库里重读注入,admin 改技能下一 run 即生效。
2. **注入方式 = 全文进系统提示词**:新插槽 `{SKILLS}`,零新依赖、沙箱/本地两种运行模式同构;不做文件同步/渐进披露(留后续迭代)。
3. **失效处理 = 跳过 + 系统提示**:run 时挂载的技能损坏/被删 → 跳过该技能,事件流开头插 `role=system` 提示(仿降级提示),任务照常跑,不阻塞用户。

## 2. 目标 / 非目标 / 反目标

### 目标

1. `session_store` meta 新增 `skill_ids`(默认 `[]`,旧数据免迁移);`update_session` 支持修改,owner 校验不变。
2. `PATCH /api/sessions/{sid}` 接受 `skill_ids`,挂载时校验(形状/存在/非损坏/预算);`run_start` 记录挂载快照。
3. `context.py` 新增纯函数 `build_skills_block(skills)`;`agent_core.build_system_prompt` 新增 `{SKILLS}` 插槽与 `skills_block` 参数,`create_agent` 透传。
4. `_execute_run` 每 run 按会话 meta 重读技能库 → 失效跳过 + system 提示 → 拼块注入;正文不落 JSONL。
5. 前端发送区技能选择器(胶囊按钮 + 徽标 + 选择面板),每会话状态镜像,运行中禁改挂载。
6. CLI `main.py` 可选 `--skills id1,id2`,走同一拼块函数。

### 非目标(这次不做,架构留位)

- 定义级/模板级 `AgentDefinition.skill_ids`(项目 4 Agent 生成)。
- 渐进披露(常驻 name+description、正文按需读文件)、SKILL.md 文件同步到沙箱。
- run 级技能选择、`POST /api/sessions` 创建时带 skill_ids、技能中心详情里的挂载快捷入口。
- 技能版本历史、挂载审计报表。

### 反目标(做出来就算失败)

- 技能正文被写进会话 JSONL(它不是会话事实;JSONL 里只允许出现 id 列表与 system 提示文本)。
- 无技能挂载时系统提示词与现状不一致(现有逐字快照 fixture 必须继续绿)。
- admin 获得他人会话的挂载写豁免(会话写归属现状不变)。
- 为注入引入新依赖或新模块(方案 A:零新模块)。

## 3. 约束

- 零新增依赖;方案 A 完全仿照三层 context 注入链路:`session_store` meta → `context.py` 纯函数 → `agent_core` 插槽 → `web_app` 组装。
- 前端保持单文件、无框架、BEM `c-` 前缀、颜色只走 `:root --c-*`、`[hidden]` 全局兜底不单独补规则。
- 现有全部测试继续绿(尤其 `test_agent_templates.py` 逐字快照);测试零依赖脚本风格。
- Agent.md 随当次 commit 同步(文件地图/执行链路/API 表/前端约定)。

## 4. 考虑过的方案(Approaches)

| 备选 | 取舍 | 结论 |
|---|---|---|
| A. 仿 context 注入链路,零新模块(context.py 加纯函数 + agent_core 加插槽) | 与已验证的三层 context 注入同构,改动面最小,测试模式直接复用 | **选(用户确认)** |
| B. 新建独立模块 skill_injection.py | 边界更显式,但读库时机/owner 校验仍要 web_app 配合,多一个模块收益有限 | 否 |
| C. 渐进披露 + SKILL.md 文件同步到沙箱/本地 | 省 token,但要做双模式文件同步、多一轮工具调用,复杂度高 | 否(留后续迭代) |

挂载粒度与注入方式的备选(run 级选择/全库自动常驻;渐进披露)已在澄清阶段被用户否决,见第 1 节。

## 5. 数据模型与接口

### 会话 meta

- `skill_ids: list[str]`,默认 `[]`;旧会话无此字段一律视为 `[]`(免迁移,仿 owner 兜底姿态)。
- `update_session` 支持改 `skill_ids`;改不动 owner(防提权现状不变)。
- 去重保序;空数组 = 全部卸载。

### PATCH /api/sessions/{sid} 挂载校验(我的判断,用户已确认框架)

按序校验,任一失败 → 400 + 原因:
1. 每个 id 形状合法(`^[a-z0-9-]{3,32}$`,复用 skill_store 的 id 正则)且库中存在;
2. 损坏项拒绝挂载(挂载时能读到状态就当场拒绝;run 时跳过只是兜底后续变坏);
3. 数量 ≤5;
4. 正文总量 ≤128KB(=128×1024 字节,按挂载时库内现状 sum(body 字节))。

配套:`GET /api/skills` 列表项新增 `size` 字段(body 字节数,损坏项无)——前端选择器靠它做预算预检,不用逐个拉详情;`skill_store.list_skills` 输出同步扩展(现有列表形状测试随之更新)。

归属:本人全权;admin 对他人会话只读豁免不覆盖写(403);其他用户 404。全员可挂载自己会话(库全员浏览;技能是指令包不是凭据)。

### run 链路

- `POST /api/runs` **不加字段**——技能来自会话 meta。
- `run_start` 新增 `skill_ids`(run 启动时的挂载快照,仿 `template_id`);会话详情/group_runs 显式透传(含缺 run_start 兜底分支)。
- `_execute_run` 落 run_start 后按 meta 逐个 `skill_store.get_skill`(`to_thread`):
  - 损坏(`SkillCorrupted`)/已删(`SkillNotFound`)→ 跳过,事件流开头插一条 `role=system` 提示:「技能 <id> 不可用(<原因>),本次已跳过」(措辞仿降级提示;不含正文);任务照常跑。
  - run 时总量超 128KB(admin 后来把技能改大了)→ 按挂载顺序注入到预算用尽,其余跳过并同样 system 提示。
  - 拼块进系统提示词;正文不落 JSONL。
- 不变式沿用:注入身份/挂载永远是会话主人的(`run.owner == session.owner`)。

### 拼块与插槽

- `context.py` 纯函数 `build_skills_block(skills: list[dict]) -> str`:
  - 空列表返回 `""`;
  - 外层一句平台说明(「以下是本会话挂载的技能指令包,执行任务时遵循其中的流程知识」),每技能一段 `### 技能:{name}\n{description}\n\n{body}`;
  - 顺序 = 挂载顺序。
- `agent_core.build_system_prompt(..., skills_block: str = "")`:新插槽 `{SKILLS}` 位于 `{CONTEXT}` 之后、`{PROTOCOL}` 之前;空则整段移除(含尾随空行,仿 `{CONTEXT}` 的移除方式)——**无技能时提示词与现状逐字一致**。
- `create_agent(..., skills_block: str = "")` 透传;CLI/Web 共用。

### CLI

`main.py` 可选 `--skills id1,id2`(逗号分隔):逐个 get_skill,损坏/未知报错退出(命令行场景 fail-fast,与 web 的跳过兜底不同,文档明示);缺省无技能,行为不变。

### 前端(static/index.html)

- 发送区 `#planToggle` 旁新增「📚 技能」胶囊按钮 `#skillPickerBtn`,带挂载数徽标(0 时不显数字)。
- 点击弹 `#skillPickerModal`(复用 `.c-modal` 基类,Esc/点遮罩关闭):
  - 非损坏项 checkbox + name + description;损坏项置灰带「损坏」标记不可勾(视觉与技能中心 `--corrupt` 一致);
  - 底部预算提示(已选 n/5、总量 x/128KB,用列表 `size` 字段计算),超限时「保存」禁用并给出原因;
  - 保存 → `PATCH /api/sessions/{sid} {skill_ids}`,成功更新徽标,失败 toast 后端 detail。
- 每会话状态 `SKILL_IDS{sid:[...]}` 客户端镜像(仿 `PLAN_MODE{sid}`),`switchSession` 时从会话 meta 刷新。
- 三态锁 running 时选择器可打开查看,保存禁用(挂载变更下一 run 才生效,与运行中锁定输入机制一致);idle/background 可改。
- system 跳过提示复用现有 `role=system` 降级提示渲染样式,零新渲染逻辑。

## 6. 测试策略

- `tests/test_session_store.py` 增补:meta `skill_ids` round-trip、旧数据缺字段视为 `[]`、update 改 skill_ids 不动 owner。
- `tests/test_context_injection.py` 增补:`build_skills_block` 空/单/多技能拼块形状、顺序保持。
- 新文件 `tests/test_skill_mount.py`(web 层,仿 test_skills_api 的假 agent + SKILLS_DIR/SESSIONS_DIR/PLATFORM_DIR 临时目录隔离):
  - PATCH 挂载:正常 round-trip、未知 id 400、非法形状 400、损坏项 400、超数量 400、超总量 400、非本人 404、admin 写他人 403;
  - run 注入:假 agent 捕获系统提示词含技能 name/body;run_start 记录 skill_ids;JSONL 全程不含技能正文(反目标断言);
  - 失效兜底:挂载后手动损坏/删除技能文件 → run 照常完成、事件流含 system 跳过提示、提示不含正文;run 时超预算跳过分支;
  - 无技能 run:提示词与无插槽版本逐字一致(快照防漂移)。
- 现有全部测试继续绿;Agent.md 随实现 commit 同步。

## 7. 我的判断(builder 可直接执行,用户可否决)

- 预算:数量 ≤5、正文总量 ≤128KB(128×1024 字节);挂载时按库内现状校验,run 时按挂载顺序注入到预算用尽、其余跳过+提示。
- 损坏项挂载当场 400 拒绝;run 时跳过只兜底"挂载后才变坏/被删"。
- `POST /api/sessions` 不带 skill_ids(创建后 PATCH 挂载);技能中心详情不加挂载快捷入口(选择器唯一入口)。
- run_start 记挂载快照(非实际注入结果);实际跳过情况由 system 事件可见。
- CLI 对未知/损坏技能 fail-fast 报错退出(web 才跳过兜底)。
- 运行中(running)禁改挂载,background/idle 可改。

## 8. 留给 builder 的决策

- `{SKILLS}` 空段移除的具体替换写法(对齐 `{CONTEXT}` 的既有方式,保逐字快照)。
- 选择面板 DOM 细节与徽标样式;commit 拆分。

## 9. 与后续项目的接口

- 项目 4(Agent 生成):定义级 `skill_ids` 叠加在会话级之上(合并去重规则届时设计);本 spec 的 `build_skills_block`/`{SKILLS}` 插槽直接复用。
- 渐进披露/文件同步若将来立项,替换的是"正文到达 Agent 的通道",挂载/校验/预算/失效语义可原样保留。