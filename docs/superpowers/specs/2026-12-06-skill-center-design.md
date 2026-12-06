# Skill Center(技能库)设计文档

日期:2026-12-06
状态:待评审
前置阅读:`Agent.md`、enterprise-context spec、`2026-12-06-agent-template-design.md`
实施分支:独立分支(建议 `skill-center`,基于 `agent-template` 分支 tip;顺序在拆分之后)
平台路线:拆分 → **Skill Center(本 spec)** → MCP → Agent 生成

## 1. 背景与意图(为什么做)

平台路线第 2 站。用户拍板:**skill = 指令包(SKILL.md 式)**——打包的提示词/流程知识,与 MCP(工具能力)职责分离、不重叠。**v1 只做库**(用户拍板):浏览/管理,消费点在 Agent 生成(项目 4),不做会话级挂载。

为什么现在做:Agent 生成需要技能注册表作为组件来源;先把存储/管理/校验立住,注入管道留给项目 4。

## 2. 目标 / 非目标 / 反目标

### 目标

1. `skill_store.py` 独占 `data/skills/` 文件 IO:每技能一个 `<id>/SKILL.md`(frontmatter `name`/`description` + markdown 正文);原子写(tmp + `os.replace`)、threading 锁、损坏兜底。
2. API(需登录,沿用登录分支认证):`GET /api/skills` 列表、`GET /api/skills/{id}` 全文;`POST /api/skills`、`PUT /api/skills/{id}`、`DELETE /api/skills/{id}` 仅 admin。
3. Center 前端:单文件 `static/index.html` 内新增技能中心视图——列表 + 详情阅读 + admin 新建/编辑/删除;原生 JS、沿用 `--c-*` 设计令牌。
4. 校验:id 正则 `^[a-z0-9-]{3,32}$`;frontmatter `name`/`description` 必填;正文非空;单文件上限 64KB(我的判断)。

### 非目标(这次不做,架构留位)

- 会话级 / 定义级挂载与注入(项目 4 Agent 生成)。
- 附件 / 附带脚本 / zip 导入 / 从 Claude skills 目录批量导入。
- 技能版本历史、市场 / 分享、渐进披露加载。

### 反目标(做出来就算失败)

- 技能内容被写进会话 JSONL(它不是会话事实)。
- 普通用户能改技能库(所有权混淆:admin 管库、全员浏览)。
- 为库引入新依赖。
- Center 变成代码执行入口(skill 是指令包,不是可执行工具)。

## 3. 约束

- 零新增依赖;「文件只当存储用,不当数据库用」;单一模块独占 IO(仿 session_store)。
- 前端保持单文件、无框架、BEM `c-` 前缀、颜色只走 `:root --c-*`。
- 登录分支的认证/角色现状为前提(admin/user);现有测试继续绿;测试零依赖脚本风格。
- Agent.md 随当次 commit 同步。

## 4. 考虑过的方案(Approaches)

| 备选 | 取舍 | 结论 |
|---|---|---|
| A. 目录库 `<id>/SKILL.md` + `skill_store.py` | 与 session_store 同哲学;SKILL.md 与 Claude skills 同构,将来可直接导入导出;目录扫描即索引,无需 index.json | **选**(唯一合理路) |
| B. 单 JSON 文件存全部技能 | 大文本塞 JSON 难编辑、丢失 SKILL.md 便携性 | 否 |
| C. append-only JSONL | 技能是可变文档,不是事件流 | 否 |

## 5. 数据模型与接口

### SKILL.md 格式

```markdown
---
name: 市场调研流程
description: 一句话说明(供未来 Agent 生成时选择展示)
---
正文:markdown 指令/流程知识
```

frontmatter 契约(我的判断):**宽容解析**——必填 name/description;额外键(allowed-tools/license/metadata 等) tolerated、不算损坏;update 时从解析出的有序键值重写 frontmatter,**保留未知键**(注释不保留,文档明示);引号值按简单规则去引号。这样手工放入的 Claude SKILL.md 不会被误判损坏、也不会被 PUT 静默剥键。`updated_at` 取**文件 mtime**(我的判断):不污染 SKILL.md 格式、保便携性;git checkout/复制会重置 mtime,demo 可接受,文档明示。

### skill_store.py 动词

`list_skills() / get_skill(id) / create_skill(id, name, description, body) / update_skill(id, ...) / delete_skill(id)`;
异常:`SkillNotFound`、非法 id/缺 frontmatter/空正文/超大小 → `ValueError`。
损坏兜底与生命周期(我的判断,builder 审查后定):损坏 = frontmatter 缺失/不可解析、缺 name/description、空正文,或目录名不合法 id。列表**不隐藏**损坏项,返回 `{id, corrupted:true}`(无 name/description)供 UI 链接修复;`GET` 损坏项 → 409 + 原因;admin `PUT` 可整体覆写修复、`DELETE` 可删——技能是 admin 管理的内容而非凭据,不走 users.json 那种「隔离拒碰」姿态。目录可用 `SKILLS_DIR` 环境变量覆盖(默认 `./data/skills`)。

### API 形状

- `GET /api/skills` → `{"skills":[{id,name,description,updated_at} 或 {id,corrupted:true}]}`(全员;损坏项带标记、不隐藏)
- `GET /api/skills/{id}` → `{id,name,description,body,updated_at}`(全员;不存在 404;损坏 409)
- `POST /api/skills {id,name,description,body}`(admin;重复 id 409)
- `PUT /api/skills/{id} {name?,description?,body?}`(admin;可修复损坏项;保留未知 frontmatter 键)
- `DELETE /api/skills/{id}`(admin;真删目录)
- 非 admin 写操作 403;未登录 401。

### 前端

技能中心入口与现有面板体系并列(具体 DOM/视图组织 builder 定);列表卡片 + 详情 markdown 渲染(复用现有手写渲染器);admin 才见新建/编辑/删除按钮;编辑为 textarea + name/description 表单。

## 6. 测试策略

- `tests/test_skill_store.py`:CRUD、原子性、损坏项列表可见/GET 409/PUT 修复/DELETE、未知 frontmatter 键 round-trip 保留、id/大小/必填校验、`SKILLS_DIR` 隔离。
- web 层测试(并入现有风格新文件 `tests/test_skills_api.py`):未登录 401、用户写 403、admin CRUD、列表/详情形状、重复 id 409。
- 现有全部测试继续绿。

## 7. 我的判断(builder 可直接执行,用户可否决)

- admin 管库、全员浏览;v1 仅 SKILL.md、无附件。
- 新建 = 表单 + textarea;可选上传 `.md` 文件解析 frontmatter(手写简单 `---` 块解析,零依赖)。
- 单文件 64KB 上限;损坏列表跳过 + 计数。
- 不做 index.json:目录扫描即索引(技能量级小)。
- 损坏生命周期:列表可见+标记、GET 409、admin PUT 修复/DELETE 删(builder 审查问题 1 的自决)。
- frontmatter 宽容解析+保留未知键;updated_at = 文件 mtime(builder 审查问题 2/3 的自决)。

## 8. 留给 builder 的决策

- Center 视图的 DOM 结构与导航位置;frontmatter 解析的具体实现。
- commit 拆分;与 `agent-template` 分支的基线/合并顺序执行细节。

## 9. 与后续项目的接口

项目 4(Agent 生成)消费 `list_skills` / `get_skill`;`AgentDefinition.skill_ids` 引用技能 id;注入管道(常驻 name+description、正文随 run 注入,渐进披露以后再说)在项目 4 设计,本 spec 不预埋。