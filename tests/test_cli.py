"""CLI 子 Agent 提示格式化与退出清理测试。"""

import asyncio
from types import SimpleNamespace

from cli.app import format_delegation_notice
import cli.app as cli_app
from engine.events import DelegationCreated, DelegationFinished, DelegationUpdated


def test_format_delegation_notice_for_lifecycle_events():
    created = DelegationCreated(
        turn_id="t1",
        seq=1,
        task_id="t1",
        role="researcher",
        title="调研",
        tools=["grep", "glob"],
        status="queued",
    )
    text = format_delegation_notice(created)
    assert "t1" in text and "researcher" in text and "调研" in text and "grep" in text

    updated = DelegationUpdated(
        turn_id="t1", seq=2, task_id="t1", role="researcher", title="调研", status="running", instructions="只看 README"
    )
    text = format_delegation_notice(updated)
    assert "更新" in text and "只看 README" in text

    finished = DelegationFinished(
        turn_id="t1", seq=3, task_id="t1", role="researcher", title="调研", status="failed", error="boom"
    )
    text = format_delegation_notice(finished)
    assert "完成" in text and "failed" in text and "boom" in text

    assert format_delegation_notice(SimpleNamespace()) is None


def test_cli_main_async_exits_cleanly_on_eof_and_closes_runtime(monkeypatch):
    import cli.app as cli_app

    closed = {"called": False}

    monkeypatch.setattr(cli_app, "resolve_settings", lambda: SimpleNamespace())
    monkeypatch.setattr(cli_app, "build_model", lambda settings: object())
    monkeypatch.setattr(
        cli_app,
        "new_session_state",
        lambda workspace: SimpleNamespace(
            id="s1", messages=[], summary="", todos=[], context_snapshots=[], delegations=[]
        ),
    )

    class FakeRuntime:
        def __init__(self, *args, **kwargs):
            pass

        def set_loop(self, loop):
            pass

        def close(self):
            closed["called"] = True

    async def fake_read_line(prompt="> "):
        raise EOFError

    monkeypatch.setattr(cli_app, "SubagentRuntime", FakeRuntime)
    monkeypatch.setattr(cli_app, "_read_line", fake_read_line)
    asyncio.run(cli_app.main_async())
    assert closed["called"] is True


def _cli_role(messages) -> str:
    system_text = str(messages[0].content) if messages else ""
    if "子Agent「researcher」" in system_text:
        return "researcher"
    if "主Agent（总控）" in system_text:
        return "main"
    return "unknown"


def _cli_last_type(messages) -> str:
    return str(getattr(messages[-1], "type", "")) if messages else ""


def test_cli_notification_activation_prints_automatic_reply(monkeypatch, tmp_path, capsys):
    from tests.fake_model import RouterModel, ai_tool
    from langchain_core.messages import AIMessage

    def responder(messages):
        role = _cli_role(messages)
        if role == "researcher":
            return AIMessage(content="子调研结论")
        system_text = str(messages[0].content) if messages else ""
        if "<task-notification>" in system_text:
            return AIMessage(content="自动汇总回复")
        if _cli_last_type(messages) == "tool":
            return AIMessage(content="已派发")
        return ai_tool(
            "start_delegation",
            {"role": "researcher", "goal": "后台调研"},
            call_id="c-cli-async",
        )

    reads = {"n": 0}

    async def fake_read_line(prompt="> "):
        reads["n"] += 1
        if reads["n"] == 1:
            return "启动任务"
        await asyncio.sleep(1.0)
        raise EOFError

    monkeypatch.setattr(cli_app, "_read_line", fake_read_line)
    asyncio.run(cli_app.main_async(model=RouterModel(responder=responder), workspace=tmp_path))
    out = capsys.readouterr().out
    assert "自动汇总回复" in out


def test_cli_queues_input_entered_during_activation(monkeypatch, tmp_path, capsys):
    from tests.fake_model import RouterModel
    from langchain_core.messages import AIMessage

    def responder(messages):
        user_text = ""
        for message in reversed(messages):
            if str(getattr(message, "type", "")) == "human":
                user_text = str(getattr(message, "content", ""))
                break
        return AIMessage(content=f"回复:{user_text}")

    reads = {"n": 0}

    async def fake_read_line(prompt="> "):
        reads["n"] += 1
        if reads["n"] == 1:
            return "第一条"
        if reads["n"] == 2:
            await asyncio.sleep(0.05)  # 此时第一条激活仍在模型调用中
            return "第二条"
        await asyncio.sleep(1.0)
        raise EOFError

    monkeypatch.setattr(cli_app, "_read_line", fake_read_line)
    model = RouterModel(responder=responder, delay=0.15)
    asyncio.run(cli_app.main_async(model=model, workspace=tmp_path))
    out = capsys.readouterr().out
    assert "回复:第一条" in out and "回复:第二条" in out
    assert out.index("回复:第一条") < out.index("回复:第二条")


def test_cli_exit_command_closes_runtime(monkeypatch):
    import cli.app as local_cli

    closed = {"called": False}

    monkeypatch.setattr(local_cli, "resolve_settings", lambda: SimpleNamespace(api_key=""))
    monkeypatch.setattr(local_cli, "build_model", lambda settings: object())
    monkeypatch.setattr(
        local_cli,
        "new_session_state",
        lambda workspace: SimpleNamespace(
            id="s1",
            messages=[],
            summary="",
            todos=[],
            context_snapshots=[],
            delegations=[],
            pending_notifications=[],
        ),
    )

    class FakeRuntime:
        def __init__(self, *args, **kwargs):
            pass

        def set_loop(self, loop):
            pass

        def close(self):
            closed["called"] = True

    async def fake_read_line(prompt="> "):
        return "/exit"

    monkeypatch.setattr(local_cli, "SubagentRuntime", FakeRuntime)
    monkeypatch.setattr(local_cli, "_read_line", fake_read_line)
    asyncio.run(local_cli.main_async())
    assert closed["called"] is True
