# Created: 2026-09-20
# Author: gitdotkon
import asyncio
import os
import sys

import platform_store
import skill_store
from agent_core import create_agent, default_task, open_backend, startup_check
from context import build_context_block, build_skills_block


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


async def main():
    skill_ids, rest_argv = _split_skills_arg(sys.argv[1:])
    skills = []
    for sk_id in skill_ids:
        try:
            skills.append(skill_store.get_skill(sk_id))
        except (skill_store.SkillNotFound, skill_store.SkillCorrupted, ValueError) as exc:
            print(f"[cli] 技能 {sk_id!r} 不可用: {exc}")
            sys.exit(1)  # CLI fail-fast（web 才跳过兜底，spec §5）
    user = load_cli_user()
    # 启动时先显式探测沙箱可达性，打印模式/降级原因（与 Web 形态一致）
    for line in (await asyncio.to_thread(startup_check))["report"]:
        print(line)
    # open_backend 优先连 AIO Sandbox，连不通自动降级本地 runtime（user 传入过 policy 钩子）
    backend = await asyncio.to_thread(open_backend, user=user)
    print(f"[runtime] mode={backend.mode} working_dir={backend.working_dir} user={user['username']}")
    try:
        context_block = build_context_block(user, platform_store.get_company())
        agent = create_agent(backend, context_block=context_block,
                             skills_block=build_skills_block(skills))

        # 命令行参数作为提问，否则使用默认任务
        prompt = " ".join(rest_argv) if rest_argv else default_task(backend.working_dir)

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
