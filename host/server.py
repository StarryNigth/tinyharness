"""FastAPI 应用：受 token 保护的 HTTP + SSE 接口。"""

import asyncio
import json
import os
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from host import HOST_VERSION
from host.service import HostError, HostService, NotFound

TOKEN_HEADER = "x-tinycoder-desktop-token"
TOKEN_COOKIE = "tinycoder-desktop-session"
DEFAULT_DEV_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173", "app://bundle")


class SettingsUpdate(BaseModel):
    api_key: str | None = None
    api_url: str | None = None
    model_name: str | None = None
    models: list[dict] | None = None
    active_model_id: str | None = None
    search_api_key: str | None = None
    theme: str | None = None
    approval_mode: str | None = None


class WorkspaceOpen(BaseModel):
    path: str
    session_id: str | None = None


class SessionCreate(BaseModel):
    workspace: str | None = None


class TurnStart(BaseModel):
    text: str
    session_id: str | None = None


class ApprovalDecision(BaseModel):
    decision: str


class MemoryUpdate(BaseModel):
    content: str


class CommandRun(BaseModel):
    name: str
    session_id: str | None = None


def _dev_origins() -> list[str]:
    origins = list(DEFAULT_DEV_ORIGINS)
    extra = os.environ.get("TINYCODER_DEV_ORIGIN", "").strip()
    if extra:
        origins.append(extra)
    return origins


def create_app(token: str | None = None, service: HostService | None = None) -> FastAPI:
    expected_token = token or os.environ.get("TINYCODER_HOST_TOKEN") or secrets.token_hex(16)
    svc = service or HostService()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        svc.set_loop(asyncio.get_running_loop())
        try:
            yield
        finally:
            svc.shutdown()

    app = FastAPI(title="TinyCoder Host", version=HOST_VERSION, lifespan=lifespan)
    app.state.service = svc
    app.state.token = expected_token

    @app.exception_handler(HostError)
    async def _host_error(_request: Request, exc: HostError):
        return JSONResponse({"detail": str(exc)}, status_code=getattr(exc, "status_code", 400))

    @app.middleware("http")
    async def auth_middleware(request: Request, call_next):
        if request.method == "OPTIONS":
            return await call_next(request)
        if request.url.path.startswith("/api/"):
            supplied = request.headers.get(TOKEN_HEADER) or request.cookies.get(TOKEN_COOKIE) or ""
            if not supplied or not secrets.compare_digest(supplied, expected_token):
                return JSONResponse({"detail": "unauthorized"}, status_code=401)
        return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=_dev_origins(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ------------------------------------------------------------ 基础
    @app.get("/api/health")
    async def health():
        return {"ok": True, "version": HOST_VERSION}

    @app.get("/api/bootstrap")
    async def bootstrap():
        return svc.bootstrap()

    @app.get("/api/status")
    async def status():
        return svc.status()

    # ------------------------------------------------------------ 设置
    @app.put("/api/settings")
    async def update_settings(body: SettingsUpdate):
        settings = svc.update_settings(body.model_dump(exclude_none=True))
        return {
            "settings": settings,
            "permission_labels": svc.bootstrap()["permission_labels"],
            "revision": svc.model.revision,
        }

    # ------------------------------------------------------------ 工作区 / 会话
    @app.post("/api/workspaces/open")
    async def open_workspace(body: WorkspaceOpen):
        return svc.open_workspace(body.path, session_id=body.session_id)

    @app.get("/api/sessions")
    async def list_sessions():
        return svc.sessions_payload()

    @app.post("/api/sessions")
    async def new_session(body: SessionCreate | None = None):
        return svc.new_session(body.workspace if body is not None else None)

    @app.get("/api/sessions/{session_id}")
    async def select_session(session_id: str):
        return svc.select_session(session_id)

    @app.delete("/api/sessions/{session_id}")
    async def delete_session(session_id: str, workspace: str | None = None):
        return svc.delete_session(session_id, workspace=workspace)

    @app.post("/api/sessions/{session_id}/clear")
    async def clear_session(session_id: str):
        return svc.clear_session(session_id)

    # ------------------------------------------------------------ 记忆库 / 上下文
    @app.get("/api/memory")
    async def get_memory():
        return {"content": svc.read_memory()}

    @app.put("/api/memory")
    async def put_memory(body: MemoryUpdate):
        return {"content": svc.write_memory(body.content), "revision": svc.model.revision}

    @app.get("/api/context")
    async def get_context():
        return svc.context_payload()

    # ------------------------------------------------------------ 命令
    @app.post("/api/commands/run")
    async def run_command(body: CommandRun):
        return svc.run_command(body.name, body.session_id)

    # ------------------------------------------------------------ 轮次 / 审批
    @app.post("/api/turns")
    async def start_turn(body: TurnStart):
        return await svc.start_turn(body.text, body.session_id)

    @app.post("/api/turns/{turn_id}/cancel")
    async def cancel_turn(turn_id: str):
        if not svc.cancel_turn(turn_id):
            raise NotFound("没有运行中的轮次")
        return {"cancelling": True}

    @app.post("/api/approvals/{request_id}")
    async def resolve_approval(request_id: str, body: ApprovalDecision):
        if not svc.resolve_approval(request_id, body.decision):
            raise NotFound("审批请求不存在或已处理")
        return {"ok": True}

    # ------------------------------------------------------------ SSE
    @app.get("/api/events")
    async def events(request: Request):
        svc.set_loop(asyncio.get_running_loop())
        queue = svc.subscribe()

        async def stream():
            try:
                yield ": connected\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=15)
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
                        continue
                    yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
            finally:
                svc.unsubscribe(queue)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return app
