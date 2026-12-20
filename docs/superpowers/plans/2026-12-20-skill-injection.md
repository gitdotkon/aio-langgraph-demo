# Skill 消费/注入实施计划（会话级挂载 + 全文进提示词）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让技能库真正被 Agent 用上：会话级挂载 skill_ids，每次 run 全文注入系统提示词，失效跳过 + 系统提示。

**Architecture:** 完全仿照三层 context 注入链路（方案 A，零新模块）：session_store meta 存 skill_ids → context.py 纯函数拼块 → agent_core `{SKILLS}` 插槽 → web_app._execute_run 每 run 重读组装。前端发送区加技能选择器。

**Tech Stack:** Python 3 / FastAPI / DeepAgents（现有依赖，零新增）；前端单文件原生 JS；测试零依赖脚本（`python tests/xxx.py` / `node tests/xxx.js`，无 pytest）。

**Spec:** `docs/superpowers/specs/2026-12-20-skill-injection-design.md`（实施前必读，与本计划同仓）

## Global Constraints

- 零新增依赖、零新模块（方案 A）；测试零依赖脚本风格，现有全部测试继续绿。
- **技能正文绝不写进会话 JSONL**（JSONL 只允许 id 列表与 system 提示文本）——每个 run 级测试都要断言。
- **无技能挂载时系统提示词与现状逐字一致**（`tests/fixtures/market_research_prompt_snapshot.txt` 快照必须继续绿）。
- 预算 exact 值：数量 ≤5；正文总量 ≤128KB = 128×1024 = 131072 字节（只算 body 的 UTF-8 字节数）。
- id 正则复用 `skill_store.SKILL_ID_RE = ^[a-z0-9-]{3,32}$`。
- admin 对他人会话**只读豁免不覆盖写**（挂载 PATCH 走 `_require_session(write=True)` 现状）。
- 前端：BEM `c-` 前缀、颜色只走 `:root --c-*`（次要色变量是 `--c-fg-muted`）、`[hidden]` 全局兜底已存在勿补规则、单文件无框架。
- Agent.md 的修改必须随当次 commit 提交（仓库级 git 身份已配好，commit 无需 `-c`）。
- 实施分支：`git checkout -b skill-injection`（基于 main tip）；每任务一 commit。
- 运行测试统一用 `.venv/bin/python tests/xxx.py`（项目用 uv，`.venv` 已存在）。

## File Structure

| 文件 | 动作 | 职责变化 |
|---|---|---|
| `session_store.py` | 改 | meta 增 `skill_ids`（create/update/list/get/重建兜底）；`group_runs` 两分支透传 |
| `skill_store.py` | 改 | `list_skills` 列表项增 `size`（body 字节数） |
| `context.py` | 改 | 新增纯函数 `build_skills_block(skills)` |
| `agent_core.py` | 改 | `_PLATFORM_PROMPT` 增 `{SKILLS}` 插槽；`build_system_prompt`/`create_agent` 增 `skills_block` 参数 |
| `web_app.py` | 改 | `SessionPatch.skill_ids` + `_validate_skill_mount`；`_execute_run` 读库/跳过/拼块/注入；run_start 记 skill_ids |
| `main.py` | 改 | `--skills id1,id2` 可选参数（fail-fast） |
| `static/index.html` | 改 | 发送区 `#skillPickerBtn` + `#skillPickerModal` + `SKILL_IDS` 镜像 + 纯函数 `skillSelectionBudget` |
| `tests/test_session_store.py` | 改 | skill_ids round-trip/旧数据兜底/group_runs 透传 |
| `tests/test_skill_store.py`、`tests/test_skills_api.py` | 改 | 列表形状断言加 `size` |
| `tests/test_context_injection.py`、`tests/test_agent_templates.py` | 改 | 拼块形状/插槽位置/空技能快照 |
| `tests/test_skill_mount.py` | 新建 | web 层挂载校验 + run 注入 + 失效兜底 + CLI 参数解析 |
| `tests/test_skill_picker.js` | 新建 | 前端预算纯函数（从 index.html 抠出 eval，防漂移） |
| `Agent.md` | 改 | 文件地图/执行链路/API 表/前端约定同步 |

---

### Task 1: session_store 会话 meta 支持 skill_ids

**Files:**
- Modify: `session_store.py`（create_session / update_session / list_sessions / get_session / _session_from_file / group_runs）
- Test: `tests/test_session_store.py`

**Interfaces:**
- Consumes: 无（存储层不 import skill_store，形状/存在校验是 web 层职责）
- Produces: meta 字段 `skill_ids: list[str]`（默认 `[]`）；`update_session(sid, skill_ids=[...])`（去重保序，非字符串数组抛 `ValueError`）；`group_runs` 每个 run 带 `"skill_ids": list`（老记录/兜底分支为 `[]`）

- [ ] **Step 1: 写失败测试**——在 `tests/test_session_store.py` 末尾的总结块（`print()` + `if FAILURES:`）**之前**插入：

```python
# ------------------------------------------------------------------ skill_ids 挂载
case("skill_ids 会话级挂载")
sk_sid = ss.create_session(owner="alice")["id"]
check("新会话 skill_ids 默认 []", ss.get_session(sk_sid)["skill_ids"] == [])
ss.update_session(sk_sid, skill_ids=["demo-skill", "demo-skill", "other-skill"])
got_meta = ss.get_session(sk_sid)
check("update 去重保序", got_meta["skill_ids"] == ["demo-skill", "other-skill"], str(got_meta))
check("update 不动 owner", got_meta["owner"] == "alice")
check("list 也带 skill_ids",
      next(s for s in ss.list_sessions() if s["id"] == sk_sid)["skill_ids"] == ["demo-skill", "other-skill"])
ss.update_session(sk_sid, skill_ids=[])
check("空数组 = 全部卸载", ss.get_session(sk_sid)["skill_ids"] == [])
try:
    ss.update_session(sk_sid, skill_ids="not-a-list")
    check("非数组抛 ValueError", False)
except ValueError:
    check("非数组抛 ValueError", True)

# 旧数据缺字段：手工造一个无 skill_ids 的 index 项
import json as _json
_idx_path = Path(tmp) / "index.json"
_idx = _json.loads(_idx_path.read_text(encoding="utf-8"))
for _s in _idx["sessions"]:
    _s.pop("skill_ids", None)
_idx_path.write_text(_json.dumps(_idx, ensure_ascii=False), encoding="utf-8")
check("旧数据缺字段视为 []", ss.get_session(sk_sid)["skill_ids"] == [])

# group_runs 透传（两分支）
ss.append(sk_sid, {"t": "run_start", "run_id": "sk0", "message": "旧记录"})
ss.append(sk_sid, {"t": "run_start", "run_id": "sk1", "message": "m", "skill_ids": ["demo-skill"]})
_g = ss.group_runs(ss.read_session(sk_sid)["records"])
check("group_runs 透传 skill_ids", next(r for r in _g if r["id"] == "sk1")["skill_ids"] == ["demo-skill"])
check("老 run_start 无字段 → []", next(r for r in _g if r["id"] == "sk0")["skill_ids"] == [])
_orphan = ss.group_runs([{"t": "event", "run_id": "sk2", "event": {"role": "user", "content": "x"}}])
check("缺 run_start 兜底分支带 skill_ids=[]", _orphan[0]["skill_ids"] == [])

# index 损坏重建：从最近 run_start 恢复挂载快照
_idx_path.write_text("{损坏", encoding="utf-8")
check("重建后 skill_ids 从 run_start 恢复", ss.get_session(sk_sid)["skill_ids"] == ["demo-skill"])
```

- [ ] **Step 2: 跑测试确认失败**：`.venv/bin/python tests/test_session_store.py`，预期新增用例 FAIL（KeyError `skill_ids`）。
- [ ] **Step 3: 实现**——`session_store.py` 六处：

`create_session` meta 字典 `"last_plan_mode"` 行后加：
```python
            "skill_ids": [],
```
`_session_from_file` meta 字典 `"last_plan_mode": True,` 行后加 `"skill_ids": [],`；其 `run_start` 分支 `meta["last_plan_mode"] = ...` 行后加：
```python
                    meta["skill_ids"] = list(rec.get("skill_ids") or [])
```
`update_session`：allowed 集合加 `"skill_ids"`，docstring 同步；`last_plan_mode` 归一化块后加：
```python
        if "skill_ids" in patch:
            ids = patch["skill_ids"]
            if not isinstance(ids, list) or any(not isinstance(x, str) for x in ids):
                raise ValueError("skill_ids 须为字符串数组")
            patch["skill_ids"] = list(dict.fromkeys(ids))
```
`list_sessions`：`item.setdefault("run_count", 0)` 行后加 `item.setdefault("skill_ids", [])`。
`get_session`：`item["owner"] = _owner(item)` 行前加 `item.setdefault("skill_ids", [])`。
`group_runs` 两分支的 run 字典各加一行（`"template_id"` 行后）：
```python
                "skill_ids": list(r.get("skill_ids") or []),
```
（兜底分支缩进为 16 空格，与相邻键对齐。）

- [ ] **Step 4: 跑测试确认通过**：`.venv/bin/python tests/test_session_store.py` 全绿；再跑 `.venv/bin/python tests/test_web_sessions.py` 与 `.venv/bin/python tests/test_templates_api.py` 确认无回归。
- [ ] **Step 5: commit**：`git add session_store.py tests/test_session_store.py && git commit -m "feat(sessions): meta 支持 skill_ids 会话级挂载——去重保序/旧数据兜底/group_runs 透传"`

---

### Task 2: skill_store 列表项增加 size 字段

**Files:**
- Modify: `skill_store.py:136-156`（list_skills）
- Test: `tests/test_skill_store.py`、`tests/test_skills_api.py`

**Interfaces:**
- Consumes: `_read_parsed(sid) -> (meta, body, mtime)`（现有）
- Produces: `list_skills()` 健康项形状 `{id, name, description, updated_at, size}`，`size = len(body.encode("utf-8"))`；损坏项仍 `{id, corrupted: True}`（无 size）。前端预算预检与 web 挂载校验都消费它。

- [ ] **Step 1: 改两处形状断言（失败测试）**：

`tests/test_skill_store.py` 第 52-53 行替换为：
```python
check("list 形状 {id,name,description,updated_at,size}",
      listed and set(listed[0]) == {"id", "name", "description", "updated_at", "size"}, str(listed))
check("size = body UTF-8 字节数", listed[0]["size"] == len(got["body"].encode("utf-8")), str(listed[0]))
```
`tests/test_skills_api.py` 第 53-54 行替换为：
```python
    check("列表形状 {id,name,description,updated_at,size}",
          listed and set(listed[0]) == {"id", "name", "description", "updated_at", "size"}, str(listed))
    check("size = body 字节数", listed[0]["size"] == len("# 流程\n1. 做".encode("utf-8")), str(listed[0]))
```
- [ ] **Step 2: 跑测试确认失败**：`.venv/bin/python tests/test_skill_store.py` 与 `.venv/bin/python tests/test_skills_api.py`，预期形状断言 FAIL。
- [ ] **Step 3: 实现**——`list_skills` 中 `meta, _body, mtime = _read_parsed(sid)` 改为 `meta, body, mtime = _read_parsed(sid)`；append 改为：
```python
        out.append({"id": sid, "name": meta["name"], "description": meta["description"],
                    "updated_at": mtime, "size": len(body.encode("utf-8"))})
```
- [ ] **Step 4: 跑测试确认通过**：两个测试文件全绿。
- [ ] **Step 5: commit**：`git add skill_store.py tests/test_skill_store.py tests/test_skills_api.py && git commit -m "feat(skills): 列表项增加 size 字段——挂载预算预检不用逐个拉详情"`

---

### Task 3: build_skills_block 纯函数 + {SKILLS} 插槽

**Files:**
- Modify: `context.py`（追加纯函数）、`agent_core.py:37-117`（_PLATFORM_PROMPT）、`agent_core.py:153-177`（build_system_prompt）、`agent_core.py:351-367`（create_agent）
- Test: `tests/test_context_injection.py`、`tests/test_agent_templates.py`

**Interfaces:**
- Consumes: `get_skill` 返回的 dict 形状 `{id, name, description, body, updated_at}`（Task 2 不改 get_skill）
- Produces: `context.build_skills_block(skills: list[dict]) -> str`（空列表返回 `""`）；`agent_core.build_system_prompt(working_dir, *, sandbox_mode=True, plan_mode=True, context_block="", skills_block="", template=None)`；`create_agent(backend, *, plan_mode=True, context_block="", skills_block="", template_id=DEFAULT)`。Task 5/6 按此签名透传。

- [ ] **Step 1: 写失败测试**——`tests/test_context_injection.py` 总结块前插入：

```python
# ------------------------------------------------------------------ 技能拼块
from context import build_skills_block  # noqa: E402

check("空技能列表返回空串", build_skills_block([]) == "")
_one = build_skills_block([{"name": "调研流程", "description": "一句话", "body": "# 步骤\n1. 做"}])
check("单技能含名称/描述/正文", "调研流程" in _one and "一句话" in _one and "# 步骤" in _one)
check("拼块带平台说明", "技能指令包" in _one)
_two = build_skills_block([
    {"name": "甲", "description": "d1", "body": "B1_MARKER"},
    {"name": "乙", "description": "d2", "body": "B2_MARKER"},
])
check("顺序 = 传入顺序", _two.index("B1_MARKER") < _two.index("B2_MARKER"))
```
`tests/test_agent_templates.py` 总结块前插入：
```python
# {SKILLS} 插槽：位置正确、空则整段移除（逐字快照不破）
ps = ac.build_system_prompt("/w", context_block="CTX_MARKER", skills_block="SKILL_MARKER")
check("skills 注入在 context 后协议前",
      ps.index("CTX_MARKER") < ps.index("SKILL_MARKER") < ps.index("执行协议"))
check("空 skills 不留占位", "{SKILLS}" not in p)
check("不传 skills_block == 逐字快照", ac.build_system_prompt("/home/gem") == snapshot)
check("空串 skills_block == 逐字快照", ac.build_system_prompt("/home/gem", skills_block="") == snapshot)
```
- [ ] **Step 2: 跑测试确认失败**：两个测试文件，预期 ImportError（build_skills_block 不存在）/ TypeError（skills_block 参数不存在）。
- [ ] **Step 3: 实现**——`context.py` 末尾追加：

```python
_SKILLS_INTRO = (
    "## 技能指令包（平台注入）\n"
    "以下是本会话挂载的技能指令包，执行任务时遵循其中的流程知识。"
)


def build_skills_block(skills: list[dict]) -> str:
    """技能拼块（纯函数）：顺序 = 挂载顺序；空列表返回 ""（插槽整段移除）。

    与 build_context_block 同一哲学：注入内容只进系统提示词，不落会话 JSONL。
    """
    if not skills:
        return ""
    sections = [_SKILLS_INTRO]
    for s in skills:
        sections.append(f"### 技能：{s['name']}\n{s['description']}\n\n{s['body']}")
    return "\n\n".join(sections)
```
`agent_core.py`：`_PLATFORM_PROMPT` 中 `{CONTEXT}` 与 `{PROTOCOL}` 之间改为：
```
{CONTEXT}

{SKILLS}

{PROTOCOL}
```
`build_system_prompt` 签名在 `context_block` 后加 `skills_block: str = ""`；context 处理块后加：
```python
    if skills_block:
        prompt = prompt.replace("{SKILLS}", skills_block)
    else:
        prompt = prompt.replace("{SKILLS}\n\n", "")
```
`create_agent` 签名加 `skills_block: str = ""`，`build_system_prompt(...)` 调用加 `skills_block=skills_block`。docstring 各补一句。
- [ ] **Step 4: 跑测试确认通过**：`.venv/bin/python tests/test_context_injection.py`、`.venv/bin/python tests/test_agent_templates.py` 全绿（**逐字快照必须绿**）。
- [ ] **Step 5: commit**：`git add context.py agent_core.py tests/test_context_injection.py tests/test_agent_templates.py && git commit -m "feat(prompt): {SKILLS} 插槽 + build_skills_block 拼块——空技能逐字快照不破"`

---

### Task 4: PATCH 挂载校验（web 层）

**Files:**
- Modify: `web_app.py`（SessionPatch 模型、patch_session_api、新增 `_validate_skill_mount` 与两个预算常量）
- Test: `tests/test_skill_mount.py`（新建，本任务写挂载部分；Task 5 续写 run 部分）

**Interfaces:**
- Consumes: `skill_store.valid_skill_id / get_skill / SkillNotFound / SkillCorrupted`；`store_update(sid, skill_ids=[...])`（Task 1）
- Produces: `PATCH /api/sessions/{sid}` 接受 `skill_ids: list[str]`；`web_app.MAX_MOUNTED_SKILLS = 5`、`web_app.MAX_MOUNTED_BYTES = 128 * 1024`；`_validate_skill_mount(ids: list[str]) -> list[str]`（同步阻塞，失败抛 `ValueError`，调用方 `to_thread` + 转 400）。Task 5 复用两个常量。

- [ ] **Step 1: 写失败测试**——新建 `tests/test_skill_mount.py`：

```python
"""技能挂载 + run 注入的零依赖自测：`python tests/test_skill_mount.py`

覆盖 spec §5/§6：PATCH 挂载校验（形状/存在/损坏/预算/归属）、run 注入
（run_start 快照/提示词含正文/正文不落 JSONL）、失效跳过 + system 提示、
run 时超预算跳过、CLI --skills 参数解析。假 agent 捕获 create_agent 入参。
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

TMP = tempfile.mkdtemp(prefix="skill-mount-")
SKILLS_TMP = tempfile.mkdtemp(prefix="skill-mount-skills-")
os.environ["SESSIONS_DIR"] = TMP
os.environ["SKILLS_DIR"] = SKILLS_TMP
os.environ["PLATFORM_DIR"] = tempfile.mkdtemp(prefix="skill-mount-platform-")
os.environ["ADMIN_INITIAL_PASSWORD"] = "test-admin-pass"

import agent_templates as at  # noqa: E402
import skill_store  # noqa: E402
import web_app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from langchain_core.messages import AIMessage  # noqa: E402

FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (f"  <- {detail}" if not cond and detail else ""))
    if not cond:
        FAILURES.append(name)


class _FakeBackend:
    mode = "local"
    working_dir = str(Path(TMP) / "workspace")

    def close(self):
        pass


class _FakeAgent:
    async def astream(self, inp, **kwargs):
        base = list(inp["messages"])
        yield {"messages": base + [AIMessage(content="总结")]}


AGENT_KWARGS: list[dict] = []


def _fake_create_agent(backend, *, plan_mode, context_block="", template_id=at.DEFAULT_TEMPLATE_ID,
                       skills_block=""):
    AGENT_KWARGS.append({"skills_block": skills_block})
    return _FakeAgent()


web_app.open_backend = lambda client=None, session_id=None, *, user=None: _FakeBackend()
web_app.sandbox_reachable = lambda: False
web_app.create_agent = _fake_create_agent


def wait_done(client, run_id: str, timeout: float = 5.0) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        for item in client.get("/api/runs").json()["runs"]:
            if item["id"] == run_id and item["status"] != "running":
                return item["status"]
        time.sleep(0.05)
    return "timeout"


def jsonl_text(sid: str) -> str:
    return (Path(TMP) / f"{sid}.jsonl").read_text(encoding="utf-8")


def run_start_rec(sid: str, rid: str) -> dict | None:
    for line in jsonl_text(sid).splitlines():
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if rec.get("t") == "run_start" and rec.get("run_id") == rid:
            return rec
    return None


with TestClient(web_app.app) as client:
    client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass"})
    for sid_, name in [("skill-a", "技能甲"), ("skill-b", "技能乙")]:
        r = client.post("/api/skills", json={
            "id": sid_, "name": name, "description": "一句话", "body": f"BODY_MARKER_{sid_}"})
        check(f"建技能 {sid_} 200", r.status_code == 200, r.text)
    sid = client.post("/api/sessions", json={"title": "挂载"}).json()["session"]["id"]

    # ---------------------------------------------------------- PATCH 挂载校验
    ok = client.patch(f"/api/sessions/{sid}", json={"skill_ids": ["skill-a", "skill-b", "skill-a"]})
    check("挂载 200 去重保序", ok.status_code == 200
          and ok.json()["session"]["skill_ids"] == ["skill-a", "skill-b"], ok.text)
    check("会话详情可见 skill_ids",
          client.get(f"/api/sessions/{sid}").json()["session"]["skill_ids"] == ["skill-a", "skill-b"])
    check("未知 id → 400", client.patch(f"/api/sessions/{sid}",
          json={"skill_ids": ["no-such"]}).status_code == 400)
    check("非法形状 → 400", client.patch(f"/api/sessions/{sid}",
          json={"skill_ids": ["BAD_ID"]}).status_code == 400)
    (Path(SKILLS_TMP) / "broken-mount").mkdir()
    (Path(SKILLS_TMP) / "broken-mount" / "SKILL.md").write_text("没有 frontmatter", encoding="utf-8")
    check("损坏项拒绝挂载 → 400", client.patch(f"/api/sessions/{sid}",
          json={"skill_ids": ["broken-mount"]}).status_code == 400)
    for i in range(6):
        client.post("/api/skills", json={"id": f"tiny-{i}", "name": "n", "description": "d", "body": "x"})
    check("超数量（6>5）→ 400", client.patch(f"/api/sessions/{sid}",
          json={"skill_ids": [f"tiny-{i}" for i in range(6)]}).status_code == 400)
    big_body = "x" * (64 * 1024 - 100)  # 单技能限 64KB（含 frontmatter），留余量
    for i in range(3):
        client.post("/api/skills", json={"id": f"big-{i}", "name": "n", "description": "d", "body": big_body})
    check("超总量（3×~64KB>128KB）→ 400", client.patch(f"/api/sessions/{sid}",
          json={"skill_ids": [f"big-{i}" for i in range(3)]}).status_code == 400)
    check("空数组卸载 200", client.patch(f"/api/sessions/{sid}",
          json={"skill_ids": []}).json()["session"]["skill_ids"] == [])
    client.patch(f"/api/sessions/{sid}", json={"skill_ids": ["skill-a", "skill-b"]})

    # 归属：user1 碰 admin 的会话 404；admin 碰 user1 的会话写 403
    client.post("/api/admin/users", json={"username": "user1", "password": "u1-pass-123", "role": "user"})
    client.post("/api/auth/login", json={"username": "user1", "password": "u1-pass-123"})
    check("非本人会话 PATCH → 404", client.patch(f"/api/sessions/{sid}",
          json={"skill_ids": []}).status_code == 404)
    u_sid = client.post("/api/sessions", json={"title": "user1"}).json()["session"]["id"]
    check("user1 挂载自己会话 200", client.patch(f"/api/sessions/{u_sid}",
          json={"skill_ids": ["skill-a"]}).status_code == 200)
    client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass"})
    check("admin 写他人会话 → 403", client.patch(f"/api/sessions/{u_sid}",
          json={"skill_ids": []}).status_code == 403)

print()
if FAILURES:
    print(f"{len(FAILURES)} 条失败: {FAILURES}")
    sys.exit(1)
print("全部通过")
```
- [ ] **Step 2: 跑测试确认失败**：`.venv/bin/python tests/test_skill_mount.py`，预期挂载 round-trip FAIL（skill_ids 被 SessionPatch 忽略 → 400「没有要改的字段」）。
- [ ] **Step 3: 实现**——`web_app.py`：

`SessionPatch` 加字段：
```python
    skill_ids: list[str] | None = None
```
技能中心段之前（或 `_require_session` 附近）加常量与校验函数：
```python
MAX_MOUNTED_SKILLS = 5
MAX_MOUNTED_BYTES = 128 * 1024  # 正文总量预算（只算 body UTF-8 字节，spec §7）


def _validate_skill_mount(ids: list[str]) -> list[str]:
    """挂载校验（同步阻塞，调用方 to_thread）：形状/存在/非损坏/预算；失败 ValueError。"""
    if not isinstance(ids, list) or any(not isinstance(x, str) for x in ids):
        raise ValueError("skill_ids 须为字符串数组")
    ids = list(dict.fromkeys(ids))
    if len(ids) > MAX_MOUNTED_SKILLS:
        raise ValueError(f"最多挂载 {MAX_MOUNTED_SKILLS} 个技能")
    total = 0
    for sk_id in ids:
        if not skill_store.valid_skill_id(sk_id):
            raise ValueError(f"非法 skill id: {sk_id!r}")
        try:
            skill = skill_store.get_skill(sk_id)
        except skill_store.SkillNotFound:
            raise ValueError(f"技能不存在: {sk_id}") from None
        except skill_store.SkillCorrupted as exc:
            raise ValueError(f"技能已损坏，无法挂载: {sk_id}（{exc}）") from None
        total += len(skill["body"].encode("utf-8"))
    if total > MAX_MOUNTED_BYTES:
        raise ValueError(f"技能正文总量超过 {MAX_MOUNTED_BYTES // 1024}KB 上限")
    return ids
```
`patch_session_api` 在 `if req.plan_mode is not None:` 块后、`if not fields:` 前加：
```python
    if req.skill_ids is not None:
        try:
            fields["skill_ids"] = await asyncio.to_thread(_validate_skill_mount, req.skill_ids)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
```
- [ ] **Step 4: 跑测试确认通过**：`.venv/bin/python tests/test_skill_mount.py` 全绿；`.venv/bin/python tests/test_web_sessions.py` 无回归。
- [ ] **Step 5: commit**：`git add web_app.py tests/test_skill_mount.py && git commit -m "feat(skills): 会话挂载 PATCH 校验——形状/存在/损坏/数量/总量预算"`

---

### Task 5: run 注入 + 失效跳过 + run_start 快照

**Files:**
- Modify: `web_app.py`（import 行、_execute_run）
- Test: `tests/test_skill_mount.py`（续写 run 部分）

**Interfaces:**
- Consumes: `build_skills_block(skills)`（Task 3）、`create_agent(..., skills_block=...)`（Task 3）、`MAX_MOUNTED_BYTES`（Task 4）、meta `skill_ids`（Task 1）
- Produces: `run_start` 记录含 `"skill_ids": [...]`（启动时 meta 快照）；`_execute_run` 注入后 `create_agent` 收到 `skills_block`；失效/超预算技能以 `role=system` 事件提示（措辞含技能 id，不含正文）

- [ ] **Step 1: 写失败测试**——在 `tests/test_skill_mount.py` 的 `with TestClient(...)` 块内（admin 重新登录之后、块结束前）追加：

```python
    # ---------------------------------------------------------- run 注入
    r = client.post("/api/runs", json={"message": "调研 X", "session_id": sid})
    check("带挂载发 run 200", r.status_code == 200, r.text)
    rid = r.json()["run_id"]
    check("run 跑完", wait_done(client, rid) == "done")
    rec = run_start_rec(sid, rid)
    check("run_start 落挂载快照", rec is not None and rec.get("skill_ids") == ["skill-a", "skill-b"], str(rec))
    blk = AGENT_KWARGS[-1]["skills_block"]
    check("提示词含技能名与正文", "技能甲" in blk and "BODY_MARKER_skill-a" in blk
          and "BODY_MARKER_skill-b" in blk, blk[:200])
    check("正文不落 JSONL（反目标）", "BODY_MARKER_skill-a" not in jsonl_text(sid))
    detail = client.get(f"/api/sessions/{sid}").json()
    run_view = next(x for x in detail["runs"] if x["id"] == rid)
    check("sessions 详情 run 带 skill_ids", run_view.get("skill_ids") == ["skill-a", "skill-b"], str(run_view))

    # 无挂载 run：skills_block 为空（提示词逐字不变由 test_agent_templates 快照保证）
    client.patch(f"/api/sessions/{sid}", json={"skill_ids": []})
    r2 = client.post("/api/runs", json={"message": "无技能", "session_id": sid})
    rid2 = r2.json()["run_id"]
    check("无挂载 run 跑完", wait_done(client, rid2) == "done")
    check("无挂载 skills_block 为空", AGENT_KWARGS[-1]["skills_block"] == "")
    check("run_start 快照为空数组", run_start_rec(sid, rid2).get("skill_ids") == [])

    # ---------------------------------------------------------- 失效兜底
    client.patch(f"/api/sessions/{sid}", json={"skill_ids": ["skill-a", "skill-b"]})
    (Path(SKILLS_TMP) / "skill-a" / "SKILL.md").write_text("坏了", encoding="utf-8")
    shutil.rmtree(Path(SKILLS_TMP) / "skill-b")
    r3 = client.post("/api/runs", json={"message": "失效", "session_id": sid})
    rid3 = r3.json()["run_id"]
    check("失效不阻塞 run", wait_done(client, rid3) == "done")
    evs = [json.loads(l)["event"] for l in jsonl_text(sid).splitlines()
           if l.strip() and json.loads(l).get("t") == "event"
           and json.loads(l).get("run_id") == rid3]
    notes = [e for e in evs if e.get("role") == "system"]
    check("损坏技能有 system 提示", any("skill-a" in e["content"] for e in notes), str(notes))
    check("被删技能有 system 提示", any("skill-b" in e["content"] for e in notes), str(notes))
    check("全失效 skills_block 为空", AGENT_KWARGS[-1]["skills_block"] == "")
    check("提示不含正文", all("BODY_MARKER" not in e["content"] for e in notes))

    # ---------------------------------------------------------- run 时超预算
    # 挂载时 60+60+8=128KB 恰好过线；随后 admin 把 small-c 改大到 64KB → run 时跳过
    for id_, kb in [("big-a", 60), ("big-b", 60), ("small-c", 8)]:
        client.post("/api/skills", json={"id": id_, "name": id_, "description": "d",
                                         "body": "y" * (kb * 1024)})
    ok = client.patch(f"/api/sessions/{sid}", json={"skill_ids": ["big-a", "big-b", "small-c"]})
    check("128KB 恰好可挂载", ok.status_code == 200, ok.text)
    client.put("/api/skills/small-c", json={"body": "z" * (64 * 1024 - 100)})
    r4 = client.post("/api/runs", json={"message": "预算", "session_id": sid})
    rid4 = r4.json()["run_id"]
    check("超预算 run 照常完成", wait_done(client, rid4) == "done")
    blk4 = AGENT_KWARGS[-1]["skills_block"]
    check("按序注入到预算用尽", "big-a" in blk4 and "big-b" in blk4 and "small-c" not in blk4)
    evs4 = [json.loads(l)["event"] for l in jsonl_text(sid).splitlines()
            if l.strip() and json.loads(l).get("t") == "event"
            and json.loads(l).get("run_id") == rid4]
    check("超预算跳过有 system 提示",
          any(e.get("role") == "system" and "small-c" in e["content"] for e in evs4), str(evs4)[:300])
```
- [ ] **Step 2: 跑测试确认失败**：`.venv/bin/python tests/test_skill_mount.py`，预期 run_start 快照 FAIL（缺 skill_ids 键）。
- [ ] **Step 3: 实现**——`web_app.py`：

import 行 `from context import build_context_block` 改为：
```python
from context import build_context_block, build_skills_block  # noqa: E402
```
`_execute_run` try 块开头改为（meta 读取提前到 run_start 之前，快照即启动时挂载）：
```python
    try:
        meta = await asyncio.to_thread(store_get, run.session_id)
        mounted = list((meta or {}).get("skill_ids") or [])
        await _persist(run.session_id, {
            "t": "run_start", "run_id": run.id, "message": run.message,
            "plan_mode": run.plan_mode, "template_id": run.template_id,
            "skill_ids": mounted,
            "mode": "sandbox" if sandbox_reachable() else "local",
            "working_dir": _working_dir(run.session_id),
        })
```
`context_block = build_context_block(user, company)` 行后加：
```python
        # 技能挂载每次 run 重读（admin 改库下一 run 即生效）；失效/超预算跳过 + system 提示；
        # 正文只进系统提示词，不落 JSONL（它不是会话事实）
        skills: list[dict] = []
        used = 0
        for sk_id in mounted:
            try:
                skill = await asyncio.to_thread(skill_store.get_skill, sk_id)
            except skill_store.SkillNotFound:
                await _emit(run, {"role": "system", "content": f"技能 {sk_id} 已被删除，本次已跳过"})
                continue
            except skill_store.SkillCorrupted as exc:
                await _emit(run, {"role": "system", "content": f"技能 {sk_id} 不可用（{exc}），本次已跳过"})
                continue
            size = len(skill["body"].encode("utf-8"))
            if used + size > MAX_MOUNTED_BYTES:
                await _emit(run, {"role": "system",
                                  "content": f"技能 {sk_id} 超出本次注入预算（{MAX_MOUNTED_BYTES // 1024}KB），本次已跳过"})
                continue
            skills.append(skill)
            used += size
        skills_block = build_skills_block(skills)
```
`create_agent` 调用加 `skills_block=skills_block`。

同步更新既有测试的假 agent 签名（镜像真实接口，加 `skills_block=""` 关键字参数，否则后台 run 报 TypeError）：
- `tests/test_templates_api.py` 的 `_fake_create_agent`
- `tests/test_web_sessions.py` 三处 `web_app.create_agent = lambda ...`
- `tests/test_ownership.py` 一处 `web_app.create_agent = lambda ...`
- `tests/test_context_injection.py` 的 `fake_create_agent`（全量回归时发现的同类遗漏）

- [ ] **Step 4: 跑测试确认通过**：`.venv/bin/python tests/test_skill_mount.py` 全绿；回归 `.venv/bin/python tests/test_templates_api.py`、`.venv/bin/python tests/test_web_sessions.py`、`.venv/bin/python tests/test_ownership.py`。
- [ ] **Step 5: commit**：`git add web_app.py tests/test_skill_mount.py tests/test_templates_api.py tests/test_web_sessions.py tests/test_ownership.py && git commit -m "feat(skills): run 注入——run_start 挂载快照/失效跳过+system 提示/预算用尽跳过/正文不落 JSONL"`

---

### Task 6: CLI --skills 参数

**Files:**
- Modify: `main.py`
- Test: `tests/test_skill_mount.py`（本任务追加 CLI 参数解析用例）

**Interfaces:**
- Consumes: `skill_store.get_skill`、`build_skills_block`、`create_agent(..., skills_block=...)`
- Produces: `main._split_skills_arg(argv: list[str]) -> tuple[list[str], list[str]]`（纯函数；`--skills` 缺值 `sys.exit(1)`）；CLI 用法 `uv run main.py --skills id1,id2 "任务"`

- [ ] **Step 1: 写失败测试**——在 `tests/test_skill_mount.py` 的 `with TestClient(...)` 块内末尾追加：

```python
    # ---------------------------------------------------------- CLI 参数解析
    import main as cli  # noqa: E402
    ids_, rest = cli._split_skills_arg(["--skills", "a,b", "调研", "X"])
    check("CLI 拆出 ids 与剩余参数", ids_ == ["a", "b"] and rest == ["调研", "X"], str((ids_, rest)))
    check("CLI 无 flag 原样返回", cli._split_skills_arg(["调研"]) == ([], ["调研"]))
    try:
        cli._split_skills_arg(["--skills"])
        check("CLI --skills 缺值报错退出", False)
    except SystemExit:
        check("CLI --skills 缺值报错退出", True)
```
- [ ] **Step 2: 确认失败**：`.venv/bin/python tests/test_skill_mount.py`，预期 CLI 段 FAIL（AttributeError `_split_skills_arg`）。
- [ ] **Step 3: 实现**——`main.py`：

import 区加 `import skill_store`；`from context import build_context_block` 改为 `from context import build_context_block, build_skills_block`。`load_cli_user` 后加：
```python
def _split_skills_arg(argv: list[str]) -> tuple[list[str], list[str]]:
    """拆出 --skills id1,id2（可出现在任意位置）；返回 (技能 ids, 剩余参数)。"""
    ids: list[str] = []
    rest: list[str] = []
    i = 0
    while i < len(argv):
        if argv[i] == "--skills":
            if i + 1 >= len(argv):
                print("[cli] --skills 需要逗号分隔的技能 id 列表")
                sys.exit(1)
            ids.extend(x.strip() for x in argv[i + 1].split(",") if x.strip())
            i += 2
            continue
        rest.append(argv[i])
        i += 1
    return ids, rest
```
`main()` 开头（`user = load_cli_user()` 前）加：
```python
    skill_ids, rest_argv = _split_skills_arg(sys.argv[1:])
    skills = []
    for sk_id in skill_ids:
        try:
            skills.append(skill_store.get_skill(sk_id))
        except (skill_store.SkillNotFound, skill_store.SkillCorrupted, ValueError) as exc:
            print(f"[cli] 技能 {sk_id!r} 不可用: {exc}")
            sys.exit(1)  # CLI fail-fast（web 才跳过兜底，spec §5）
```
`create_agent` 调用改为 `create_agent(backend, context_block=context_block, skills_block=build_skills_block(skills))`；prompt 行改为：
```python
        prompt = " ".join(rest_argv) if rest_argv else default_task(backend.working_dir)
```
- [ ] **Step 4: 跑测试确认通过**：`.venv/bin/python tests/test_skill_mount.py` 全绿。
- [ ] **Step 5: commit**：`git add main.py tests/test_skill_mount.py && git commit -m "feat(cli): --skills id1,id2 可选挂载——fail-fast，与 web 跳过兜底区分"`

---

### Task 7: 前端技能选择器

**Files:**
- Modify: `static/index.html`（CSS、composer HTML、skillsModal 后新增 modal、JS）
- Test: `tests/test_skill_picker.js`（新建）

**Interfaces:**
- Consumes: `GET /api/skills`（含 `size`，Task 2）、`PATCH /api/sessions/{sid} {skill_ids}`（Task 4）、会话详情 `session.skill_ids`（Task 1）
- Produces: 纯函数 `skillSelectionBudget(ids, skills) -> {ok, bytes, reason}`（node 测试从页面抠出 eval）；常量 `SKILL_MAX_COUNT = 5`、`SKILL_MAX_BYTES = 128 * 1024`；客户端镜像 `SKILL_IDS{sid: [...]}`

- [ ] **Step 1: 写失败测试**——新建 `tests/test_skill_picker.js`：

```javascript
// skillSelectionBudget 的零依赖自测：`node tests/test_skill_picker.js`
// 不复制实现：从 static/index.html 抠出纯函数 eval，防测试与页面漂移。
const fs = require("node:fs");
const path = require("node:path");
const html = fs.readFileSync(path.join(__dirname, "..", "static", "index.html"), "utf8");
function slice(startMark, endMark) {
  const i = html.indexOf(startMark);
  const j = html.indexOf(endMark, i);
  if (i < 0 || j < 0) throw new Error("抠不出代码段：" + startMark);
  return html.slice(i, j);
}
const code = slice("  const SKILL_MAX_COUNT", "  function syncSkillBadge")
  + "\nmodule.exports = { skillSelectionBudget, SKILL_MAX_COUNT, SKILL_MAX_BYTES };";
const mod = { exports: {} };
new Function("module", code)(mod);
const { skillSelectionBudget } = mod.exports;
let fails = 0;
const check = (name, cond, detail = "") => {
  console.log((cond ? "  ok   " : "  FAIL ") + name + (!cond && detail ? "  <- " + detail : ""));
  if (!cond) fails++;
};
const skills = [
  { id: "a", name: "甲", size: 60 * 1024 },
  { id: "b", name: "乙", size: 60 * 1024 },
  { id: "c", name: "丙", size: 8 * 1024 },
  { id: "bad", corrupted: true },
];
check("预算内 ok", skillSelectionBudget(["a", "b", "c"], skills).ok === true);
check("字节数正确", skillSelectionBudget(["a", "c"], skills).bytes === 68 * 1024);
check("超数量不 ok", skillSelectionBudget(["a", "b", "c", "a", "b", "c"], skills).ok === false);
check("超总量不 ok", skillSelectionBudget(["a", "b", "c"], skills.map(s =>
  s.id === "c" ? { ...s, size: 64 * 1024 } : s)).ok === false);
check("损坏项不计字节", skillSelectionBudget(["a", "bad"], skills).bytes === 60 * 1024);
check("空选择 ok", skillSelectionBudget([], skills).ok === true);
console.log();
if (fails) { console.log(fails + " 条失败"); process.exit(1); }
console.log("全部通过");
```
注意：超数量用例传了 6 个 id（含重复）——`skillSelectionBudget` 按传入数组长度判数量（去重是保存时后端/保存逻辑的事），与后端 `_validate_skill_mount` 先去重再判数量的语义差异可接受（前端更保守）。
- [ ] **Step 2: 跑测试确认失败**：`node tests/test_skill_picker.js`，预期「抠不出代码段」。
- [ ] **Step 3: 实现**——`static/index.html` 五处：

(a) CSS（技能中心样式附近追加）：
```css
.c-skillpick { display: flex; align-items: baseline; gap: 8px; padding: 8px 10px; border-radius: 10px; cursor: pointer; }
.c-skillpick:hover { background: var(--c-surface); }
.c-skillpick--corrupt { opacity: .55; cursor: not-allowed; }
.c-skillpick__name { font-weight: 600; white-space: nowrap; }
.c-skillpick__desc { color: var(--c-fg-muted); font-size: 12px; flex: 1; }
.c-skillpick__badge { display: inline-block; min-width: 16px; margin-left: 4px; padding: 0 5px;
  border-radius: 980px; background: var(--c-primary); color: var(--c-primary-fg);
  font-size: 11px; line-height: 16px; text-align: center; }
```
(b) composer 发送区 `#planToggle` 按钮后加：
```html
          <button class="c-btn c-btn--ghost" id="skillPickerBtn" type="button"
                  title="为本会话挂载技能指令包（下一个任务生效）">📚 技能<span class="c-skillpick__badge" id="skillBadge" hidden></span></button>
```
(c) `skillsModal` 结束标签后加选择器 modal（骨架仿 skillsModal）：
```html
<!-- 技能挂载选择器：会话级挂载，下一 run 生效；运行中禁改（三态锁一致） -->
<div class="c-modal" id="skillPickerModal" hidden>
  <div class="c-modal__card">
    <div class="c-modal__head">
      <h2 class="c-modal__title">📚 本会话技能</h2>
      <span class="c-modal__note">勾选保存后下一个任务生效</span>
      <button class="c-btn c-btn--ghost" id="skillPickerClose" type="button">✕ 关闭</button>
    </div>
    <div class="c-modal__section">
      <div class="c-skills__list" id="skillPickerList"></div>
      <div class="c-modal__row">
        <span class="c-modal__note" id="skillPickerBudget"></span>
        <span id="skillPickerMsg" hidden></span>
        <button class="c-btn" id="skillPickerSave" type="button">保存</button>
      </div>
    </div>
  </div>
</div>
```
(d) JS 状态镜像：`const PLAN_MODE = {};` 行后加 `const SKILL_IDS = {};   // sid -> 挂载清单镜像，与会话 meta.skill_ids 同步`；
`loadSessions` 的 forEach 内加 `if (SKILL_IDS[s.id] === undefined) SKILL_IDS[s.id] = s.skill_ids || [];`；
`createSession` 的 `PLAN_MODE[s.id] = ...` 行后加 `SKILL_IDS[s.id] = s.skill_ids || [];`；
`closeSession` 的 `delete PLAN_MODE[s.id];` 行后加 `delete SKILL_IDS[s.id];`；
`switchSession` 的 `PLAN_MODE[sid] = d.plan_mode !== false;` 行后加：
```javascript
    SKILL_IDS[sid] = (d.session && d.session.skill_ids) || [];
    syncSkillBadge();
```
(e) JS 选择器逻辑（技能中心段之前插入；**常量与纯函数必须紧邻且在 `function syncSkillBadge` 之前**，node 测试靠这个标记抠代码）：
```javascript
  // ---- 技能挂载选择器（会话级；预算纯函数供 node 测试抠出） ----
  const SKILL_MAX_COUNT = 5, SKILL_MAX_BYTES = 128 * 1024;
  function skillSelectionBudget(ids, skills) {
    const byId = {};
    skills.forEach(s => { byId[s.id] = s; });
    let bytes = 0;
    ids.forEach(id => { const s = byId[id]; if (s && !s.corrupted) bytes += s.size || 0; });
    if (ids.length > SKILL_MAX_COUNT) return { ok: false, bytes, reason: "最多挂载 " + SKILL_MAX_COUNT + " 个技能" };
    if (bytes > SKILL_MAX_BYTES) return { ok: false, bytes, reason: "正文总量超过 " + (SKILL_MAX_BYTES / 1024) + "KB" };
    return { ok: true, bytes, reason: "" };
  }
  function syncSkillBadge() {
    const n = (SKILL_IDS[CURRENT] || []).length;
    const badge = document.getElementById("skillBadge");
    badge.textContent = n ? String(n) : "";
    badge.hidden = n === 0;
  }
  const skillPickerModal = document.getElementById("skillPickerModal");
  const skillPickerList = document.getElementById("skillPickerList");
  let pickerSkills = [], pickerSelected = new Set();
  function updatePickerBudget() {
    const ids = pickerSkills.filter(s => pickerSelected.has(s.id)).map(s => s.id);
    const b = skillSelectionBudget(ids, pickerSkills);
    document.getElementById("skillPickerBudget").textContent =
      "已选 " + ids.length + "/" + SKILL_MAX_COUNT + " · 总量 " + (b.bytes / 1024).toFixed(1) + "/" + (SKILL_MAX_BYTES / 1024) + "KB";
    const save = document.getElementById("skillPickerSave");
    save.disabled = !b.ok || inputState === "running";
    save.title = inputState === "running" ? "任务运行中，挂载下一任务才生效，暂不可改" : b.reason;
  }
  function renderSkillPicker() {
    skillPickerList.innerHTML = "";
    pickerSkills.forEach(s => {
      const row = el("label", "c-skillpick" + (s.corrupted ? " c-skillpick--corrupt" : ""));
      const cb = el("input", "c-skillpick__cb");
      cb.type = "checkbox";
      cb.checked = pickerSelected.has(s.id);
      cb.disabled = !!s.corrupted || inputState === "running";
      cb.addEventListener("change", () => {
        if (cb.checked) pickerSelected.add(s.id); else pickerSelected.delete(s.id);
        updatePickerBudget();
      });
      row.appendChild(cb);
      row.appendChild(el("span", "c-skillpick__name", s.corrupted ? "⚠ " + s.id + "（损坏）" : s.name));
      row.appendChild(el("span", "c-skillpick__desc", s.corrupted ? "修复后才能挂载" : s.description));
      skillPickerList.appendChild(row);
    });
    updatePickerBudget();
  }
  async function openSkillPicker() {
    skillPickerModal.hidden = false;
    document.getElementById("skillPickerMsg").hidden = true;
    pickerSelected = new Set(SKILL_IDS[CURRENT] || []);
    const r = await apiFetch("/api/skills");
    pickerSkills = r.ok ? ((await r.json()).skills || []) : [];
    renderSkillPicker();
  }
  document.getElementById("skillPickerBtn").addEventListener("click", () => { openSkillPicker().catch(() => {}); });
  document.getElementById("skillPickerClose").addEventListener("click", () => { skillPickerModal.hidden = true; });
  skillPickerModal.addEventListener("click", e => { if (e.target === skillPickerModal) skillPickerModal.hidden = true; });
  document.getElementById("skillPickerSave").addEventListener("click", async () => {
    const ids = pickerSkills.filter(s => pickerSelected.has(s.id)).map(s => s.id);
    const r = await apiFetch("/api/sessions/" + CURRENT, {
      method: "PATCH", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ skill_ids: ids }),
    });
    const msg = document.getElementById("skillPickerMsg");
    if (!r.ok) {
      const d = await r.json().catch(() => ({}));
      msg.textContent = d.detail || "保存失败：HTTP " + r.status;
      msg.className = "c-modal__err"; msg.hidden = false;
      return;
    }
    SKILL_IDS[CURRENT] = ids;
    syncSkillBadge();
    skillPickerModal.hidden = true;
  });
```
注意：`inputState`、`el`、`apiFetch`、`CURRENT` 均为 IIFE 内既有变量/函数；Esc 关闭由既有全局 `.c-modal` 处理器覆盖，勿新增。
- [ ] **Step 4: 跑测试确认通过**：`node tests/test_skill_picker.js` 全绿；`node tests/test_plan_steps.js` 无回归。
- [ ] **Step 5: 浏览器冒烟**（起服务后人工或 Browser 子代理）：登录 → 发送区见「📚 技能」→ 勾选 2 个保存 → 徽标显 2 → 刷新页面徽标仍在 → 发一条任务，聊天流无技能正文泄露。
- [ ] **Step 6: commit**：`git add static/index.html tests/test_skill_picker.js && git commit -m "feat(skills-ui): 发送区技能选择器——会话级挂载/预算预检/运行中禁改/徽标"`

---

### Task 8: Agent.md 同步 + 全量回归

**Files:**
- Modify: `Agent.md`（文件地图 4 行、执行链路、API 表、前端约定）

**Interfaces:**
- Consumes: Task 1-7 全部落地形态
- Produces: 文档与实现一致；全量测试绿

- [ ] **Step 1: 更新 Agent.md**（随本任务 commit 一起提交，维护约定）：
  - 文件地图 `session_store.py` 行补：meta 含 `skill_ids`（会话级技能挂载，去重保序，旧数据视为 `[]`）；
  - `skill_store.py` 行补：列表项含 `size`（body 字节数）；
  - `context.py` 行补：`build_skills_block(skills)` 技能拼块（空列表返回 ""）；
  - `agent_core.py` 行插槽顺序更新为 `{ROLE}→{WORKDIR}→{CONTEXT}→{SKILLS}→{PROTOCOL}→A2UI→能力段→{WORKFLOW}→{ARTIFACTS}`；
  - `main.py` 行补 `--skills id1,id2`（fail-fast）；
  - 执行链路第一段补：`run_start(含 template_id, skill_ids)`；三层 context 注入 bullet 后新增一条：**技能注入（会话级）**：meta.skill_ids 每 run 重读，全文拼进 `{SKILLS}`（≤5 个、正文总量 ≤128KB）；损坏/被删/超预算跳过 + system 提示；正文不落 JSONL；admin 改库下一 run 即生效；
  - API 表 `GET/POST /api/sessions` 行补 PATCH 接受 `skill_ids`（校验 400：形状/存在/损坏/超预算）；`POST /api/runs` 行补 run_start 记 skill_ids；`GET /api/skills` 行补列表项含 size；
  - 前端约定技能中心 bullet 后新增：**技能选择器**（`#skillPickerBtn`/`#skillPickerModal`，发送区；`SKILL_IDS{sid}` 镜像；预算纯函数 `skillSelectionBudget` 与 `tests/test_skill_picker.js` 共用抠出代码；running 禁改）；
  - tests 行补 `test_skill_mount.py`、`test_skill_picker.js`。
- [ ] **Step 2: 全量回归**（逐条跑，全绿才算过）：

```bash
for t in tests/test_*.py; do .venv/bin/python "$t" || exit 1; done
node tests/test_plan_steps.js && node tests/test_skill_picker.js
```
- [ ] **Step 3: commit**：`git add Agent.md && git commit -m "docs: Agent.md 同步技能消费/注入——文件地图/执行链路/API 表/前端约定"`
- [ ] **Step 4: 收尾**——用 finishing-a-development-branch 技能决定合并方式（merge 回 main / PR / 保留分支），由用户拍板。

---

## Self-Review 记录

- Spec 覆盖：§5 会话 meta→Task1；size 字段→Task2；拼块/插槽→Task3；PATCH 校验→Task4；run 链路/失效/预算→Task5；CLI→Task6；前端→Task7；§6 测试策略分散在各任务 + Task8 全量；Agent.md→Task8。无缺口。
- 类型一致性：`skills_block`（str）、`skill_ids`（list[str]）、`skillSelectionBudget` 返回 `{ok,bytes,reason}`、`MAX_MOUNTED_BYTES=131072` 前后一致；`_fake_create_agent` 签名与 Task3 扩展后的 `create_agent` 一致。
- 已知语义差异（明示）：前端数量预检按传入数组长度（不去重），后端先去重再判——前端更保守，不会漏放。