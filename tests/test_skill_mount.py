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

print()
if FAILURES:
    print(f"{len(FAILURES)} 条失败: {FAILURES}")
    sys.exit(1)
print("全部通过")