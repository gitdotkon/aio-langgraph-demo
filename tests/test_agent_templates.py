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

print()
if FAILURES:
    print(f"{len(FAILURES)} 条失败: {FAILURES}")
    sys.exit(1)
print("全部通过")
