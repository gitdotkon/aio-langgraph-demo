# 会话管理改造 · 设计（2026-10-05）

## 1. 背景与目标

现状（改造前）：`session_id` 存在 `app.state` 上、进程级唯一；客户端传来的 id 被忽略；
上下文靠内存 `MemorySaver`；刷新页面聊天记录清空但服务端 thread 仍在；产物全部写
`/home/gem` 或 `./local_workspace` 根目录，互相覆盖。

目标（用户逐条确认）：

1. 页内会话标签栏，多会话并存、互不干扰，切换不打断运行中的任务
2. 会话与历史全量持久化：刷新、重启服务后能接回原会话继续问
3. 产物按会话拆目录，沙箱与本地降级两种模式行为一致
4. 发送区新增「先规划后执行 / 直接执行」开关
5. 规划模式下计划原地显示执行状态：完成条目划删除线，执行中条目高亮
6. 运行中锁定当前会话输入，只能「打断」或「后台执行」；其他会话照常可发

## 2. 核心决策

**JSONL 是唯一真源，取消 checkpointer。**
每次 run 前从会话文件重建历史消息，作为输入显式传给 agent，不再使用
`MemorySaver`/`SqliteSaver`。模型侧真源与 UI 侧真源是同一个文件，不会漂移；
不引入新依赖；每次进模型的 token 与原方案相同（原方案同样是全量历史）。

**文件当存储，但不许当数据库用。** 所有磁盘操作收进 `session_store.py`，
对外只暴露动词；`web_app.py` 内不得出现 `open()`。裁剪按整个 run 丢最老的，
绝不丢半截对话。

## 3. 存储

```
data/sessions/            # SESSIONS_DIR 可覆盖；已加入 .gitignore
  index.json              # 会话元数据，原子替换（tmp + os.replace）
  <sid>.jsonl             # 该会话的 run 与事件，append-only
```

记录类型（每行一个 JSON 对象）：

```json
{"t":"run_start","run_id":"a1b2c3d4","message":"…","plan_mode":true,"mode":"sandbox","working_dir":"/home/gem/a1b2…","ts":1730000000.0}
{"t":"event","run_id":"a1b2c3d4","seq":3,"event":{"role":"assistant","content":"…","tool_calls":[{"id":"call_1","name":"execute","args":{}}]}}
{"t":"run_end","run_id":"a1b2c3d4","status":"done","ts":1730000060.0}
```

`index.json`：`{"version":1,"sessions":[{"id","title","created_at","updated_at","order","closed","last_plan_mode"}]}`。

事件 schema 新增两处 id（历史重建的硬要求）：assistant 的每个 `tool_calls[i].id`、
tool 事件的 `tool_call_id`。缺失（老数据）时该条不参与模型历史重建，仍可正常渲染。

自愈：JSONL 单行解析失败跳过并计数（响应带 `corrupted_lines`）；`index.json` 损坏
时从 `*.jsonl` 重建（标题取首个 run 消息前 24 字）；index 引用了不存在的文件则标记
`missing`。裁剪阈值：每会话保留最近 50 个完整 run。

## 4. 后端

### `session_store.py`（新）
`list_sessions / create_session / update_session / delete_session / append / read_session /
rebuild_message_dicts / ensure_dirs`。纯 IO + 格式，不 import langchain、不 import web_app。

### `agent_core.py`
- `build_system_prompt(working_dir, *, sandbox_mode=True, plan_mode=True)`：执行协议段抽成
  `{PROTOCOL}` 占位，配 `_PROTOCOL_PLAN`（沿用现有已实测协议，含"不要等待用户确认"这句
  必需的显式指令）与 `_PROTOCOL_DIRECT`（直接执行、不输出计划、不要求步骤标记）。
- `session_subdir(base, sid)`：拼 `<base>/<sid>`，sid 限定 `[a-z0-9]` 防路径穿越。
- `open_backend(client=None, session_id=None)`：沙箱模式先 `mkdir -p` 会话子目录再把
  `backend.working_dir` 指过去（shell 会话 exec_dir 仍是 `/home/gem`，提示词里全是绝对路径）；
  本地模式先 `mkdir` 再以其为 `root_dir`。
- `messages_from_dicts(dicts)`：把重建出的消息字典转成 LangChain 消息对象。

### `web_app.py`
- `SESSIONS: dict[sid, _Session]` 是磁盘之上的激活缓存（LRU 20）；`RUNS` 仍按 run_id 全局，
  便于 stream/stop 只凭 run_id 工作。
- `_execute_run`：每条事件既进内存缓冲也落盘；启动前读历史重建消息；`plan_mode` 决定提示词；
  工作目录取会话子目录。
- API：新增 `GET|POST /api/sessions`、`PATCH|DELETE /api/sessions/{sid}`、
  `GET /api/sessions/{sid}`；`POST /api/runs` 的 `session_id` 改必填并新增 `plan_mode`，
  同会话已有 running run 返回 409；`GET /api/runs/{run_id}/stream` 加 `?skip=N`；
  `GET /api/config` 去掉 `session_id`、加 `sessions_root` 与 `default_plan_mode`；
  `/api/files` 默认根改为该会话子目录。
- 删除 `MemorySaver` 与 `/api/session/new`（由 `POST /api/sessions` 取代）。

## 5. 前端

- **会话标签栏** `.c-sessions`：聊天区顶部一条横向标签，显示标题（截断）+ 运行中圆点，
  右侧「＋」新建。切标签 = 换 `currentSid` → `GET /api/sessions/{sid}` 重建 → 有 running 则
  `attach(sid_run, skip=已加载条数)`。关标签 = `PATCH closed`（数据保留，可从列表重开）。
- **规划开关**：composer 内一个 `aria-pressed` 按钮「🗒 先规划后执行」，状态存会话
  （`last_plan_mode`），新会话默认开。
- **输入三态**：空闲（textarea 可写 + 发送 + 开关）／运行中（textarea 只读保留草稿，
  按钮换成「打断」「后台执行」）／已转后台（恢复可写 + 顶部状态芯片）。
- **计划清单卡**：纯函数 `derivePlanSteps(events)` 从事件流推导，渲染与历史重建共用一条路，
  天然幂等，不额外持久化字段。规则：
  1. 该 run 首条 assistant 消息里的有序列表，2–8 项、每项 ≤40 字 → 生成清单卡（全 pending）
  2. `✅\s*步骤\s*(\d+)` 命中 → 第 N 条 done（删除线）
  3. 出现带 `tool_calls` 的事件且仍有 pending → 第一个 pending 置 running（高亮）
  4. `done` 收尾只把当前 running 标 done，其余留 pending 并加浅色提示「未逐条汇报」；
     `cancelled`/`error` 把当前 running 标 failed
  5. 后续再出现有序列表不重置清单，只追加「Agent 调整了计划：<原文>」
  6. 直接执行模式不出清单卡

## 6. 迁移与兼容

- 已删除的 `/api/session/new` 与 `/api/config.session_id` 只被本项目前端使用，同步改掉即可。
- `local_workspace/` 根目录下的历史产物**不迁移**：改造后新产物写会话子目录，老文件留在根目录，
  文件面板默认进会话目录，可上一级查看。
- 老数据无 `tool_call_id`：渲染正常，仅该条工具消息不进模型历史。

## 7. 测试

- `tests/test_session_store.py`：零依赖自测脚本（`python tests/test_session_store.py`），
  覆盖建/列/改/删、append+read、坏行跳过计数、index 损坏重建、按 run 裁剪、路径穿越拒绝。
- `derivePlanSteps` 用同一份事件序列在前端自测页跑（文本打勾、工具推进、收尾、改计划）。
- 后端 curl 冒烟：建会话 → 发 run（plan_mode 两种）→ 读历史 → 同会话重复发返回 409 →
  重启服务后历史仍在。
- 端到端真跑一次消耗模型额度，需用户点头；平时用回放历史 run 验证渲染。

## 8. 实施顺序

`session_store.py` → 其自测 → `agent_core.py` → `web_app.py` → 后端冒烟 → 前端 →
浏览器验证 → `.gitignore`/`Agent.md`/`README.md` 同步提交。
