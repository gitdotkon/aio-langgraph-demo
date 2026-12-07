# Created: 2026-12-06
# Author: gitdotkon
"""policy 硬拦截钩子的零依赖自测：`python tests/test_policy.py`

本地模式黑名单 + 代理包装 + open_backend 集成（LOCAL_WORKSPACE_DIR 指临时目录）。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import policy  # noqa: E402
from agent_core import open_backend  # noqa: E402

FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (f"  <- {detail}" if not cond and detail else ""))
    if not cond:
        FAILURES.append(name)


def case(title: str) -> None:
    print(f"\n[{title}]")


U = {"username": "alice", "role": "user", "org": {"permissions": []}}
WD = tempfile.mkdtemp(prefix="policy-wd-")

case("check_execute 规则")
check("沙箱模式全放行", policy.check_execute(U, "rm -rf /", "sandbox") is None)
check("本地 ls 放行", policy.check_execute(U, "ls -la", "local", working_dir=WD) is None)
check("本地 rm -rf / 拦截", policy.check_execute(U, "rm -rf /", "local", working_dir=WD) is not None)
check("本地 rm -rf 工作区外绝对路径拦截", policy.check_execute(U, "rm -rf /tmp/x", "local", working_dir=WD) is not None)
check("本地 rm -rf ../ 越界拦截", policy.check_execute(U, "rm -rf ../outside", "local", working_dir=WD) is not None)
check("本地 rm -rf 工作区内放行", policy.check_execute(U, "rm -rf ./sub", "local", working_dir=WD) is None)
check("本地 rm -rf 工作区内绝对路径放行", policy.check_execute(U, f"rm -rf {WD}/sub", "local", working_dir=WD) is None)
check("普通 rm（无 -rf）放行", policy.check_execute(U, "rm file.txt", "local", working_dir=WD) is None)
check("mkfs 拦截", policy.check_execute(U, "mkfs.ext4 /dev/sda1", "local", working_dir=WD) is not None)
check("dd 写设备拦截", policy.check_execute(U, "dd if=/dev/zero of=/dev/sda", "local", working_dir=WD) is not None)
check("dd 写普通文件放行", policy.check_execute(U, "dd if=/dev/zero of=./img bs=1M count=1", "local", working_dir=WD) is None)
check("user=None 也过钩子", policy.check_execute(None, "mkfs /dev/sda", "local", working_dir=WD) is not None)
check("长选项 --recursive --force 拦截", policy.check_execute(U, "rm --recursive --force /", "local", working_dir=WD) is not None)
check("-Rf 拦截", policy.check_execute(U, "rm -Rf /", "local", working_dir=WD) is not None)
check("--recursive 无 force 放行", policy.check_execute(U, "rm --recursive ./sub", "local", working_dir=WD) is None)

case("代理包装")


class _Inner:
    mode = "local"
    working_dir = WD

    def __init__(self):
        self.calls = []

    def execute(self, command, *, timeout=None):
        self.calls.append(command)
        from deepagents.backends.protocol import ExecuteResponse
        return ExecuteResponse(output="ran", exit_code=0)

    def close(self):
        self.closed = True


inner = _Inner()
wrapped = policy.wrap_backend(inner, U)
r = wrapped.execute("rm -rf /")
check("拦截以工具结果返回", r.exit_code == 1 and "平台策略拦截" in r.output, r.output)
check("拦截不触达内层", inner.calls == [])
check("安全命令透传", wrapped.execute("ls").output == "ran" and inner.calls == ["ls"])
check("属性透传", wrapped.mode == "local" and wrapped.working_dir == WD)
wrapped.close()
check("close 透传", inner.closed)

case("open_backend 集成（本地模式）")
os.environ["LOCAL_WORKSPACE_DIR"] = WD
import agent_core  # noqa: E402

agent_core.sandbox_reachable = lambda url=None, force=False: False
b = open_backend(user=U)
check("open_backend 本地返回已包装", b.execute("rm -rf /").exit_code == 1)
check("open_backend 不传 user 也包装", open_backend().execute("mkfs /dev/sda").exit_code == 1)

case("真 deepagents 集成（不 fake create_agent，零模型调用）")
os.environ.setdefault("OPENAI_MODEL_ID", "dummy-model")
os.environ.setdefault("OPENAI_BASEURL", "http://127.0.0.1:9/v1")
os.environ.setdefault("OPENAI_API_KEY", "dummy-key")
import asyncio  # noqa: E402

from deepagents.middleware.filesystem import FilesystemMiddleware, supports_execution  # noqa: E402

real = open_backend(user=U)  # 真 LocalShellBackend 经 wrap_backend
check("isinstance 协议检查通过（execute 工具可见的前提）", supports_execution(real))
mw = FilesystemMiddleware(backend=real)
unsupported, execution_active, _b = mw._unsupported_tools_and_execution_state({"execute", "delete"})
check("execute 工具不被中间件剔除", "execute" not in unsupported and execution_active)
check("delete 类级内省不抛 AttributeError", hasattr(type(real), "delete"))
agent = agent_core.create_agent(real)  # 真 create_deep_agent（dummy 模型，构造期零网络）
check("真 agent 构建成功", agent is not None)
r = asyncio.run(real.aexecute("rm -rf /"))
check("aexecute 异步路径也过硬钩子", r.exit_code == 1 and "平台策略拦截" in r.output, r.output)
r2 = real.execute("echo policy-ok")
check("真后端安全命令可执行", r2.exit_code == 0 and "policy-ok" in r2.output, r2.output)

print("\n" + ("全部通过" if not FAILURES else f"{len(FAILURES)} 条失败: {FAILURES}"))
sys.exit(1 if FAILURES else 0)
