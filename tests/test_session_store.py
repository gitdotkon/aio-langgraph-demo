# Created: 2026-11-28
# Author: gitdotkon
"""session_store 的零依赖自测：`python tests/test_session_store.py`

不用 pytest（项目目前没有测试依赖），靠显式断言 + 打印，任何一条挂了退出码非 0。
所有用例跑在临时目录里（SESSIONS_DIR 指过去），不碰项目 data/。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

tmp = tempfile.mkdtemp(prefix="sessions-test-")
os.environ["SESSIONS_DIR"] = tmp

import session_store as ss  # noqa: E402

FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (f"  <- {detail}" if not cond and detail else ""))
    if not cond:
        FAILURES.append(name)


def case(title: str) -> None:
    print(f"\n[{title}]")


# ----------------------------------------------------------------- 基本 CRUD
case("create / list / update / delete")
s = ss.create_session(plan_mode=False)
sid = s["id"]
check("新建返回 12 位 id", ss.valid_session_id(sid), sid)
check("新会话在列表里", any(x["id"] == sid for x in ss.list_sessions()))
check("plan_mode 落进元数据", s["last_plan_mode"] is False)
check("空会话文件存在", (Path(tmp) / f"{sid}.jsonl").exists())

ss.update_session(sid, title="咖啡调研")
check("改标题生效", ss.get_session(sid)["title"] == "咖啡调研")
ss.update_session(sid, closed=True)
check("closed 会话默认不列出", all(x["id"] != sid for x in ss.list_sessions()))
check("include_closed 能列出", any(x["id"] == sid for x in ss.list_sessions(include_closed=True)))

# ------------------------------------------------------------------ 记录读写
case("append / read / group")
ss.append(sid, {"t": "run_start", "run_id": "r1", "message": "帮我调研家用咖啡机市场", "plan_mode": True})
ss.append(sid, {"t": "event", "run_id": "r1", "seq": 0, "event": {"role": "user", "content": "帮我调研家用咖啡机市场"}})
ss.append(sid, {"t": "event", "run_id": "r1", "seq": 1, "event": {
    "role": "assistant", "content": "1. 收集资料\n2. 写报告",
    "tool_calls": [{"id": "call_1", "name": "execute", "args": {"command": "curl .."}}]}})
ss.append(sid, {"t": "event", "run_id": "r1", "seq": 2, "event": {
    "role": "tool", "name": "execute", "content": "ok", "tool_call_id": "call_1"}})
ss.append(sid, {"t": "system_note", "run_id": "r1"})   # 非 run_end：run 仍在跑
runs = ss.group_runs(ss.read_session(sid)["records"])
check("分组出 1 个 run", len(runs) == 1)
check("未结束的 run 状态是 running", runs[0]["status"] == "running")
check("事件按序归入 run", [e["role"] for e in runs[0]["events"]] == ["user", "assistant", "tool"])
check("run_start 不覆盖已有标题", ss.get_session(sid)["title"] == "咖啡调研")
check("run_start 计入 run_count", ss.get_session(sid)["run_count"] == 1)

auto_sid = ss.create_session()["id"]
ss.append(auto_sid, {"t": "run_start", "run_id": "a1", "message": "请对 AI 编程助手市场进行调研并产出报告"})
check("空标题会话用首条任务自动补标题", ss.get_session(auto_sid)["title"] == "请对 AI 编程助手市场进行调研并产出报告")
long_sid = ss.create_session()["id"]
ss.append(long_sid, {"t": "run_start", "run_id": "b1", "message": "字" * 40})
check("自动标题截到 24 字加省略号", ss.get_session(long_sid)["title"] == "字" * 24 + "…", ss.get_session(long_sid)["title"])

ss.append(sid, {"t": "run_end", "run_id": "r1", "status": "done"})
runs = ss.group_runs(ss.read_session(sid)["records"])
check("run_end 后状态为 done", runs[0]["status"] == "done")

# ------------------------------------------------------------------ 坏行自愈
case("corrupted lines")
with (Path(tmp) / f"{sid}.jsonl").open("a", encoding="utf-8") as fh:
    fh.write("{not json at all\n")
    fh.write("[1,2,3]\n")
data = ss.read_session(sid)
check("坏行计数为 2", data["corrupted_lines"] == 2, str(data["corrupted_lines"]))
check("坏行不影响好行", len(data["records"]) == 6, str(len(data["records"])))

# ------------------------------------------------------------- index 损坏重建
case("index.json 损坏后从 jsonl 重建")
ss.append(sid, {"t": "run_start", "run_id": "r2", "message": "第二段任务", "plan_mode": False})
ss.append(sid, {"t": "run_end", "run_id": "r2", "status": "done"})
(Path(tmp) / "index.json").write_text("{ broken", encoding="utf-8")
listed = ss.list_sessions(include_closed=True)
back = next((x for x in listed if x["id"] == sid), None)
check("index 损坏后会话没丢", back is not None)
check("重建后 run_count 正确", back and back["run_count"] == 2, str(back and back["run_count"]))
check("重建后 last_plan_mode 取最后一个 run", back and back["last_plan_mode"] is False)
check("重建后 index 已修好", json.loads((Path(tmp) / "index.json").read_text())["version"] == ss.INDEX_VERSION)

# ---------------------------------------------------------------------- 裁剪
case("按整个 run 裁剪")
sid2 = ss.create_session(title="裁剪")["id"]
for i in range(5):
    ss.append(sid2, {"t": "run_start", "run_id": f"x{i}", "message": f"任务 {i}"})
    ss.append(sid2, {"t": "event", "run_id": f"x{i}", "seq": 0, "event": {"role": "user", "content": f"任务 {i}"}})
    ss.append(sid2, {"t": "run_end", "run_id": f"x{i}", "status": "done"})
dropped = ss.trim(sid2, keep=2)
recs = ss.read_session(sid2)["records"]
ids = {r.get("run_id") for r in recs}
check("丢弃 3 个 run", dropped == 3, str(dropped))
check("留下最新的两个", ids == {"x3", "x4"}, str(ids))
check("没有半截 run（每个留下的 id 都有 run_start）",
      all(any(r["t"] == "run_start" and r["run_id"] == rid for r in recs) for rid in ids))
check("裁剪后 run_count 同步", ss.get_session(sid2)["run_count"] == 2)

# ------------------------------------------------------------------ 非法 id
case("路径穿越必须拒绝")
for bad in ["../../etc/passwd", "a b", "ABC123", "", None]:
    try:
        ss.read_session(bad)  # type: ignore[arg-type]
        ok = False
    except ss.SessionNotFound:
        ok = True
    check(f"拒绝 {bad!r}", ok)

# ---------------------------------------------------------------- 历史重建
case("rebuild_message_dicts")
recs = ss.read_session(sid)["records"]
msgs = ss.rebuild_message_dicts(recs)
roles = [m["role"] for m in msgs]
check("user/assistant/tool 顺序还原", roles == ["user", "assistant", "tool"], str(roles))
check("assistant 带上带 id 的 tool_calls", msgs[1]["tool_calls"][0]["id"] == "call_1")
check("tool 消息带 tool_call_id", msgs[2]["tool_call_id"] == "call_1")

orphan = [{"t": "event", "event": {"role": "assistant", "content": "hi",
                                   "tool_calls": [{"name": "execute", "args": {}}]}},
          {"t": "event", "event": {"role": "tool", "content": "out"}}]
om = ss.rebuild_message_dicts(orphan)
check("缺 id 的 tool_calls 被丢弃", om[0]["tool_calls"] == [], str(om[0]))
check("缺 tool_call_id 的 tool 消息不进气泡历史", [m["role"] for m in om] == ["assistant"], str(om))
check("system/error 不进模型历史",
      ss.rebuild_message_dicts([{"t": "event", "event": {"role": "system", "content": "降级"}}]) == [])

# ------------------------------------------------------------------ 会话归属
case("会话归属 owner")
sa = ss.create_session(owner="alice")["id"]
sb = ss.create_session(owner="bob")["id"]
check("owner 落进 meta", ss.get_session(sa)["owner"] == "alice")
check("按 owner 过滤", [x["id"] for x in ss.list_sessions(owner="alice")] == [sa])
check("默认 owner 是 admin", ss.create_session()["owner"] == "admin")
ss.update_session(sa, owner="bob")
check("update 改不动 owner（防提权）", ss.get_session(sa)["owner"] == "alice")
# 旧数据兜底：手工抹掉 index 里的 owner
idx = json.loads((Path(tmp) / "index.json").read_text(encoding="utf-8"))
for s in idx["sessions"]:
    if s["id"] == sa:
        s.pop("owner", None)
(Path(tmp) / "index.json").write_text(json.dumps(idx), encoding="utf-8")
check("无 owner 旧会话视为 admin", ss.get_session(sa)["owner"] == "admin")
check("过滤时旧会话归 admin", any(x["id"] == sa for x in ss.list_sessions(owner="admin")))
# index 整个损坏 → 从 jsonl 重建也补 owner
(Path(tmp) / "index.json").write_text("{ broken", encoding="utf-8")
check("重建后 owner 兜底 admin", ss.get_session(sa)["owner"] == "admin")

# --------------------------------------------------------------------- 删除
case("delete_session")
check("删除返回 True", ss.delete_session(sid2) is True)
check("文件随之消失", not (Path(tmp) / f"{sid2}.jsonl").exists())
check("删不存在的会话返回 False", ss.delete_session("zzzzzz") is False)

# ------------------------------------------------------------------ skill_ids 挂载
case("skill_ids 会话级挂载")
sk_sid = ss.create_session(owner="alice")["id"]
check("新会话 skill_ids 默认 []", ss.get_session(sk_sid)["skill_ids"] == [])
ss.update_session(sk_sid, skill_ids=["demo-skill", "demo-skill", "other-skill"])
got_meta = ss.get_session(sk_sid)
check("update 去重保序", got_meta["skill_ids"] == ["demo-skill", "other-skill"], str(got_meta))
check("update 不动 owner", got_meta["owner"] == "alice")
check("list 也带 skill_ids",
      next(s for s in ss.list_sessions() if s["id"] == sk_sid)["skill_ids"] == ["demo-skill", "other-skill"])
ss.update_session(sk_sid, skill_ids=[])
check("空数组 = 全部卸载", ss.get_session(sk_sid)["skill_ids"] == [])
try:
    ss.update_session(sk_sid, skill_ids="not-a-list")
    check("非数组抛 ValueError", False)
except ValueError:
    check("非数组抛 ValueError", True)

# 旧数据缺字段：手工造一个无 skill_ids 的 index 项
import json as _json
_idx_path = Path(tmp) / "index.json"
_idx = _json.loads(_idx_path.read_text(encoding="utf-8"))
for _s in _idx["sessions"]:
    _s.pop("skill_ids", None)
_idx_path.write_text(_json.dumps(_idx, ensure_ascii=False), encoding="utf-8")
check("旧数据缺字段视为 []", ss.get_session(sk_sid)["skill_ids"] == [])

# group_runs 透传（两分支）
ss.append(sk_sid, {"t": "run_start", "run_id": "sk0", "message": "旧记录"})
ss.append(sk_sid, {"t": "run_start", "run_id": "sk1", "message": "m", "skill_ids": ["demo-skill"]})
_g = ss.group_runs(ss.read_session(sk_sid)["records"])
check("group_runs 透传 skill_ids", next(r for r in _g if r["id"] == "sk1")["skill_ids"] == ["demo-skill"])
check("老 run_start 无字段 → []", next(r for r in _g if r["id"] == "sk0")["skill_ids"] == [])
_orphan = ss.group_runs([{"t": "event", "run_id": "sk2", "event": {"role": "user", "content": "x"}}])
check("缺 run_start 兜底分支带 skill_ids=[]", _orphan[0]["skill_ids"] == [])

# index 损坏重建：从最近 run_start 恢复挂载快照
_idx_path.write_text("{损坏", encoding="utf-8")
check("重建后 skill_ids 从 run_start 恢复", ss.get_session(sk_sid)["skill_ids"] == ["demo-skill"])

print("\n" + ("全部通过" if not FAILURES else f"{len(FAILURES)} 条失败: {FAILURES}"))
sys.exit(1 if FAILURES else 0)
