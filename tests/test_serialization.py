from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

import pytest

from engine.serialization import (
    SessionFormatError,
    new_session_state,
    state_from_dict,
    state_to_dict,
    title_from_messages,
)
from engine.state import SessionState


def sample_state():
    ai_call = AIMessage(
        content="",
        tool_calls=[{"name": "read_file", "args": {"file_path": "a.txt"}, "id": "call_9", "type": "tool_call"}],
    )
    return SessionState(
        id="sess-1",
        title="修复 bug",
        workspace="D:\\proj",
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:01:00+00:00",
        messages=[
            HumanMessage(content="帮我修 bug"),
            ai_call,
            ToolMessage(content="文件内容", tool_call_id="call_9"),
            AIMessage(content="修好了"),
        ],
        summary="之前讨论了修复计划",
        todos=[{"name": "定位问题", "description": "看日志", "status": "已完成"}],
    )


def test_roundtrip_preserves_tool_pairing_and_metadata():
    state = sample_state()
    data = state_to_dict(state)
    assert data["version"] == 1
    restored = state_from_dict(data)
    assert restored.id == state.id
    assert restored.title == state.title
    assert restored.workspace == state.workspace
    assert restored.summary == state.summary
    assert restored.todos == state.todos
    assert len(restored.messages) == 4
    ai_call = restored.messages[1]
    assert ai_call.tool_calls[0]["id"] == "call_9"
    assert ai_call.tool_calls[0]["args"] == {"file_path": "a.txt"}
    tool_msg = restored.messages[2]
    assert isinstance(tool_msg, ToolMessage) and tool_msg.tool_call_id == "call_9"


def test_title_from_first_user_message_truncated():
    long_text = "  请帮我  修复一个非常非常长的标题问题并且超过四十个字符的限制需要被截断处理  "
    messages = [AIMessage(content="系统消息"), HumanMessage(content=long_text), HumanMessage(content="第二条")]
    title = title_from_messages(messages, max_chars=10)
    assert title == "请帮我 修复一个非常"
    assert len(title) <= 10


def test_title_fallback_when_no_user_message():
    assert title_from_messages([AIMessage(content="hi")]) == "新会话"


def test_unknown_version_raises():
    with pytest.raises(SessionFormatError):
        state_from_dict({"version": 99, "messages": []})
    with pytest.raises(SessionFormatError):
        state_from_dict({"id": "x"})


def test_invalid_structure_raises():
    with pytest.raises(SessionFormatError):
        state_from_dict({"version": 1, "messages": "not-a-list"})
    with pytest.raises(SessionFormatError):
        state_from_dict({"version": 1, "messages": [], "todos": [{"description": "缺 name"}]})
    with pytest.raises(SessionFormatError):
        state_from_dict("nope")


def test_new_session_state_has_id_and_defaults(tmp_path):
    state = new_session_state(tmp_path)
    assert state.id and state.workspace == str(tmp_path)
    assert state.messages == [] and state.summary == "" and state.todos == []
    assert state.created_at


def test_delegations_roundtrip_and_interrupted_restore():
    state = sample_state()
    state.delegations = [
        {
            "task_id": "t-done",
            "role": "researcher",
            "title": "调研",
            "goal": "看看结构",
            "tools": ["grep", "glob"],
            "status": "completed",
            "created_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:01:00+00:00",
            "result": {"summary": "结论"},
            "error": "",
        },
        {
            "task_id": "t-running",
            "role": "implementer",
            "title": "实现",
            "goal": "改代码",
            "tools": ["write_file"],
            "status": "running",
            "created_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:00:30+00:00",
            "result": None,
            "error": "",
        },
    ]
    data = state_to_dict(state)
    assert len(data["delegations"]) == 2
    restored = state_from_dict(data)
    assert restored.delegations[0]["task_id"] == "t-done"
    assert restored.delegations[0]["status"] == "completed"
    assert restored.delegations[0]["result"] == {"summary": "结论"}
    interrupted = restored.delegations[1]
    assert interrupted["status"] == "failed"
    assert interrupted["error"] == "interrupted"


def test_old_session_without_delegations_loads_empty_list():
    data = state_to_dict(sample_state())
    data.pop("delegations")
    restored = state_from_dict(data)
    assert restored.delegations == []


def test_pending_notifications_roundtrip_and_defaults():
    state = sample_state()
    state.pending_notifications = [
        {
            "id": "n1",
            "task_id": "t-async",
            "role": "researcher",
            "title": "调研",
            "status": "completed",
            "summary": "结论",
            "error": "",
            "created_at": "2026-01-01T00:02:00+00:00",
        }
    ]
    data = state_to_dict(state)
    assert data["pending_notifications"][0]["task_id"] == "t-async"
    restored = state_from_dict(data)
    assert restored.pending_notifications == state.pending_notifications

    legacy = state_to_dict(sample_state())
    legacy.pop("pending_notifications")
    assert state_from_dict(legacy).pending_notifications == []

    # 缺 id/created_at 的旧通知按默认值补全
    legacy["pending_notifications"] = [{"task_id": "t-old", "status": "completed"}]
    normalized = state_from_dict(legacy).pending_notifications[0]
    assert normalized["id"] and normalized["task_id"] == "t-old"
    assert normalized["summary"] == "" and normalized["created_at"] == ""


def test_title_raw_empty_persisted_and_legacy_new_session_normalized():
    state = sample_state()
    state.title = ""
    data = state_to_dict(state)
    assert data["title"] == ""
    restored = state_from_dict(data)
    assert restored.title == ""

    legacy = state_to_dict(sample_state())
    legacy["title"] = "新会话"
    assert state_from_dict(legacy).title == ""
    legacy.pop("title")
    assert state_from_dict(legacy).title == ""


def test_delegation_metrics_roundtrip_and_old_record_defaults():
    state = sample_state()
    state.delegations = [
        {
            "task_id": "t-metrics",
            "role": "researcher",
            "title": "调研",
            "goal": "看看",
            "tools": ["grep"],
            "status": "completed",
            "created_at": "t0",
            "updated_at": "t1",
            "result": {"summary": "结论"},
            "error": "",
            "call_id": "c1",
            "mode": "sync",
            "elapsed_ms": 1234.5,
            "tokens_estimated": 900,
            "tokens_input": 300,
            "tokens_output": 200,
            "tokens_final": True,
            "steps": [
                {
                    "call_id": "s1",
                    "name": "grep",
                    "args_summary": "pattern=foo",
                    "status": "done",
                    "elapsed_ms": 12.0,
                    "ok": True,
                    "denied": False,
                }
            ],
        },
        {
            "task_id": "t-old",
            "role": "researcher",
            "status": "completed",
            "created_at": "",
            "updated_at": "",
        },
    ]
    restored = state_from_dict(state_to_dict(state))
    first = restored.delegations[0]
    assert first["call_id"] == "c1" and first["mode"] == "sync"
    assert first["elapsed_ms"] == 1234.5
    assert first["tokens_input"] == 300 and first["tokens_output"] == 200 and first["tokens_final"] is True
    assert first["steps"][0]["name"] == "grep" and first["steps"][0]["args_summary"] == "pattern=foo"
    old = restored.delegations[1]
    assert old["elapsed_ms"] == 0.0
    assert old["tokens_estimated"] == 0 and old["tokens_final"] is False and old["steps"] == []
    assert old["call_id"] == "" and old["mode"] == "async"
