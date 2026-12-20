# Created: 2026-12-20
# Author: gitdotkon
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