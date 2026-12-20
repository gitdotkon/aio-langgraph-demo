"""skills API 的零依赖自测：`python tests/test_skills_api.py`

覆盖 spec §5/§6：未登录 401、全员浏览（列表/详情形状）、admin CRUD、
用户写 403、重复 id 409、损坏项列表可见/GET 409/PUT 修复/DELETE、非法 id 400。
技能/会话/平台数据全写临时目录，不碰项目 data/。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

SKILLS_TMP = tempfile.mkdtemp(prefix="skills-api-")
os.environ["SKILLS_DIR"] = SKILLS_TMP
os.environ["SESSIONS_DIR"] = tempfile.mkdtemp(prefix="skills-sessions-")
os.environ["PLATFORM_DIR"] = tempfile.mkdtemp(prefix="skills-platform-")
os.environ["ADMIN_INITIAL_PASSWORD"] = "test-admin-pass"

import web_app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (f"  <- {detail}" if not cond and detail else ""))
    if not cond:
        FAILURES.append(name)


with TestClient(web_app.app) as client:
    # ------------------------------------------------------------------ 认证
    check("未登录 GET /api/skills → 401", client.get("/api/skills").status_code == 401)
    check("未登录 POST /api/skills → 401",
          client.post("/api/skills", json={"id": "x-y-z", "name": "n", "description": "d", "body": "b"}).status_code == 401)

    login = client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass"})
    check("admin 登录 200", login.status_code == 200, login.text)

    # ------------------------------------------------------------------ admin CRUD
    empty = client.get("/api/skills")
    check("空库列表 200 {skills:[]}", empty.status_code == 200 and empty.json() == {"skills": []}, empty.text)

    created = client.post("/api/skills", json={
        "id": "demo-skill", "name": "演示技能", "description": "一句话", "body": "# 流程\n1. 做"})
    check("admin 新建 200", created.status_code == 200, created.text)

    listed = client.get("/api/skills").json()["skills"]
    check("列表形状 {id,name,description,updated_at,size}",
          listed and set(listed[0]) == {"id", "name", "description", "updated_at", "size"}, str(listed))
    check("size = body 字节数", listed[0]["size"] == len("# 流程\n1. 做".encode("utf-8")), str(listed[0]))

    detail = client.get("/api/skills/demo-skill")
    check("详情 200 全文", detail.status_code == 200, detail.text)
    d = detail.json()
    check("详情形状", set(d) == {"id", "name", "description", "body", "updated_at"}, str(d))
    check("详情 body 往返", d["body"] == "# 流程\n1. 做", str(d))

    dup = client.post("/api/skills", json={"id": "demo-skill", "name": "n", "description": "d", "body": "b"})
    check("重复 id → 409", dup.status_code == 409, f"{dup.status_code} {dup.text}")
    bad = client.post("/api/skills", json={"id": "BAD", "name": "n", "description": "d", "body": "b"})
    check("非法 id → 400", bad.status_code == 400, f"{bad.status_code} {bad.text}")
    bad2 = client.post("/api/skills", json={"id": "ok-id", "name": "", "description": "d", "body": "b"})
    check("缺 name → 400", bad2.status_code == 400, f"{bad2.status_code} {bad2.text}")
    bad3 = client.post("/api/skills", json={"id": "ok-id", "name": "n", "description": "d", "body": " "})
    check("空正文 → 400", bad3.status_code == 400, f"{bad3.status_code} {bad3.text}")

    put = client.put("/api/skills/demo-skill", json={"body": "新正文"})
    check("admin PUT 部分更新 200", put.status_code == 200, put.text)
    d2 = client.get("/api/skills/demo-skill").json()
    check("PUT 生效且不动 name", d2["body"] == "新正文" and d2["name"] == "演示技能", str(d2))
    check("PUT 不存在 → 404", client.put("/api/skills/no-such", json={"body": "x"}).status_code == 404)
    check("GET 不存在 → 404", client.get("/api/skills/no-such").status_code == 404)
    check("GET 非法 id → 400", client.get("/api/skills/BAD_ID").status_code == 400)

    # ------------------------------------------------------------------ 普通用户
    cu = client.post("/api/admin/users", json={"username": "user1", "password": "u1-pass-123", "role": "user"})
    check("建普通用户 200", cu.status_code == 200, cu.text)
    client.post("/api/auth/login", json={"username": "user1", "password": "u1-pass-123"})
    check("用户 GET 列表 200", client.get("/api/skills").status_code == 200)
    check("用户 GET 详情 200", client.get("/api/skills/demo-skill").status_code == 200)
    check("用户 POST → 403",
          client.post("/api/skills", json={"id": "user-skill", "name": "n", "description": "d", "body": "b"}).status_code == 403)
    check("用户 PUT → 403", client.put("/api/skills/demo-skill", json={"body": "x"}).status_code == 403)
    check("用户 DELETE → 403", client.delete("/api/skills/demo-skill").status_code == 403)

    # ------------------------------------------------------------------ 损坏兜底
    (Path(SKILLS_TMP) / "broken-skill").mkdir()
    (Path(SKILLS_TMP) / "broken-skill" / "SKILL.md").write_text("没有 frontmatter", encoding="utf-8")
    client.post("/api/auth/login", json={"username": "admin", "password": "test-admin-pass"})

    bl = {s["id"]: s for s in client.get("/api/skills").json()["skills"]}
    check("损坏项列表可见带标记", bl.get("broken-skill", {}).get("corrupted") is True, str(bl))
    bg = client.get("/api/skills/broken-skill")
    check("GET 损坏 → 409", bg.status_code == 409, f"{bg.status_code} {bg.text}")
    check("409 带原因", "frontmatter" in bg.text, bg.text)
    fix = client.put("/api/skills/broken-skill", json={"name": "修复", "description": "修复描述", "body": "修复正文"})
    check("admin PUT 整体覆写修复 200", fix.status_code == 200, fix.text)
    check("修复后 GET 200", client.get("/api/skills/broken-skill").status_code == 200)
    part = client.put("/api/skills/broken-skill", json={"body": "x"})
    check("修复后部分 PUT 也 200", part.status_code == 200, part.text)

    (Path(SKILLS_TMP) / "broken2").mkdir()
    (Path(SKILLS_TMP) / "broken2" / "SKILL.md").write_text("---\ndescription: d\n---\n正文", encoding="utf-8")
    check("损坏项部分 PUT → 409", client.put("/api/skills/broken2", json={"body": "x"}).status_code == 409)
    check("admin DELETE 损坏项 200", client.delete("/api/skills/broken2").status_code == 200)
    check("DELETE 不存在 → 404", client.delete("/api/skills/broken2").status_code == 404)

    # ------------------------------------------------------------------ 删除
    check("admin DELETE 200", client.delete("/api/skills/demo-skill").status_code == 200)
    check("删除后 GET 404", client.get("/api/skills/demo-skill").status_code == 404)
    check("删除后目录真删", not (Path(SKILLS_TMP) / "demo-skill").exists())

print()
if FAILURES:
    print(f"{len(FAILURES)} 条失败: {FAILURES}")
    sys.exit(1)
print("全部通过")