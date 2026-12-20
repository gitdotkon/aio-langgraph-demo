"""agent_templates 注册表 + 平台骨架组装的零依赖自测：`python tests/test_agent_templates.py`

覆盖 spec §6/§7：注册表取用/校验、模板字段、平台插槽组装、逐字快照防搬运漂移、
旧调用兼容、group_runs 透传 template_id。快照基准见 tests/fixtures/。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (f"  <- {detail}" if not cond and detail else ""))
    if not cond:
        FAILURES.append(name)


def raises(fn, exc):
    try:
        fn()
    except exc:
        return True
    except Exception as e:  # noqa: BLE001
        print("   unexpected:", type(e).__name__, e)
        return False
    return False


import agent_templates as at  # noqa: E402

# ------------------------------------------------------------------ 注册表
check("默认 id 是 market-research", at.DEFAULT_TEMPLATE_ID == "market-research")
tpl = at.get_template(at.DEFAULT_TEMPLATE_ID)
check("默认模板存在", tpl is not None and tpl.id == "market-research")
for field in ("id", "name", "description", "role", "workflow", "artifacts", "default_task"):
    check(f"字段非空 {field}", bool(getattr(tpl, field, "").strip()), field)
check("未知 id 抛 KeyError", raises(lambda: at.get_template("no-such-agent"), KeyError))
check("非法 id 抛 ValueError", raises(lambda: at.get_template("Bad_ID!"), ValueError))
check("id 正则放行合法", at.TEMPLATE_ID_RE.match("market-research") is not None)
check("id 正则拒绝大写", at.TEMPLATE_ID_RE.match("Market") is None)
listed = at.list_templates()
check("list 形状 id/name/description",
      isinstance(listed, list) and listed
      and set(listed[0]) == {"id", "name", "description"}, str(listed)[:120])
check("list 含默认模板", any(x["id"] == "market-research" for x in listed))
check("default_task 含 WORKDIR 占位", "{WORKDIR}" in tpl.default_task)

# ------------------------------------------------------------------ 平台骨架组装
import agent_core as ac  # noqa: E402

p = ac.build_system_prompt("/home/gem")
check("组装含模板 role", tpl.role in p)
check("组装含模板 workflow", "Workflow for market research" in p)
check("组装含模板 artifacts", "HTML report requirements" in p)
check("组装含平台 A2UI 段", "## A2UI" in p)
check("组装含平台执行协议", "执行协议" in p)
check("组装含平台 Method 1/2", "Method 1: Python httpx" in p and "Method 2: curl" in p)
check("沙箱模式含 Method 3", "Method 3: Browser screenshot" in p)
check("本地降级无 Method 3", "Method 3" not in ac.build_system_prompt("/tmp/x", sandbox_mode=False))
check("plan_mode=False 走直接执行", "直接执行" in ac.build_system_prompt("/w", plan_mode=False)
      and "先 Plan" not in ac.build_system_prompt("/w", plan_mode=False))
pc = ac.build_system_prompt("/w", context_block="CTX_MARKER")
check("context 注入在 role 后协议前",
      pc.index(tpl.role) < pc.index("CTX_MARKER") < pc.index("执行协议"))
check("空 context 不留占位", "{CONTEXT}" not in p)

# 逐字快照：market-research 组装 == 改造前 prompt（经两处 A2UI 泛化）
snapshot = (Path(__file__).parent / "fixtures" / "market_research_prompt_snapshot.txt").read_text(encoding="utf-8")
check("逐字快照无搬运漂移", p == snapshot,
      f"len new={len(p)} old={len(snapshot)}")

# 平台残留：core 源码不得再含定位文本
src = (Path(__file__).resolve().parents[1] / "agent_core.py").read_text(encoding="utf-8")
check("core 无角色残留", "market research analyst" not in src)
check("core 无产物契约残留", "HTML report requirements" not in src and "report.md" not in src)

# 旧调用兼容：不传 template 与传默认模板一致
check("不传 template == 默认模板",
      ac.build_system_prompt("/w") == ac.build_system_prompt("/w", template=at.get_template(at.DEFAULT_TEMPLATE_ID)))
check("default_task 旧签名兼容", ac.default_task("/w") == tpl.default_task.replace("{WORKDIR}", "/w"))
check("default_task 按模板替换", ac.default_task("/w", template_id="market-research").startswith("请对 AI 编程助手市场"))

# {SKILLS} 插槽：位置正确、空则整段移除（逐字快照不破）
ps = ac.build_system_prompt("/w", context_block="CTX_MARKER", skills_block="SKILL_MARKER")
check("skills 注入在 context 后协议前",
      ps.index("CTX_MARKER") < ps.index("SKILL_MARKER") < ps.index("执行协议"))
check("空 skills 不留占位", "{SKILLS}" not in p)
check("不传 skills_block == 逐字快照", ac.build_system_prompt("/home/gem") == snapshot)
check("空串 skills_block == 逐字快照", ac.build_system_prompt("/home/gem", skills_block="") == snapshot)

print()
if FAILURES:
    print(f"{len(FAILURES)} 条失败: {FAILURES}")
    sys.exit(1)
print("全部通过")
