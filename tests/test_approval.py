from langchain_core.messages import AIMessage, ToolMessage

from engine.events import ApprovalRequested, Decision, Hooks, ToolFinished
from engine.runner import run_turn_sync
from engine.serialization import new_session_state
from tests.fake_model import FakeModel, ai_call


def run(tmp_path, responses, approve, state=None):
    state = state or new_session_state(tmp_path)
    events = []
    result = run_turn_sync(
        state, "做点事", FakeModel(responses=responses), tmp_path, Hooks(sink=events.append, approve=approve)
    )
    return result, events


def test_deny_does_not_execute_and_model_receives_refusal(tmp_path):
    requests = []
    result, events = run(
        tmp_path,
        [ai_call("write_file", {"file_path": "new.txt", "content": "data"}), AIMessage(content="好的，不写")],
        lambda req: (requests.append(req), Decision.DENY)[1],
    )
    assert len(requests) == 1
    assert not (tmp_path / "new.txt").exists()
    tool_results = [m for m in result.state.messages if isinstance(m, ToolMessage)]
    assert "用户拒绝了该工具调用（write_file）" in tool_results[0].content
    finished = [e for e in events if isinstance(e, ToolFinished)]
    assert finished[0].ok is False and finished[0].denied is True
    assert isinstance(events[-1], __import__("engine.events", fromlist=["TurnCompleted"]).TurnCompleted)
    assert result.state.messages[-1].content == "好的，不写"


def test_allow_executes_tool(tmp_path):
    result, events = run(
        tmp_path,
        [ai_call("write_file", {"file_path": "new.txt", "content": "data"}), AIMessage(content="写好了")],
        lambda req: Decision.ALLOW,
    )
    assert (tmp_path / "new.txt").read_text(encoding="utf-8") == "data"
    finished = [e for e in events if isinstance(e, ToolFinished)]
    assert finished[0].ok is True and finished[0].denied is False


def test_always_allow_covers_only_current_turn(tmp_path):
    calls = []

    def approve(request):
        calls.append(request.name)
        return Decision.ALWAYS_ALLOW

    result, _ = run(
        tmp_path,
        [
            ai_call("write_file", {"file_path": "a.txt", "content": "1"}, call_id="c1"),
            ai_call("write_file", {"file_path": "b.txt", "content": "2"}, call_id="c2"),
            AIMessage(content="都写了"),
        ],
        approve,
    )
    assert calls == ["write_file"]  # 第二次写入不再询问
    assert (tmp_path / "a.txt").exists() and (tmp_path / "b.txt").exists()

    # 下一轮重新询问
    calls.clear()
    next_state = result.state
    next_model = FakeModel(
        responses=[ai_call("write_file", {"file_path": "c.txt", "content": "3"}), AIMessage(content="好")]
    )
    run_turn_sync(next_state, "再写", next_model, tmp_path, Hooks(approve=approve))
    assert calls == ["write_file"]


def test_read_only_tools_never_request_approval(tmp_path):
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")

    def approve(request):
        raise AssertionError(f"不应询问：{request.name}")

    result, events = run(
        tmp_path,
        [
            ai_call("read_file", {"file_path": "a.txt"}, call_id="c1"),
            ai_call("grep", {"pattern": "hello", "path": ".", "include": "*.txt"}, call_id="c2"),
            ai_call("glob", {"pattern": "*.txt", "path": "."}, call_id="c3"),
            ai_call("remember", {"content": "记住这个"}, call_id="c4"),
            ai_call("write_todos", {"todos": [{"name": "任务", "description": "", "status": "未完成"}]}, call_id="c5"),
            AIMessage(content="完成"),
        ],
        approve,
    )
    assert result.error == ""
    assert not any(isinstance(e, ApprovalRequested) for e in events)
    assert result.state.todos[0]["name"] == "任务"
    assert "记住这个" in (tmp_path / ".tinycoder" / "memory.md").read_text(encoding="utf-8")


def test_approval_request_event_and_preview_for_edit(tmp_path):
    target = tmp_path / "code.py"
    target.write_text("value = 1\nprint(value)\n", encoding="utf-8")
    requests = []

    def approve(request):
        requests.append(request)
        return Decision.DENY

    result, events = run(
        tmp_path,
        [
            ai_call("edit_file", {"file_path": "code.py", "old_str": "value = 1", "new_str": "value = 2"}),
            AIMessage(content="没改"),
        ],
        approve,
    )
    assert len(requests) == 1
    preview = requests[0].preview
    assert "code.py" in preview
    assert "value = 2" in preview
    assert "-value = 1" in preview or "- value = 1" in preview
    assert "+value = 2" in preview or "+ value = 2" in preview
    assert "code.py" in target.name
    requested = [e for e in events if isinstance(e, ApprovalRequested)]
    assert requested and requested[0].name == "edit_file"
    assert "value = 2" in requested[0].preview
    assert target.read_text(encoding="utf-8").startswith("value = 1")


def test_preview_for_write_bash_delete(tmp_path):
    from engine.graph import make_preview

    write_preview = make_preview("write_file", {"file_path": "new.txt", "content": "你好"}, tmp_path)
    assert "new.txt" in write_preview and "新建文件" in write_preview

    bash_preview = make_preview("bash", {"cmd": "echo hi"}, tmp_path)
    assert "echo hi" in bash_preview

    delete_preview = make_preview("delete", {"file_path": "old.txt", "recursive": True}, tmp_path)
    assert "递归删除目录" in delete_preview and "old.txt" in delete_preview


def test_delete_workspace_still_refused_after_approval(tmp_path):
    result, events = run(
        tmp_path,
        [ai_call("delete", {"file_path": ".", "recursive": True}), AIMessage(content="删不掉")],
        lambda req: Decision.ALLOW,
    )
    assert tmp_path.exists()
    tool_results = [m for m in result.state.messages if isinstance(m, ToolMessage)]
    assert tool_results[0].content.startswith("Error: refusing to delete")
    finished = [e for e in events if isinstance(e, ToolFinished)]
    assert finished[0].denied is False and finished[0].ok is False


def test_cancel_while_dialog_open_closes_without_executing(tmp_path):
    import threading

    cancel_event = threading.Event()

    def approve(request):
        # 模拟审批弹窗期间用户点了停止：控制器回填 CANCELLED
        cancel_event.set()
        return Decision.CANCELLED

    state = new_session_state(tmp_path)
    events = []
    result = run_turn_sync(
        state,
        "删文件",
        FakeModel(responses=[ai_call("write_file", {"file_path": "x.txt", "content": "1"}), AIMessage(content="好")]),
        tmp_path,
        Hooks(sink=events.append, approve=approve, cancel_event=cancel_event),
    )
    assert result.cancelled is True
    assert not (tmp_path / "x.txt").exists()
    assert result.state.messages == []
    assert any(type(e).__name__ == "TurnCancelledEvent" for e in events)


def test_auto_approve_skips_event_and_callback(tmp_path):
    approve_calls = []
    auto_calls = []

    def approve(request):
        approve_calls.append(request.name)
        return Decision.DENY

    def auto_approve(request):
        auto_calls.append(request.name)
        return True

    events = []
    result = run_turn_sync(
        new_session_state(tmp_path),
        "写文件",
        FakeModel(
            responses=[
                ai_call("write_file", {"file_path": "auto.txt", "content": "data"}),
                AIMessage(content="写好了"),
            ]
        ),
        tmp_path,
        Hooks(sink=events.append, approve=approve, auto_approve=auto_approve),
    )
    assert result.error == ""
    assert approve_calls == []
    assert auto_calls == ["write_file"]
    assert not any(isinstance(e, ApprovalRequested) for e in events)
    assert (tmp_path / "auto.txt").read_text(encoding="utf-8") == "data"
    finished = [e for e in events if isinstance(e, ToolFinished)]
    assert finished and finished[0].ok is True and finished[0].denied is False


def test_auto_approve_false_still_prompts(tmp_path):
    approve_calls = []
    result, events = run(
        tmp_path,
        [ai_call("write_file", {"file_path": "no.txt", "content": "data"}), AIMessage(content="未写")],
        lambda req: (approve_calls.append(req.name), Decision.DENY)[1],
    )
    # run() 不传 auto_approve：默认路径照常询问
    assert approve_calls == ["write_file"]
    assert any(isinstance(e, ApprovalRequested) for e in events)
    assert not (tmp_path / "no.txt").exists()
