"""轮次运行器：把一次用户输入驱动成 Agent 图的一轮执行。

负责：事件总线、流式/取消、异常回滚、轮末折叠与最终 SessionState。
"""

import asyncio
import threading
import uuid
from dataclasses import replace
from datetime import datetime, timezone

from langchain_core.messages import HumanMessage

from integrations import openspec
from config.config import CONTEXT_SNAPSHOT_KEEP, MAX_ACTIVATION_TURNS
from engine.events import (
    ErrorEvent,
    EventBus,
    Hooks,
    RunHooks,
    TurnCancelled,
    TurnCancelledEvent,
    TurnCompleted,
)
from engine.graph import build_graph, tool_schema_tokens
from engine.prompt import build_system_prompt
from engine.state import SessionState, TurnResult
from engine.window import fold_after_turn
from engine.workspace import workspace_scope


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def openspec_context(workspace) -> str:
    """每轮开头算一次 OpenSpec 上下文段落：CLI 缺失 / 不是 OpenSpec 项目 / 出错都返回空串"""
    try:
        with workspace_scope(workspace):
            return openspec.render_context(workspace)
    except Exception:
        return ""


async def _cancel_watcher(cancel_event: threading.Event, task: asyncio.Task) -> None:
    while not cancel_event.is_set():
        await asyncio.sleep(0.05)
    task.cancel()


async def run_turn(
    state: SessionState,
    user_text: str | None,
    model,
    workspace,
    hooks: Hooks | None = None,
    *,
    runtime=None,
    tools=None,
    tools_map=None,
    turn_id: str | None = None,
    bus=None,
    task_id: str = "",
    prompt_builder=None,
    write_lock=None,
    steer=None,
    notices=None,
    ack_notices=None,
    release_notices=None,
    max_turns: int | None = None,
) -> TurnResult:
    """运行一轮对话（或一次激活），返回 TurnResult（最终状态 + cancelled/error/partial）。

    - user_text 为 None 时是恢复/通知激活：不追加 HumanMessage，直接从已有历史继续
    - 成功：轮末折叠后得到新的历史窗口与摘要，发出 turn_completed
    - 取消：回滚本轮用户输入，发出 turn_cancelled，partial 携带已流式输出的文本
    - 异常：回滚本轮用户输入，发出 error
    - runtime：主 Agent 的委派运行时；传入时主工具集为编排工具（write_todos/remember/委派管理）
    - 子 Agent 调用时传入 tools/tools_map/prompt_builder/write_lock/turn_id/task_id/steer，不传 runtime
    - max_turns：本次激活的最大模型调用轮数（缺省用 MAX_ACTIVATION_TURNS；0 = 不限制）
    """

    hooks = hooks or Hooks()
    if runtime is not None:
        if hasattr(runtime, "bind_model"):
            runtime.bind_model(model)
        if tools is None:
            tools = runtime.main_tools()
        if notices is None:
            notices = runtime.take_notifications
            if ack_notices is None:
                ack_notices = runtime.ack_notifications
            if release_notices is None:
                release_notices = runtime.release_notifications
    resolved_map = tools_map
    if resolved_map is None and tools is not None:
        resolved_map = {tool.name: tool for tool in tools}

    turn_id = turn_id or uuid.uuid4().hex
    bus = bus or EventBus(turn_id, hooks.sink)
    cancel_event = hooks.cancel_event or threading.Event()
    running = RunHooks(
        bus=bus,
        approve=hooks.approve,
        cancel_event=cancel_event,
        auto_approve=hooks.auto_approve,
        task_id=task_id,
        write_lock=write_lock,
        steer=steer,
        notices=notices,
        on_notices_delivered=ack_notices,
        on_notices_released=release_notices,
        on_usage=hooks.on_usage,
    )

    if prompt_builder is None:
        # 每轮只算一次（render_context 内部有 TTL 缓存）：llm_call 每次请求都重建 prompt，不能在那儿调 CLI
        openspec_text = openspec_context(workspace)
        orchestrator = runtime is not None

        def prompt_builder(summary_text, todo_items, ws, snapshot_items):
            return build_system_prompt(
                summary_text,
                todo_items,
                ws,
                snapshot_items,
                openspec=openspec_text,
                orchestrator=orchestrator,
            )
    else:
        openspec_text = ""

    graph = build_graph(model, workspace, running, tool_list=tools, tool_map=resolved_map, prompt_builder=prompt_builder)

    orig_messages = list(state.messages)
    base_messages = orig_messages + ([HumanMessage(content=user_text)] if user_text is not None else [])
    summary = state.summary
    todos = list(state.todos)
    snapshots = list(state.context_snapshots)
    resolved_max_turns = MAX_ACTIVATION_TURNS if max_turns is None else int(max_turns or 0)
    initial = {
        "messages": base_messages,
        "llm_calls": 0,
        "summary": summary,
        "summarized": 0,
        "summarized_ids": frozenset(),
        "todos": todos,
        "context_snapshots": snapshots,
        "session_id": state.id,
        "openspec": openspec_text,
        "max_turns": resolved_max_turns,
    }

    new_messages: list = []
    summarized = 0
    summarized_ids: frozenset = frozenset()

    async def consume():
        nonlocal summary, todos, summarized, summarized_ids, snapshots
        async for update in graph.astream(initial, stream_mode="updates"):
            for _node, payload in update.items():
                if not payload:
                    continue
                for message in payload.get("messages", []) or []:
                    new_messages.append(message)
                if "todos" in payload:
                    todos = payload["todos"]
                if "summary" in payload:
                    summary = payload["summary"]
                if "summarized" in payload:
                    summarized = payload["summarized"]
                if "summarized_ids" in payload:
                    summarized_ids = payload["summarized_ids"]
                if "context_snapshots" in payload:
                    snapshots = list(payload["context_snapshots"])

    runner_task = asyncio.create_task(consume())
    watcher = asyncio.create_task(_cancel_watcher(cancel_event, runner_task))

    try:
        try:
            await runner_task
        finally:
            if not runner_task.done():
                runner_task.cancel()
            if not watcher.done():
                watcher.cancel()
            try:
                await runner_task
            except BaseException:
                pass

        final_messages = base_messages + new_messages
        # 轮末折叠同样按「窗口占用 80%」判定，压缩前会把原文快照落盘
        with workspace_scope(workspace):
            base_system_prompt = prompt_builder("", todos, workspace, snapshots)
        history, summary, new_snapshots = await fold_after_turn(
            final_messages,
            summary,
            summarized,
            summarized_ids,
            model=model,
            bus=bus,
            system_prompt=base_system_prompt,
            tool_schema_tokens=tool_schema_tokens(),
            session_id=state.id,
            turn_id=turn_id,
        )
        if new_snapshots:
            snapshots = (snapshots + new_snapshots)[-CONTEXT_SNAPSHOT_KEEP:]
        now = _now()
        final_state = replace(
            state,
            title=state.title,
            workspace=str(workspace),
            created_at=state.created_at or now,
            updated_at=now,
            messages=history,
            summary=summary,
            todos=todos,
            context_snapshots=snapshots,
        )
        bus.emit(TurnCompleted, state=final_state)
        return TurnResult(state=final_state)
    except (asyncio.CancelledError, TurnCancelled) as e:
        reason = str(e) or "cancelled"
        rolled = replace(state, messages=orig_messages)
        bus.emit(TurnCancelledEvent, state=rolled, reason=reason)
        if isinstance(e, asyncio.CancelledError):
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                # 外部任务取消（如会话切换/关闭主循环）：继续向上传播，避免吞掉 CancelledError
                raise
        return TurnResult(state=rolled, cancelled=True, partial="".join(running.partial))
    except Exception as e:
        message = str(e) or type(e).__name__
        if hooks.sanitize is not None:
            message = hooks.sanitize(message)
        bus.emit(ErrorEvent, message=message)
        rolled = replace(state, messages=orig_messages)
        return TurnResult(state=rolled, error=message)


def run_turn_sync(
    state: SessionState,
    user_text: str,
    model,
    workspace,
    hooks: Hooks | None = None,
    **kwargs,
) -> TurnResult:
    """同步封装（终端 REPL / 测试使用）"""
    return asyncio.run(run_turn(state, user_text, model, workspace, hooks, **kwargs))
