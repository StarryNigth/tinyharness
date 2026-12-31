"""Host 侧序列化：SessionState / LangChain 消息 / 引擎事件 -> JSON 可传输结构。"""

from dataclasses import fields, is_dataclass
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from engine.state import SessionState


def message_text(content: Any) -> str:
    """把消息 content（字符串或 block 列表）拍平成纯文本。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                text = block.get("text")
                parts.append(str(text) if text is not None else "")
            else:
                parts.append(str(block))
        return "".join(parts)
    return "" if content is None else str(content)


def serialize_message(message: Any) -> dict:
    """单条消息 -> 渲染端使用的简化结构。"""
    data: dict[str, Any] = {
        "id": getattr(message, "id", "") or "",
        "type": "message",
        "content": message_text(getattr(message, "content", "")),
    }
    if isinstance(message, HumanMessage):
        data["type"] = "human"
    elif isinstance(message, AIMessage):
        data["type"] = "ai"
        calls = getattr(message, "tool_calls", None) or []
        data["tool_calls"] = [
            {
                "id": str(call.get("id") or ""),
                "name": str(call.get("name") or ""),
                "args": call.get("args") if isinstance(call.get("args"), dict) else {},
            }
            for call in calls
        ]
    elif isinstance(message, ToolMessage):
        data["type"] = "tool"
        data["tool_call_id"] = getattr(message, "tool_call_id", "") or ""
        data["name"] = getattr(message, "name", "") or ""
        data["status"] = getattr(message, "status", "success") or "success"
    elif isinstance(message, SystemMessage):
        data["type"] = "system"
    return data


def serialize_state(state: SessionState | None) -> dict | None:
    if state is None:
        return None
    return {
        "id": state.id,
        "title": state.title or "新会话",
        "workspace": state.workspace,
        "created_at": state.created_at,
        "updated_at": state.updated_at,
        "messages": [serialize_message(m) for m in state.messages],
        "summary": state.summary,
        "todos": [dict(t) for t in state.todos],
        "context_snapshots": [str(p) for p in state.context_snapshots],
        "delegations": [dict(d) for d in state.delegations],
    }


def session_summary(state: SessionState) -> dict:
    return {
        "id": state.id,
        "title": state.title or "新会话",
        "workspace": state.workspace,
        "created_at": state.created_at,
        "updated_at": state.updated_at,
        "message_count": len(state.messages),
    }


def _plain(value: Any) -> Any:
    if isinstance(value, SessionState):
        return serialize_state(value)
    if isinstance(value, (HumanMessage, AIMessage, ToolMessage, SystemMessage)):
        return serialize_message(value)
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: _plain(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def serialize_event(event: Any, turn_id: str | None = None) -> dict:
    """引擎事件 dataclass -> SSE 负载 {type, turn_id, seq, payload}。"""
    payload: dict[str, Any] = {}
    if is_dataclass(event) and not isinstance(event, type):
        for f in fields(event):
            if f.name in ("turn_id", "seq"):
                continue
            payload[f.name] = _plain(getattr(event, f.name))
    return {
        "type": type(event).__name__,
        "turn_id": turn_id or getattr(event, "turn_id", ""),
        "seq": getattr(event, "seq", 0),
        "payload": payload,
    }
