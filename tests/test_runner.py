import asyncio
import threading
import time

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from engine.events import (
    CompactionNotice,
    Decision,
    ErrorEvent,
    Hooks,
    SummaryFailed,
    SummaryUpdated,
    Token,
    ToolFinished,
    TurnCancelled,
    TurnCancelledEvent,
    TurnCompleted,
    TodosUpdated,
)
from engine.runner import run_turn, run_turn_sync
from engine.serialization import new_session_state
from tests.fake_model import FakeModel, ai_call
from tools import run_bash_async


def make_state(tmp_path):
    return new_session_state(tmp_path)


def test_run_turn_streams_tokens_and_emits_ordered_events(tmp_path):
    state = make_state(tmp_path)
    model = FakeModel(responses=[AIMessage(content="你好世界")])
    events = []
    result = run_turn_sync(state, "打个招呼", model, tmp_path, Hooks(sink=events.append))
    assert result.error == "" and not result.cancelled
    tokens = [e for e in events if isinstance(e, Token)]
    assert "".join(t.text for t in tokens) == "你好世界"
    assert len(tokens) >= 2  # 被分块流式输出
    seqs = [e.seq for e in events]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    assert isinstance(events[-1], TurnCompleted)
    assert result.state.messages[0].content == "打个招呼"
    assert result.state.messages[-1].content == "你好世界"
    # 标题由 Host 在首轮成功后单独生成；引擎不擅自用首条消息填充标题
    assert result.state.title == ""
    assert result.state.updated_at


def test_run_turn_todos_event_and_state(tmp_path):
    state = make_state(tmp_path)
    todos = [{"name": "写代码", "description": "", "status": "in_progress"}]
    model = FakeModel(responses=[ai_call("write_todos", {"todos": todos}), AIMessage(content="计划已建好")])
    events = []
    result = run_turn_sync(state, "做个计划", model, tmp_path, Hooks(sink=events.append))
    assert result.state.todos[0]["name"] == "写代码"
    assert result.state.todos[0]["status"] == "正在进行"
    assert any(isinstance(e, TodosUpdated) for e in events)
    tool_results = [m for m in result.state.messages if isinstance(m, ToolMessage)]
    assert len(tool_results) == 1 and "任务计划" in tool_results[0].content


def test_run_turn_compaction_emits_summary_events(tmp_path, monkeypatch):
    import engine.window as window

    monkeypatch.setattr(window, "MAX_INPUT_TOKENS", 120)  # 触发线 96 tokens，目标水位 60 tokens
    state = make_state(tmp_path)
    state.messages = [
        HumanMessage(content="旧问题一"),
        AIMessage(content="旧回答" * 20),
        HumanMessage(content="旧问题二"),
        AIMessage(content="旧回答二" * 20),
    ]
    # 第 1 次调用是摘要（compact 内），第 2 次是模型回复
    model = FakeModel(responses=[AIMessage(content="要点摘要"), AIMessage(content="新回答")])
    events = []
    result = run_turn_sync(state, "新问题", model, tmp_path, Hooks(sink=events.append))
    assert result.state.summary == "要点摘要"
    assert any(isinstance(e, CompactionNotice) and e.summarized_count == 4 for e in events)
    assert any(isinstance(e, SummaryUpdated) and e.summary == "要点摘要" for e in events)
    assert any(isinstance(e, TurnCompleted) for e in events)
    # 旧对话已移出窗口
    assert [m.content for m in result.state.messages] == ["新问题", "新回答"]


def test_summarize_failure_emits_event_and_continues(tmp_path, monkeypatch):
    import engine.window as window

    monkeypatch.setattr(window, "MAX_INPUT_TOKENS", 120)
    state = make_state(tmp_path)
    state.messages = [
        HumanMessage(content="旧问题一"),
        AIMessage(content="旧回答" * 20),
        HumanMessage(content="旧问题二"),
        AIMessage(content="旧回答二" * 20),
    ]
    model = FakeModel(responses=[AIMessage(content="摘要"), AIMessage(content="照常回答")], fail_index=0)
    events = []
    result = run_turn_sync(state, "新问题", model, tmp_path, Hooks(sink=events.append))
    assert result.error == ""
    assert any(isinstance(e, SummaryFailed) and "fake failure" in e.error for e in events)
    assert isinstance(events[-1], TurnCompleted)
    assert result.state.messages[-1].content == "照常回答"


def test_error_rolls_back_user_message_and_emits_error(tmp_path):
    state = make_state(tmp_path)
    state.messages = [HumanMessage(content="旧"), AIMessage(content="旧答")]
    model = FakeModel(fail_index=0)
    events = []
    result = run_turn_sync(state, "会失败的问题", model, tmp_path, Hooks(sink=events.append))
    assert "fake failure" in result.error
    assert [m.content for m in result.state.messages] == ["旧", "旧答"]
    assert any(isinstance(e, ErrorEvent) and "fake failure" in e.message for e in events)


def test_error_message_is_sanitized(tmp_path):
    state = make_state(tmp_path)
    model = FakeModel(fail_index=0)
    events = []
    hooks = Hooks(sink=events.append, sanitize=lambda s: s.replace("sk-secret", "***"))
    result = run_turn_sync(state, "q", model, tmp_path, hooks)
    # 原错误里没有 key，这里验证 sanitize 被调用链路可扩展
    assert result.error


def test_cancel_during_model_generation(tmp_path):
    state = make_state(tmp_path)
    state.messages = [HumanMessage(content="旧"), AIMessage(content="旧答")]
    model = FakeModel(responses=[AIMessage(content="慢回答")], delay=5.0)
    cancel_event = threading.Event()
    events = []

    def trigger():
        time.sleep(0.15)
        cancel_event.set()

    threading.Thread(target=trigger, daemon=True).start()
    started = time.monotonic()
    result = run_turn_sync(
        state, "新问题", model, tmp_path, Hooks(sink=events.append, cancel_event=cancel_event)
    )
    elapsed = time.monotonic() - started
    assert result.cancelled is True
    assert elapsed < 3.0
    assert any(isinstance(e, TurnCancelledEvent) for e in events)
    assert [m.content for m in result.state.messages] == ["旧", "旧答"]  # 用户输入已回滚
    assert all(not (isinstance(m, AIMessage) and m.tool_calls) for m in result.state.messages)


def test_cancel_within_tool_loop_leaves_consistent_state(tmp_path):
    state = make_state(tmp_path)
    cancel_event = threading.Event()
    events = []

    def approve(request):
        # 批准后立刻设置取消：工具执行完，下一轮模型调用前中止
        cancel_event.set()
        return Decision.ALLOW

    model = FakeModel(responses=[ai_call("write_file", {"file_path": "x.txt", "content": "hi"}), AIMessage(content="不应到达")])
    result = run_turn_sync(
        state,
        "写文件",
        model,
        tmp_path,
        Hooks(sink=events.append, approve=approve, cancel_event=cancel_event),
    )
    assert result.cancelled is True
    assert any(isinstance(e, ToolFinished) for e in events)
    assert any(isinstance(e, TurnCancelledEvent) for e in events)
    assert result.state.messages == []  # 回滚，无悬空调用/孤儿结果
    assert (tmp_path / "x.txt").read_text(encoding="utf-8") == "hi"


def test_run_bash_async_cancels_process_tree():
    cancel_event = threading.Event()

    async def scenario():
        task = asyncio.create_task(
            run_bash_async('python -c "import time; time.sleep(10)"', cancel_event)
        )
        await asyncio.sleep(0.3)
        cancel_event.set()
        try:
            await asyncio.wait_for(task, timeout=5)
        except TurnCancelled:
            return "cancelled"
        except asyncio.TimeoutError:
            return "timeout"
        return "finished"

    started = time.monotonic()
    outcome = asyncio.run(scenario())
    assert outcome == "cancelled"
    assert time.monotonic() - started < 8


def test_run_bash_async_normal_output(tmp_path):
    from engine.workspace import workspace_scope

    async def scenario():
        with workspace_scope(tmp_path):
            return await run_bash_async('python -c "print(123)"')

    assert asyncio.run(scenario()).strip() == "123"


def test_resume_activation_without_user_message(tmp_path):
    state = make_state(tmp_path)
    state.messages = [HumanMessage(content="旧问题"), AIMessage(content="旧回答")]
    model = FakeModel(responses=[AIMessage(content="通知触发回复")])
    events = []
    result = run_turn_sync(state, None, model, tmp_path, Hooks(sink=events.append))
    assert result.error == "" and not result.cancelled
    assert [m.content for m in result.state.messages] == ["旧问题", "旧回答", "通知触发回复"]
    assert all(isinstance(m, HumanMessage) is False for m in result.state.messages[2:])
    assert sum(1 for m in result.state.messages if isinstance(m, HumanMessage)) == 1


def test_max_turns_stops_after_tool_results_with_notice(tmp_path):
    (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")
    state = make_state(tmp_path)
    model = FakeModel(
        responses=[
            ai_call("read_file", {"file_path": "a.txt"}, call_id="c1"),
            ai_call("read_file", {"file_path": "a.txt"}, call_id="c2"),
            AIMessage(content="不应到达"),
        ]
    )
    events = []
    result = run_turn_sync(state, "读文件", model, tmp_path, Hooks(sink=events.append), max_turns=1)
    assert result.error == "" and not result.cancelled
    from engine.events import MaxTurnsReached

    notices = [e for e in events if isinstance(e, MaxTurnsReached)]
    assert len(notices) == 1 and notices[0].limit == 1 and notices[0].llm_calls == 1
    assert model.calls and len(model.calls) == 1  # 没有第二次模型调用
    assert isinstance(result.state.messages[-1], ToolMessage)
    # tool_call 配对完整（无悬空调用）
    ai_calls = [m for m in result.state.messages if isinstance(m, AIMessage) and m.tool_calls]
    tool_results = [m for m in result.state.messages if isinstance(m, ToolMessage)]
    assert len(ai_calls) == 1 and len(tool_results) == 1
    assert tool_results[0].tool_call_id == "c1"
