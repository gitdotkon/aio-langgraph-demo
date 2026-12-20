"""skill_store 文件层的零依赖自测：`python tests/test_skill_store.py`

覆盖 spec §5/§6：CRUD、原子写、损坏项列表可见/GET 抛 SkillCorrupted/PUT 整体覆写修复/
DELETE 可删、未知 frontmatter 键 round-trip 保留、引号值去引号、id/大小/必填校验、
SKILLS_DIR 隔离。技能数据写临时目录，不碰项目 data/。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

TMP = tempfile.mkdtemp(prefix="skill-store-")
os.environ["SKILLS_DIR"] = TMP

import skill_store as sk  # noqa: E402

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


# ------------------------------------------------------------------ CRUD 往返
sk.create_skill("market-research", "市场调研流程", "一句话说明", "# 步骤\n1. 收集\n2. 写报告")
got = sk.get_skill("market-research")
check("get 往返 name", got["name"] == "市场调研流程", str(got))
check("get 往返 description", got["description"] == "一句话说明")
check("get 往返 body", got["body"].startswith("# 步骤"))
check("get 带 id", got["id"] == "market-research")
check("updated_at = 文件 mtime", abs(got["updated_at"] - (Path(TMP) / "market-research" / "SKILL.md").stat().st_mtime) < 1)

listed = sk.list_skills()
check("list 形状 {id,name,description,updated_at,size}",
      listed and set(listed[0]) == {"id", "name", "description", "updated_at", "size"}, str(listed))
check("size = body UTF-8 字节数", listed[0]["size"] == len(got["body"].encode("utf-8")), str(listed[0]))

check("落盘位置 <SKILLS_DIR>/<id>/SKILL.md", (Path(TMP) / "market-research" / "SKILL.md").exists())
check("原子写无 tmp 残留", not list(Path(TMP).rglob("*.tmp")) and not list(Path(TMP).rglob("tmp*")))

# ------------------------------------------------------------------ 校验
check("重复 id → FileExistsError", raises(lambda: sk.create_skill("market-research", "x", "y", "z"), FileExistsError))
for bad_id in ["UPPER", "ab", "../evil", "a b", "x" * 33, ""]:
    check(f"非法 id {bad_id!r} → ValueError", raises(lambda: sk.create_skill(bad_id, "n", "d", "b"), ValueError))
check("缺 name → ValueError", raises(lambda: sk.create_skill("no-name", "", "d", "b"), ValueError))
check("缺 description → ValueError", raises(lambda: sk.create_skill("no-desc", "n", "", "b"), ValueError))
check("空正文 → ValueError", raises(lambda: sk.create_skill("empty-body", "n", "d", "  \n"), ValueError))
check("超 64KB → ValueError", raises(lambda: sk.create_skill("too-big", "n", "d", "x" * (64 * 1024 + 1)), ValueError))
check("get 非法 id → ValueError", raises(lambda: sk.get_skill("../evil"), ValueError))
check("get 不存在 → SkillNotFound", raises(lambda: sk.get_skill("no-such-skill"), sk.SkillNotFound))
check("update 不存在 → SkillNotFound", raises(lambda: sk.update_skill("no-such-skill", body="x"), sk.SkillNotFound))
check("delete 不存在 → SkillNotFound", raises(lambda: sk.delete_skill("no-such-skill"), sk.SkillNotFound))

# ------------------------------------------------------------------ 宽容 frontmatter
raw = '---\nname: "带引号的名字"\ndescription: \'带引号的描述\'\nallowed-tools: Bash, Read\nlicense: MIT\n---\n正文内容\n'
(Path(TMP) / "quoted-skill").mkdir()
(Path(TMP) / "quoted-skill" / "SKILL.md").write_text(raw, encoding="utf-8")
q = sk.get_skill("quoted-skill")
check("双引号值去引号", q["name"] == "带引号的名字", str(q))
check("单引号值去引号", q["description"] == "带引号的描述")
sk.update_skill("quoted-skill", body="新正文")
raw2 = (Path(TMP) / "quoted-skill" / "SKILL.md").read_text(encoding="utf-8")
check("update 保留未知键 allowed-tools", "allowed-tools: Bash, Read" in raw2, raw2)
check("update 保留未知键 license", "license: MIT" in raw2)
check("update 生效 body", sk.get_skill("quoted-skill")["body"] == "新正文")
check("update 不动 name", sk.get_skill("quoted-skill")["name"] == "带引号的名字")

# update 校验同样生效
check("update 空 body → ValueError", raises(lambda: sk.update_skill("quoted-skill", body=""), ValueError))
check("update 空 name → ValueError", raises(lambda: sk.update_skill("quoted-skill", name=""), ValueError))

# ------------------------------------------------------------------ 损坏兜底
def make_corrupt(sid: str, content: str):
    (Path(TMP) / sid).mkdir(exist_ok=True)
    (Path(TMP) / sid / "SKILL.md").write_text(content, encoding="utf-8")


make_corrupt("no-frontmatter", "只有正文没有 frontmatter")
make_corrupt("missing-name", "---\ndescription: d\n---\n正文")
make_corrupt("empty-body-skill", "---\nname: n\ndescription: d\n---\n")
(Path(TMP) / "Bad_Dir").mkdir()  # 目录名不合法 id
(Path(TMP) / "Bad_Dir" / "SKILL.md").write_text("---\nname: n\ndescription: d\n---\n正文", encoding="utf-8")

listed = {s["id"]: s for s in sk.list_skills()}
for cid in ["no-frontmatter", "missing-name", "empty-body-skill", "Bad_Dir"]:
    check(f"损坏项 {cid} 列表可见带标记", listed.get(cid, {}).get("corrupted") is True, str(listed.get(cid)))
    check(f"损坏项 {cid} 无 name/description", "name" not in listed.get(cid, {}))
check("健康项不受损坏项影响", listed["market-research"].get("name") == "市场调研流程")

check("GET 损坏 → SkillCorrupted", raises(lambda: sk.get_skill("no-frontmatter"), sk.SkillCorrupted))
try:
    sk.get_skill("missing-name")
    check("SkillCorrupted 带原因", False)
except sk.SkillCorrupted as e:
    check("SkillCorrupted 带原因", bool(str(e)), str(e))

# admin PUT 整体覆写修复损坏项
sk.update_skill("no-frontmatter", name="修复后", description="修复描述", body="修复正文")
fixed = sk.get_skill("no-frontmatter")
check("PUT 整体覆写修复损坏项", fixed["name"] == "修复后" and fixed["body"] == "修复正文")
check("修复后列表不再标损坏",
      next(s for s in sk.list_skills() if s["id"] == "no-frontmatter").get("corrupted") is None)
# 损坏项缺字段的部分 update 无法合并 → 报错而非静默
check("损坏项部分 update → SkillCorrupted",
      raises(lambda: sk.update_skill("missing-name", body="x"), sk.SkillCorrupted))

# DELETE 可删损坏项，真删目录
sk.delete_skill("empty-body-skill")
check("DELETE 真删目录", not (Path(TMP) / "empty-body-skill").exists())
sk.delete_skill("no-frontmatter")
check("DELETE 修复后的也能删", not (Path(TMP) / "no-frontmatter").exists())

# ------------------------------------------------------------------ 删除健康项
sk.delete_skill("market-research")
check("delete 后 get → SkillNotFound", raises(lambda: sk.get_skill("market-research"), sk.SkillNotFound))
check("delete 后 list 不含", all(s["id"] != "market-research" for s in sk.list_skills()))

print()
if FAILURES:
    print(f"{len(FAILURES)} 条失败: {FAILURES}")
    sys.exit(1)
print("全部通过")