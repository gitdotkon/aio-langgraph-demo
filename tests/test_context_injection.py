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

print("\n" + ("全部通过" if not FAILURES else f"{len(FAILURES)} 条失败: {FAILURES}"))
sys.exit(1 if FAILURES else 0)
