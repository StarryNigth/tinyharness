"""父子 Agent 委派运行时测试：角色授权、异步执行、上下文隔离、通知、更新/取消、写锁与持久化。"""

import asyncio
import copy
import threading
import time

import pytest
from langchain_core.messages import AIMessage
from pydantic import Field

from engine.events import Hooks
from engine.runner import run_turn, run_turn_sync
from engine.serialization import new_session_state, state_from_dict, state_to_dict
from engine.state import SessionState
from engine.subagents import ROLE_PROFILES, SubagentRuntime, validate_grant
from tests.fake_model import FakeModel, RouterModel, ai_tool


def role_of(messages) -> str:
    system_text = str(messages[0].content) if messages else ""
    for role in ROLE_PROFILES:
        if f"子Agent「{role}」" in system_text:
            return role
    if "主Agent（总控）" in system_text:
        return "main"
    return "unknown"


def last_role(messages) -> str:
    if not messages:
        return ""
    return str(getattr(messages[-1], "type", "") or "")


def last_human_text(messages) -> str:
    for message in reversed(messages):
        if str(getattr(message, "type", "")) == "human":
            return str(getattr(message, "content", ""))
    return ""


async def wait_until(predicate, timeout: float = 3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        await asyncio.sleep(0.01)
    raise AssertionError("等待状态超时")


# ---------------------------------------------------------------- 角色与授权


def test_role_profiles_core_tools_and_grants():
    for name, profile in ROLE_PROFILES.items():
        granted_profile, granted, error = validate_grant(name, None)
        assert error == "" and granted_profile is profile
        assert granted == list(profile.core_tools)
    assert set(validate_grant("researcher", None)[1]) == {"read_file", "grep", "glob", "web_search"}
    assert validate_grant("implementer", ["delete", "bash"])[1] == ["delete", "bash"]
    assert validate_grant("researcher", ["grep", "glob"])[1] == ["grep", "glob"]
    assert validate_grant("verifier", ["write_file", "edit_file"])[1] == ["write_file", "edit_file"]
    assert validate_grant("spec-writer", ["bash"])[1] == ["bash"]
    assert validate_grant("researcher", ["openspec_list"])[1] == ["openspec_list"]


def test_role_grants_reject_disallowed_and_delegation_tools():
    assert "未知的子Agent角色" in validate_grant("hacker", None)[2]
    assert "不允许使用工具" in validate_grant("researcher", ["write_file"])[2]
    assert "不允许使用工具" in validate_grant("implementer", ["web_search"])[2]
    assert "不允许使用工具" in validate_grant("verifier", ["delete"])[2]
    assert "不允许使用工具" in validate_grant("spec-writer", ["delete"])[2]
    assert "委派工具" in validate_grant("implementer", ["delegate_task"])[2]
    assert "tools 不能为空" in validate_grant("researcher", [])[2]


def test_main_tools_are_orchestration_only():
    runtime = SubagentRuntime("s1", ".")
    names = [tool.name for tool in runtime.main_tools()]
    assert names == [
        "write_todos",
        "remember",
        "delegate_task",
        "start_delegation",
        "update_delegation",
        "cancel_delegation",
        "list_delegations",
    ]


def test_invalid_delegation_rejected_without_record(tmp_path):
    runtime = SubagentRuntime("s1", tmp_path)
    message = runtime.delegate("researcher", "看看", tools=["write_file"])
    assert message.startswith("Error:")
    assert runtime.records() == []
    assert runtime.delegate("researcher", "   ").startswith("Error:")


# ---------------------------------------------------------------- 主Agent 编排 / 异步 / 隔离


class ToolRecordingModel(RouterModel):
    bound_tool_sets: list = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        self.bound_tool_sets.append([tool.name for tool in tools])
        return self


def test_main_turn_binds_orchestration_tools_and_delegates(tmp_path):
    (tmp_path / "a.txt").write_text("alpha\n", encoding="utf-8")

    def responder(messages):
        role = role_of(messages)
        if role == "main":
            if last_role(messages) == "tool":
                return AIMessage(content="已委派调研")
            return ai_tool(
                "delegate_task",
                {"role": "researcher", "goal": "查看 a.txt", "title": "调研"},
                call_id="c-delegate",
            )
        if role == "researcher":
            if last_role(messages) == "tool":
                return AIMessage(content="a.txt 里是 alpha")
            return ai_tool("read_file", {"file_path": "a.txt"}, call_id="c-read")
        return AIMessage(content="ok")

    model = ToolRecordingModel(responder=responder)
    runtime = SubagentRuntime("s1", str(tmp_path))
    state = new_session_state(tmp_path)

    async def scenario():
        result = await run_turn(state, "请调研", model, tmp_path, Hooks(), runtime=runtime)
        await wait_until(lambda: runtime.records() and runtime.records()[0]["status"] == "completed")
        return result

    result = asyncio.run(scenario())
    assert result.error == "" and result.state.messages[-1].content == "已委派调研"
    assert model.bound_tool_sets[0] == [
        "write_todos",
        "remember",
        "delegate_task",
        "start_delegation",
        "update_delegation",
        "cancel_delegation",
        "list_delegations",
    ]
    # 子Agent只绑定获授的工具
    assert "write_file" not in model.bound_tool_sets[1]
    assert "delegate_task" not in model.bound_tool_sets[1]

    records = runtime.records()
    assert len(records) == 1
    record = records[0]
    assert record["role"] == "researcher" and record["status"] == "completed"
    assert record["tools"] == ["read_file", "grep", "glob", "web_search"]
    assert record["result"]["summary"] == "a.txt 里是 alpha"

    # 上下文隔离：主Agent只看到同步委派返回的结果摘要，不含子Agent的 read_file 工具调用/输出
    main_text = "\n".join(str(getattr(m, "content", "")) for m in result.state.messages)
    assert "c-read" not in main_text
    assert "alpha" in main_text
    assert not any(
        getattr(m, "tool_call_id", "") == "c-read" for m in result.state.messages
    )
    assert any(
        getattr(m, "tool_call_id", "") == "c-delegate"
        or any(call.get("id") == "c-delegate" for call in (getattr(m, "tool_calls", None) or []))
        for m in result.state.messages
    )
    assert "tools" not in records[0] or isinstance(records[0]["tools"], list)


def test_start_delegation_returns_immediately_and_main_finishes_first(tmp_path):
    def responder(messages):
        role = role_of(messages)
        if role == "main":
            if last_role(messages) == "tool":
                return AIMessage(content="已派发")
            return ai_tool("start_delegation", {"role": "researcher", "goal": "做个慢调研"}, call_id="c-slow")
        return AIMessage(content="慢调研结论")

    model = RouterModel(responder=responder, delay=0.02, stream_delay=0.05)
    runtime = SubagentRuntime("s1", str(tmp_path))
    state = new_session_state(tmp_path)

    async def scenario():
        result = await run_turn(state, "开始", model, tmp_path, Hooks(), runtime=runtime)
        at_main_end = copy.deepcopy(runtime.records())
        await wait_until(lambda: runtime.records() and runtime.records()[0]["status"] == "completed")
        return result, at_main_end

    result, at_main_end = asyncio.run(scenario())
    assert result.state.messages[-1].content == "已派发"
    assert at_main_end and at_main_end[0]["status"] in ("queued", "running")
    final_record = runtime.records()[0]
    assert final_record["status"] == "completed"
    assert final_record["result"]["summary"] == "慢调研结论"

    # 结果通知入队且以 <task-notification> 投递一次
    notifications = runtime.take_notifications()
    assert len(notifications) == 1
    assert final_record["task_id"] in notifications[0] and "慢调研结论" in notifications[0]
    assert "<task-notification>" in notifications[0] and "</task-notification>" in notifications[0]
    assert runtime.take_notifications() == []
    runtime.ack_notifications()


def test_result_notice_injected_into_next_main_model_call(tmp_path):
    captured_main_prompts = []

    def responder(messages):
        role = role_of(messages)
        if role == "main":
            captured_main_prompts.append(str(messages[0].content))
            return AIMessage(content="已汇总")
        return AIMessage(content="子Agent完成结论")

    model = RouterModel(responder=responder)
    runtime = SubagentRuntime("s1", str(tmp_path))

    async def scenario():
        runtime.bind_model(model)
        runtime.delegate("researcher", "快速调研")
        await wait_until(lambda: runtime.records() and runtime.records()[0]["status"] == "completed")
        state = new_session_state(tmp_path)
        result = await run_turn(state, "结果如何", model, tmp_path, Hooks(), runtime=runtime)
        return result

    result = asyncio.run(scenario())
    assert result.state.messages[-1].content == "已汇总"
    assert captured_main_prompts, "main model should be called"
    assert "待处理通知" in captured_main_prompts[0]
    assert "子Agent完成结论" in captured_main_prompts[0]
    # 已投递并确认，不再重复
    runtime.ack_notifications()
    assert runtime.take_notifications() == []
    # 注入的通知不应进入主消息历史
    text = "\n".join(str(getattr(m, "content", "")) for m in result.state.messages)
    assert "待处理通知" not in text


# ---------------------------------------------------------------- 更新 / 取消 / 列表


def test_update_steers_running_subagent(tmp_path):
    seen_update = []

    def responder(messages):
        role = role_of(messages)
        if role == "researcher":
            for message in messages:
                content = str(getattr(message, "content", ""))
                if "补充：只看 README" in content and last_role(messages) == "tool":
                    seen_update.append(content)
                    return AIMessage(content="已按更新执行")
            if last_role(messages) == "tool":
                return AIMessage(content="未收到更新")
            return ai_tool("read_file", {"file_path": "a.txt"}, call_id="c-steer")
        return AIMessage(content="ok")

    (tmp_path / "a.txt").write_text("x\n", encoding="utf-8")
    model = RouterModel(responder=responder, delay=0.05)
    runtime = SubagentRuntime("s1", str(tmp_path))

    async def scenario():
        runtime.bind_model(model)
        message = runtime.delegate("researcher", "原始任务")
        assert "task_id" not in message or True
        task_id = runtime.records()[0]["task_id"]
        await asyncio.sleep(0.02)
        response = runtime.update(task_id, "补充：只看 README")
        assert response.startswith("已更新")
        await wait_until(lambda: runtime.records()[0]["status"] == "completed")
        return task_id

    task_id = asyncio.run(scenario())
    record = runtime.records()[0]
    assert record["task_id"] == task_id
    assert record["status"] == "completed"
    assert record["result"]["summary"] == "已按更新执行"
    assert "[更新指令] 补充：只看 README" in record["goal"]
    assert seen_update


def test_cancel_running_subagent_stops_work(tmp_path):
    def responder(messages):
        role = role_of(messages)
        if role == "researcher":
            return AIMessage(content="很长的调研结论")
        return AIMessage(content="ok")

    model = RouterModel(responder=responder, delay=1.0)
    runtime = SubagentRuntime("s1", str(tmp_path))

    async def scenario():
        runtime.bind_model(model)
        runtime.delegate("researcher", "慢任务")
        await wait_until(lambda: runtime.records() and runtime.records()[0]["status"] == "running")
        task_id = runtime.records()[0]["task_id"]
        response = runtime.cancel(task_id)
        assert response.startswith("已请求取消")
        await wait_until(lambda: runtime.records()[0]["status"] == "cancelled")
        return task_id

    task_id = asyncio.run(scenario())
    record = runtime.records()[0]
    assert record["task_id"] == task_id
    assert record["status"] == "cancelled"
    assert record["error"] == "已取消"
    notifications = runtime.take_notifications()
    assert any(task_id in n and "cancelled" in n for n in notifications)


def test_cancel_queued_delegation_and_invalid_transitions(tmp_path):
    runtime = SubagentRuntime("s1", str(tmp_path))
    # 未绑定 loop 时 delegate 会失败为 failed；先手动造一条 queued 记录验证 queued 取消
    from engine.subagents import _Delegation

    queued = _Delegation(
        task_id="q1", role="researcher", title="排队", goal="做", tools=["grep"], status="queued"
    )
    runtime._records["q1"] = queued
    assert runtime.cancel("q1").startswith("已请求取消")
    assert runtime.records()[0]["status"] == "cancelled"

    assert runtime.update("missing", "x").startswith("Error:")
    assert runtime.cancel("missing").startswith("Error:")
    # 终态不能更新/取消
    assert runtime.update("q1", "x").startswith("Error:")
    assert runtime.cancel("q1").startswith("Error:")


def test_list_delegations_shows_status_and_summary(tmp_path):
    def responder(messages):
        role = role_of(messages)
        if role == "researcher":
            return AIMessage(content="调研摘要内容")
        return AIMessage(content="ok")

    model = RouterModel(responder=responder)
    runtime = SubagentRuntime("s1", str(tmp_path))

    async def scenario():
        runtime.bind_model(model)
        runtime.delegate("researcher", "列出测试", title="列表演示")
        await wait_until(lambda: runtime.records()[0]["status"] == "completed")

    asyncio.run(scenario())
    listing = runtime.list_delegations()
    assert "completed" in listing and "researcher" in listing and "列表演示" in listing
    assert "调研摘要内容" in listing
    assert SubagentRuntime("empty", tmp_path).list_delegations() == "（当前没有子Agent任务）"


def test_unknown_role_and_failed_subagent_digest(tmp_path):
    def responder(messages):
        role = role_of(messages)
        if role == "verifier":
            raise RuntimeError("verifier boom")
        return AIMessage(content="ok")

    model = RouterModel(responder=responder)
    runtime = SubagentRuntime("s1", str(tmp_path))

    async def scenario():
        runtime.bind_model(model)
        runtime.delegate("verifier", "跑测试")
        await wait_until(lambda: runtime.records()[0]["status"] == "failed")

    asyncio.run(scenario())
    record = runtime.records()[0]
    assert record["status"] == "failed"
    assert "verifier boom" in record["error"]
    notifications = runtime.take_notifications()
    assert "failed" in notifications[0] and "verifier boom" in notifications[0]


# ---------------------------------------------------------------- 写串行化 / 只读并发


class _FakeTool:
    def __init__(self, name: str, sleep: float, tracker: dict):
        self.name = name
        self._sleep = sleep
        self._tracker = tracker

    def invoke(self, args):
        with self._tracker["lock"]:
            self._tracker["active"] += 1
            self._tracker["max"] = max(self._tracker["max"], self._tracker["active"])
            self._tracker["calls"].append(args)
        time.sleep(self._sleep)
        with self._tracker["lock"]:
            self._tracker["active"] -= 1
        return "done"


def test_write_tools_serialized_per_workspace(tmp_path, monkeypatch):
    tracker = {"lock": threading.Lock(), "active": 0, "max": 0, "calls": []}
    monkeypatch.setitem(__import__("tools").tools_map, "write_file", _FakeTool("write_file", 0.08, tracker))

    def responder(messages):
        role = role_of(messages)
        if role == "implementer":
            if last_role(messages) == "tool":
                return AIMessage(content="写完")
            goal = last_human_text(messages)
            return ai_tool("write_file", {"file_path": "f.txt", "content": goal}, call_id="c-w")
        return AIMessage(content="ok")

    model = RouterModel(responder=responder)
    runtime = SubagentRuntime("s1", str(tmp_path))

    async def scenario():
        runtime.bind_model(model)
        runtime.delegate("implementer", "任务一")
        runtime.delegate("implementer", "任务二")
        await wait_until(lambda: len(runtime.records()) == 2 and all(r["status"] == "completed" for r in runtime.records()))
        await asyncio.sleep(0.1)

    asyncio.run(scenario())
    assert len(tracker["calls"]) == 2
    assert tracker["max"] == 1, f"写工具应串行，实际最大并发 {tracker['max']}"


def test_read_only_tools_run_concurrently(tmp_path, monkeypatch):
    tracker = {"lock": threading.Lock(), "active": 0, "max": 0, "calls": []}
    monkeypatch.setitem(__import__("tools").tools_map, "read_file", _FakeTool("read_file", 0.1, tracker))

    def responder(messages):
        role = role_of(messages)
        if role == "researcher":
            if last_role(messages) == "tool":
                return AIMessage(content="读完")
            return ai_tool("read_file", {"file_path": "f.txt"}, call_id="c-r")
        return AIMessage(content="ok")

    model = RouterModel(responder=responder)
    runtime = SubagentRuntime("s1", str(tmp_path))

    async def scenario():
        runtime.bind_model(model)
        runtime.delegate("researcher", "读一")
        runtime.delegate("researcher", "读二")
        await wait_until(lambda: len(runtime.records()) == 2 and all(r["status"] == "completed" for r in runtime.records()))
        await asyncio.sleep(0.15)

    asyncio.run(scenario())
    assert len(tracker["calls"]) == 2
    assert tracker["max"] == 2, f"只读工具应可并发，实际最大并发 {tracker['max']}"


# ---------------------------------------------------------------- 持久化 / 恢复


def test_sync_persist_and_restore_interrupted(tmp_path):
    def responder(messages):
        role = role_of(messages)
        if role == "researcher":
            return AIMessage(content="已完成")
        return AIMessage(content="ok")

    model = RouterModel(responder=responder)
    runtime = SubagentRuntime("s1", str(tmp_path))

    async def scenario():
        runtime.bind_model(model)
        runtime.delegate("researcher", "任务")
        await wait_until(lambda: runtime.records()[0]["status"] == "completed")

    asyncio.run(scenario())
    state = new_session_state(tmp_path)
    synced = runtime.sync_into_state(state)
    assert len(synced.delegations) == 1
    restored_data = state_from_dict(state_to_dict(synced))
    assert restored_data.delegations[0]["status"] == "completed"
    assert restored_data.delegations[0]["result"]["summary"] == "已完成"

    # 运行中记录在 restore 时标记 failed/interrupted，且不启动任务
    running_state = SessionState(
        id="s2",
        workspace=str(tmp_path),
        delegations=[
            {
                "task_id": "t-run",
                "role": "implementer",
                "title": "进行中",
                "goal": "改代码",
                "tools": ["write_file"],
                "status": "running",
                "created_at": "",
                "updated_at": "",
                "result": None,
                "error": "",
            }
        ],
    )
    fresh = SubagentRuntime("s2", str(tmp_path))
    fresh.restore_from_state(running_state)
    records = fresh.records()
    assert records[0]["status"] == "failed"
    assert records[0]["error"] == "interrupted"


def test_subagent_compaction_uses_its_own_state(tmp_path, monkeypatch):
    import engine.window as window_mod

    monkeypatch.setattr(window_mod, "trigger_tokens", lambda: 1)
    monkeypatch.setattr(window_mod, "target_tokens", lambda: 1)
    (tmp_path / "a.txt").write_text("x\n", encoding="utf-8")
    summary_calls = []
    researcher_calls = {"count": 0}

    def responder(messages):
        role = role_of(messages)
        system = str(messages[0].content) if messages else ""
        if role == "researcher":
            researcher_calls["count"] += 1
            if researcher_calls["count"] == 1:
                return ai_tool("read_file", {"file_path": "a.txt"}, call_id="c1")
            if researcher_calls["count"] == 2:
                return ai_tool("read_file", {"file_path": "a.txt"}, call_id="c2")
            return AIMessage(content="最终结论")
        if "压缩成要点摘要" in system:
            summary_calls.append(system)
            return AIMessage(content="子Agent摘要")
        return AIMessage(content="ok")

    model = RouterModel(responder=responder)
    runtime = SubagentRuntime("s1", str(tmp_path))
    main_state = new_session_state(tmp_path)

    async def scenario():
        runtime.bind_model(model)
        runtime.delegate("researcher", "多步调研")
        await wait_until(lambda: runtime.records()[0]["status"] == "completed")

    asyncio.run(scenario())
    assert summary_calls, "子Agent上下文达到阈值时应压缩进自己的摘要"
    assert runtime.records()[0]["result"]["summary"] == "最终结论"
    # 主Agent的会话状态不受子Agent压缩影响
    assert main_state.summary == "" and main_state.messages == []


# ---------------------------------------------------------------- 同步/异步委派与通知队列


def test_sync_delegate_task_returns_digest_and_main_continues(tmp_path):
    main_calls = []

    def responder(messages):
        role = role_of(messages)
        if role == "main":
            main_calls.append(messages)
            if last_role(messages) == "tool":
                return AIMessage(content="根据子Agent结论完成")
            return ai_tool("delegate_task", {"role": "researcher", "goal": "查看 a.txt"}, call_id="c-sync")
        if role == "researcher":
            return AIMessage(content="子Agent摘要：alpha")
        return AIMessage(content="ok")

    model = RouterModel(responder=responder)
    runtime = SubagentRuntime("s1", str(tmp_path))
    state = new_session_state(tmp_path)

    async def scenario():
        result = await run_turn(state, "请调研", model, tmp_path, Hooks(), runtime=runtime)
        return result

    result = asyncio.run(scenario())
    assert result.error == "" and result.state.messages[-1].content == "根据子Agent结论完成"
    assert len(main_calls) == 2
    # 同步委派结果内联返回给主模型（工具结果包含 status/summary）
    tool_messages = [m for m in result.state.messages if getattr(m, "type", "") == "tool"]
    assert len(tool_messages) == 1
    assert "completed" in tool_messages[0].content and "子Agent摘要：alpha" in tool_messages[0].content
    assert len(runtime.records()) == 1
    record = runtime.records()[0]
    assert record["mode"] == "sync" and record["call_id"] == "c-sync"
    assert record["status"] == "completed"
    # 同步委派不进入通知队列
    assert runtime.pending_notifications_snapshot() == []
    assert runtime.take_notifications() == []


def test_sync_delegate_task_failure_returns_failed_digest(tmp_path):
    def responder(messages):
        role = role_of(messages)
        if role == "main":
            if last_role(messages) == "tool":
                return AIMessage(content="已处理失败")
            return ai_tool("delegate_task", {"role": "verifier", "goal": "跑测试"}, call_id="c-fail")
        if role == "verifier":
            raise RuntimeError("verifier boom")
        return AIMessage(content="ok")

    model = RouterModel(responder=responder)
    runtime = SubagentRuntime("s1", str(tmp_path))
    state = new_session_state(tmp_path)

    async def scenario():
        return await run_turn(state, "验证", model, tmp_path, Hooks(), runtime=runtime)

    result = asyncio.run(scenario())
    assert result.error == "" and result.state.messages[-1].content == "已处理失败"
    tool_message = [m for m in result.state.messages if getattr(m, "type", "") == "tool"][0]
    assert "failed" in tool_message.content and "verifier boom" in tool_message.content
    assert runtime.pending_notifications_snapshot() == []


def test_cancelling_activation_cancels_sync_child_and_approvals(tmp_path):
    cancelled_owners = []

    def responder(messages):
        role = role_of(messages)
        if role == "main":
            if last_role(messages) == "tool":
                return AIMessage(content="完成")
            return ai_tool("delegate_task", {"role": "researcher", "goal": "慢调研"}, call_id="c-cancel")
        if role == "researcher":
            return AIMessage(content="慢结论")
        return AIMessage(content="ok")

    model = RouterModel(responder=responder, delay=0.4)
    runtime = SubagentRuntime(
        "s1", str(tmp_path), cancel_approvals=lambda task_id: cancelled_owners.append(task_id)
    )
    state = new_session_state(tmp_path)
    cancel_event = threading.Event()
    events = []

    async def scenario():
        loop = asyncio.get_running_loop()
        loop.call_later(0.65, cancel_event.set)
        return await run_turn(
            state,
            "开始",
            model,
            tmp_path,
            Hooks(sink=events.append, cancel_event=cancel_event),
            runtime=runtime,
        )

    result = asyncio.run(scenario())
    assert result.cancelled is True
    assert result.state.messages == []
    records = runtime.records()
    assert records and records[0]["mode"] == "sync" and records[0]["status"] == "cancelled"
    assert records[0]["task_id"] in cancelled_owners
    assert runtime.pending_notifications_snapshot() == []
    assert any(type(e).__name__ == "TurnCancelledEvent" for e in events)


def test_notification_batch_ack_release_and_no_duplicate(tmp_path):
    def responder(messages):
        if role_of(messages) == "researcher":
            return AIMessage(content="异步结论")
        return AIMessage(content="ok")

    runtime = SubagentRuntime("s1", str(tmp_path))
    model = RouterModel(responder=responder)

    async def scenario():
        runtime.bind_model(model)
        runtime.delegate("researcher", "异步任务", call_id="c-async")
        await wait_until(lambda: runtime.records() and runtime.records()[0]["status"] == "completed")
        assert runtime.records()[0]["mode"] == "async"
        assert runtime.records()[0]["call_id"] == "c-async"

    asyncio.run(scenario())
    assert runtime.has_pending_notifications() is True
    assert len(runtime.pending_notifications_snapshot()) == 1

    first = runtime.take_notifications()
    assert len(first) == 1 and "异步结论" in first[0]
    # in-flight 期间不重复取出
    assert runtime.take_notifications() == []
    assert runtime.has_pending_notifications() is False
    # 未确认 -> 释放回队首
    runtime.release_notifications()
    assert runtime.has_pending_notifications() is True
    assert len(runtime.pending_notifications_snapshot()) == 1
    again = runtime.take_notifications()
    assert again == first
    runtime.ack_notifications()
    assert runtime.pending_notifications_snapshot() == []
    assert runtime.take_notifications() == []


def test_failed_model_call_keeps_notification_pending(tmp_path):
    runtime = SubagentRuntime("s1", str(tmp_path))

    async def prepare():
        runtime.bind_model(RouterModel(responder=lambda m: AIMessage(content="异步结论")))
        runtime.delegate("researcher", "异步任务")
        await wait_until(lambda: runtime.records() and runtime.records()[0]["status"] == "completed")

    asyncio.run(prepare())
    state = new_session_state(tmp_path)
    result = run_turn_sync(state, "会失败", FakeModel(fail_index=0), tmp_path, Hooks(), runtime=runtime)
    assert "fake failure" in result.error
    assert len(runtime.pending_notifications_snapshot()) == 1
    assert runtime.has_pending_notifications() is True


def test_cancelled_model_call_keeps_notification_pending(tmp_path):
    runtime = SubagentRuntime("s1", str(tmp_path))

    async def prepare():
        runtime.bind_model(RouterModel(responder=lambda m: AIMessage(content="异步结论")))
        runtime.delegate("researcher", "异步任务")
        await wait_until(lambda: runtime.records() and runtime.records()[0]["status"] == "completed")

    asyncio.run(prepare())
    state = new_session_state(tmp_path)
    cancel_event = threading.Event()

    def trigger():
        time.sleep(0.15)
        cancel_event.set()

    threading.Thread(target=trigger, daemon=True).start()
    model = FakeModel(responses=[AIMessage(content="慢回答")], delay=5.0)
    result = run_turn_sync(
        state, "新问题", model, tmp_path, Hooks(cancel_event=cancel_event), runtime=runtime
    )
    assert result.cancelled is True
    assert len(runtime.pending_notifications_snapshot()) == 1
    assert runtime.has_pending_notifications() is True


def test_pending_notifications_persist_and_restore(tmp_path):
    runtime = SubagentRuntime("s1", str(tmp_path))

    async def prepare():
        runtime.bind_model(RouterModel(responder=lambda m: AIMessage(content="待投递结论")))
        runtime.delegate("researcher", "异步任务")
        await wait_until(lambda: runtime.records() and runtime.records()[0]["status"] == "completed")

    asyncio.run(prepare())
    state = new_session_state(tmp_path)
    synced = runtime.sync_into_state(state)
    assert len(synced.pending_notifications) == 1
    restored_state = state_from_dict(state_to_dict(synced))
    assert restored_state.pending_notifications == synced.pending_notifications

    fresh = SubagentRuntime("s1", str(tmp_path))
    fresh.restore_from_state(restored_state)
    assert fresh.has_pending_notifications() is True
    notifications = fresh.take_notifications()
    assert len(notifications) == 1 and "待投递结论" in notifications[0]
    fresh.ack_notifications()
    assert fresh.sync_into_state(restored_state).pending_notifications == []


# ---------------------------------------------------------------- 进度遥测 / 时间线 / token 校准


def test_delegation_progress_steps_elapsed_and_estimated_tokens(tmp_path):
    from engine.events import DelegationFinished, DelegationProgress

    (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")
    events = []
    runtime = SubagentRuntime("s1", str(tmp_path), event_sink=events.append)

    def responder(messages):
        role = role_of(messages)
        if role == "researcher":
            if last_role(messages) == "tool":
                return AIMessage(content="调研结论摘要")
            return ai_tool("read_file", {"file_path": "a.txt"}, call_id="c-read-step")
        return AIMessage(content="ok")

    model = RouterModel(responder=responder, delay=0.02)

    async def scenario():
        runtime.bind_model(model)
        runtime.delegate("researcher", "读文件并总结", title="读文件")
        await wait_until(lambda: runtime.records() and runtime.records()[0]["status"] == "completed")

    asyncio.run(scenario())
    record = runtime.records()[0]
    assert record["elapsed_ms"] > 0
    assert record["tokens_estimated"] > 0
    assert record["tokens_final"] is False
    assert record["tokens_input"] == 0 and record["tokens_output"] == 0
    assert len(record["steps"]) == 1
    step = record["steps"][0]
    assert step["call_id"] == "c-read-step" and step["name"] == "read_file"
    assert step["status"] == "done" and step["ok"] is True and step["denied"] is False
    assert "file_path=a.txt" in step["args_summary"]

    progress = [e for e in events if isinstance(e, DelegationProgress)]
    assert progress, "运行期间应发出 DelegationProgress 事件"
    assert all(e.task_id == record["task_id"] and e.turn_id == record["task_id"] for e in progress)
    assert any(e.status == "running" and e.tokens_estimated > 0 for e in progress)
    assert any(e.elapsed_ms > 0 for e in progress)
    finished = [e for e in events if isinstance(e, DelegationFinished)][0]
    assert finished.elapsed_ms > 0 and finished.tokens_estimated == record["tokens_estimated"]
    assert finished.tokens_final is False
    # 重启/载入后时间线保留
    state = new_session_state(tmp_path)
    restored = state_from_dict(state_to_dict(runtime.sync_into_state(state)))
    assert restored.delegations[0]["steps"][0]["name"] == "read_file"
    assert restored.delegations[0]["elapsed_ms"] > 0


def test_delegation_token_calibration_from_usage_metadata(tmp_path):
    from langchain_core.messages import AIMessageChunk
    from langchain_core.outputs import ChatGenerationChunk

    class UsageModel(FakeModel):
        async def _astream(self, messages, stop=None, run_manager=None, **kwargs):
            self.calls.append(messages)
            yield ChatGenerationChunk(
                message=AIMessageChunk(
                    content="带用量的结论",
                    usage_metadata={"input_tokens": 7, "output_tokens": 3, "total_tokens": 10},
                    id="usage-1",
                )
            )

    runtime = SubagentRuntime("s1", str(tmp_path))

    async def scenario():
        runtime.bind_model(UsageModel())
        runtime.delegate("researcher", "任务")
        await wait_until(lambda: runtime.records() and runtime.records()[0]["status"] == "completed")

    asyncio.run(scenario())
    record = runtime.records()[0]
    assert record["tokens_final"] is True
    assert record["tokens_input"] == 7 and record["tokens_output"] == 3
    assert record["tokens_estimated"] > 0


def test_sync_delegation_progress_and_persisted_timeline(tmp_path):
    from engine.events import DelegationProgress

    (tmp_path / "a.txt").write_text("alpha\n", encoding="utf-8")
    events = []
    runtime = SubagentRuntime("s1", str(tmp_path), event_sink=events.append)

    def responder(messages):
        role = role_of(messages)
        if role == "main":
            if last_role(messages) == "tool":
                return AIMessage(content="完成")
            return ai_tool("delegate_task", {"role": "researcher", "goal": "读文件"}, call_id="c-sync-progress")
        if role == "researcher":
            if last_role(messages) == "tool":
                return AIMessage(content="同步结论")
            return ai_tool("read_file", {"file_path": "a.txt"}, call_id="c-sync-read")
        return AIMessage(content="ok")

    model = RouterModel(responder=responder)
    state = new_session_state(tmp_path)

    async def scenario():
        result = await run_turn(state, "调研", model, tmp_path, Hooks(), runtime=runtime)
        return result

    result = asyncio.run(scenario())
    assert result.error == ""
    record = runtime.records()[0]
    assert record["mode"] == "sync" and record["call_id"] == "c-sync-progress"
    assert record["steps"] and record["steps"][0]["name"] == "read_file"
    assert record["elapsed_ms"] >= 0 and record["tokens_estimated"] > 0
    sync_progress = [e for e in events if isinstance(e, DelegationProgress) and e.task_id == record["task_id"]]
    assert sync_progress, "同步委派也应发出进度事件"
    synced = runtime.sync_into_state(result.state)
    restored = state_from_dict(state_to_dict(synced))
    saved = restored.delegations[0]
    assert saved["steps"][0]["name"] == "read_file"
    assert saved["tokens_estimated"] == record["tokens_estimated"]
