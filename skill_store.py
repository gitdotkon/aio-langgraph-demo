"""技能库的唯一文件 IO 入口（仿 session_store：单一模块独占磁盘 IO）。

每技能一个 `<SKILLS_DIR>/<id>/SKILL.md`（frontmatter name/description + markdown 正文），
目录扫描即索引，不做 index.json（技能量级小）。原子写（tmp + os.replace）+ threading 锁。

frontmatter **宽容解析**（spec §5）：必填 name/description；额外键（allowed-tools/
license/metadata 等）tolerated、不算损坏；update 时从解析出的有序键值重写 frontmatter，
**保留未知键**（注释不保留）；引号值按简单规则去引号。手工放入的 Claude SKILL.md
不会被误判损坏、也不会被 PUT 静默剥键。

损坏 = frontmatter 缺失/不可解析、缺 name/description、空正文，或目录名不合法 id。
列表**不隐藏**损坏项（返回 {id, corrupted:true} 供 UI 链接修复）；get 损坏项抛
SkillCorrupted（API 层转 409）；admin PUT 整体覆写可修复、DELETE 可删——技能是
admin 管理的内容而非凭据，不走 users.json 那种「隔离拒碰」姿态。

updated_at 取**文件 mtime**：不污染 SKILL.md 格式、保便携性；git checkout/复制会
重置 mtime，demo 可接受。正文读写各去掉一个首尾换行（落盘保证以换行结尾）。
"""

from __future__ import annotations

import os
import re
import shutil
import threading
from pathlib import Path

SKILL_ID_RE = re.compile(r"^[a-z0-9-]{3,32}$")
MAX_SKILL_BYTES = 64 * 1024  # 单文件上限（spec §2 我的判断）
SKILL_FILENAME = "SKILL.md"

_LOCK = threading.Lock()


class SkillNotFound(Exception):
    """id 对应的技能目录/SKILL.md 不存在（API 层转 404）。"""


class SkillCorrupted(Exception):
    """技能文件损坏（API 层转 409 + 原因）；消息即原因。"""


def skills_dir() -> Path:
    """技能库根目录；SKILLS_DIR 可覆盖（默认 ./data/skills），测试用临时目录隔离。"""
    return Path(os.getenv("SKILLS_DIR", "./data/skills"))


def valid_skill_id(skill_id: str | None) -> bool:
    return bool(skill_id) and bool(SKILL_ID_RE.match(skill_id))


def _require_id(skill_id: str) -> None:
    if not valid_skill_id(skill_id):
        raise ValueError(f"非法 skill id: {skill_id!r}（须匹配 {SKILL_ID_RE.pattern}）")


# ------------------------------------------------------------------ frontmatter
def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def _parse(text: str) -> tuple[dict[str, str], str]:
    """宽容解析 `---` 块 → (有序键值, 正文)。块缺失/不闭合抛 ValueError。

    键值按首个冒号切；空行与 # 注释跳过（注释不保留）；无冒号的行跳过（宽容）。
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("缺 frontmatter（文件须以 --- 行开头）")
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        raise ValueError("frontmatter 不闭合（缺第二个 --- 行）")
    meta: dict[str, str] = {}
    for line in lines[1:end]:
        s = line.strip()
        if not s or s.startswith("#") or ":" not in s:
            continue
        k, v = s.split(":", 1)
        meta[k.strip()] = _unquote(v.strip())
    body = "\n".join(lines[end + 1:])
    if body.startswith("\n"):
        body = body[1:]
    if body.endswith("\n"):
        body = body[:-1]
    return meta, body


def _serialize(meta: dict[str, str], body: str) -> str:
    head = "".join(f"{k}: {v}\n" for k, v in meta.items())
    return f"---\n{head}---\n{body}\n"


def _check_fields(name: str, description: str, body: str) -> None:
    if not (name or "").strip():
        raise ValueError("name 必填")
    if not (description or "").strip():
        raise ValueError("description 必填")
    if not (body or "").strip():
        raise ValueError("正文不能为空")


def _check_size(text: str) -> None:
    if len(text.encode("utf-8")) > MAX_SKILL_BYTES:
        raise ValueError(f"SKILL.md 超过 {MAX_SKILL_BYTES // 1024}KB 上限")


def _read_parsed(skill_id: str) -> tuple[dict[str, str], str, float]:
    """读并解析一个技能；损坏抛 SkillCorrupted（消息即原因）。调用方先保证存在。"""
    path = skills_dir() / skill_id / SKILL_FILENAME
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise SkillCorrupted(f"SKILL.md 不可读: {exc}") from exc
    try:
        meta, body = _parse(text)
    except ValueError as exc:
        raise SkillCorrupted(str(exc)) from exc
    if not meta.get("name", "").strip():
        raise SkillCorrupted("frontmatter 缺 name")
    if not meta.get("description", "").strip():
        raise SkillCorrupted("frontmatter 缺 description")
    if not body.strip():
        raise SkillCorrupted("正文为空")
    return meta, body, path.stat().st_mtime


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


# ------------------------------------------------------------------ 对外动词
def list_skills() -> list[dict]:
    """目录扫描即索引。损坏项不隐藏：{id, corrupted:true}（无 name/description）。"""
    root = skills_dir()
    out: list[dict] = []
    if not root.is_dir():
        return out
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        if not entry.is_dir():
            continue
        sid = entry.name
        if not valid_skill_id(sid) or not (entry / SKILL_FILENAME).is_file():
            out.append({"id": sid, "corrupted": True})
            continue
        try:
            meta, body, mtime = _read_parsed(sid)
        except SkillCorrupted:
            out.append({"id": sid, "corrupted": True})
            continue
        out.append({"id": sid, "name": meta["name"], "description": meta["description"],
                    "updated_at": mtime, "size": len(body.encode("utf-8"))})
    return out


def get_skill(skill_id: str) -> dict:
    """全文 {id,name,description,body,updated_at}；不存在 SkillNotFound、损坏 SkillCorrupted。"""
    _require_id(skill_id)
    path = skills_dir() / skill_id / SKILL_FILENAME
    if not path.is_file():
        raise SkillNotFound(skill_id)
    meta, body, mtime = _read_parsed(skill_id)
    return {"id": skill_id, "name": meta["name"], "description": meta["description"],
            "body": body, "updated_at": mtime}


def create_skill(skill_id: str, name: str, description: str, body: str) -> dict:
    _require_id(skill_id)
    _check_fields(name, description, body)
    text = _serialize({"name": name.strip(), "description": description.strip()}, body)
    _check_size(text)
    with _LOCK:
        directory = skills_dir() / skill_id
        if (directory / SKILL_FILENAME).exists():
            raise FileExistsError(skill_id)
        directory.mkdir(parents=True, exist_ok=True)
        _atomic_write(directory / SKILL_FILENAME, text)
    return get_skill(skill_id)


def update_skill(skill_id: str, name: str | None = None, description: str | None = None,
                 body: str | None = None) -> dict:
    """部分更新，保留未知 frontmatter 键。损坏项仅当三字段全给时整体覆写修复，
    否则抛 SkillCorrupted（无法合并，不静默）。"""
    _require_id(skill_id)
    path = skills_dir() / skill_id / SKILL_FILENAME
    with _LOCK:
        if not path.is_file():
            raise SkillNotFound(skill_id)
        try:
            meta, old_body, _mtime = _read_parsed(skill_id)
        except SkillCorrupted:
            if name is None or description is None or body is None:
                raise SkillCorrupted("技能已损坏，部分更新无法合并；请整体覆写（name/description/body 全给）")
            meta, old_body = {}, ""
        new_name = meta.get("name", "") if name is None else name
        new_desc = meta.get("description", "") if description is None else description
        new_body = old_body if body is None else body
        _check_fields(new_name, new_desc, new_body)
        meta["name"] = new_name.strip()
        meta["description"] = new_desc.strip()
        text = _serialize(meta, new_body)
        _check_size(text)
        _atomic_write(path, text)
    return get_skill(skill_id)


def delete_skill(skill_id: str) -> None:
    """真删目录（含损坏项）。"""
    _require_id(skill_id)
    with _LOCK:
        directory = skills_dir() / skill_id
        if not (directory / SKILL_FILENAME).is_file():
            raise SkillNotFound(skill_id)
        shutil.rmtree(directory)