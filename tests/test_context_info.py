from langchain_core.messages import AIMessage, HumanMessage

from config.config import CONTEXT_TRIGGER_RATIO, MAX_INPUT_TOKENS
from session.context_info import context_usage
from engine.graph import tool_schema_tokens
from engine.prompt import build_system_prompt
from engine.serialization import new_session_state
from engine.tokens import estimate_input_tokens, estimate_tokens
from engine.window import trigger_tokens


def make_state(workspace):
    state = new_session_state(workspace)
    state.todos = [{"name": "步骤 A", "description": "", "status": "未完成"}]
    state.summary = "更早对话的摘要要点"
    state.context_snapshots = ["context/llm_context/s1.md"]
    state.messages = [HumanMessage(content="问题"), AIMessage(content="回答内容")]
    return state


def test_context_usage_matches_engine_formula(tmp_path):
    (tmp_path / ".tinycoder").mkdir()
    (tmp_path / ".tinycoder" / "memory.md").write_text("- 记忆条目\n", encoding="utf-8")
    state = make_state(tmp_path)
    usage = context_usage(state, tmp_path)
    base = build_system_prompt("", state.todos, tmp_path, state.context_snapshots)
    expected = estimate_input_tokens(
        system_prompt=base,
        tool_schema_tokens=tool_schema_tokens(),
        summary=state.summary,
        messages=state.messages,
    )
    assert usage["used_tokens"] == expected
    assert usage["window_tokens"] == MAX_INPUT_TOKENS
    assert usage["percent"] == expected / MAX_INPUT_TOKENS * 100
    assert usage["trigger_tokens"] == trigger_tokens()
    assert usage["trigger_ratio"] == CONTEXT_TRIGGER_RATIO
    assert usage["message_count"] == 2
    assert usage["summary_tokens"] == estimate_tokens(state.summary)
    assert usage["snapshots"] == ["context/llm_context/s1.md"]


def test_context_usage_without_workspace(tmp_path):
    state = make_state(None)
    usage = context_usage(state, None)
    expected = estimate_input_tokens(
        system_prompt="",
        tool_schema_tokens=tool_schema_tokens(),
        summary=state.summary,
        messages=state.messages,
    )
    assert usage["used_tokens"] == expected


def test_context_usage_includes_memory(tmp_path):
    state = make_state(tmp_path)
    before = context_usage(state, tmp_path)["used_tokens"]
    (tmp_path / ".tinycoder").mkdir()
    (tmp_path / ".tinycoder" / "memory.md").write_text("- 一条比较长的记忆内容" * 20, encoding="utf-8")
    after = context_usage(state, tmp_path)["used_tokens"]
    assert after > before
