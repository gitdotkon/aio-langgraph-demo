"""权限硬拦截钩子（先软后硬，spec §8）。

软约束在 context 注入文案里由 Agent 自我把握；本模块是平台级硬钩子，
第一版规则刻意小：

* 沙箱模式全部放行（容器已隔离，硬拦没有保护对象）；
* 本地降级模式拒绝明显破坏性命令：rm -rf 指向工作区之外、mkfs 类、
  dd 写 /dev/ 设备。拒绝以工具结果形式告知 Agent「平台策略拦截」。

已知边界：内层后端的继承方法（如 BaseSandbox.grep_raw）内部自调 execute
不经过代理——v1 只拦直接 execute 调用；黑名单不是沙箱，宁漏勿误杀。
钩子签名带 user，将来长策略引擎（按权限清单拦工具/数据）不改调用方。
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
    """rm 同时带 r 与 f 旗标、且任一目标解析后落在工作区之外 → True。"""
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError:
        return False  # 解析失败放行：黑名单不是沙箱，宁漏勿误杀
    if "rm" not in tokens:
        return False
    flags = "".join(t[1:] for t in tokens if t.startswith("-") and not t.startswith("--"))
    if "r" not in flags or "f" not in flags:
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


class _PolicyBackend:
    """execute 先过硬钩子的代理；其余属性/方法全透传内层后端。"""

    def __init__(self, inner, user: dict | None):
        self._inner = inner
        self._user = user

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def execute(self, command: str, **kwargs) -> ExecuteResponse:
        reason = check_execute(
            self._user, command,
            getattr(self._inner, "mode", "sandbox"),
            working_dir=getattr(self._inner, "working_dir", ""),
        )
        if reason is not None:
            return ExecuteResponse(output="平台策略拦截：" + reason, exit_code=1)
        return self._inner.execute(command, **kwargs)


def wrap_backend(backend, user: dict | None):
    return _PolicyBackend(backend, user)
