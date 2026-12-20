# Created: 2026-09-20
# Author: gitdotkon
"""FastAPI Web UI for the AIO Sandbox DeepAgents demo.

Exposes the agent as a browser-based chat interface with:
  * POST /api/chat      -> Server-Sent Events stream of the agent run
                           (AI text, tool calls and tool results)
  * GET  /api/screenshot -> the AIO Sandbox browser/desktop screen as PNG
  * GET  /               -> the single-page UI (static/index.html)

Run:
    uvicorn web_app:app --reload --port 7860
then open http://localhost:7860
"""

from __future__ import annotations

import asyncio
import json
import os
import posixpath
import uuid
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel

load_dotenv()

import auth  # noqa: E402
import platform_store  # noqa: E402
import skill_store  # noqa: E402
from auth import current_user, require_admin  # noqa: E402
from context import build_context_block, build_skills_block  # noqa: E402
from agent_templates import DEFAULT_TEMPLATE_ID, get_template, list_templates  # noqa: E402

from agent_core import (  # noqa: E402
    SANDBOX_WORKING_DIR,
    create_agent,
    create_client,
    default_task,
    local_workspace,
    messages_from_dicts,
    open_backend,
    sandbox_reachable,
    sandbox_url,
    session_subdir,
    startup_check,
)
from session_store import (  # noqa: E402
    append as store_append,
    create_session as store_create,
    delete_session as store_delete,
    get_session as store_get,
    group_runs as store_group,
    list_sessions as store_list,
    read_session as store_read,
    rebuild_message_dicts as store_rebuild,
    sessions_dir as store_sessions_dir,
    update_session as store_update,
    valid_session_id,
)

STATIC_DIR = Path(__file__).parent / "static"


def _working_dir(session_id: str | None = None) -> str:
    """当前模式对应的工作目录；给了 session_id 就下沉到会话子目录（两种模式一致）。"""
    base = SANDBOX_WORKING_DIR if sandbox_reachable() else str(local_workspace())
    return session_subdir(base, session_id)


async def _persist(sid: str, record: dict) -> None:
    """写一条会话记录：文件 IO 是阻塞的，一律走 to_thread。失败不影响 run。"""
    try:
        await asyncio.to_thread(store_append, sid, record)
    except Exception as exc:  # 磁盘只读/权限等异常不能拖死任务
        print(f"[session_store] append 失败 ({sid}): {exc}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # One stateless SDK client is shared across requests; the sandbox shell
    # session is created per chat run (see /api/chat) to avoid idle timeouts.
    app.state.client = create_client()
    app.state.sandbox_url = sandbox_url()
    # 平台层：确保 admin 账号与 Cookie secret 存在（首次启动建 admin 并醒目警告）
    pinfo = await asyncio.to_thread(platform_store.bootstrap)
    if pinfo["admin_created"]:
        print("[platform] ⚠️⚠️ 已创建初始管理员 admin（密码取 ADMIN_INITIAL_PASSWORD，默认 admin123）"
              "——请立即登录并修改密码！")
    # 会话不再全局唯一，也不靠内存检查点：每个会话一个 JSONL 文件是真源
    # （见 session_store.py），服务重启后历史仍在。
    await asyncio.to_thread(store_sessions_dir)
    # 启动时显式探测沙箱可达性（force 跳过缓存），打印模式与降级原因；
    # 探测为阻塞网络调用，放 to_thread 避免阻塞事件循环启动。
    info = await asyncio.to_thread(startup_check)
    app.state.startup = info
    for line in info["report"]:
        print(line)
    yield
    # Nothing to tear down on the client; per-run backends close themselves.


app = FastAPI(title="AIO DeepAgents UI", lifespan=lifespan)


class ChatRequest(BaseModel):
    message: str
    session_id: str  # 必填：会话是真源，不属于任何会话的任务无处落盘
    plan_mode: bool = True
    template_id: str = DEFAULT_TEMPLATE_ID  # 可选 Agent 定位模板，未知/非法在 start_run 转 400


class SessionCreate(BaseModel):
    title: str = ""
    plan_mode: bool = True


class SessionPatch(BaseModel):
    title: str | None = None
    order: float | None = None
    closed: bool | None = None
    plan_mode: bool | None = None
    skill_ids: list[str] | None = None  # 会话级技能挂载；校验在 _validate_skill_mount


class OpenRequest(BaseModel):
    path: str


class LoginRequest(BaseModel):
    username: str
    password: str


class PasswordChange(BaseModel):
    old_password: str
    new_password: str


class PersonalUpdate(BaseModel):
    preferences: str


class UserCreate(BaseModel):
    username: str
    password: str
    role: str = "user"
    org: dict | None = None


class UserPatch(BaseModel):
    # 刻意不含 personal：管理员禁改用户个人偏好（spec 反目标：所有权混淆）
    org: dict | None = None
    role: str | None = None
    active: bool | None = None
    password: str | None = None


class CompanyUpdate(BaseModel):
    name: str | None = None
    industry: str | None = None
    glossary: str | None = None
    policies: str | None = None
    extra: str | None = None


class SkillCreate(BaseModel):
    id: str
    name: str
    description: str
    body: str


class SkillUpdate(BaseModel):
    # 部分更新；损坏项仅三字段全给时整体覆写修复（skill_store 层把关）
    name: str | None = None
    description: str | None = None
    body: str | None = None


def _public_user(u: dict) -> dict:
    """返回给前端的用户信息一律剥 password_hash。"""
    return {k: v for k, v in u.items() if k != "password_hash"}


class _Run:
    """A background agent execution decoupled from any HTTP connection.

    Events accumulate in `events` so a client can disconnect (background) and
    later reconnect and replay them; the same events are appended to the
    session's JSONL, which is the single source of truth. `task.cancel()`
    interrupts the agent.
    """

    __slots__ = (
        "id", "message", "session_id", "plan_mode", "template_id", "working_dir",
        "events", "seq", "ended", "status", "task", "owner",
    )

    def __init__(self, run_id: str, message: str, session_id: str, *, plan_mode: bool, owner: str,
                 template_id: str = DEFAULT_TEMPLATE_ID):
        self.id = run_id
        self.message = message
        self.session_id = session_id
        self.plan_mode = plan_mode
        self.template_id = template_id
        # 不变式：run.owner == session.owner（注入身份永远是会话主人）
        self.owner = owner
        self.working_dir = ""  # _execute_run 拿到 backend 后回填
        # The user's own message is the first event, so a reconnecting client
        # re-renders the full transcript (including it) from scratch.
        # 首条事件（用户自己的消息）由 _execute_run 发，保证内存缓冲与落盘同一份
        self.events: list[dict] = []
        self.seq = 0  # 落盘序号，与 events 下标一致
        self.ended = False
        self.status = "running"  # running | done | error | cancelled | cancelling
        self.task: asyncio.Task | None = None


class _Session:
    """磁盘之上的激活缓存：该会话在内存里活着的 run 列表与当前执行模式。"""

    __slots__ = ("id", "plan_mode", "run_ids")

    def __init__(self, sid: str, plan_mode: bool):
        self.id = sid
        self.plan_mode = plan_mode
        self.run_ids: list[str] = []


RUNS: dict[str, _Run] = {}
SESSIONS: dict[str, _Session] = {}
MAX_RUNS = 20  # keep the in-memory buffer from growing unbounded
MAX_SESSIONS = 20


def _prune_runs() -> None:
    if len(RUNS) <= MAX_RUNS:
        return
    finished = [r for r in RUNS.values() if r.status != "running"]
    for r in sorted(finished, key=lambda x: x.id)[: len(RUNS) - MAX_RUNS]:
        RUNS.pop(r.id, None)
        for sess in SESSIONS.values():
            if r.id in sess.run_ids:
                sess.run_ids.remove(r.id)


def _activate(sid: str, plan_mode: bool) -> _Session:
    """取（或建）会话的内存激活项，并把开关同步成本次的值；LRU 只剔缓存不碰磁盘。"""
    sess = SESSIONS.get(sid)
    if sess is None:
        while len(SESSIONS) >= MAX_SESSIONS:
            SESSIONS.pop(next(iter(SESSIONS)))
        sess = _Session(sid, plan_mode=bool(plan_mode))
        SESSIONS[sid] = sess
    sess.plan_mode = bool(plan_mode)
    return sess


def _running_run(sess: _Session) -> _Run | None:
    for rid in reversed(sess.run_ids):
        run = RUNS.get(rid)
        if run is not None and run.status in ("running", "cancelling"):
            return run
    return None


async def _require_session(sid: str, user: dict, *, write: bool = False) -> dict:
    """校验 id 格式、会话存在与归属。

    归属规则（spec §9）：本人全权；admin 对他人会话**只读**豁免（write=False
    放行，write=True 403）；其他用户一律 404（不泄露存在性）。
    """
    if not valid_session_id(sid):
        raise HTTPException(status_code=400, detail="session_id 需为 4~32 位小写字母或数字")
    meta = await asyncio.to_thread(store_get, sid)
    if meta is None:
        raise HTTPException(status_code=404, detail="会话不存在，请先创建")
    if meta.get("owner", "admin") != user["username"]:
        if user.get("role") == "admin" and not write:
            return meta  # 只读豁免：运维/审计可看，不可动
        if user.get("role") == "admin":
            raise HTTPException(status_code=403, detail="admin 对他人会话只读")
        raise HTTPException(status_code=404, detail="会话不存在，请先创建")
    return meta


async def _check_file_access(path: str, user: dict) -> None:
    """文件 API 三层归属兜底（spec §9，用户拍板）：

    1. 路径落在现存会话子目录 → 会话主人 + admin 可访问；
    2. sid 形状子目录但会话元数据已不存在（删会话遗留产物）→ 仅 admin；
    3. 根目录散文件 → 所有登录用户（demo 共享工作区，明示接受）。
    根校验：local 限工作区子树、sandbox 限 /home/gem 前缀，违反 400。
    """
    if not sandbox_reachable():
        root = local_workspace()
        target = Path(path).resolve()
        if not target.is_relative_to(root):
            raise HTTPException(status_code=400, detail="path must be inside the local workspace")
        rel = target.relative_to(root)
        seg = rel.parts[0] if rel.parts else ""
    else:
        # 必须先归一化再验前缀/取首段：否则 /home/gem/<自己的sid>/../<他人sid>/x
        # 这类前缀内 .. 穿越会绕过归属校验（web 层是指定的执法点）
        path = posixpath.normpath(path)
        if path != SANDBOX_WORKING_DIR and not path.startswith(SANDBOX_WORKING_DIR + "/"):
            raise HTTPException(status_code=400, detail="path must be inside the sandbox working dir")
        rest = path[len(SANDBOX_WORKING_DIR):].lstrip("/")
        seg = rest.split("/", 1)[0] if rest else ""
    if valid_session_id(seg):
        meta = await asyncio.to_thread(store_get, seg)
        if meta is None:
            if user.get("role") != "admin":
                raise HTTPException(status_code=403, detail="会话已删除的遗留产物仅管理员可访问")
        elif meta.get("owner", "admin") != user["username"] and user.get("role") != "admin":
            raise HTTPException(status_code=403, detail="无权访问他人会话的产物")


def _text_of(content) -> str:
    """Coerce LangChain message content (str | list[prompt parts]) to text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for p in content:
            if isinstance(p, str):
                parts.append(p)
            elif isinstance(p, dict):
                parts.append(p.get("text") or p.get("content") or "")
        return "\n".join(x for x in parts if x)
    return str(content)


def _serialize_message(msg) -> dict | None:
    """Turn a LangChain message into a compact JSON event for the UI.

    这里的 `id` / `tool_call_id` 不只是展示用：下一轮从 JSONL 重建模型历史时，
    靠它们把 AIMessage 的工具调用和 ToolMessage 配对，缺了就拼不出合法消息。
    """
    mtype = getattr(msg, "type", None)
    if mtype == "tool":
        return {
            "role": "tool",
            "name": getattr(msg, "name", "") or "tool",
            "content": _text_of(getattr(msg, "content", "")),
            "tool_call_id": getattr(msg, "tool_call_id", None),
        }
    if mtype == "ai":
        tool_calls = []
        for tc in getattr(msg, "tool_calls", None) or []:
            tool_calls.append({
                "id": tc.get("id"),
                "name": tc.get("name"),
                "args": tc.get("args"),
            })
        return {
            "role": "assistant",
            "content": _text_of(getattr(msg, "content", "")),
            "tool_calls": tool_calls,
        }
    return None


async def _emit(run: _Run, event: dict) -> None:
    """一条事件：进内存缓冲（供 SSE 回放）也落盘（供重启后重建）。"""
    run.events.append(event)
    await _persist(run.session_id, {
        "t": "event", "run_id": run.id, "seq": run.seq, "event": event,
    })
    run.seq += 1


async def _persist_end(run: _Run) -> None:
    """写 run_end。shield + 吞异常：收尾写入失败不能让 run 卡在 running。"""
    if run.ended:
        return
    run.ended = True
    try:
        await asyncio.shield(asyncio.to_thread(
            store_append, run.session_id,
            {"t": "run_end", "run_id": run.id, "status": run.status},
        ))
    except Exception as exc:
        print(f"[session_store] run_end 写入失败 ({run.session_id}/{run.id}): {exc}")


async def _execute_run(run: _Run):
    """Run the agent to completion in the background, buffering events.

    上下文不再靠 checkpointer：启动前从会话 JSONL 重建历史消息，显式传给 agent。
    """
    client = app.state.client
    backend = None
    try:
        meta = await asyncio.to_thread(store_get, run.session_id)
        mounted = list((meta or {}).get("skill_ids") or [])
        await _persist(run.session_id, {
            "t": "run_start", "run_id": run.id, "message": run.message,
            "plan_mode": run.plan_mode, "template_id": run.template_id,
            "skill_ids": mounted,
            "mode": "sandbox" if sandbox_reachable() else "local",
            "working_dir": _working_dir(run.session_id),
        })
        await _emit(run, {"role": "user", "content": run.message})

        # 三层 context 每次 run 按会话 owner 重建（管理员改了企业 context 下一 run 即生效）；
        # 注入只进系统提示词，不落会话 JSONL（它不是会话事实）
        user = await asyncio.to_thread(platform_store.get_user, run.owner)
        company = await asyncio.to_thread(platform_store.get_company)
        context_block = build_context_block(user, company)

        # 技能挂载每次 run 重读（admin 改库下一 run 即生效）；失效/超预算跳过 + system 提示；
        # 正文只进系统提示词，不落 JSONL（它不是会话事实）
        skills: list[dict] = []
        used = 0
        for sk_id in mounted:
            try:
                skill = await asyncio.to_thread(skill_store.get_skill, sk_id)
            except skill_store.SkillNotFound:
                await _emit(run, {"role": "system", "content": f"技能 {sk_id} 已被删除，本次已跳过"})
                continue
            except skill_store.SkillCorrupted as exc:
                await _emit(run, {"role": "system", "content": f"技能 {sk_id} 不可用（{exc}），本次已跳过"})
                continue
            size = len(skill["body"].encode("utf-8"))
            if used + size > MAX_MOUNTED_BYTES:
                await _emit(run, {"role": "system",
                                  "content": f"技能 {sk_id} 超出本次注入预算（{MAX_MOUNTED_BYTES // 1024}KB），本次已跳过"})
                continue
            skills.append(skill)
            used += size
        skills_block = build_skills_block(skills)

        # open_backend 优先沙箱，连不通自动降级 LocalShellBackend（本地 runtime）；
        # user 传入使两种模式都过 policy 硬拦截钩子
        backend = await asyncio.to_thread(open_backend, client, run.session_id, user=user)
        run.working_dir = getattr(backend, "working_dir", "") or run.working_dir
        if getattr(backend, "mode", "sandbox") == "local":
            await _emit(run, {
                "role": "system",
                "content": f"沙箱不可达，本次任务已降级到本地 runtime（工作目录 {run.working_dir}）",
            })

        records = (await asyncio.to_thread(store_read, run.session_id))["records"]
        # 当前 run 的 user 事件已在上面落盘，重建出的历史天然以它结尾
        history = store_rebuild(records)
        if not history or history[-1].get("role") != "user" or history[-1].get("content") != run.message:
            history.append({"role": "user", "content": run.message})
        messages = messages_from_dicts(history)

        agent = create_agent(backend, plan_mode=run.plan_mode, context_block=context_block,
                             skills_block=skills_block, template_id=run.template_id)
        # stream_mode="values" 连初始状态一起往外发，第一个 chunk 里就是我们传进去的
        # 整段历史；seen 从输入长度起算，否则上一轮的 AI/工具消息会被当新事件重复落盘。
        seen = len(messages)
        async for chunk in agent.astream(
            {"messages": messages},
            stream_mode="values",
        ):
            msgs = chunk.get("messages", []) if isinstance(chunk, dict) else []
            for m in msgs[seen:]:
                event = _serialize_message(m)
                if event is not None:
                    await _emit(run, event)
            seen = len(msgs)
            await asyncio.sleep(0)  # yield so cancellation between chunks is prompt
        if run.status == "running":
            run.status = "done"
    except asyncio.CancelledError:
        run.status = "cancelled"
    except Exception as exc:
        run.status = "error"
        await _emit(run, {"role": "error", "content": f"{type(exc).__name__}: {exc}"})
    finally:
        await _persist_end(run)
        if backend is not None:
            # shield cleanup from a pending cancellation so the session closes;
            # LocalShellBackend 没有 close，用 getattr 保护
            close = getattr(backend, "close", None)
            if callable(close):
                try:
                    await asyncio.shield(asyncio.to_thread(close))
                except Exception:
                    pass
        _prune_runs()


# ---------------------------------------------------------------- 认证与个人中心

@app.post("/api/auth/login")
async def login(req: LoginRequest):
    user = await asyncio.to_thread(platform_store.authenticate, req.username, req.password)
    if user is None:
        # 不存在/停用/错密码同一文案，防用户名枚举
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    resp = JSONResponse({"user": _public_user(user)})
    auth.set_login_cookie(resp, user["username"])
    return resp


@app.post("/api/auth/logout")
async def logout():
    # 不挂认证：过期令牌也能登出（清 Cookie 无副作用）
    resp = JSONResponse({"ok": True})
    auth.clear_login_cookie(resp)
    return resp


@app.get("/api/auth/me")
async def auth_me(user: dict = Depends(current_user)):
    company = await asyncio.to_thread(platform_store.get_company)
    return {
        "username": user["username"],
        "role": user["role"],
        "org": user.get("org") or {},
        "personal": user.get("personal") or {},
        "company": company,
    }


@app.post("/api/auth/password")
async def change_password(req: PasswordChange, user: dict = Depends(current_user)):
    ok = await asyncio.to_thread(platform_store.authenticate, user["username"], req.old_password)
    if ok is None:
        raise HTTPException(status_code=400, detail="旧密码错误")
    try:
        await asyncio.to_thread(platform_store.set_password, user["username"], req.new_password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # 已知取舍（spec 明示）：改密不吊销旧令牌，到期前仍有效
    return {"ok": True}


@app.get("/api/me/personal")
async def get_personal(user: dict = Depends(current_user)):
    return {"preferences": (user.get("personal") or {}).get("preferences", "")}


@app.put("/api/me/personal")
async def put_personal(req: PersonalUpdate, user: dict = Depends(current_user)):
    u = await asyncio.to_thread(platform_store.set_personal, user["username"], req.preferences)
    return {"personal": u["personal"]}


# ------------------------------------------------------------------ 管理后台

@app.get("/api/admin/users")
async def admin_list_users(user: dict = Depends(require_admin)):
    users = await asyncio.to_thread(platform_store.list_users)
    return {"users": [_public_user(u) for u in users]}


@app.post("/api/admin/users")
async def admin_create_user(req: UserCreate, user: dict = Depends(require_admin)):
    try:
        u = await asyncio.to_thread(
            platform_store.create_user, req.username, req.password, role=req.role, org=req.org
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"user": _public_user(u)}


@app.patch("/api/admin/users/{username}")
async def admin_patch_user(username: str, req: UserPatch, user: dict = Depends(require_admin)):
    try:
        if req.org is not None:
            await asyncio.to_thread(platform_store.set_org, username, **req.org)
        if req.role is not None:
            await asyncio.to_thread(platform_store.set_role, username, req.role)
        if req.active is not None:
            await asyncio.to_thread(platform_store.set_active, username, req.active)
        if req.password is not None:
            await asyncio.to_thread(platform_store.set_password, username, req.password)
        u = await asyncio.to_thread(platform_store.get_user, username)
    except platform_store.UserNotFound:
        raise HTTPException(status_code=404, detail="用户不存在") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if u is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    return {"user": _public_user(u)}


@app.get("/api/admin/company")
async def admin_get_company(user: dict = Depends(require_admin)):
    return await asyncio.to_thread(platform_store.get_company)


@app.put("/api/admin/company")
async def admin_put_company(req: CompanyUpdate, user: dict = Depends(require_admin)):
    fields = {k: v for k, v in req.model_dump().items() if v is not None}
    company = await asyncio.to_thread(platform_store.set_company, **fields)
    return {"company": company}


# ------------------------------------------------------------------ 技能中心

MAX_MOUNTED_SKILLS = 5
MAX_MOUNTED_BYTES = 128 * 1024  # 正文总量预算（只算 body UTF-8 字节，spec §7）


def _validate_skill_mount(ids: list[str]) -> list[str]:
    """挂载校验（同步阻塞，调用方 to_thread）：形状/存在/非损坏/预算；失败 ValueError。"""
    if not isinstance(ids, list) or any(not isinstance(x, str) for x in ids):
        raise ValueError("skill_ids 须为字符串数组")
    ids = list(dict.fromkeys(ids))
    if len(ids) > MAX_MOUNTED_SKILLS:
        raise ValueError(f"最多挂载 {MAX_MOUNTED_SKILLS} 个技能")
    total = 0
    for sk_id in ids:
        if not skill_store.valid_skill_id(sk_id):
            raise ValueError(f"非法 skill id: {sk_id!r}")
        try:
            skill = skill_store.get_skill(sk_id)
        except skill_store.SkillNotFound:
            raise ValueError(f"技能不存在: {sk_id}") from None
        except skill_store.SkillCorrupted as exc:
            raise ValueError(f"技能已损坏，无法挂载: {sk_id}（{exc}）") from None
        total += len(skill["body"].encode("utf-8"))
    if total > MAX_MOUNTED_BYTES:
        raise ValueError(f"技能正文总量超过 {MAX_MOUNTED_BYTES // 1024}KB 上限")
    return ids


@app.get("/api/skills")
async def list_skills_api(user: dict = Depends(current_user)):
    """全员浏览；损坏项不隐藏（{id,corrupted:true} 供 UI 链接修复）。"""
    return {"skills": await asyncio.to_thread(skill_store.list_skills)}


@app.get("/api/skills/{skill_id}")
async def get_skill_api(skill_id: str, user: dict = Depends(current_user)):
    try:
        return await asyncio.to_thread(skill_store.get_skill, skill_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except skill_store.SkillNotFound as exc:
        raise HTTPException(status_code=404, detail="技能不存在") from exc
    except skill_store.SkillCorrupted as exc:
        raise HTTPException(status_code=409, detail=f"技能已损坏: {exc}") from exc


@app.post("/api/skills")
async def create_skill_api(req: SkillCreate, user: dict = Depends(require_admin)):
    """仅 admin；重复 id 409，校验失败 400。"""
    try:
        skill = await asyncio.to_thread(
            skill_store.create_skill, req.id, req.name, req.description, req.body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=f"技能 id 已存在: {req.id}") from exc
    return {"skill": skill}


@app.put("/api/skills/{skill_id}")
async def update_skill_api(skill_id: str, req: SkillUpdate, user: dict = Depends(require_admin)):
    """仅 admin；可整体覆写修复损坏项；保留未知 frontmatter 键。"""
    try:
        skill = await asyncio.to_thread(
            skill_store.update_skill, skill_id, req.name, req.description, req.body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except skill_store.SkillNotFound as exc:
        raise HTTPException(status_code=404, detail="技能不存在") from exc
    except skill_store.SkillCorrupted as exc:
        raise HTTPException(status_code=409, detail=f"技能已损坏: {exc}") from exc
    return {"skill": skill}


@app.delete("/api/skills/{skill_id}")
async def delete_skill_api(skill_id: str, user: dict = Depends(require_admin)):
    """仅 admin；真删目录（含损坏项）。"""
    try:
        await asyncio.to_thread(skill_store.delete_skill, skill_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except skill_store.SkillNotFound as exc:
        raise HTTPException(status_code=404, detail="技能不存在") from exc
    return {"ok": True}


# ------------------------------------------------------------------ 运行配置

@app.get("/api/templates")
async def get_templates(user: dict = Depends(current_user)):
    """Agent 定位模板注册表（代码级静态，不落盘）；前端暂不消费，零改动。"""
    return {"templates": list_templates()}


@app.get("/api/config")
async def get_config(user: dict = Depends(current_user)):
    reachable = sandbox_reachable()
    mode = "sandbox" if reachable else "local"
    wd = _working_dir()
    return {
        "sandbox_url": app.state.sandbox_url,
        "sandbox_reachable": reachable,
        "mode": mode,
        "working_dir": wd,
        "default_task": default_task(wd),
        # 会话是真源：前端启动后自己拉会话列表，不再靠服务端发一个全局 id
        "sessions_root": str(store_sessions_dir()),
        "default_plan_mode": True,
        # 启动检查时的不可达原因（如 ConnectError），供前端本地模式提示展示
        "sandbox_error": getattr(app.state, "startup", {}).get("error"),
    }


@app.get("/api/sessions")
async def list_sessions_api(include_closed: bool = False, all: bool = False, user: dict = Depends(current_user)):
    """会话列表（按 order）；附 running_run，供标签栏画运行中小圆点。

    默认只返回本人会话；admin 可 all=true 看全部（非 admin 静默忽略）。
    """
    owner = None if (all and user.get("role") == "admin") else user["username"]
    sessions = await asyncio.to_thread(store_list, include_closed, owner=owner)
    for s in sessions:
        sess = SESSIONS.get(s["id"])
        running = _running_run(sess) if sess else None
        s["running_run"] = running.id if running else None
    return {"sessions": sessions}


@app.post("/api/sessions")
async def create_session_api(req: SessionCreate, user: dict = Depends(current_user)):
    """开新会话（取代旧的 /api/session/new）：只写元数据，不落任务。"""
    meta = await asyncio.to_thread(store_create, req.title, plan_mode=req.plan_mode, owner=user["username"])
    _activate(meta["id"], meta["last_plan_mode"])
    return {"session": meta}


@app.get("/api/sessions/{sid}")
async def get_session_api(sid: str, user: dict = Depends(current_user)):
    """一个会话的全部历史：元数据 + 按 run 分组的事件，供前端重建聊天区。"""
    meta = await _require_session(sid, user)
    data = await asyncio.to_thread(store_read, sid)
    runs = store_group(data["records"])
    for r in runs:
        live = RUNS.get(r["id"])
        if live is not None:  # 内存里的状态更新（磁盘可能还停在 running）
            r["status"] = live.status
        elif r["status"] == "running":
            # 磁盘说在跑、进程里没这个任务 = 服务重启把它弄丢了（文件是 append-only，
            # 不改写历史，只在这个读接口上报 interrupted）
            r["status"] = "interrupted"
    sess = SESSIONS.get(sid)
    return {
        "session": meta,
        "runs": runs,
        "plan_mode": sess.plan_mode if sess else meta.get("last_plan_mode", True),
        "working_dir": _working_dir(sid),
        "corrupted_lines": data["corrupted_lines"],
        "running_run": (_running_run(sess).id if sess and _running_run(sess) else None),
    }


@app.patch("/api/sessions/{sid}")
async def patch_session_api(sid: str, req: SessionPatch, user: dict = Depends(current_user)):
    await _require_session(sid, user, write=True)
    fields: dict = {}
    if req.title is not None:
        fields["title"] = req.title
    if req.order is not None:
        fields["order"] = req.order
    if req.closed is not None:
        fields["closed"] = req.closed
    if req.plan_mode is not None:
        fields["last_plan_mode"] = req.plan_mode
    if req.skill_ids is not None:
        try:
            fields["skill_ids"] = await asyncio.to_thread(_validate_skill_mount, req.skill_ids)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not fields:
        raise HTTPException(status_code=400, detail="没有要改的字段")
    meta = await asyncio.to_thread(store_update, sid, **fields)
    if req.plan_mode is not None and sid in SESSIONS:
        SESSIONS[sid].plan_mode = req.plan_mode
    if req.closed and sid in SESSIONS:
        # 关标签只是移出激活缓存，磁盘历史与跑着的任务都不动
        SESSIONS.pop(sid, None)
    return {"session": meta}


@app.delete("/api/sessions/{sid}")
async def delete_session_api(sid: str, user: dict = Depends(current_user)):
    """真删：抹掉会话文件与 index 项。产物目录不动（容器 --rm 会自己消失）。"""
    await _require_session(sid, user, write=True)
    sess = SESSIONS.get(sid)
    if sess is not None and _running_run(sess) is not None:
        raise HTTPException(status_code=409, detail="该会话有任务在运行，请先打断")
    ok = await asyncio.to_thread(store_delete, sid)
    if not ok:
        raise HTTPException(status_code=404, detail="会话不存在")
    SESSIONS.pop(sid, None)
    return {"ok": True, "artifacts_kept": True}


@app.post("/api/runs")
async def start_run(req: ChatRequest, user: dict = Depends(current_user)):
    """Start an agent run in the background and return its id immediately."""
    if not req.message.strip():
        raise HTTPException(status_code=400, detail="Empty message")
    try:
        get_template(req.template_id)  # 注册表校验：非法形状 ValueError / 未知 KeyError 都转干净 400
    except (ValueError, KeyError):
        raise HTTPException(status_code=400, detail=f"未知 template_id: {req.template_id}")
    meta = await _require_session(req.session_id, user, write=True)
    sess = _activate(req.session_id, req.plan_mode)
    if _running_run(sess) is not None:
        raise HTTPException(status_code=409, detail="该会话已有任务在运行，请先打断或转后台")
    run_id = uuid.uuid4().hex[:8]
    run = _Run(run_id, req.message.strip(), req.session_id, plan_mode=sess.plan_mode, owner=meta["owner"],
               template_id=req.template_id)
    RUNS[run_id] = run
    sess.run_ids.append(run_id)
    await asyncio.to_thread(store_update, req.session_id, last_plan_mode=run.plan_mode)
    run.task = asyncio.create_task(_execute_run(run))
    return {
        "run_id": run_id,
        "session_id": req.session_id,
        "plan_mode": run.plan_mode,
        "template_id": run.template_id,
        "working_dir": _working_dir(req.session_id),
    }


async def _stream_run(run_id: str, skip: int = 0):
    run = RUNS.get(run_id)
    if run is None:
        return
    # skip：前端已经渲染过 N 条，从断点接着发；越界一律从头发
    idx = max(0, skip) if skip <= len(run.events) else 0
    while True:
        while idx < len(run.events):
            ev = run.events[idx]
            idx += 1
            yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        if run.status != "running":
            yield f"event: end\ndata: {json.dumps({'status': run.status})}\n\n"
            return
        await asyncio.sleep(0.2)  # light polling; avoids multi-subscriber races


@app.get("/api/runs/{run_id}/stream")
async def stream_run(run_id: str, skip: int = 0, user: dict = Depends(current_user)):
    """Attach to a run: replay buffered events, then follow live. GET so the
    browser can use EventSource; disconnecting here does NOT stop the run."""
    run = RUNS.get(run_id)
    if run is None or run.owner != user["username"]:
        # admin 无豁免：不能续流他人的 run（spec §9）
        raise HTTPException(status_code=404, detail="no such run")
    return StreamingResponse(
        _stream_run(run_id, skip),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/runs/{run_id}/stop")
async def stop_run(run_id: str, user: dict = Depends(current_user)):
    """Interrupt (cancel) a running agent task."""
    run = RUNS.get(run_id)
    if run is None or run.owner != user["username"]:
        # admin 无豁免：不能打断他人的 run（spec §9）
        raise HTTPException(status_code=404, detail="no such run")
    if run.task and not run.task.done():
        run.status = "cancelling"
        run.task.cancel()
    return {"run_id": run_id, "status": run.status}


@app.get("/api/runs")
async def list_runs(session_id: str | None = None, user: dict = Depends(current_user)):
    """内存里最近的 run（可按会话过滤，前端切标签时用它接回后台任务）。"""
    runs = [
        {
            "id": r.id,
            "session_id": r.session_id,
            "status": r.status,
            "plan_mode": r.plan_mode,
            "message": (r.message or "")[:60],
            "events": len(r.events),
        }
        for r in RUNS.values()
        if r.owner == user["username"] and (session_id is None or r.session_id == session_id)
    ]
    return {"runs": runs}


@app.get("/api/screenshot")
async def screenshot(user: dict = Depends(current_user)):
    """Return the current AIO Sandbox browser/desktop screen as a PNG."""
    if not sandbox_reachable():
        raise HTTPException(status_code=503, detail="本地模式：无沙箱浏览器画面，截图不可用")
    client = app.state.client

    def _grab() -> bytes:
        return b"".join(client.browser.screenshot())

    try:
        png = await asyncio.to_thread(_grab)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"screenshot unavailable: {exc}") from exc
    if not png:
        raise HTTPException(status_code=503, detail="empty screenshot")
    return Response(content=png, media_type="image/png")


@app.get("/api/files")
async def list_files(path: str | None = None, session_id: str | None = None, user: dict = Depends(current_user)):
    """List a working directory: sandbox file API, or local scandir when degraded.

    不传 path 时默认列该会话的子目录（产物按会话拆，不传 session_id 就退回根目录）。
    """
    sid = session_id if valid_session_id(session_id) else None
    await _check_file_access(path or _working_dir(sid), user)
    if not sandbox_reachable():
        root = local_workspace()
        target = Path(path).resolve() if path else Path(_working_dir(sid))
        if not target.is_relative_to(root):
            raise HTTPException(status_code=400, detail="path must be inside the local workspace")
        # 根列表对非 admin 隐藏孤儿 sid 目录（第 2 类：会话已删的遗留产物）
        hide_orphans = target == root and user.get("role") != "admin"

        def _ls_local() -> list[dict]:
            items = []
            try:
                entries = list(os.scandir(target))
            except OSError:
                return items
            for e in entries:
                # 只显示 Agent 生成的产物：跳过以点开头的隐藏文件/目录
                if e.name.startswith("."):
                    continue
                if hide_orphans and e.is_dir() and valid_session_id(e.name) and store_get(e.name) is None:
                    continue
                stat = e.stat()
                items.append({
                    "name": e.name,
                    "path": e.path,
                    "is_dir": e.is_dir(),
                    "size": None if e.is_dir() else stat.st_size,
                    "modified_at": stat.st_mtime,
                })
            items.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
            return items

        try:
            return {"path": str(target), "files": await asyncio.to_thread(_ls_local)}
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"list failed: {exc}") from exc

    client = app.state.client
    path = posixpath.normpath(path or _working_dir(sid))
    hide_orphans = path == SANDBOX_WORKING_DIR and user.get("role") != "admin"

    def _ls() -> list[dict]:
        try:
            resp = client.file.list_path(path=path, include_size=True)
        except Exception as exc:
            # 会话还没跑过任务时子目录不存在：当空目录看，不要把文件面板打成 503
            if "does not exist" in str(exc):
                return []
            raise
        items = []
        for f in getattr(resp.data, "files", None) or []:
            full = f.path
            name = full.rstrip("/").rsplit("/", 1)[-1] or full
            # 只显示 Agent 生成的产物：跳过以点开头的隐藏文件/系统目录
            if name.startswith("."):
                continue
            if hide_orphans and getattr(f, "is_directory", False) and valid_session_id(name) and store_get(name) is None:
                continue
            items.append({
                "name": name,
                "path": full,
                "is_dir": bool(getattr(f, "is_directory", False)),
                "size": getattr(f, "size", None),
                "modified_at": getattr(f, "modified_time", None),
            })
        items.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
        return items

    try:
        return {"path": path, "files": await asyncio.to_thread(_ls)}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"list failed: {exc}") from exc


@app.get("/api/file")
async def read_file(path: str, user: dict = Depends(current_user)):
    """Read a file's text content: sandbox file API, or local disk when degraded."""
    await _check_file_access(path, user)
    if not sandbox_reachable():
        root = local_workspace()
        target = Path(path).resolve()
        if not target.is_relative_to(root):
            raise HTTPException(status_code=400, detail="path must be inside the local workspace")

        def _read_local() -> str:
            return target.read_text(encoding="utf-8", errors="replace")[:200_000]

        try:
            return {"path": path, "content": await asyncio.to_thread(_read_local)}
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"read failed: {exc}") from exc

    client = app.state.client
    path = posixpath.normpath(path)

    def _read() -> str:
        resp = client.file.read_file(file=path, start_line=0, end_line=6000)
        return getattr(resp.data, "content", "") or ""

    try:
        return {"path": path, "content": await asyncio.to_thread(_read)}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"read failed: {exc}") from exc


@app.post("/api/open")
async def open_in_sandbox(req: OpenRequest, user: dict = Depends(current_user)):
    """Open a file for preview.

    sandbox 模式：用沙箱自己的 Chrome 在桌面（DISPLAY :99）打开，结果体现在
    “浏览器”页签的 /api/screenshot 回显里；
    local 模式：用宿主机默认浏览器打开 file:// 地址（沙箱桌面不可用）。
    """
    path = req.path or ""
    await _check_file_access(path, user)
    if not sandbox_reachable():
        root = local_workspace()
        target = Path(path).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise HTTPException(status_code=400, detail="path must be a file inside the local workspace")
        opened = await asyncio.to_thread(webbrowser.open, target.as_uri())
        return {"ok": opened, "path": str(target), "detail": "opened in host browser (local mode)"}

    path = posixpath.normpath(path)
    if not path.startswith(SANDBOX_WORKING_DIR + "/"):
        raise HTTPException(status_code=400, detail="path must be inside the sandbox working dir")
    # crude sanitize: keep it a plain filesystem path
    safe = path.replace('"', "").replace("`", "").replace(";", "").replace("$", "")
    display = os.getenv("SANDBOX_DISPLAY", ":99.0")
    client = app.state.client

    def _open() -> str:
        s = client.shell.create_session(exec_dir=SANDBOX_WORKING_DIR)
        sid = s.data.session_id
        try:
            cmd = (
                f"DISPLAY={display} nohup /opt/browser/chrome --no-sandbox "
                f"--new-window \"file://{safe}\" >/tmp/aio_open.log 2>&1 & echo opened"
            )
            r = client.shell.exec_command(command=cmd, id=sid, timeout=30)
            return getattr(r.data, "output", "") or ""
        finally:
            try:
                client.shell.cleanup_session(session_id=sid)
            except Exception:
                pass

    try:
        out = await asyncio.to_thread(_open)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"open failed: {exc}") from exc
    return {"ok": True, "path": path, "detail": out.strip()}


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")
