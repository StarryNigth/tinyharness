import asyncio

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from engine.events import ErrorEvent, MessageComplete, RunHooks, ToolFinished, Token, TurnCompleted, TurnCancelled
from engine.graph import build_graph, ensure_tool_pairs
from engine.state import SessionState
from engine.workspace import workspace_scope
from tests.fake_model import FakeModel, ai_call


def run_graph(model, workspace, initial, hooks=None):
    hooks = hooks or RunHooks(bus=__import__("engine.events", fromlist=["EventBus"]).EventBus("t", None))
    graph = build_graph(model, workspace, hooks)
    return asyncio.run(graph.ainvoke(initial)), hooks


def base_state(**overrides):
    state = {
        "messages": [HumanMessage(content="hi")],
        "llm_calls": 0,
        "summary": "",
        "summarized": 0,
        "summarized_ids": frozenset(),
        "todos": [],
    }
    state.update(overrides)
    return state


def test_llm_call_then_tool_node_then_final_reply(tmp_path):
    (tmp_path / "a.txt").write_text("hello\nworld", encoding="utf-8")
    model = FakeModel(responses=[ai_call("read_file", {"file_path": "a.txt"}), AIMessage(content="读完了")])
    seen = []
    from engine.events import EventBus, RunHooks as RH

    hooks = RH(bus=EventBus("t", seen.append))
    graph = build_graph(model, tmp_path, hooks)
    result = asyncio.run(graph.ainvoke(base_state()))
    messages = result["messages"]
    assert [type(m).__name__ for m in messages] == ["HumanMessage", "AIMessage", "ToolMessage", "AIMessage"]
    assert "hello" in messages[2].content
    assert messages[3].content == "读完了"
    assert result["llm_calls"] == 2
    types = [type(e).__name__ for e in seen]
    assert "ToolStarted" in types and "ToolFinished" in types
    assert types.count("Token") >= 1
    assert types.count("MessageComplete") == 2


def test_write_todos_valid_normalizes_and_updates_state(tmp_path):
    raw = [{"name": "步骤一", "description": "d", "status": "done"}, {"name": "步骤二", "status": "in_progress"}]
    model = FakeModel(responses=[ai_call("write_todos", {"todos": raw}), AIMessage(content="ok")])
    seen = []
    from engine.events import EventBus

    hooks = RunHooks(bus=EventBus("t", seen.append))
    graph = build_graph(model, tmp_path, hooks)
    result = asyncio.run(graph.ainvoke(base_state()))
    assert result["todos"] == [
        {"name": "步骤一", "description": "d", "status": "已完成"},
        {"name": "步骤二", "description": "", "status": "正在进行"},
    ]
    assert any(type(e).__name__ == "TodosUpdated" for e in seen)


def test_write_todos_invalid_keeps_previous_plan(tmp_path):
    previous = [{"name": "旧计划", "description": "", "status": "未完成"}]
    model = FakeModel(responses=[ai_call("write_todos", {"todos": "not json"}), AIMessage(content="ok")])
    hooks = RunHooks(bus=__import__("engine.events", fromlist=["EventBus"]).EventBus("t", None))
    graph = build_graph(model, tmp_path, hooks)
    result = asyncio.run(graph.ainvoke(base_state(todos=previous)))
    assert result["todos"] == previous
    tool_results = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert tool_results[0].content.startswith("Error:")


def test_tool_exception_returns_error_tool_message(tmp_path):
    model = FakeModel(responses=[ai_call("no_such_tool", {}), AIMessage(content="恢复")])
    seen = []
    from engine.events import EventBus

    hooks = RunHooks(bus=EventBus("t", seen.append))
    graph = build_graph(model, tmp_path, hooks)
    result = asyncio.run(graph.ainvoke(base_state()))
    tool_results = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert tool_results[0].content.startswith("Error: tool 'no_such_tool'")
    assert result["messages"][-1].content == "恢复"
    finished = [e for e in seen if isinstance(e, ToolFinished)]
    assert finished[0].ok is False


def test_ensure_tool_pairs_fixes_dangling_and_orphans():
    dangling_ai = AIMessage(
        content="",
        tool_calls=[
            {"name": "read_file", "args": {}, "id": "c1", "type": "tool_call"},
            {"name": "read_file", "args": {}, "id": "c2", "type": "tool_call"},
        ],
    )
    messages = [
        HumanMessage(content="q"),
        dangling_ai,
        ToolMessage(content="ok", tool_call_id="c1"),
        ToolMessage(content="orphan", tool_call_id="zzz"),
    ]
    fixed = ensure_tool_pairs(messages)
    ids = [m.tool_call_id for m in fixed if isinstance(m, ToolMessage)]
    assert ids == ["c1", "c2"]
    assert fixed[1] is dangling_ai  # tool_calls 原样保留


def test_workspace_scope_inside_tool_node(tmp_path):
    sub = tmp_path / "proj"
    sub.mkdir()
    (sub / "data.txt").write_text("inside-proj", encoding="utf-8")
    model = FakeModel(responses=[ai_call("read_file", {"file_path": "data.txt"}), AIMessage(content="ok")])
    from engine.events import EventBus

    hooks = RunHooks(bus=EventBus("t", None))
    graph = build_graph(model, sub, hooks)
    result = asyncio.run(graph.ainvoke(base_state()))
    tool_results = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert "inside-proj" in tool_results[0].content
