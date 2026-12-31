"""Host 核心服务：把引擎 / 会话 / 设置 / 工作区 / 命令包装成桌面端可调用的方法。"""

import asyncio
import pathlib
import threading
import uuid
from dataclasses import replace
from datetime import datetime, timezone

from config.config import (
    CONTEXT_SNAPSHOT_KEEP,
    CONTEXT_TRIGGER_RATIO,
    ENABLE_SUMMARY,
    MAX_INPUT_TOKENS,
    MEMORY_FILE,
    MODEL_NAME,
)
from config.settings import (
    APPROVAL_MODES,
    THEME_OPTIONS,
    DEFAULT_APPROVAL_MODE,
    DEFAULT_THEME,
    MissingCredentialsError,
    ModelProfile,
    build_model,
    load_settings,
    normalize_reasoning,
    profile_payload,
    resolve_settings,
    save_settings,
)
from engine.events import (
    ApprovalRequest,
    CompactionNotice,
    Decision,
    Hooks,
    SummaryUpdated,
    TodosUpdated,
    ToolFinished,
)
from engine.loop import Activation, SessionLoop
from engine.runner import run_turn
from engine.serialization import new_session_state
from engine.state import SessionState
from engine.subagents import SubagentRuntime
from engine.title import generate_title
from engine.tokens import estimate_tokens
from engine.window import total_tokens
from integrations import openspec
from session import commands as command_defs
from session import context_info
from session.permissions import PERMISSION_LABELS, normalize_mode
from session.permissions import make_auto_approve
from session.storage import SessionRepository
from session.workspaces import normalize_workspaces
from tools import render_todos

from host import HOST_VERSION
from host.broadcast import EventBroadcaster
from host.model import AppModel
from host.serialization import serialize_event, serialize_state, session_summary, message_text
from langchain_core.messages import HumanMessage


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class HostError(Exception):
    status_code = 400


class TurnBusy(HostError):
    status_code = 409
    def __init__(self, message: str = "当前会话有运行中的任务，请稍候或先停止"):
        super().__init__(message)


class NotFound(HostError):
    status_code = 404


class HostService:
    """单进程内的桌面端服务状态。所有会改变会话/工作区的方法在运行中会被拒绝。"""

    def __init__(self, settings_path=None, model_factory=None, workspace=None):
        self.settings_path = settings_path
        self.model_factory = model_factory or build_model
        self.workspace: str = ""
        self.state: SessionState | None = None
        self.warnings: list[str] = []
        self.approval_mode: str = normalize_mode(resolve_settings(self.settings_path).approval_mode)
        self._session_loop: SessionLoop | None = None
        self._turn_id: str = ""
        self._cancel_event: threading.Event | None = None
        self._pending_approvals: dict[str, tuple[str, threading.Event, dict]] = {}
        self._early_decisions: dict[str, Decision] = {}
        self._cancelled_owners: set[str] = set()
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self.broadcaster = EventBroadcaster()
        self.model = AppModel(publish=self.broadcaster.publish)
        self._runtime: SubagentRuntime | None = None
        self._title_tasks: set[asyncio.Task] = set()
        self._title_inflight: set[str] = set()

        if workspace:
            self.open_workspace(workspace)
        else:
            self._restore_workspace()
        self._publish_model_state()

    # ------------------------------------------------------------ 子Agent 委派运行时
    def _sanitize_error(self, message: str) -> str:
        api_key = resolve_settings(self.settings_path).api_key
        if api_key:
            return str(message).replace(api_key, "***")
        return str(message)

    def _on_subagent_event(self, event) -> None:
        self.emit(serialize_event(event, turn_id=getattr(event, "turn_id", "")))
        if isinstance(event, ToolFinished):
            # 子Agent的工具（remember、edit_file 等）也可能改了工作区记忆库
            self.model.update(memory=self.read_memory())
            self._publish_context()

    def _on_delegations_changed(self, records: list[dict]) -> None:
        if self.state is None:
            return
        copied = [dict(record) for record in records]
        pending = (
            self._runtime.pending_notifications_snapshot()
            if self._runtime is not None
            else list(self.state.pending_notifications)
        )
        self.state = replace(
            self.state,
            delegations=copied,
            pending_notifications=pending,
            updated_at=_now(),
        )
        if self.workspace:
            try:
                SessionRepository(self.workspace).save(self.state)
            except Exception:
                pass
        self.model.patch_session({"delegations": copied, "updated_at": self.state.updated_at})

    def _start_session_loop(self) -> None:
        loop = self._session_loop
        if loop is None or loop.closed:
            return
        if loop._task is not None and not loop._task.done():
            return
        target = self._loop
        if target is None or not target.is_running():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is target:
            loop.start()
        else:
            target.call_soon_threadsafe(loop.start)

    def _attach_runtime(self, state) -> None:
        runtime = SubagentRuntime(
            state.id if state is not None else "",
            self.workspace,
            approve=self._wait_approval,
            auto_approve=make_auto_approve(lambda: self.approval_mode, self.workspace),
            sanitize=self._sanitize_error,
            event_sink=self._on_subagent_event,
            on_change=self._on_delegations_changed,
            cancel_approvals=self._cancel_pending_approvals,
        )
        if self._loop is not None:
            runtime.set_loop(self._loop)
        if state is not None:
            runtime.restore_from_state(state)
        self._runtime = runtime
        self._session_loop = SessionLoop(
            state.id if state is not None else "",
            runtime,
            self._run_activation,
            emit_event=self.emit,
        )
        self._start_session_loop()

    def _cancel_title_tasks(self) -> None:
        for task in list(self._title_tasks):
            if not task.done():
                task.cancel()
        self._title_tasks.clear()
        self._title_inflight.clear()

    def _close_runtime(self, remove_records: bool = False) -> None:
        """销毁当前会话循环并取消活动委派；默认把最终记录同步回当前状态并落盘"""
        self._cancel_title_tasks()
        loop = self._session_loop
        self._session_loop = None
        if loop is not None:
            loop.close_now(clear_queues=True)
        runtime = self._runtime
        if runtime is None:
            return
        runtime.close()
        records = [] if remove_records else runtime.export_records()
        self._runtime = None
        if self.state is not None:
            self.state = replace(
                self.state,
                delegations=records,
                pending_notifications=[],
                updated_at=_now(),
            )
            if self.workspace:
                try:
                    SessionRepository(self.workspace).save(self.state)
                except Exception:
                    pass

    def shutdown(self) -> None:
        """Host 退出：销毁会话循环，取消活动激活/委派并保存状态"""
        self._close_runtime()

    # ------------------------------------------------------------ 工作区 / 会话
    def _restore_workspace(self) -> None:
        resolved = resolve_settings(self.settings_path)
        candidates = normalize_workspaces(
            resolved.recent_workspaces, current=resolved.last_workspace or None
        )
        if candidates:
            try:
                self.open_workspace(candidates[0], persist=False)
            except HostError:
                pass

    @property
    def is_running(self) -> bool:
        return bool(self._session_loop is not None and self._session_loop.is_running)

    def _ensure_idle(self) -> None:
        if self.is_running:
            raise TurnBusy()

    def _require_workspace(self) -> str:
        if not self.workspace or self.state is None:
            raise HostError("请先选择工作区")
        return self.workspace

    def _sessions(self):
        repo = SessionRepository(self.workspace)
        sessions = repo.list_sessions()
        self.warnings = list(repo.warnings)
        return sessions

    def _sessions_payload(self, sessions=None) -> dict:
        sessions = sessions if sessions is not None else self._sessions()
        return {
            "sessions": [session_summary(s) for s in sessions],
            "warnings": list(self.warnings),
            "revision": self.model.revision,
        }

    def _workspace_sessions(self) -> list[dict]:
        """按最近工作区顺序列出每个工作区的会话摘要树（只读各自目录，互不混合）"""
        resolved = resolve_settings(self.settings_path)
        current = self.workspace or resolved.last_workspace or None
        paths = normalize_workspaces(resolved.recent_workspaces, current=current)
        tree = []
        for path in paths:
            repo = SessionRepository(path)
            try:
                sessions = repo.list_sessions()
            except Exception:
                sessions = []
            tree.append(
                {
                    "workspace": path,
                    "name": pathlib.Path(path).name or path,
                    "sessions": [session_summary(s) for s in sessions],
                }
            )
        return tree

    def _remember_workspace(self, workspace: str) -> None:
        saved = load_settings(self.settings_path)
        saved.recent_workspaces = normalize_workspaces(saved.recent_workspaces, current=workspace)
        saved.last_workspace = workspace
        save_settings(saved, self.settings_path)

    def _turn_status(self, running: bool, turn_id: str = "") -> dict:
        current = ""
        if running:
            current = self._session_loop.current_turn_id if self._session_loop is not None else turn_id
        return {
            "running": bool(running),
            "turn_id": current,
            "session_id": self.state.id if self.state else "",
        }

    def _model_slices(self) -> dict:
        sessions = self._sessions() if self.workspace else []
        return {
            "workspace": self.workspace,
            "session": serialize_state(self.state),
            "sessions": [session_summary(s) for s in sessions],
            "workspace_sessions": self._workspace_sessions(),
            "warnings": list(self.warnings),
            "memory": self.read_memory(),
            "context": self.context_payload(),
            "settings": self.settings_payload(),
            "status": self._turn_status(self.is_running, self._turn_id),
        }

    def _publish_model_state(self) -> None:
        """把当前 Host 状态整体发布为模型切片（值未变的切片不会重复广播）"""
        self.model.update(**self._model_slices())

    def workspace_payload(self) -> dict:
        return {
            "workspace": self.workspace,
            "session": serialize_state(self.state),
            "sessions": [session_summary(s) for s in self._sessions()] if self.workspace else [],
            "workspace_sessions": self._workspace_sessions(),
            "warnings": list(self.warnings),
            "memory": self.read_memory(),
            "context": self.context_payload(),
            "settings": self.settings_payload(),
            "status": self._turn_status(self.is_running, self._turn_id),
            "revision": self.model.revision,
        }

    def open_workspace(self, path: str, persist: bool = True, session_id: str | None = None) -> dict:
        self._ensure_idle()
        text = str(path or "").strip()
        target = pathlib.Path(text).expanduser()
        if not text or not target.is_dir():
            raise HostError(f"工作区不存在：{text}")
        workspace = str(target)
        self._close_runtime()
        repo = SessionRepository(workspace)
        sessions = repo.list_sessions()
        self.warnings = list(repo.warnings)
        if session_id:
            state = next((item for item in sessions if item.id == session_id), None)
            if state is None:
                raise NotFound(f"会话不存在或不属于该工作区：{session_id}")
        else:
            state = sessions[0] if sessions else new_session_state(workspace)
            if not sessions:
                repo.save(state)
        self.workspace = workspace
        self.state = state
        self._attach_runtime(state)

        if persist:
            self._remember_workspace(workspace)
        self._publish_model_state()
        return self.workspace_payload()

    def new_session(self, workspace: str | None = None) -> dict:
        self._ensure_idle()
        target_text = str(workspace or "").strip()
        if target_text:
            target = pathlib.Path(target_text).expanduser()
            if not target.is_dir():
                raise HostError(f"工作区不存在：{target_text}")
            target_workspace = str(target)
            if target_workspace != self.workspace:
                self._close_runtime()
                self.workspace = target_workspace
                self.warnings = []
                state = new_session_state(target_workspace)
                SessionRepository(target_workspace).save(state)
                self.state = state
                self._attach_runtime(state)
                self._remember_workspace(target_workspace)
                self._publish_model_state()
                return self.workspace_payload()
        active_workspace = self._require_workspace()
        self._close_runtime()
        state = new_session_state(active_workspace)
        SessionRepository(active_workspace).save(state)
        self.state = state
        self._attach_runtime(state)
        self._publish_model_state()
        return self.workspace_payload()

    def select_session(self, session_id: str) -> dict:
        self._ensure_idle()
        workspace = self._require_workspace()
        if self.state is not None and session_id == self.state.id:
            return self.workspace_payload()
        self._close_runtime()
        try:
            state = SessionRepository(workspace).load(session_id)
        except (OSError, ValueError, Exception) as exc:
            raise NotFound(f"无法打开会话：{exc}") from exc
        self.state = state
        self._attach_runtime(state)
        self._publish_model_state()
        return self.workspace_payload()

    def delete_session(self, session_id: str, workspace: str | None = None) -> dict:
        self._ensure_idle()
        target_text = str(workspace or "").strip()
        if target_text and target_text != self.workspace:
            target = pathlib.Path(target_text).expanduser()
            if not target.is_dir():
                raise HostError(f"工作区不存在：{target_text}")
            try:
                SessionRepository(str(target)).delete(session_id)
            except ValueError as exc:
                raise NotFound(f"非法会话 id：{exc}") from exc
            self._publish_model_state()
            return self.workspace_payload()
        active_workspace = self._require_workspace()
        if self.state is not None and self.state.id == session_id:
            self._close_runtime()
            SessionRepository(active_workspace).delete(session_id)
            state = new_session_state(active_workspace)
            SessionRepository(active_workspace).save(state)
            self.state = state
            self._attach_runtime(state)
        else:
            SessionRepository(active_workspace).delete(session_id)
        self._publish_model_state()
        return self.workspace_payload()

    def clear_session(self, session_id: str | None = None) -> dict:
        self._ensure_idle()
        workspace = self._require_workspace()
        if session_id and self.state is not None and session_id != self.state.id:
            raise NotFound("会话不存在或不是当前会话")
        self._close_runtime(remove_records=True)
        state = self.state
        cleared = replace(
            state,
            messages=[],
            summary="",
            todos=[],
            context_snapshots=[],
            delegations=[],
            pending_notifications=[],
            updated_at=_now(),
        )
        SessionRepository(workspace).save(cleared)
        self.state = cleared
        self._attach_runtime(cleared)
        self._publish_model_state()
        return self.workspace_payload()

    # ------------------------------------------------------------ 记忆库 / 上下文
    def _memory_path(self) -> pathlib.Path:
        workspace = self._require_workspace()
        return pathlib.Path(workspace) / MEMORY_FILE

    def read_memory(self) -> str:
        if not self.workspace:
            return ""
        target = pathlib.Path(self.workspace) / MEMORY_FILE
        try:
            return target.read_text(encoding="utf-8")
        except OSError:
            return ""

    def write_memory(self, content: str) -> str:
        target = self._memory_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(content or ""), encoding="utf-8")
        memory = self.read_memory()
        self.model.update(memory=memory, context=self.context_payload())
        return memory

    def context_payload(self, state=None) -> dict | None:
        state = self.state if state is None else state
        if state is None:
            return None
        usage = context_info.context_usage(state, self.workspace or None)
        usage["summary"] = state.summary
        usage["summary_enabled"] = bool(ENABLE_SUMMARY)
        return usage

    def _context_view(self):
        """用模型 session 切片里最新的 todos/summary/snapshots 重建上下文估算视图"""
        state = self.state
        if state is None:
            return None
        session = self.model.get("session") or {}
        return replace(
            state,
            todos=list(session.get("todos") or []),
            summary=str(session.get("summary") or ""),
            context_snapshots=[str(p) for p in session.get("context_snapshots") or []],
        )

    def _publish_context(self) -> None:
        self.model.update(context=self.context_payload(self._context_view()))

    # ------------------------------------------------------------ 设置
    def settings_payload(self) -> dict:
        resolved = resolve_settings(self.settings_path)
        recent = normalize_workspaces(
            resolved.recent_workspaces, current=self.workspace or resolved.last_workspace or None
        )
        return {
            "api_key": resolved.api_key,
            "api_url": resolved.api_url,
            "model_name": resolved.model_name,
            "models": [profile_payload(profile) for profile in resolved.models],
            "active_model_id": resolved.active_model_id,
            "search_api_key": resolved.search_api_key,
            "theme": resolved.theme,
            "approval_mode": resolved.approval_mode,
            "recent_workspaces": recent,
            "last_workspace": self.workspace or resolved.last_workspace,
            "has_api_key": bool(resolved.api_key),
        }

    @staticmethod
    def _parse_profiles(raw) -> list[ModelProfile] | None:
        if not isinstance(raw, list):
            return None
        profiles: list[ModelProfile] = []
        seen: set[str] = set()
        for item in raw:
            if not isinstance(item, dict):
                continue
            profile_id = str(item.get("id") or uuid.uuid4().hex)
            while profile_id in seen:
                profile_id = uuid.uuid4().hex
            seen.add(profile_id)
            base_url = item.get("base_url")
            if base_url is None:
                base_url = item.get("api_url")
            profiles.append(
                ModelProfile(
                    id=profile_id,
                    model_name=str(item.get("model_name") or "").strip() or MODEL_NAME,
                    api_key=str(item.get("api_key") or ""),
                    base_url=str(base_url or ""),
                    reasoning_effort=normalize_reasoning(item.get("reasoning_effort")),
                )
            )
        return profiles

    def update_settings(self, changes: dict) -> dict:
        changes = changes or {}
        saved = load_settings(self.settings_path)
        if "models" in changes and changes["models"] is not None:
            parsed = self._parse_profiles(changes["models"])
            if parsed is not None:
                saved.models = parsed
        if "active_model_id" in changes and changes["active_model_id"] is not None:
            saved.active_model_id = str(changes["active_model_id"])
        if not saved.models:
            saved.active_model_id = ""
        else:
            ids = {profile.id for profile in saved.models}
            if saved.active_model_id not in ids:
                saved.active_model_id = saved.models[0].id
        legacy_keys = [
            key for key in ("api_key", "api_url", "model_name") if changes.get(key) is not None
        ]
        if legacy_keys:
            if not saved.models:
                saved.models = [ModelProfile(id="default", model_name=MODEL_NAME)]
                saved.active_model_id = "default"
            active = next(
                (profile for profile in saved.models if profile.id == saved.active_model_id),
                saved.models[0],
            )
            if "api_key" in legacy_keys:
                active.api_key = str(changes.get("api_key") or "")
            if "api_url" in legacy_keys:
                active.base_url = str(changes.get("api_url") or "")
            if "model_name" in legacy_keys:
                active.model_name = str(changes.get("model_name") or "").strip() or MODEL_NAME
            saved.active_model_id = active.id
        if changes.get("search_api_key") is not None:
            saved.search_api_key = str(changes["search_api_key"])
        if changes.get("theme") is not None:
            value = str(changes["theme"]).strip().lower()
            saved.theme = value if value in THEME_OPTIONS else DEFAULT_THEME
        if changes.get("approval_mode") is not None:
            mode = normalize_mode(changes["approval_mode"])
            saved.approval_mode = mode if mode in APPROVAL_MODES else DEFAULT_APPROVAL_MODE
        save_settings(saved, self.settings_path)
        self.approval_mode = normalize_mode(load_settings(self.settings_path).approval_mode)
        self.model.update(settings=self.settings_payload(), context=self.context_payload())
        if self._session_loop is not None and not self._session_loop.closed:
            self._session_loop.resume()
        return self.settings_payload()

    # ------------------------------------------------------------ 命令目录 / 执行
    @staticmethod
    def command_catalog() -> list[dict]:
        return [{"name": c.name, "description": c.description} for c in command_defs.DESKTOP_COMMANDS]

    def _history_text(self) -> str:
        state = self.state
        messages = list(state.messages) if state else []
        used = total_tokens(messages)
        percent = used / MAX_INPUT_TOKENS * 100 if MAX_INPUT_TOKENS else 0.0
        summary_text = state.summary if state else ""
        lines = [
            f"(会话窗口：{len(messages)} 条消息，约 {used:,} tokens，"
            f"占 {MAX_INPUT_TOKENS:,} 窗口的 {percent:.1f}%（{CONTEXT_TRIGGER_RATIO:.0%} 触发压缩），"
            f"摘要 {estimate_tokens(summary_text):,} tokens)"
        ]
        snapshots = list(state.context_snapshots) if state else []
        if snapshots:
            lines.append(f"(最近原文快照：{snapshots[-1]})")
        return "\n".join(lines)

    def run_command(self, name: str, session_id: str | None = None) -> dict:
        key = str(name or "").strip().lower()
        if not key.startswith("/"):
            key = "/" + key
        known = {c.name.lower() for c in command_defs.DESKTOP_COMMANDS}
        if key not in known:
            raise NotFound(f"未知命令：{name}")
        if session_id and self.state is not None and session_id != self.state.id:
            raise NotFound("会话不存在或不是当前会话")

        if key == "/help":
            return {"kind": "notice", "tone": "info", "text": command_defs.render_command_help()}
        if key == "/clear":
            return {"kind": "clear", "text": "清空当前会话的消息、摘要与任务计划（记忆库保持不变）"}
        if key == "/todos":
            todos = self.state.todos if self.state else []
            return {"kind": "notice", "tone": "info", "text": render_todos(todos)}
        if key == "/summary":
            if not ENABLE_SUMMARY:
                return {
                    "kind": "notice",
                    "tone": "info",
                    "text": "（摘要功能已关闭：ENABLE_SUMMARY = False，窗口外的旧消息直接丢弃）",
                }
            text = (self.state.summary if self.state else "") or "（暂无摘要）"
            return {"kind": "notice", "tone": "info", "text": text}
        if key == "/history":
            return {"kind": "notice", "tone": "info", "text": self._history_text()}
        if key == "/memory":
            return {"kind": "open_tab", "tab": "memory"}
        if key == "/settings":
            return {"kind": "open_tab", "tab": "settings"}
        if key == "/openspec":
            text = openspec.render_overview(self.workspace or None)
            return {"kind": "notice", "tone": "info", "text": text}
        raise NotFound(f"未知命令：{name}")

    # ------------------------------------------------------------ 状态 / 启动数据
    def status(self) -> dict:
        return {
            "running": self.is_running,
            "turn_id": self._session_loop.current_turn_id if self._session_loop is not None else "",
            "has_api_key": bool(resolve_settings(self.settings_path).api_key),
            "workspace": self.workspace,
            "session_id": self.state.id if self.state else "",
        }

    def bootstrap(self) -> dict:
        revision, model = self.model.snapshot()
        status = model.get("status") or self._turn_status(self.is_running, self._turn_id)
        return {
            "app_version": HOST_VERSION,
            "settings": model["settings"] if model["settings"] is not None else self.settings_payload(),
            "workspace": model["workspace"],
            "session": model["session"],
            "sessions": model["sessions"],
            "workspace_sessions": model["workspace_sessions"],
            "warnings": model["warnings"],
            "memory": model["memory"],
            "context": model["context"],
            "commands": self.command_catalog(),
            "permission_labels": PERMISSION_LABELS,
            "host_running": self.is_running,
            "status": status,
            "revision": revision,
        }

    def sessions_payload(self) -> dict:
        if not self.workspace:
            return {
                "sessions": [],
                "warnings": [],
                "workspace_sessions": self._workspace_sessions(),
                "revision": self.model.revision,
            }
        payload = self._sessions_payload()
        payload["workspace_sessions"] = self._workspace_sessions()
        return payload

    # ------------------------------------------------------------ 事件订阅
    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self.broadcaster.set_loop(loop)
        if self._runtime is not None:
            self._runtime.set_loop(loop)
        self._start_session_loop()

    def subscribe(self) -> asyncio.Queue:
        return self.broadcaster.subscribe()

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self.broadcaster.unsubscribe(queue)

    def emit(self, event: dict) -> None:
        self.broadcaster.publish(event)

    def _on_engine_event(self, turn_id: str, event) -> None:
        self._observe_model_event(event)
        self.emit(serialize_event(event, turn_id=turn_id))

    def _observe_model_event(self, event) -> None:
        """把轮次中的引擎事件同步进模型并推送对应切片（不改变引擎事件本身）"""
        if self.state is None:
            return
        if isinstance(event, TodosUpdated):
            self.model.patch_session({"todos": [dict(t) for t in event.todos]})
            self._publish_context()
        elif isinstance(event, SummaryUpdated):
            self.model.patch_session({"summary": str(event.summary or "")})
            self._publish_context()
        elif isinstance(event, CompactionNotice):
            if event.snapshot_path:
                session = self.model.get("session") or {}
                snapshots = [str(p) for p in session.get("context_snapshots") or []]
                updated = (snapshots + [str(event.snapshot_path)])[-CONTEXT_SNAPSHOT_KEEP:]
                self.model.patch_session({"context_snapshots": updated})
            self._publish_context()
        elif isinstance(event, ToolFinished):
            # 工具（remember、edit_file 等）可能改了工作区记忆库：内容变了才发布
            self.model.update(memory=self.read_memory())
            self._publish_context()

    # ------------------------------------------------------------ 审批
    def _wait_approval(self, request: ApprovalRequest) -> Decision:
        request_id = request.request_id
        owner = str(request.task_id or "")
        with self._lock:
            if owner in self._cancelled_owners:
                return Decision.CANCELLED
            early = self._early_decisions.pop(request_id, None)
            if early is not None:
                return early
            done = threading.Event()
            box: dict = {}
            self._pending_approvals[request_id] = (owner, done, box)
        done.wait()
        with self._lock:
            self._pending_approvals.pop(request_id, None)
        return box.get("decision", Decision.CANCELLED)

    def resolve_approval(self, request_id: str, decision: str) -> bool:
        mapping = {
            "allow": Decision.ALLOW,
            "deny": Decision.DENY,
            "always_allow": Decision.ALWAYS_ALLOW,
            "cancelled": Decision.CANCELLED,
        }
        resolved = mapping.get(str(decision or "").strip().lower())
        if resolved is None:
            raise HostError(f"非法审批决定：{decision}")
        with self._lock:
            entry = self._pending_approvals.get(request_id)
            if entry is None:
                # 决定可能早于引擎线程注册：暂存，由 _wait_approval 领取
                self._early_decisions[request_id] = resolved
                return True
            _owner, done, box = entry
            box["decision"] = resolved
            done.set()
            return True

    def _cancel_pending_approvals(self, owner: str | None = None) -> None:
        """取消挂起审批：owner=None 全部取消；否则只取消该归属（'' 主轮次，非空为子Agent task_id）"""
        with self._lock:
            if owner is not None:
                self._cancelled_owners.add(owner)
            for _request_id, (entry_owner, done, box) in list(self._pending_approvals.items()):
                if owner is not None and entry_owner != owner:
                    continue
                box["decision"] = Decision.CANCELLED
                done.set()

    # ------------------------------------------------------------ 激活 / 轮次
    async def start_turn(self, text: str, session_id: str | None = None) -> dict:
        """提交用户消息到会话主循环队列；激活运行中也接受（不会返回忙错误）"""
        workspace = self._require_workspace()
        if session_id and self.state is not None and session_id != self.state.id:
            raise NotFound("会话不存在或不是当前会话")
        settings = resolve_settings(self.settings_path)
        try:
            self.model_factory(settings)
        except MissingCredentialsError as exc:
            raise HostError(str(exc)) from exc
        if self._runtime is None and self.state is not None:
            self._attach_runtime(self.state)
        loop = self._session_loop
        if loop is None or loop.closed:
            if self.state is not None:
                self._attach_runtime(self.state)
                loop = self._session_loop
        if loop is None:
            raise HostError("请先选择工作区")
        self._start_session_loop()
        queued = loop.is_running or bool(loop.queued_messages())
        message_id = loop.submit_user_message(str(text))
        return {
            "session_id": self.state.id if self.state else "",
            "message_id": message_id,
            "queued": bool(queued),
        }

    def _emit_turn_started(self, activation: Activation, state) -> None:
        self.emit(
            {
                "type": "turn_started",
                "turn_id": activation.turn_id,
                "seq": 0,
                "payload": {
                    "session_id": state.id if state is not None else "",
                    "reason": activation.reason,
                    "message_id": activation.message_id,
                },
            }
        )

    def _schedule_title(self, state: SessionState, settings, loop: SessionLoop) -> None:
        """首轮成功用户激活结束后，用模型把首条用户问题概括成会话标题（单飞、后台执行、失败保持空）"""
        if state.title or not state.messages:
            return
        first_question = ""
        for message in state.messages:
            if isinstance(message, HumanMessage):
                text = message_text(getattr(message, "content", "")).strip()
                if text:
                    first_question = text
                    break
        if not first_question:
            return
        session_id = state.id
        if not session_id or session_id in self._title_inflight:
            return
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._title_inflight.add(session_id)
        workspace = self.workspace

        async def run_title() -> None:
            try:
                title_model = self.model_factory(settings)
                title = await generate_title(title_model, first_question)
                if not title:
                    return
                if self._session_loop is not loop:
                    return
                if self.state is None or self.state.id != session_id or self.state.title:
                    return
                updated = replace(self.state, title=title, updated_at=_now())
                self.state = updated
                try:
                    SessionRepository(workspace).save(updated)
                except Exception:
                    pass
                self._publish_model_state()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            finally:
                self._title_inflight.discard(session_id)

        task = running_loop.create_task(run_title())
        self._title_tasks.add(task)

        def _done(finished: asyncio.Task) -> None:
            self._title_tasks.discard(finished)

        task.add_done_callback(_done)

    async def _run_activation(self, activation: Activation) -> None:
        state = self.state
        workspace = self.workspace
        runtime = self._runtime
        loop = self._session_loop
        if state is None or not workspace or runtime is None or loop is None:
            return
        turn_id = activation.turn_id
        self._turn_id = turn_id
        self._cancel_event = activation.cancel_event
        with self._lock:
            self._cancelled_owners.discard("")
        self._emit_turn_started(activation, state)

        settings = resolve_settings(self.settings_path)
        try:
            model = self.model_factory(settings)
        except MissingCredentialsError as exc:
            # 缺少凭据：保留排队消息/待投递通知并暂停循环，待设置更新后恢复
            if activation.user_text is not None:
                loop.requeue_front(activation.user_text, activation.message_id)
            loop.pause()
            self.emit(
                {
                    "type": "ErrorEvent",
                    "turn_id": turn_id,
                    "seq": 0,
                    "payload": {"message": str(exc)},
                }
            )
            payload = {
                "cancelled": False,
                "error": str(exc),
                "partial": "",
                "state": serialize_state(state),
                "sessions": [session_summary(s) for s in self._sessions()] if self.workspace else [],
                "warnings": list(self.warnings),
                "context": self.context_payload(),
            }
            self._finish_activation(turn_id, payload, runtime=runtime, loop=loop)
            return

        api_key = settings.api_key

        def sanitize(message: str) -> str:
            if api_key:
                return str(message).replace(api_key, "***")
            return str(message)

        hooks = Hooks(
            sink=lambda event: self._on_engine_event(turn_id, event),
            approve=self._wait_approval,
            cancel_event=activation.cancel_event,
            sanitize=sanitize,
            auto_approve=make_auto_approve(lambda: self.approval_mode, workspace),
        )
        self.model.update(status=self._turn_status(True, turn_id))
        payload: dict
        try:
            result = await run_turn(
                state,
                activation.user_text,
                model,
                workspace,
                hooks,
                runtime=runtime,
            )
            final = result.state
            if runtime is not None:
                final = runtime.sync_into_state(final)
            final = replace(final, updated_at=_now())
            if self._runtime is not runtime or self._session_loop is not loop:
                return
            self.state = final
            try:
                SessionRepository(workspace).save(final)
            except Exception:
                pass
            payload = {
                "cancelled": bool(result.cancelled),
                "error": result.error or "",
                "partial": result.partial or "",
                "state": serialize_state(final),
                "sessions": [session_summary(s) for s in self._sessions()],
                "warnings": list(self.warnings),
                "context": self.context_payload(),
            }
            if not result.cancelled and not result.error and activation.reason == "user_message":
                self._schedule_title(final, settings, loop)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # 兜底：任何异常都要发出 turn_finished，避免前端卡在运行态
            if self._runtime is not runtime or self._session_loop is not loop:
                return
            payload = {
                "cancelled": False,
                "error": f"{type(exc).__name__}: {exc}",
                "partial": "",
                "state": serialize_state(self.state),
                "sessions": [session_summary(s) for s in self._sessions()] if self.workspace else [],
                "warnings": list(self.warnings),
                "context": self.context_payload(),
            }
        self._finish_activation(turn_id, payload, runtime=runtime, loop=loop)

    def _finish_activation(self, turn_id: str, payload: dict, *, runtime, loop) -> None:
        if self._runtime is not runtime or self._session_loop is not loop:
            return
        self.model.update(
            session=payload.get("state"),
            sessions=payload.get("sessions") or [],
            workspace_sessions=self._workspace_sessions(),
            warnings=payload.get("warnings") or [],
            context=payload.get("context"),
            memory=self.read_memory(),
            status=self._turn_status(False),
        )
        payload["revision"] = self.model.revision
        self.emit({"type": "turn_finished", "turn_id": turn_id, "seq": 0, "payload": payload})
        self._turn_id = ""
        self._cancel_event = None
        with self._lock:
            self._cancelled_owners.discard("")

    def cancel_turn(self, turn_id: str | None = None) -> bool:
        if not self.is_running:
            return False
        current = self._session_loop.current_turn_id if self._session_loop is not None else self._turn_id
        if turn_id and turn_id != current:
            raise NotFound("轮次不存在或已结束")
        if self._session_loop is not None:
            self._session_loop.cancel_current()
        if self._cancel_event is not None:
            self._cancel_event.set()
        self._cancel_pending_approvals("")
        return True
