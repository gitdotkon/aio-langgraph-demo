# Created: 2026-11-28
# Author: gitdotkon
"""零额度的「假 agent」真服务，专给前端手测/Browser 子代理用。

跟 tests/test_web_sessions.py 一样的套路：把 create_agent / open_backend /
sandbox_reachable 换成假对象，但跑的是 web_app 的真路由与真落盘逻辑，
只是不碰模型、不花钱。区别只在：这里 yield 之间加了延时，
让浏览器能亲眼看到「运行中 → 计划逐条划掉 → 收尾」的状态流转，
也来得及点「打断」「转后台」。

用法：
    env -u OPENAI_MODEL_ID -u OPENAI_API_KEY -u OPENAI_BASEURL -u SANDBOX_URL \
        .venv/bin/python tests/stub_server.py
    # 然后浏览器开 http://127.0.0.1:7861

会话数据落在临时目录（SESSIONS_DIR），不污染项目 data/。
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# 每次起服务都换一个干净临时目录，免得上一轮的假会话糊在标签栏里
os.environ["SESSIONS_DIR"] = tempfile.mkdtemp(prefix="web-stub-")
os.environ["PLATFORM_DIR"] = tempfile.mkdtemp(prefix="stub-platform-")

import web_app  # noqa: E402
from langchain_core.messages import AIMessage, ToolMessage  # noqa: E402

# 每个 chunk 之间的停顿（秒）：够人在浏览器里看清「执行中」态
STEP_DELAY = float(os.environ.get("STUB_STEP_DELAY", "1.2"))


class _FakeBackend:
    """降级到 local：open_backend 直接给个本地工作目录，不去探沙箱。"""

    mode = "local"

    def __init__(self, session_id: str | None = None):
        root = Path(web_app.store_sessions_dir()).parent / "stub_workspace"
        self.working_dir = str(root / (session_id or "default"))
        Path(self.working_dir).mkdir(parents=True, exist_ok=True)

    def close(self):
        pass


class _FakeAgent:
    """按「计划 → 边执行边汇报步骤 → 收尾」流式回放，全程带延时。

    真 agent 用 stream_mode="values"，每个 chunk 都是累积的全量 messages，
    这里照搬该形状，好让 web_app 的 seen 逻辑走真路径。
    """

    def __init__(self, backend, plan_mode: bool):
        self.plan_mode = plan_mode
        self.steps = ["调研目标与来源", "收集并整理资料", "产出报告文件"]

    async def astream(self, inp, **kwargs):
        base = list(inp["messages"])
        out: list = []

        def emit(msg):
            out.append(msg)
            return {"messages": base + out}

        if self.plan_mode:
            plan_text = "我先规划一下：\n" + "\n".join(
                f"{i + 1}. {s}" for i, s in enumerate(self.steps)
            )
            yield emit(AIMessage(content=plan_text))
        else:
            yield emit(AIMessage(content="直接开工。"))

        for i, s in enumerate(self.steps):
            call = AIMessage(content="", tool_calls=[{
                "id": f"call_{i}", "name": "execute",
                "args": {"command": f"echo step{i + 1}"}, "type": "tool_call",
            }])
            yield emit(call)
            await asyncio.sleep(STEP_DELAY)
            yield emit(ToolMessage(content=f"done {s}", tool_call_id=f"call_{i}", name="execute"))
            await asyncio.sleep(STEP_DELAY)
            if self.plan_mode:
                yield emit(AIMessage(content=f"✅ 步骤 {i + 1} 完成：{s}"))
            else:
                yield emit(AIMessage(content=f"进度 {i + 1}/{len(self.steps)}：{s}"))

        yield emit(AIMessage(content="全部完成，产物在工作目录里。"))


web_app.open_backend = lambda client=None, session_id=None, *, user=None: _FakeBackend(session_id)
web_app.sandbox_reachable = lambda: False
web_app.create_agent = lambda backend, *, plan_mode, context_block="", skills_block="", template_id="market-research": _FakeAgent(backend, plan_mode)


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("STUB_PORT", "7861"))
    print(f"[stub] 假 agent 服务起在 http://127.0.0.1:{port} "
          f"（STEP_DELAY={STEP_DELAY}s，会话目录 {web_app.store_sessions_dir()}）")
    print(f"[stub] 登录：admin / {os.environ.get('ADMIN_INITIAL_PASSWORD', 'admin123')}")
    uvicorn.run(web_app.app, host="127.0.0.1", port=port, log_level="warning")
