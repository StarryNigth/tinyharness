"""会话状态的 JSON 序列化/反序列化。

轮内游标 summarized / summarized_ids 不持久化（它们只在一轮内有意义，
下一轮开始总是重置为 0 / 空集——与终端版 main() 的行为一致）。
"""

import copy
import uuid
from datetime import datetime, timezone

from langchain_core.messages import HumanMessage, message_to_dict, messages_from_dict

from config.config import SESSION_VERSION, TITLE_MAX_CHARS
from engine.state import (
    DELEGATION_ACTIVE_STATUSES,
    DELEGATION_INTERRUPTED_ERROR,
    SessionState,
)


class SessionFormatError(ValueError):
    """会话文件结构不合法或版本不受支持"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def title_from_messages(messages, max_chars: int = TITLE_MAX_CHARS) -> str:
    """取首条用户消息的截断作为会话标题；没有则返回「新会话」"""
    for message in messages:
        if isinstance(message, HumanMessage):
            text = " ".join(str(message.content).split())
            if text:
                return text[:max_chars]
    return "新会话"


def new_session_state(workspace="") -> SessionState:
    now = _now()
    return SessionState(
        id=uuid.uuid4().hex,
        title="",
        workspace=str(workspace),
        created_at=now,
        updated_at=now,
    )


def state_to_dict(state: SessionState) -> dict:
    return {
        "version": SESSION_VERSION,
        "id": state.id or uuid.uuid4().hex,
        "title": state.title,
        "workspace": state.workspace,
        "created_at": state.created_at,
        "updated_at": state.updated_at,
        "messages": [message_to_dict(m) for m in state.messages],
        "summary": state.summary,
        "todos": [dict(t) for t in state.todos],
        "context_snapshots": [str(p) for p in state.context_snapshots],
        "delegations": [copy.deepcopy(d) for d in state.delegations if isinstance(d, dict)],
        "pending_notifications": [
            copy.deepcopy(n) for n in state.pending_notifications if isinstance(n, dict)
        ],
    }


def _as_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _normalize_steps(raw) -> list[dict]:
    if not isinstance(raw, list):
        return []
    steps = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        steps.append(
            {
                "call_id": str(item.get("call_id") or ""),
                "name": str(item.get("name") or ""),
                "args_summary": str(item.get("args_summary") or ""),
                "status": str(item.get("status") or "done"),
                "elapsed_ms": _as_float(item.get("elapsed_ms")),
                "ok": bool(item.get("ok", True)),
                "denied": bool(item.get("denied", False)),
            }
        )
    return steps


def normalize_delegation(item: dict) -> dict:
    """规整一条委派记录；非终态（上次运行中/排队中）载入时标记为 failed(interrupted)"""
    status = str(item.get("status") or "failed")
    error = str(item.get("error") or "")
    if status in DELEGATION_ACTIVE_STATUSES:
        status = "failed"
        error = error or DELEGATION_INTERRUPTED_ERROR
    raw_tools = item.get("tools")
    tools = [str(t) for t in raw_tools] if isinstance(raw_tools, list) else []
    result = item.get("result")
    return {
        "task_id": str(item.get("task_id") or ""),
        "role": str(item.get("role") or ""),
        "title": str(item.get("title") or ""),
        "goal": str(item.get("goal") or ""),
        "tools": tools,
        "status": status,
        "created_at": str(item.get("created_at") or ""),
        "updated_at": str(item.get("updated_at") or ""),
        "result": copy.deepcopy(result) if isinstance(result, dict) else None,
        "error": error,
        "call_id": str(item.get("call_id") or ""),
        "mode": str(item.get("mode") or "async"),
        "elapsed_ms": _as_float(item.get("elapsed_ms")),
        "tokens_estimated": _as_int(item.get("tokens_estimated")),
        "tokens_input": _as_int(item.get("tokens_input")),
        "tokens_output": _as_int(item.get("tokens_output")),
        "tokens_final": bool(item.get("tokens_final", False)),
        "steps": _normalize_steps(item.get("steps")),
    }


def _normalize_delegations(raw) -> list[dict]:
    if not isinstance(raw, list):
        return []
    items = []
    for item in raw:
        if isinstance(item, dict) and item.get("task_id"):
            items.append(normalize_delegation(item))
    return items


def normalize_notification(item: dict) -> dict:
    """规整一条待投递通知；保留缺失字段的默认值以兼容旧会话"""
    return {
        "id": str(item.get("id") or uuid.uuid4().hex),
        "task_id": str(item.get("task_id") or ""),
        "role": str(item.get("role") or ""),
        "title": str(item.get("title") or ""),
        "status": str(item.get("status") or ""),
        "summary": str(item.get("summary") or ""),
        "error": str(item.get("error") or ""),
        "created_at": str(item.get("created_at") or ""),
    }


def _normalize_notifications(raw) -> list[dict]:
    if not isinstance(raw, list):
        return []
    items = []
    for item in raw:
        if isinstance(item, dict) and item.get("task_id"):
            items.append(normalize_notification(item))
    return items


def state_from_dict(data) -> SessionState:
    if not isinstance(data, dict):
        raise SessionFormatError("会话数据必须是 JSON 对象")
    version = data.get("version")
    if version != SESSION_VERSION:
        raise SessionFormatError(f"不支持的会话文件版本：{version!r}")
    raw_messages = data.get("messages", [])
    if not isinstance(raw_messages, list):
        raise SessionFormatError("messages 必须是数组")
    raw_todos = data.get("todos", [])
    if not isinstance(raw_todos, list):
        raise SessionFormatError("todos 必须是数组")
    raw_snapshots = data.get("context_snapshots", [])
    if not isinstance(raw_snapshots, list):
        raw_snapshots = []
    delegations = _normalize_delegations(data.get("delegations", []))
    pending_notifications = _normalize_notifications(data.get("pending_notifications", []))
    try:
        messages = messages_from_dict(raw_messages) if raw_messages else []
    except Exception as e:
        raise SessionFormatError(f"消息反序列化失败：{e}") from e
    todos = []
    for item in raw_todos:
        if not isinstance(item, dict) or not item.get("name"):
            raise SessionFormatError("todos 项缺少 name")
        todos.append(
            {
                "name": str(item.get("name", "")),
                "description": str(item.get("description", "")),
                "status": str(item.get("status", "")),
            }
        )
    raw_title = str(data.get("title") or "").strip()
    # 旧版本把未命名会话持久化成字面量「新会话」，载入时统一还原为空串，便于后续生成标题
    title = "" if raw_title in ("", "新会话") else raw_title
    return SessionState(
        id=str(data.get("id") or uuid.uuid4().hex),
        title=title,
        workspace=str(data.get("workspace") or ""),
        created_at=str(data.get("created_at") or ""),
        updated_at=str(data.get("updated_at") or ""),
        messages=messages,
        summary=str(data.get("summary") or ""),
        todos=todos,
        context_snapshots=[str(p) for p in raw_snapshots],
        delegations=delegations,
        pending_notifications=pending_notifications,
    )
