"""templates API + group_runs 透传的零依赖自测：`python tests/test_templates_api.py`

覆盖 spec §5/§6：GET /api/templates 形状与认证（未登录 401）；POST /api/runs
template_id 校验（未知 400）/默认值/落 run_start/经 sessions 详情可见；
group_runs 两分支（含缺 run_start 兜底）显式透传 template_id。
假 agent 记录 create_agent 收到的 template_id，验证透传到执行层。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

TMP = tempfile.mkdtemp(prefix="templates-api-")
os.environ["SESSIONS_DIR"] = TMP
os.environ["PLATFORM_DIR"] = tempfile.mkdtemp(prefix="templates-platform-")
os.environ["ADMIN_INITIAL_PASSWORD"] = "test-admin-pass"

import agent_templates as at  # noqa: E402
import session_store as ss  # noqa: E402
import web_app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from langchain_core.messages import AIMessage  # noqa: E402

FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (f"  <- {detail}" if not cond and detail else ""))
    if not cond:
        FAILURES.append(name)


# ------------------------------------------------------- group_runs 纯函数透传
recs_with = [
    {"t": "run_start", "run_id": "r1", "message": "m", "plan_mode": True,
     "template_id": "market-research", "ts": 1},
    {"t": "event", "run_id": "r1", "event": {"role": "ai", "content": "x"}, "ts": 2},
    {"t": "run_end", "run_id": "r1", "status": "done", "ts": 3},
]
g = ss.group_runs(recs_with)
check("group_runs 透传 run_start 的 template_id", g[0].get("template_id") == "market-research", str(g[0]))

recs_without = [{"t": "run_start", "run_id": "r2", "message": "m", "ts": 1}]
check("group_runs 老记录无 template_id → None",
      ss.group_runs(recs_without)[0].get("template_id") is None)

recs_orphan = [{"t": "event", "run_id": "r3", "event": {"role": "ai", "content": "x"}, "ts": 1}]
g3 = ss.group_runs(recs_orphan)
check("缺 run_start 兜底分支也带 template_id 键", "template_id" in g3[0], str(g3[0]))
check("兜底分支 template_id 为 None", g3[0]["template_id"] is None)

# ------------------------------------------------------------- 假的执行后端
class _FakeBackend:
    mode = "local"
    working_dir = str(Path(TMP) / "workspace")

    def close(self):
        pass


class _FakeAgent:
    def __init__(self):
        pass

    async def astream(self, inp, **kwargs):
        base = list(inp["messages"])
        final = AIMessage(content="✅ 步骤 1 完成\n总结")
        yield {"messages": base + [final]}


AGENT_KWARGS: list[dict] = []


def _fake_create_agent(backend, *, plan_mode, context_block="", template_id=at.DEFAULT_TEMPLATE_ID,
                       skills_block=""):
    AGENT_KWARGS.append({"plan_mode": plan_mode, "template_id": template_id})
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


def run_start_rec(sid: str, rid: str) -> dict | None:
    for line in (Path(TMP) / f"{sid}.jsonl").read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if rec.get("t") == "run_start" and rec.get("run_id") == rid:
            return rec
    return None


with TestClient(web_app.app) as client:
    # ---------------------------------------------------------- templates 认证
    check("未登录 GET /api/templates → 401", client.get("/api/templates").status_code == 401)

    login = client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass"})
    check("admin 登录 200", login.status_code == 200, login.text)

    resp = client.get("/api/templates")
    check("登录后 GET /api/templates 200", resp.status_code == 200, resp.text)
    body = resp.json()
    check("形状 {templates:[...]}", isinstance(body.get("templates"), list), str(body))
    tpl = next((t for t in body["templates"] if t["id"] == at.DEFAULT_TEMPLATE_ID), None)
    check("含默认模板 market-research", tpl is not None, str(body))
    check("条目只含 id/name/description", tpl is not None and set(tpl) == {"id", "name", "description"}, str(tpl))

    # ------------------------------------------------------------- runs 透传
    sid = client.post("/api/sessions", json={"title": "模板"}).json()["session"]["id"]

    r = client.post("/api/runs", json={"message": "调研 X", "session_id": sid, "template_id": "market-research"})
    check("带 template_id 发 run 200", r.status_code == 200, r.text)
    rid = r.json()["run_id"]
    check("run 跑完", wait_done(client, rid) == "done")
    rec = run_start_rec(sid, rid)
    check("run_start 落盘带 template_id", rec is not None and rec.get("template_id") == "market-research", str(rec))
    check("create_agent 收到 template_id", AGENT_KWARGS and AGENT_KWARGS[-1]["template_id"] == "market-research",
          str(AGENT_KWARGS[-1] if AGENT_KWARGS else None))
    detail = client.get(f"/api/sessions/{sid}").json()
    run_view = next((x for x in detail["runs"] if x["id"] == rid), None)
    check("sessions 详情 run 带 template_id", run_view is not None and run_view.get("template_id") == "market-research",
          str(run_view))

    # 不传 template_id → 默认 market-research
    r2 = client.post("/api/runs", json={"message": "默认模板", "session_id": sid})
    check("不带 template_id 发 run 200", r2.status_code == 200, r2.text)
    rid2 = r2.json()["run_id"]
    check("默认 run 跑完", wait_done(client, rid2) == "done")
    rec2 = run_start_rec(sid, rid2)
    check("run_start 默认 template_id=market-research",
          rec2 is not None and rec2.get("template_id") == at.DEFAULT_TEMPLATE_ID, str(rec2))

    # 未知 template_id → 干净 400（不是 500/KeyError）
    bad = client.post("/api/runs", json={"message": "x", "session_id": sid, "template_id": "no-such-agent"})
    check("未知 template_id → 400", bad.status_code == 400, f"{bad.status_code} {bad.text}")
    bad2 = client.post("/api/runs", json={"message": "x", "session_id": sid, "template_id": "UPPER_CASE"})
    check("非法格式 template_id → 400", bad2.status_code == 400, f"{bad2.status_code} {bad2.text}")

print()
if FAILURES:
    print(f"{len(FAILURES)} 条失败: {FAILURES}")
    sys.exit(1)
print("全部通过")