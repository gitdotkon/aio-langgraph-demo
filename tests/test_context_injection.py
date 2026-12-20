# Created: 2026-12-06
# Author: gitdotkon
"""三层 context 注入的零依赖自测：`python tests/test_context_injection.py`

本文件两段：纯函数拼块 + 提示词插槽（Task 3）；run/CLI 注入（Task 9 追加）。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from context import build_context_block  # noqa: E402
from agent_core import build_system_prompt  # noqa: E402

FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (f"  <- {detail}" if not cond and detail else ""))
    if not cond:
        FAILURES.append(name)


def case(title: str) -> None:
    print(f"\n[{title}]")


COMPANY = {"name": "示例科技有限公司", "industry": "软件/互联网",
           "glossary": "黑话→解释", "policies": "报销需发票", "extra": ""}
USER = {"username": "alice", "org": {"display_name": "张三", "title": "财务经理",
        "department": "财务部", "permissions": ["查看财务报表", "发起报销"]},
        "personal": {"preferences": "报告写简短点；代码用 Python"}}

case("三层拼块")
block = build_context_block(USER, COMPANY)
check("企业段标题", "## 企业上下文（平台注入，无需向用户询问这些事实）" in block)
check("公司行", "公司：示例科技有限公司（软件/互联网）" in block)
check("用户段", "## 当前用户" in block and "alice（张三）｜财务部｜财务经理" in block)
check("权限清单顿号连接", "权限清单：查看财务报表、发起报销" in block)
check("权限约束文案（spec 逐字）",
      "权限约束：以上清单之外的操作不要主动执行；用户要求越权操作时，说明权限不足并建议联系管理员，不要尝试绕过。" in block)
check("个人偏好段", "## 用户个人偏好（平台级，对该用户的所有智能体生效）" in block
      and "报告写简短点；代码用 Python" in block)
check("空公司整段省略", "企业上下文" not in build_context_block(USER, {}))
check("user=None 省略用户段", "当前用户" not in build_context_block(None, COMPANY))
check("空偏好省略个人段", "个人偏好" not in build_context_block({"username": "a", "org": {}, "personal": {"preferences": ""}}, None))
check("全空返回空串", build_context_block(None, None) == "")
check("空 industry 不带括号", "公司：示例科技有限公司\n" in build_context_block(None, {"name": "示例科技有限公司"}) + "\n")

case("提示词插槽")
p = build_system_prompt("/home/gem", context_block=block)
check("context 进提示词", block in p)
check("位置在角色描述后、执行协议前",
      p.index("market research analyst") < p.index(block) < p.index("## 执行协议"))
p0 = build_system_prompt("/home/gem")
check("不传 context 与旧行为一致（无占位符残留）", "{CONTEXT}" not in p0)
check("不传时无企业段", "企业上下文" not in p0)
check("无 context 残留占位", "{CONTEXT}" not in p)

# ============================================================ run / CLI 注入段
import os  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402

SESSIONS_TMP = tempfile.mkdtemp(prefix="ctx-inject-")
os.environ["SESSIONS_DIR"] = SESSIONS_TMP
os.environ["PLATFORM_DIR"] = tempfile.mkdtemp(prefix="ctx-platform-")
os.environ["ADMIN_INITIAL_PASSWORD"] = "test-admin-pass"
os.environ["LOCAL_WORKSPACE_DIR"] = str(Path(SESSIONS_TMP) / "workspace")

import web_app  # noqa: E402
import platform_store as ps  # noqa: E402
from policy import wrap_backend  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from langchain_core.messages import AIMessage  # noqa: E402


class _FakeBackend:
    mode = "local"
    working_dir = str(Path(SESSIONS_TMP) / "workspace")

    def close(self):
        pass


class _FakeAgent:
    async def astream(self, inp, **kwargs):
        base = list(inp["messages"])
        final = AIMessage(content="总结见 report.md")
        yield {"messages": base + [final]}


captured = {}


def fake_create_agent(backend, *, plan_mode, context_block="", skills_block="", template_id="market-research"):
    captured["block"] = context_block
    captured["backend"] = backend
    return _FakeAgent()


web_app.open_backend = lambda client=None, session_id=None, *, user=None: wrap_backend(_FakeBackend(), user)
web_app.sandbox_reachable = lambda: False
web_app.create_agent = fake_create_agent


def wait_done(client, run_id: str, timeout: float = 5.0) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        for item in client.get("/api/runs").json()["runs"]:
            if item["id"] == run_id and item["status"] != "running":
                return item["status"]
        time.sleep(0.05)
    return "timeout"


case("run 注入管道")
with TestClient(web_app.app) as admin:
    admin.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass"})
    admin.post("/api/admin/users", json={"username": "alice", "password": "alice-pass",
        "org": {"display_name": "张三", "title": "财务经理", "department": "财务部",
                "permissions": ["查看财务报表"]}})
    ps.set_personal("alice", "报告写简短点；代码用 Python")
    ps.set_company(name="示例科技有限公司", industry="软件/互联网")
    # alice 必须进 with（持久 portal）：否则 POST /api/runs 的请求级事件循环
    # 一结束，后台 run 任务就被取消（run_end=cancelled）
    with TestClient(web_app.app) as alice:
        alice.post("/api/auth/login", json={"username": "alice", "password": "alice-pass"})
        sid = alice.post("/api/sessions", json={"title": "注入验证"}).json()["session"]["id"]
        rid = alice.post("/api/runs", json={"message": "调研任务", "session_id": sid}).json()["run_id"]
        check("注入验证 run 跑完", wait_done(alice, rid) == "done")
        check("run 注入企业 context", "示例科技有限公司" in captured["block"])
        check("run 注入组织身份", "财务经理" in captured["block"])
        check("run 注入个人偏好", "报告写简短点" in captured["block"])
        raw = (Path(SESSIONS_TMP) / f"{sid}.jsonl").read_text(encoding="utf-8")
        check("企业 context 不落 JSONL", "示例科技有限公司" not in raw)
        check("个人偏好不落 JSONL", "报告写简短点" not in raw)
        # admin 改 company 后下一次 run 即生效（无缓存）
        ps.set_company(name="改名后的公司")
        rid2 = alice.post("/api/runs", json={"message": "第二个任务", "session_id": sid}).json()["run_id"]
        check("第二个 run 跑完", wait_done(alice, rid2) == "done")
        check("改 company 下一 run 即生效", "改名后的公司" in captured["block"])
        # backend 已过 policy 钩子（local 模式）
        check("run 的 backend 带硬拦截", captured["backend"].execute("rm -rf /").exit_code == 1)

case("CLI 身份")
import main  # noqa: E402

check("CLI 默认 admin", main.load_cli_user()["username"] == "admin")
os.environ["CLI_USER"] = "alice"
check("CLI_USER 指定用户", main.load_cli_user()["username"] == "alice")
os.environ["CLI_USER"] = "ghost"
try:
    main.load_cli_user()
    ok = False
except SystemExit:
    ok = True
check("CLI_USER 不存在报错退出", ok)
del os.environ["CLI_USER"]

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

print("\n" + ("全部通过" if not FAILURES else f"{len(FAILURES)} 条失败: {FAILURES}"))
sys.exit(1 if FAILURES else 0)
