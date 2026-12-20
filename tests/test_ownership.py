# Created: 2026-12-06
# Author: gitdotkon
"""会话/run/文件归属的零依赖自测：`python tests/test_ownership.py`

骨架照 test_web_sessions.py：假 agent 跑真 web_app 路径。
三个用户（admin/alice/bob）各自登录，验证归属校验与 admin 只读豁免。
注意：发起 run 的 client 必须进 with（持久 portal），否则请求级事件循环
结束时后台 run 会被取消。文件 API 三层兜底段在 Task 8 追加。
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

TMP = tempfile.mkdtemp(prefix="ownership-")
os.environ["SESSIONS_DIR"] = TMP
os.environ["PLATFORM_DIR"] = tempfile.mkdtemp(prefix="ownership-platform-")
os.environ["ADMIN_INITIAL_PASSWORD"] = "test-admin-pass"
os.environ["LOCAL_WORKSPACE_DIR"] = str(Path(TMP) / "workspace")

import web_app  # noqa: E402
import session_store as ss  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from langchain_core.messages import AIMessage, ToolMessage  # noqa: E402

FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (f"  <- {detail}" if not cond and detail else ""))
    if not cond:
        FAILURES.append(name)


def case(title: str) -> None:
    print(f"\n[{title}]")


class _FakeBackend:
    mode = "local"
    working_dir = str(Path(TMP) / "workspace")

    def close(self):
        pass


class _FakeAgent:
    async def astream(self, inp, **kwargs):
        base = list(inp["messages"])
        plan = AIMessage(content="1. 收集资料\n2. 写报告")
        call = AIMessage(content="", tool_calls=[
            {"id": "call_1", "name": "execute", "args": {"command": "ls"}, "type": "tool_call"}])
        out = ToolMessage(content="files", tool_call_id="call_1", name="execute")
        final = AIMessage(content="✅ 步骤 1 完成：资料\n✅ 步骤 2 完成：报告\n总结见 report.md")
        for i, m in enumerate([plan, call, out, final], start=1):
            yield {"messages": base + [plan, call, out, final][:i]}


web_app.open_backend = lambda client=None, session_id=None, *, user=None: _FakeBackend()
web_app.sandbox_reachable = lambda: False
web_app.create_agent = lambda backend, *, plan_mode, context_block="", skills_block="", template_id="market-research": _FakeAgent()


def wait_done(client, run_id: str, timeout: float = 5.0) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        for item in client.get("/api/runs").json()["runs"]:
            if item["id"] == run_id and item["status"] != "running":
                return item["status"]
        time.sleep(0.05)
    return "timeout"


def stream_body(client, url: str) -> str:
    with client.stream("GET", url) as st:
        st.raise_for_status()
        return "".join(st.iter_text())


with TestClient(web_app.app) as admin:
    admin.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass"})
    admin.post("/api/admin/users", json={"username": "alice", "password": "alice-pass"})
    admin.post("/api/admin/users", json={"username": "bob", "password": "bob-pass"})
    bob = TestClient(web_app.app)
    bob.post("/api/auth/login", json={"username": "bob", "password": "bob-pass"})

    with TestClient(web_app.app) as alice:
        alice.post("/api/auth/login", json={"username": "alice", "password": "alice-pass"})

        case("会话归属")
        sa = alice.post("/api/sessions", json={"title": "alice 的会话"}).json()["session"]["id"]
        check("会话 owner 是创建者", alice.get(f"/api/sessions/{sa}").json()["session"]["owner"] == "alice")
        check("bob 列表看不到 alice 会话", all(s["id"] != sa for s in bob.get("/api/sessions").json()["sessions"]))
        check("bob 读 alice 会话 404", bob.get(f"/api/sessions/{sa}").status_code == 404)
        check("bob 改 alice 会话 404", bob.patch(f"/api/sessions/{sa}", json={"title": "x"}).status_code == 404)
        check("bob 删 alice 会话 404", bob.delete(f"/api/sessions/{sa}").status_code == 404)
        check("bob 在 alice 会话发 run 404", bob.post("/api/runs", json={"message": "x", "session_id": sa}).status_code == 404)
        check("admin 默认列表也不含他人会话", all(s["id"] != sa for s in admin.get("/api/sessions").json()["sessions"]))
        check("admin all=true 看全部", any(s["id"] == sa for s in admin.get("/api/sessions?all=true").json()["sessions"]))
        check("非 admin all=true 被忽略", all(s["id"] != sa for s in alice.get("/api/sessions?all=true").json()["sessions"] if s["owner"] != "alice"))

        case("admin 只读豁免")
        check("admin 可看他人会话", admin.get(f"/api/sessions/{sa}").status_code == 200)
        check("admin 不能在他人会话发 run（403）", admin.post("/api/runs", json={"message": "x", "session_id": sa}).status_code == 403)
        check("admin 不能改他人会话（403）", admin.patch(f"/api/sessions/{sa}", json={"title": "x"}).status_code == 403)
        check("admin 不能删他人会话（403）", admin.delete(f"/api/sessions/{sa}").status_code == 403)

        case("run 归属与不变式")
        rid = alice.post("/api/runs", json={"message": "调研任务", "session_id": sa}).json()["run_id"]
        check("alice 的 run 跑完", wait_done(alice, rid) == "done")
        check("alice 能流自己的 run", stream_body(alice, f"/api/runs/{rid}/stream").count("event: end") == 1)
        check("bob 流他人 run 404", bob.get(f"/api/runs/{rid}/stream").status_code == 404)
        check("admin 流他人 run 404（无豁免）", admin.get(f"/api/runs/{rid}/stream").status_code == 404)
        check("bob 停他人 run 404", bob.post(f"/api/runs/{rid}/stop").status_code == 404)
        check("admin 停他人 run 404（无豁免）", admin.post(f"/api/runs/{rid}/stop").status_code == 404)
        check("run 列表只含本人", all(r["session_id"] == sa for r in alice.get("/api/runs").json()["runs"]))
        check("admin run 列表为空（没跑过自己的）", admin.get("/api/runs").json()["runs"] == [])
        check("run.owner == session.owner 不变式", web_app.RUNS[rid].owner == "alice")

        case("旧会话归 admin")
        legacy = ss.create_session()["id"]  # 不传 owner → admin
        check("旧会话 admin 可读", admin.get(f"/api/sessions/{legacy}").status_code == 200)
        check("旧会话 alice 404", alice.get(f"/api/sessions/{legacy}").status_code == 404)

        case("文件三层兜底（local 模式）")
        ROOT = Path(os.environ["LOCAL_WORKSPACE_DIR"])
        # 第 1 类：alice 现存会话子目录
        (ROOT / sa).mkdir(parents=True, exist_ok=True)
        (ROOT / sa / "report.md").write_text("alice 的报告", encoding="utf-8")
        check("本人读自己会话产物 200", alice.get("/api/file", params={"path": str(ROOT / sa / "report.md")}).status_code == 200)
        check("bob 读他人会话产物 403", bob.get("/api/file", params={"path": str(ROOT / sa / "report.md")}).status_code == 403)
        check("admin 读他人会话产物 200（只读豁免）", admin.get("/api/file", params={"path": str(ROOT / sa / "report.md")}).status_code == 200)
        check("bob 列他人会话目录 403", bob.get("/api/files", params={"path": str(ROOT / sa)}).status_code == 403)
        check("bob 带 session_id 列他人目录 403", bob.get("/api/files", params={"session_id": sa}).status_code == 403)
        check("bob open 他人产物 403", bob.post("/api/open", json={"path": str(ROOT / sa / "report.md")}).status_code == 403)
        # 第 2 类：孤儿 sid 目录（会话已删）
        orphan = ss.create_session(owner="alice")["id"]
        (ROOT / orphan).mkdir(parents=True, exist_ok=True)
        (ROOT / orphan / "left.md").write_text("遗留", encoding="utf-8")
        ss.delete_session(orphan)
        check("孤儿目录仅 admin 可读", admin.get("/api/file", params={"path": str(ROOT / orphan / "left.md")}).status_code == 200)
        check("孤儿目录 alice 也 403（会话已不存在）", alice.get("/api/file", params={"path": str(ROOT / orphan / "left.md")}).status_code == 403)
        # 第 3 类：根目录散文件
        (ROOT / "shared.md").write_text("散文件", encoding="utf-8")
        for name, c in [("alice", alice), ("bob", bob), ("admin", admin)]:
            check(f"根散文件 {name} 可读", c.get("/api/file", params={"path": str(ROOT / "shared.md")}).status_code == 200)
        # 根列表隐藏孤儿目录
        names_bob = [f["name"] for f in bob.get("/api/files", params={"path": str(ROOT)}).json()["files"]]
        check("非 admin 根列表隐藏孤儿目录", orphan not in names_bob, str(names_bob))
        names_admin = [f["name"] for f in admin.get("/api/files", params={"path": str(ROOT)}).json()["files"]]
        check("admin 根列表可见孤儿目录", orphan in names_admin)
        # 路径穿越（Review Focus 3）
        check("../ 穿越 400", alice.get("/api/file", params={"path": str(ROOT / ".." / "outside.txt")}).status_code == 400)
        check("工作区外绝对路径 400", alice.get("/api/file", params={"path": "/etc/passwd"}).status_code == 400)
        check("open 穿越 400", alice.post("/api/open", json={"path": str(ROOT / ".." / "x")}).status_code == 400)

        case("文件归属（sandbox 模式，假 client）")
        from types import SimpleNamespace  # noqa: E402

        class _FakeFileAPI:
            def read_file(self, file=None, start_line=0, end_line=6000):
                return SimpleNamespace(data=SimpleNamespace(content="沙箱内容"))

            def list_path(self, path=None, include_size=True):
                return SimpleNamespace(data=SimpleNamespace(files=[]))

        real_client = web_app.app.state.client
        web_app.app.state.client = SimpleNamespace(file=_FakeFileAPI())
        web_app.sandbox_reachable = lambda: True
        check("sandbox 根外路径 400", alice.get("/api/file", params={"path": "/etc/passwd"}).status_code == 400)
        check("sandbox 他人会话目录 403", bob.get("/api/file", params={"path": f"/home/gem/{sa}/report.md"}).status_code == 403)
        check("sandbox 本人会话 200", alice.get("/api/file", params={"path": f"/home/gem/{sa}/report.md"}).status_code == 200)
        check("sandbox 根散文件全员可读", bob.get("/api/file", params={"path": "/home/gem/shared.md"}).status_code == 200)
        # C2：前缀内 .. 穿越必须被归一化拦截（Review Focus 3）
        sb = bob.post("/api/sessions", json={"title": "bob 的会话"}).json()["session"]["id"]
        check("sandbox 借自己 sid 用 .. 跨读他人产物 403",
              bob.get("/api/file", params={"path": f"/home/gem/{sb}/../{sa}/report.md"}).status_code == 403)
        check("sandbox /home/gem/../etc/passwd 400",
              alice.get("/api/file", params={"path": "/home/gem/../etc/passwd"}).status_code == 400)
        check("sandbox 归一化后 ./ 散文件仍可读",
              bob.get("/api/file", params={"path": "/home/gem/./shared.md"}).status_code == 200)
        check("sandbox open 借 sid .. 穿越 403",
              bob.post("/api/open", json={"path": f"/home/gem/{sb}/../{sa}/report.md"}).status_code == 403)

        # M3（随 C2 归一化一并修）：带尾斜杠的根列表也要隐藏孤儿目录
        class _FakeFileAPIWithOrphan(_FakeFileAPI):
            def list_path(self, path=None, include_size=True):
                return SimpleNamespace(data=SimpleNamespace(files=[
                    SimpleNamespace(path=f"/home/gem/{orphan}", is_directory=True, size=None, modified_time=None),
                    SimpleNamespace(path="/home/gem/shared.md", is_directory=False, size=3, modified_time=None),
                ]))

        web_app.app.state.client = SimpleNamespace(file=_FakeFileAPIWithOrphan())
        names_bob_slash = [f["name"] for f in bob.get("/api/files", params={"path": "/home/gem/"}).json()["files"]]
        check("sandbox 尾斜杠根列表对非 admin 隐藏孤儿目录", orphan not in names_bob_slash, str(names_bob_slash))
        names_admin_slash = [f["name"] for f in admin.get("/api/files", params={"path": "/home/gem/"}).json()["files"]]
        check("sandbox 尾斜杠根列表 admin 可见孤儿目录", orphan in names_admin_slash)
        web_app.app.state.client = real_client
        web_app.sandbox_reachable = lambda: False

print("\n" + ("全部通过" if not FAILURES else f"{len(FAILURES)} 条失败: {FAILURES}"))
sys.exit(1 if FAILURES else 0)
