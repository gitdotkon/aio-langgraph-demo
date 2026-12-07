# Created: 2026-09-20
# Author: gitdotkon
import asyncio
import os
import sys

import platform_store
from agent_core import create_agent, default_task, open_backend, startup_check
from context import build_context_block


def load_cli_user() -> dict:
    """CLI 无登录交互：默认以 admin 身份注入 context，CLI_USER 可指定其他用户。

    用户不存在则报错退出（不静默降级，避免以错误身份执行）。
    """
    platform_store.bootstrap()
    username = os.getenv("CLI_USER", "admin")
    user = platform_store.get_user(username)
    if user is None:
        print(f"[cli] 用户 {username!r} 不存在（CLI_USER 可指定已有用户，默认 admin）")
        sys.exit(1)
    return user


async def main():
    user = load_cli_user()
    # 启动时先显式探测沙箱可达性，打印模式/降级原因（与 Web 形态一致）
    for line in (await asyncio.to_thread(startup_check))["report"]:
        print(line)
    # open_backend 优先连 AIO Sandbox，连不通自动降级本地 runtime（user 传入过 policy 钩子）
    backend = await asyncio.to_thread(open_backend, user=user)
    print(f"[runtime] mode={backend.mode} working_dir={backend.working_dir} user={user['username']}")
    try:
        context_block = build_context_block(user, platform_store.get_company())
        agent = create_agent(backend, context_block=context_block)

        # 命令行参数作为提问，否则使用默认任务
        prompt = " ".join(sys.argv[1:]) if len(sys.argv) > 1 else default_task(backend.working_dir)

        # 流式输出执行过程
        async for chunk in agent.astream(
            {"messages": [{"role": "user", "content": prompt}]},
            stream_mode="values"
        ):
            if "messages" in chunk:
                chunk["messages"][-1].pretty_print()
    finally:
        close = getattr(backend, "close", None)
        if callable(close):
            close()


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv()
    asyncio.run(main())
