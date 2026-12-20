# Created: 2026-11-28
# Author: gitdotkon
"""会话与运行记录的本地文件存储：JSONL 是唯一真源。

设计要点（见 docs/superpowers/specs/2026-10-05-session-management-design.md）：

* 每个会话一个 append-only 的 `<sid>.jsonl`，会话元数据集中在 `index.json`；
* 本模块是**唯一**允许碰这些文件的地方——调用方（web_app / CLI）只使用下面这些动词：
  `list_sessions / create_session / update_session / delete_session / append /
  read_session / rebuild_message_dicts`，不要在这里之外做文件 IO；
* 文件只当存储用，不当数据库用：裁剪按整个 run 丢最老的，绝不丢半截对话；
* 模型上下文与 UI 记录同源：`rebuild_message_dicts` 从事件流还原消息序列，
  由调用方显式传给 agent，因此不需要 LangGraph checkpointer。

记录格式（每行一个 JSON 对象）：

    {"t":"run_start","run_id":..,"message":..,"plan_mode":..,"mode":..,"working_dir":..,"ts":..}
    {"t":"event","run_id":..,"seq":..,"event":{..}}     # event 即 SSE 推给前端的那条
    {"t":"run_end","run_id":..,"status":..,"ts":..}
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

#: 会话 id 只允许小写字母与数字：既当目录名也当 thread 标识，必须防路径穿越
SID_RE = re.compile(r"^[a-z0-9]{4,32}$")

INDEX_VERSION = 1
#: 每会话保留的完整 run 数上限，超出按最老的整段丢弃
MAX_RUNS_PER_SESSION = 50
#: 自动标题取首个任务消息的字数
TITLE_CHARS = 24

_index_lock = threading.Lock()
_append_lock = threading.Lock()


class SessionNotFound(Exception):
    """会话不存在（index 里没有，或文件已被删）。"""


def valid_session_id(sid: str | None) -> bool:
    return bool(sid) and bool(SID_RE.match(sid or ""))


def new_session_id() -> str:
    return uuid.uuid4().hex[:12]


def sessions_dir() -> Path:
    """会话数据目录（默认项目下 ./data/sessions，可用 SESSIONS_DIR 覆盖）。"""
    dir_ = os.getenv("SESSIONS_DIR") or str(Path(__file__).parent / "data" / "sessions")
    root = Path(dir_).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _index_path() -> Path:
    return sessions_dir() / "index.json"


def _session_file(sid: str) -> Path:
    if not valid_session_id(sid):
        raise SessionNotFound(f"非法会话 id: {sid!r}")
    return sessions_dir() / f"{sid}.jsonl"


# ---------------------------------------------------------------- index.json

def _empty_index() -> dict:
    return {"version": INDEX_VERSION, "sessions": []}


def _write_index(data: dict) -> None:
    """原子替换：先写临时文件再 rename，避免半截 index。"""
    path = _index_path()
    tmp = path.with_suffix(f".json.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _session_from_file(path: Path) -> dict | None:
    """从单个 jsonl 反推会话元数据（index 损坏或缺项时的兜底）。"""
    sid = path.stem
    if not valid_session_id(sid):
        return None
    meta = {
        "id": sid,
        "title": "",
        "created_at": path.stat().st_mtime,
        "updated_at": path.stat().st_mtime,
        "order": 0,
        "closed": True,
        "last_plan_mode": True,
        "skill_ids": [],
        "run_count": 0,
        "owner": "admin",  # 从文件反推无从知晓归属：旧数据一律归 admin
    }
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(rec, dict):
                    continue
                meta["updated_at"] = max(meta["updated_at"], rec.get("ts") or 0)
                if rec.get("t") == "run_start":
                    meta["run_count"] += 1
                    meta["last_plan_mode"] = bool(rec.get("plan_mode", True))
                    meta["skill_ids"] = list(rec.get("skill_ids") or [])
                    if not meta["title"]:
                        meta["title"] = _make_title(rec.get("message") or "")
                        meta["created_at"] = rec.get("ts") or meta["created_at"]
    except OSError:
        return None
    return meta


def _rebuild_index() -> dict:
    """扫目录重建 index：index.json 缺失/损坏时调用，不丢任何会话。"""
    sessions = []
    for path in sorted(sessions_dir().glob("*.jsonl")):
        meta = _session_from_file(path)
        if meta:
            sessions.append(meta)
    sessions.sort(key=lambda s: s["updated_at"], reverse=True)
    for i, s in enumerate(sessions):
        s["order"] = i
    data = {"version": INDEX_VERSION, "sessions": sessions}
    _write_index(data)
    return data


def _read_index() -> dict:
    path = _index_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _rebuild_index()
    if not isinstance(data, dict) or not isinstance(data.get("sessions"), list):
        return _rebuild_index()
    # 目录里存在但 index 漏掉的会话（比如 index 写失败）补回来
    known = {s.get("id") for s in data["sessions"] if isinstance(s, dict)}
    for p in sorted(sessions_dir().glob("*.jsonl")):
        if p.stem not in known:
            meta = _session_from_file(p)
            if meta:
                data["sessions"].append(meta)
    return data


def _make_title(message: str) -> str:
    text = " ".join((message or "").split())
    return text[:TITLE_CHARS] + ("…" if len(text) > TITLE_CHARS else "")


def _find(data: dict, sid: str) -> dict | None:
    for s in data["sessions"]:
        if isinstance(s, dict) and s.get("id") == sid:
            return s
    return None


# ------------------------------------------------------------ 会话 CRUD

def _owner(meta: dict) -> str:
    """生效归属：meta 无 owner 的旧会话一律视为 admin（免迁移脚本）。"""
    return meta.get("owner") or "admin"


def list_sessions(include_closed: bool = False, *, owner: str | None = None) -> list[dict]:
    """按 order 排列的会话元数据；`missing` 标记 index 有记录但文件已不在的会话。

    owner 非 None 时只返回该用户的会话（按生效 owner 比较）。
    """
    data = _read_index()
    out = []
    for s in sorted(data["sessions"], key=lambda x: (x.get("order", 0), -_num(x.get("updated_at")))):
        if not isinstance(s, dict) or not valid_session_id(s.get("id")):
            continue
        if s.get("closed") and not include_closed:
            continue
        item = dict(s)
        item.setdefault("run_count", 0)
        item.setdefault("skill_ids", [])
        item["owner"] = _owner(item)
        if owner is not None and item["owner"] != owner:
            continue
        item["missing"] = not _session_file(item["id"]).exists()
        out.append(item)
    return out


def get_session(sid: str) -> dict | None:
    data = _read_index()
    s = _find(data, sid)
    if not s:
        return None
    item = dict(s)
    item.setdefault("skill_ids", [])
    item["owner"] = _owner(item)
    return item


def create_session(title: str = "", *, plan_mode: bool = True, owner: str = "admin") -> dict:
    sid = new_session_id()
    now = time.time()
    with _index_lock:
        data = _read_index()
        order = max((_num(s.get("order")) for s in data["sessions"]), default=-1) + 1
        meta = {
            "id": sid,
            "title": (title or "").strip(),
            "created_at": now,
            "updated_at": now,
            "order": order,
            "closed": False,
            "last_plan_mode": bool(plan_mode),
            "skill_ids": [],
            "run_count": 0,
            "owner": owner,
        }
        data["sessions"].append(meta)
        _write_index(data)
    # 先落一个空文件，让「新建会话」在磁盘上立刻成立
    _session_file(sid).touch(exist_ok=True)
    return meta


def update_session(sid: str, **fields) -> dict:
    """允许改：title / order / closed / last_plan_mode / skill_ids。"""
    allowed = {"title", "order", "closed", "last_plan_mode", "skill_ids"}
    patch = {k: v for k, v in fields.items() if k in allowed}
    with _index_lock:
        data = _read_index()
        s = _find(data, sid)
        if s is None:
            raise SessionNotFound(sid)
        if "title" in patch:
            patch["title"] = str(patch["title"] or "").strip()[:60]
        if "order" in patch:
            patch["order"] = _num(patch["order"])
        if "closed" in patch:
            patch["closed"] = bool(patch["closed"])
        if "last_plan_mode" in patch:
            patch["last_plan_mode"] = bool(patch["last_plan_mode"])
        if "skill_ids" in patch:
            ids = patch["skill_ids"]
            if not isinstance(ids, list) or any(not isinstance(x, str) for x in ids):
                raise ValueError("skill_ids 须为字符串数组")
            patch["skill_ids"] = list(dict.fromkeys(ids))
        s.update(patch)
        s["updated_at"] = time.time()
        _write_index(data)
        return dict(s)


def delete_session(sid: str) -> bool:
    """真删：移除 index 项并删除会话文件。调用方负责另行清理会话工作目录。"""
    with _index_lock:
        data = _read_index()
        before = len(data["sessions"])
        data["sessions"] = [s for s in data["sessions"] if s.get("id") != sid]
        if len(data["sessions"]) == before:
            return False
        _write_index(data)
    try:
        _session_file(sid).unlink()
    except OSError:
        pass
    return True


# ---------------------------------------------------------------- 记录读写

def append(sid: str, record: dict) -> None:
    """追加一条记录。run_start 会顺带补标题、run_count 与自动裁剪。"""
    path = _session_file(sid)
    rec = dict(record)
    rec.setdefault("ts", time.time())
    line = json.dumps(rec, ensure_ascii=False) + "\n"
    with _append_lock:
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
    if rec.get("t") == "run_start":
        with _index_lock:
            data = _read_index()
            s = _find(data, sid)
            if s is not None:
                s["run_count"] = _num(s.get("run_count")) + 1
                s["last_plan_mode"] = bool(rec.get("plan_mode", True))
                if not s.get("title"):
                    s["title"] = _make_title(rec.get("message") or "")
                s["updated_at"] = rec["ts"]
                _write_index(data)
        if _run_count_in_file(sid) > MAX_RUNS_PER_SESSION:
            trim(sid)
    elif rec.get("t") == "run_end":
        with _index_lock:
            data = _read_index()
            s = _find(data, sid)
            if s is not None:
                s["updated_at"] = rec["ts"]
                _write_index(data)


def _run_count_in_file(sid: str) -> int:
    return sum(1 for r in read_session(sid)["records"] if r.get("t") == "run_start")


def read_session(sid: str, *, after_ts: float = 0.0) -> dict:
    """返回 {"records":[...], "corrupted_lines":n}；坏行跳过而不是整读失败。"""
    path = _session_file(sid)
    records: list[dict] = []
    corrupted = 0
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    corrupted += 1
                    continue
                if not isinstance(rec, dict):
                    corrupted += 1
                    continue
                if after_ts and _num(rec.get("ts")) <= after_ts:
                    continue
                records.append(rec)
    except OSError:
        raise SessionNotFound(sid) from None
    return {"records": records, "corrupted_lines": corrupted}


def trim(sid: str, *, keep: int = MAX_RUNS_PER_SESSION) -> int:
    """按整个 run 裁剪，保留最近 keep 个；返回丢弃的 run 数。"""
    data = read_session(sid)
    records = data["records"]
    run_ids: list[str] = []
    for r in records:
        rid = r.get("run_id")
        if r.get("t") == "run_start" and rid and rid not in run_ids:
            run_ids.append(rid)
    if len(run_ids) <= keep:
        return 0
    drop = set(run_ids[: len(run_ids) - keep])
    kept = [r for r in records if r.get("run_id") not in drop]
    path = _session_file(sid)
    tmp = path.with_suffix(".jsonl.tmp")
    body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in kept)
    tmp.write_text(body, encoding="utf-8")
    os.replace(tmp, path)
    with _index_lock:
        idx = _read_index()
        s = _find(idx, sid)
        if s is not None:
            s["run_count"] = len(run_ids) - len(drop)
            _write_index(idx)
    return len(drop)


def group_runs(records: list[dict]) -> list[dict]:
    """把扁平记录按 run 分组，供前端重建聊天区。"""
    runs: list[dict] = []
    by_id: dict[str, dict] = {}
    for r in records:
        rid = r.get("run_id")
        if not rid:
            continue
        t = r.get("t")
        if t == "run_start":
            if rid in by_id:
                continue
            run = {
                "id": rid,
                "message": r.get("message") or "",
                "plan_mode": bool(r.get("plan_mode", True)),
                "template_id": r.get("template_id"),
                "skill_ids": list(r.get("skill_ids") or []),
                "mode": r.get("mode"),
                "working_dir": r.get("working_dir"),
                "started_at": r.get("ts"),
                "ended_at": None,
                "status": "running",
                "events": [],
            }
            by_id[rid] = run
            runs.append(run)
        elif rid not in by_id:
            # 缺 run_start（老数据或裁剪残留）：补一个壳，事件不丢
            run = {
                "id": rid, "message": "", "plan_mode": True, "template_id": r.get("template_id"),
                "skill_ids": list(r.get("skill_ids") or []),
                "mode": None,
                "working_dir": None, "started_at": r.get("ts"), "ended_at": None,
                "status": "running", "events": [],
            }
            by_id[rid] = run
            runs.append(run)
        if t == "event":
            ev = r.get("event")
            if isinstance(ev, dict):
                by_id[rid]["events"].append(ev)
        elif t == "run_end":
            by_id[rid]["status"] = r.get("status") or "done"
            by_id[rid]["ended_at"] = r.get("ts")
    return runs


# -------------------------------------------------------------- 模型历史重建

def rebuild_message_dicts(records: list[dict]) -> list[dict]:
    """从事件流还原「喂给模型的历史消息」。

    只认 user / assistant / tool 三类事件；system、error 是 UI 侧提示，不进模型。
    缺 id 的工具调用无法拼回合法的 ToolMessage 配对，直接丢弃那几条 tool_calls
    （文本仍保留），宁可少点上下文也不要给模型一段结构非法的历史。
    """
    out: list[dict] = []
    for r in records:
        if r.get("t") != "event":
            continue
        ev = r.get("event") or {}
        role = ev.get("role")
        if role == "user":
            content = ev.get("content") or ""
            if content:
                out.append({"role": "user", "content": content})
        elif role == "assistant":
            calls = []
            for tc in ev.get("tool_calls") or []:
                if isinstance(tc, dict) and tc.get("id"):
                    calls.append({
                        "id": str(tc["id"]),
                        "name": tc.get("name") or "tool",
                        "args": tc.get("args") or {},
                    })
            content = ev.get("content") or ""
            if content or calls:
                out.append({"role": "assistant", "content": content, "tool_calls": calls})
        elif role == "tool":
            tcid = ev.get("tool_call_id")
            if not tcid:
                continue
            out.append({
                "role": "tool",
                "content": ev.get("content") or "",
                "tool_call_id": str(tcid),
            })
    return out


def _num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0
