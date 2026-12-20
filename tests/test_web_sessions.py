# Created: 2026-11-28
# Author: gitdotkon
"""web_app 会话层的零依赖自测：`python tests/test_web_sessions.py`

不发真的模型请求（省额度）：把 create_agent / open_backend 换成假对象，
但 _execute_run 的落盘、历史重建、并发 409、会话端点全是真代码路径。
会话数据写在临时目录（SESSIONS_DIR），不碰项目 data/。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

TMP = tempfile.mkdtemp(prefix="web-sessions-")
os.environ["SESSIONS_DIR"] = TMP
os.environ["PLATFORM_DIR"] = tempfile.mkdtemp(prefix="web-platform-")
os.environ["ADMIN_INITIAL_PASSWORD"] = "test-admin-pass"

import web_app  # noqa: E402
import auth  # noqa: E402
import session_store as ss  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from langchain_core.messages import AIMessage, ToolMessage  # noqa: E402

FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (f"  <- {detail}" if not cond and detail else ""))
    if not cond:
        FAILURES.append(name)


# ------------------------------------------------------------- 假的执行后端
class _FakeBackend:
    mode = "local"          # 顺便验证降级提示会作为 system 事件落盘
    working_dir = str(Path(TMP) / "workspace")

    def close(self):
        pass


class _FakeAgent:
    """记录收到的历史消息，然后按「计划 → 工具 → 工具结果 → 收尾」回放。"""

    seen_inputs: list[list[str]] = []

    def __init__(self, delay: float = 0.0):
        self.delay = delay

    async def astream(self, inp, **kwargs):
        msgs = list(inp["messages"])
        _FakeAgent.seen_inputs.append([getattr(m, "type", "?") for m in msgs])
        base = msgs
        plan = AIMessage(content="1. 收集资料\n2. 写报告")
        call = AIMessage(content="", tool_calls=[
            {"id": "call_1", "name": "execute", "args": {"command": "ls"}, "type": "tool_call"}])
        out = ToolMessage(content="files", tool_call_id="call_1", name="execute")
        final = AIMessage(content="✅ 步骤 1 完成：资料\n✅ 步骤 2 完成：报告\n总结见 report.md")
        for i, m in enumerate([plan, call, out, final], start=1):
            if self.delay:
                import asyncio
                await asyncio.sleep(self.delay)
            yield {"messages": base + [plan, call, out, final][:i]}


web_app.open_backend = lambda client=None, session_id=None, *, user=None: _FakeBackend()
web_app.sandbox_reachable = lambda: False  # 免得每次 run_start 都去探沙箱
web_app.create_agent = lambda backend, *, plan_mode, context_block="", skills_block="", template_id="market-research": _FakeAgent()


def wait_done(client, run_id: str, timeout: float = 5.0) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        for item in client.get("/api/runs").json()["runs"]:
            if item["id"] == run_id and item["status"] != "running":
                return item["status"]
        time.sleep(0.05)
    return "timeout"


def wait_run_end(sid: str, rid: str, timeout: float = 3.0) -> dict | None:
    """内存状态领先磁盘，等 run_end 落盘再断言（等不到就是没落盘）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        for line in (Path(TMP) / f"{sid}.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("t") == "run_end" and rec.get("run_id") == rid:
                return rec
        time.sleep(0.05)
    return None


def stream_body(client, url: str) -> str:
    with client.stream("GET", url) as st:
        st.raise_for_status()
        return "".join(st.iter_text())


with TestClient(web_app.app) as client:
    # ------------------------------------------------------------------ 登录
    login = client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass"})
    check("admin 登录 200", login.status_code == 200, login.text)
    check("登录返回无 password_hash", "password_hash" not in login.text)

    # ------------------------------------------------------------------ config
    cfg = client.get("/api/config").json()
    check("/api/config 不再发全局 session_id", "session_id" not in cfg, str(list(cfg)))
    check("/api/config 给出 sessions_root", Path(cfg["sessions_root"]).resolve() == Path(TMP).resolve(),
          cfg.get("sessions_root"))
    check("/api/config 有 default_plan_mode", cfg["default_plan_mode"] is True)
    check("/api/session/new 已删除", client.post("/api/session/new").status_code == 404)

    # ---------------------------------------------------------------- sessions
    created = client.post("/api/sessions", json={"title": "咖啡机", "plan_mode": True})
    check("建会话 200", created.status_code == 200, created.text)
    sid = created.json()["session"]["id"]
    check("会话写进磁盘", (Path(TMP) / f"{sid}.jsonl").exists())
    check("列表能查到", any(s["id"] == sid for s in client.get("/api/sessions").json()["sessions"]))
    check("非法 id 走 400", client.get("/api/sessions/../../etc").status_code in (400, 404))
    check("未知会话走 404", client.get("/api/sessions/zzzzzzzz").status_code == 404)

    # --------------------------------------------------------------- 第一个 run
    r1 = client.post("/api/runs", json={"message": "调研家用咖啡机市场", "session_id": sid})
    check("发 run 200", r1.status_code == 200, r1.text)
    run1 = r1.json()["run_id"]
    check("run 回执带 plan_mode", r1.json()["plan_mode"] is True)
    check("缺 session_id 报 422", client.post("/api/runs", json={"message": "hi"}).status_code == 422)
    check("空消息报 400", client.post("/api/runs", json={"message": "  ", "session_id": sid}).status_code == 400)
    check("未知会话发 run 报 404",
          client.post("/api/runs", json={"message": "hi", "session_id": "abcd"}).status_code == 404)
    check("第一个 run 跑完", wait_done(client, run1) == "done")

    hist = client.get(f"/api/sessions/{sid}").json()
    events = hist["runs"][0]["events"]
    roles = [e["role"] for e in events]
    check("首条是 user、降级提示是 system、后续 ai/tool 齐", roles ==
          ["user", "system", "assistant", "assistant", "tool", "assistant"], str(roles))
    check("assistant 工具事件带 id", events[3]["tool_calls"][0]["id"] == "call_1", str(events[3]))
    check("tool 事件带 tool_call_id", events[4]["tool_call_id"] == "call_1")
    check("run 状态落盘为 done", hist["runs"][0]["status"] == "done")
    check("标题由首个任务自动补上", hist["session"]["title"] == "咖啡机")
    check("会话历史无坏行", hist["corrupted_lines"] == 0)
    check("工作目录按会话拆", hist["working_dir"].endswith(f"local_workspace/{sid}"), hist["working_dir"])
    with (Path(TMP) / f"{sid}.jsonl").open(encoding="utf-8") as fh:
        kinds = [json.loads(line)["t"] for line in fh if line.strip()]
    check("落盘顺序 run_start/event/run_end",
          kinds[0] == "run_start" and kinds[-1] == "run_end" and kinds.count("event") == 6, str(kinds))

    # ------------------------------------------------------- 历史重建（同一会话）
    before = len(_FakeAgent.seen_inputs[0])
    r2 = client.post("/api/runs", json={"message": "再补充定价对比", "session_id": sid, "plan_mode": False})
    run2 = r2.json()["run_id"]
    check("第二个 run plan_mode=False 生效", r2.json()["plan_mode"] is False)
    check("第二个 run 跑完", wait_done(client, run2) == "done")
    check("第二轮带上了上一轮的历史", len(_FakeAgent.seen_inputs[1]) > before,
          f"{before} -> {len(_FakeAgent.seen_inputs[1])}")
    check("重建出的历史含 tool 消息", "tool" in _FakeAgent.seen_inputs[1], str(_FakeAgent.seen_inputs[1]))
    two = client.get(f"/api/sessions/{sid}").json()
    check("会话里两个 run", len(two["runs"]) == 2)
    check("第二个 run 不重发上一轮的消息", len(two["runs"][1]["events"]) == 6,
          str(len(two["runs"][1]["events"])))
    check("plan_mode 同步到会话元数据", two["session"]["last_plan_mode"] is False)
    check("run_count 记到 2", two["session"]["run_count"] == 2)

    # -------------------------------------------------------------------- 409
    web_app.create_agent = lambda backend, *, plan_mode, context_block="", skills_block="", template_id="market-research": _FakeAgent(delay=0.4)
    run3 = client.post("/api/runs", json={"message": "长任务", "session_id": sid}).json()["run_id"]
    conflict = client.post("/api/runs", json={"message": "同会话再来一发", "session_id": sid})
    check("同会话并发返回 409", conflict.status_code == 409, conflict.text)
    other = client.post("/api/sessions", json={"title": "另一个会话"}).json()["session"]["id"]
    check("别的会话不受影响",
          client.post("/api/runs", json={"message": "并行任务", "session_id": other}).status_code == 200)
    dot = next(s for s in client.get("/api/sessions").json()["sessions"] if s["id"] == sid)
    check("列表标出 running_run", dot["running_run"] == run3, str(dot))
    stop = client.post(f"/api/runs/{run3}/stop")
    check("打断返回 cancelling", stop.json()["status"] in ("cancelling", "cancelled"), stop.text)
    check("打断后能重新发", wait_done(client, run3) == "cancelled")
    check("取消状态落盘", (wait_run_end(sid, run3) or {}).get("status") == "cancelled",
          str(wait_run_end(sid, run3)))
    r4 = client.post("/api/runs", json={"message": "打断后新任务", "session_id": sid})
    check("打断后可以再发 run", r4.status_code == 200, r4.text)
    check("打断后的新 run 也能跑完", wait_done(client, r4.json()["run_id"]) == "done")
    web_app.create_agent = lambda backend, *, plan_mode, context_block="", skills_block="", template_id="market-research": _FakeAgent()

    # ------------------------------------------------------------------ stream
    body = stream_body(client, f"/api/runs/{r4.json()['run_id']}/stream?skip=3")
    check("skip=3 只回放剩余事件", body.count('"role"') == 3, str(body.count('"role"')))
    check("流以 end 收尾", "event: end" in body)
    full = stream_body(client, f"/api/runs/{r4.json()['run_id']}/stream?skip=999")
    check("skip 越界退回从头", full.count('"role"') == 6, str(full.count('"role"')))

    # ------------------------------------------------------- 关标签 / 删除 / 隔离
    check("改标题生效", client.patch(f"/api/sessions/{sid}", json={"title": "改名"}).json()["session"]["title"] == "改名")
    check("切 plan_mode 生效",
          client.patch(f"/api/sessions/{sid}", json={"plan_mode": True}).json()["session"]["last_plan_mode"] is True)
    check("空字段 PATCH 报 400", client.patch(f"/api/sessions/{sid}", json={}).status_code == 400)
    check("关标签 200", client.patch(f"/api/sessions/{sid}", json={"closed": True}).status_code == 200)
    check("closed 不在默认列表", all(s["id"] != sid for s in client.get("/api/sessions").json()["sessions"]))
    check("include_closed 能查回", any(s["id"] == sid for s in
                                  client.get("/api/sessions", params={"include_closed": True}).json()["sessions"]))
    check("关掉的会话历史还在", len(client.get(f"/api/sessions/{sid}").json()["runs"]) == 4)
    check("另一会话没被串", len(client.get(f"/api/sessions/{other}").json()["runs"]) == 1)
    check("删除会话", client.delete(f"/api/sessions/{other}").json()["ok"] is True)
    check("删后文件消失", not (Path(TMP) / f"{other}.jsonl").exists())
    check("删后再查 404", client.get(f"/api/sessions/{other}").status_code == 404)

    # -------------------------------------------------- 重启后历史仍在（换进程内存）
    web_app.RUNS.clear()
    web_app.SESSIONS.clear()
    _FakeAgent.seen_inputs.clear()
    reboot = client.get(f"/api/sessions/{sid}").json()
    check("内存清空后仍能读到 4 个 run", len(reboot["runs"]) == 4, str(len(reboot["runs"])))
    back = client.post("/api/runs", json={"message": "重启后继续问", "session_id": sid})
    check("closed 会话重开后可继续发 run", back.status_code == 200, back.text)
    check("重启后的 run 跑完", wait_done(client, back.json()["run_id"]) == "done")
    check("重启后历史从磁盘重建", len(_FakeAgent.seen_inputs[0]) >= 4, str(_FakeAgent.seen_inputs[0]))

    # ------------------------------------------- 磁盘上没收尾的 run → interrupted
    dang = client.post("/api/sessions", json={"title": "中断"}).json()["session"]["id"]
    ss.append(dang, {"t": "run_start", "run_id": "z9", "message": "没写完的任务", "plan_mode": True})
    ss.append(dang, {"t": "event", "run_id": "z9", "seq": 0, "event": {"role": "user", "content": "没写完的任务"}})
    dang_r = client.get(f"/api/sessions/{dang}").json()
    check("没收尾的 run 读作 interrupted", dang_r["runs"][0]["status"] == "interrupted",
          str(dang_r["runs"][0]["status"]))
    check("interrupted 不阻塞新任务",
          client.post("/api/runs", json={"message": "接着干", "session_id": dang}).status_code == 200)

    # ------------------------------------------------- 认证 / 个人中心 / 管理后台
    # 未登录全站 401（Review Focus：认证覆盖面）
    anon = TestClient(web_app.app)  # 独立 client，无 Cookie
    for url in ["/api/config", "/api/sessions", "/api/runs", "/api/screenshot"]:
        check(f"未登录 {url} 401", anon.get(url).status_code == 401)
    check("未登录发 run 401", anon.post("/api/runs", json={"message": "x", "session_id": sid}).status_code == 401)
    check("错密码 401", anon.post("/api/auth/login", json={"username": "admin", "password": "no"}).status_code == 401)
    check("不存在用户同一文案", anon.post("/api/auth/login", json={"username": "ghost", "password": "x"}).json()["detail"] == "用户名或密码错误")

    # me / personal / password
    me = client.get("/api/auth/me").json()
    check("me 形状", set(me) == {"username", "role", "org", "personal", "company"}, str(list(me)))
    check("PUT personal 生效", client.put("/api/me/personal", json={"preferences": "简短报告"}).status_code == 200)
    check("GET personal 读回", client.get("/api/me/personal").json()["preferences"] == "简短报告")
    check("错旧密码改密 400", client.post("/api/auth/password", json={"old_password": "no", "new_password": "x"}).status_code == 400)
    check("改密 200", client.post("/api/auth/password", json={"old_password": "test-admin-pass", "new_password": "admin-new-pass"}).status_code == 200)
    check("新密码可登录", anon.post("/api/auth/login", json={"username": "admin", "password": "admin-new-pass"}).status_code == 200)
    check("改密不吊销旧令牌（spec 明示取舍）", client.get("/api/auth/me").status_code == 200)

    # admin 用户管理
    r = client.post("/api/admin/users", json={"username": "alice", "password": "alice-pass",
        "org": {"display_name": "张三", "title": "财务经理", "department": "财务部", "permissions": ["查看财务报表"]}})
    check("建用户 200", r.status_code == 200, r.text)
    check("重复建用户 400", client.post("/api/admin/users", json={"username": "alice", "password": "x"}).status_code == 400)
    check("非法用户名 400", client.post("/api/admin/users", json={"username": "BAD!", "password": "x"}).status_code == 400)
    users = client.get("/api/admin/users").json()["users"]
    check("用户列表剥 password_hash", all("password_hash" not in u for u in users))
    check("PATCH org 生效", client.patch("/api/admin/users/alice", json={"org": {"title": "财务总监"}}).json()["user"]["org"]["title"] == "财务总监")
    check("PATCH 停用生效", client.patch("/api/admin/users/alice", json={"active": False}).json()["user"]["active"] is False)
    check("停用用户登录 401", anon.post("/api/auth/login", json={"username": "alice", "password": "alice-pass"}).status_code == 401)
    client.patch("/api/admin/users/alice", json={"active": True, "password": "alice-new"})
    check("重置密码后可登录", anon.post("/api/auth/login", json={"username": "alice", "password": "alice-new"}).status_code == 200)
    check("PATCH 未知用户 404", client.patch("/api/admin/users/ghost", json={"active": True}).status_code == 404)
    check("PATCH 塞 personal 被忽略（admin 禁改）",
          client.patch("/api/admin/users/alice", json={"personal": {"preferences": "黑客注入"}}).json()["user"]["personal"]["preferences"] != "黑客注入")

    # 非 admin 越权（Review Focus 4）
    alice = TestClient(web_app.app)
    alice.post("/api/auth/login", json={"username": "alice", "password": "alice-new"})
    check("非 admin 列用户 403", alice.get("/api/admin/users").status_code == 403)
    check("非 admin 建用户 403", alice.post("/api/admin/users", json={"username": "bob2", "password": "x"}).status_code == 403)
    check("非 admin 改公司 403", alice.put("/api/admin/company", json={"name": "x"}).status_code == 403)
    check("非 admin 读公司属性 403", alice.get("/api/admin/company").status_code == 403)
    check("用户可写自己的 personal", alice.put("/api/me/personal", json={"preferences": "我的偏好"}).status_code == 200)

    # company
    check("PUT company 生效", client.put("/api/admin/company", json={"name": "示例科技有限公司", "industry": "软件/互联网"}).json()["company"]["name"] == "示例科技有限公司")
    check("me 带 company", client.get("/api/auth/me").json()["company"]["name"] == "示例科技有限公司")

    # 登出与重启不掉线
    cookie_val = client.cookies.get(auth.COOKIE_NAME)
    check("登出 200", client.post("/api/auth/logout").status_code == 200)
    check("登出后 401", client.get("/api/auth/me").status_code == 401)
    client.cookies.set(auth.COOKIE_NAME, cookie_val)
    check("令牌重启后仍有效（secret 持久化）", client.get("/api/auth/me").status_code == 200)
    client.post("/api/auth/login", json={"username": "admin", "password": "admin-new-pass"})  # 恢复登录态

print("\n" + ("全部通过" if not FAILURES else f"{len(FAILURES)} 条失败: {FAILURES}"))
sys.exit(1 if FAILURES else 0)
