# Created: 2026-12-06
# Author: gitdotkon
"""权限硬拦截钩子（先软后硬，spec §8）。

软约束在 context 注入文案里由 Agent 自我把握；本模块是平台级硬钩子，
第一版规则刻意小：

* 沙箱模式全部放行（容器已隔离，硬拦没有保护对象）；
* 本地降级模式拒绝明显破坏性命令：rm -rf 指向工作区之外、mkfs 类、
  dd 写 /dev/ 设备。拒绝以工具结果形式告知 Agent「平台策略拦截」。

包装方式是动态子类化（见 wrap_backend）：继承方法（如 grep_raw）内部自调
self.execute 也会过钩子。黑名单不是沙箱，宁漏勿误杀（复合命令/glob/变量
展开等不做语义解析）。钩子签名带 user，将来长策略引擎不改调用方。
"""

from __future__ import annotations

import os
import re
import shlex

from deepagents.backends.protocol import ExecuteResponse

_MKFS_RE = re.compile(r"(?:^|[;&|]\s*)mkfs(?:\.\w+)?\b")
_DD_DEV_RE = re.compile(r"\bdd\b[^;&|]*\bof=/dev/")

REASON_RM = "本地模式禁止 rm -rf 指向工作区之外的路径"
REASON_MKFS = "本地模式禁止 mkfs 类命令"
REASON_DD = "本地模式禁止 dd 写入 /dev/ 设备"


def _rm_rf_escapes(command: str, working_dir: str) -> bool:
    """rm 同时带 recursive 与 force 旗标、且任一目标解析后落在工作区之外 → True。"""
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError:
        return False  # 解析失败放行：黑名单不是沙箱，宁漏勿误杀
    if "rm" not in tokens:
        return False
    recursive = force = False
    for t in tokens:
        if t == "--recursive":
            recursive = True
        elif t == "--force":
            force = True
        elif t.startswith("-") and not t.startswith("--") and len(t) > 1:
            if "r" in t[1:] or "R" in t[1:]:
                recursive = True
            if "f" in t[1:]:
                force = True
    if not recursive or not force:
        return False
    root = os.path.realpath(working_dir or os.getcwd())
    targets = [t for t in tokens if not t.startswith("-") and t != "rm"]
    for t in targets:
        path = t if os.path.isabs(t) else os.path.join(root, t)
        real = os.path.realpath(path)
        if real != root and not real.startswith(root + os.sep):
            return True
    return False


def check_execute(user: dict | None, command: str, mode: str, *, working_dir: str = "") -> str | None:
    """返回拒绝原因，放行返回 None。user 预留给将来的策略引擎。"""
    if mode == "sandbox":
        return None
    if _MKFS_RE.search(command):
        return REASON_MKFS
    if _DD_DEV_RE.search(command):
        return REASON_DD
    if _rm_rf_escapes(command, working_dir):
        return REASON_RM
    return None


def wrap_backend(backend, user: dict | None):
    """给后端实例动态挂一个覆写 execute/aexecute 的子类（保住实例状态与身份）。

    不能用外包代理：deepagents 中间件做**类级**内省（type(backend).delete）与
    名义 isinstance(backend, SandboxBackendProtocol) 检查，代理类两者都过不了，
    会导致真实 run 直接崩或 execute 工具被剔除。动态子类 + __class__ 指派后：
    isinstance/类属性/继承方法（grep_raw 等内部自调 self.execute）全部保住，
    同步与异步执行路径都过硬钩子。
    """
    base = type(backend)

    def _reason(self, command: str) -> str | None:
        return check_execute(
            user, command,
            getattr(self, "mode", "sandbox"),
            working_dir=getattr(self, "working_dir", ""),
        )

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        reason = _reason(self, command)
        if reason is not None:
            return ExecuteResponse(output="平台策略拦截：" + reason, exit_code=1)
        return base.execute(self, command, timeout=timeout)

    async def aexecute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        reason = _reason(self, command)
        if reason is not None:
            return ExecuteResponse(output="平台策略拦截：" + reason, exit_code=1)
        return await base.aexecute(self, command, timeout=timeout)

    # 显式 timeout 形参必须保留：中间件按签名判断是否支持 timeout
    sub = type("Policy" + base.__name__, (base,), {"execute": execute, "aexecute": aexecute})
    backend.__class__ = sub
    return backend
