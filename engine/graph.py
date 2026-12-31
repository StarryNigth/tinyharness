"""Agent 图工厂：每次运行闭包持有 model / workspace / hooks，不再有模块级全局 model。"""

import asyncio
import difflib
import json
import operator
import time
import uuid
from typing import Annotated, Literal, TypedDict

from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    AnyMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
    message_to_dict,
)
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.graph import END, START, StateGraph

from config.config import CONTEXT_SNAPSHOT_KEEP, DANGEROUS_TOOLS
from engine.context_store import maybe_offload_tool_output
from engine.events import (
    ApprovalRequest,
    ApprovalRequested,
    Decision,
    MaxTurnsReached,
    MessageComplete,
    RunHooks,
    Token,
    TodosUpdated,
    ToolFinished,
    ToolStarted,
    TurnCancelled,
    current_tool_call_id,
)
from engine.prompt import build_system_prompt
from engine.tokens import estimate_messages_tokens, estimate_tokens
from engine.window import compact
from engine.workspace import resolve, workspace_scope
from tools import (
    normalize_todos,
    run_bash_async,
    tools,
    tools_map,
)

DANGLING_TOOL_RESULT = "Error: 工具调用没有返回结果（由兜底校验补的占位响应）"
DENIED_TOOL_RESULT = "用户拒绝了该工具调用（{name}）。"
WRITE_TOOLS = {"bash", "write_file", "edit_file", "delete"}  # 子Agent 并发时需要按工作区串行化的工具

_TOOL_SCHEMA_TOKENS: int | None = None


def tool_schema_tokens() -> int:
    """bind_tools 的 schema 是每次请求的固定输入开销：估一次缓存起来（失败按 0 计）"""

    global _TOOL_SCHEMA_TOKENS
    if _TOOL_SCHEMA_TOKENS is None:
        try:
            payload = [convert_to_openai_tool(tool) for tool in tools]
            _TOOL_SCHEMA_TOKENS = estimate_tokens(json.dumps(payload, ensure_ascii=False, default=str))
        except Exception:
            _TOOL_SCHEMA_TOKENS = 0
    return _TOOL_SCHEMA_TOKENS


class TinyCoderState(TypedDict):
    messages: Annotated[list[AnyMessage], operator.add]
    llm_calls: int
    summary: str  # 被窗口挤掉的旧对话压缩成的摘要（每轮从调用方传进来，中途紧凑会更新它）
    summarized: int  # messages 开头有多少条已经移出窗口（连续前缀的长度），避免重复摘要
    summarized_ids: set[int]  # 已移出窗口的消息 id（含轮内裁剪丢掉的中间块），避免重复摘要
    todos: list[dict]  # 任务计划（write_todos 整体覆盖写入）：[{name, description, status}]
    context_snapshots: list[str]  # 压缩快照路径（相对工作区），最近的在后
    session_id: str  # 会话 id（只用于快照文件命名，不参与业务逻辑）
    openspec: str  # OpenSpec 上下文段落（每轮开头算一次；不是 OpenSpec 项目时为空串）
    max_turns: int  # 本次激活允许的最大模型调用轮数；0 = 不限制


def ensure_tool_pairs(messages: list[AnyMessage]) -> list[AnyMessage]:
    """发送请求前的兜底校验：保证每个 tool_call 都有配对的 ToolMessage 响应。

    - 带 tool_calls 的 AIMessage 原样保留，绝不改动 tool_calls 字段
    - 配对成功的 ToolMessage 保留；没有对应调用（或重复）的孤儿 ToolMessage 丢弃
    - 悬空的 tool_calls 在其配对位置补一条占位 ToolMessage，避免 API 因残缺配对报错
    """

    fixed: list[AnyMessage] = []
    pending: list[str] = []  # 当前 AIMessage 尚未收到结果的 tool_call id

    def flush_placeholders():
        for call_id in pending:
            fixed.append(ToolMessage(content=DANGLING_TOOL_RESULT, tool_call_id=call_id))
        pending.clear()

    for message in messages:
        tool_calls = getattr(message, "tool_calls", None) or []
        if tool_calls:
            flush_placeholders()
            fixed.append(message)
            pending.extend(tc.get("id") for tc in tool_calls if tc.get("id"))
        elif isinstance(message, ToolMessage):
            if message.tool_call_id in pending:
                pending.remove(message.tool_call_id)
                fixed.append(message)
            # 找不到对应调用的孤儿结果直接丢弃
        else:
            flush_placeholders()
            fixed.append(message)
    flush_placeholders()
    return fixed


def _chunk_text(chunk) -> str:
    content = getattr(chunk, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") in ("text", "text_delta"):
                parts.append(str(block.get("text", "")))
        return "".join(parts)
    return str(content or "")


def _finalize_reply(acc) -> AIMessage:
    """把流式累积的 AIMessageChunk 规整成普通 AIMessage"""
    if acc is None:
        return AIMessage(content="")
    if isinstance(acc, AIMessage) and not isinstance(acc, AIMessageChunk):
        return acc
    return AIMessage(
        content=acc.content,
        tool_calls=list(getattr(acc, "tool_calls", None) or []),
        additional_kwargs=dict(getattr(acc, "additional_kwargs", None) or {}),
        response_metadata=dict(getattr(acc, "response_metadata", None) or {}),
        id=getattr(acc, "id", None),
        usage_metadata=getattr(acc, "usage_metadata", None),
    )


def _unified_diff(old: str, new: str, path: str, max_chars: int = 4000) -> str:
    diff = "\n".join(
        difflib.unified_diff(
            old.splitlines(),
            new.splitlines(),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            lineterm="",
        )
    )
    if len(diff) > max_chars:
        return diff[:max_chars] + f"\n...（diff 过长，已截断，共 {len(diff)} 字符）"
    return diff


def make_preview(name: str, args: dict, workspace) -> str:
    """为审批弹窗生成变更预览（diff / 命令 / 目标路径）"""
    if name == "bash":
        return f"命令：\n{args.get('cmd', '')}\n\n工作区：{workspace}"
    if name == "edit_file":
        path = resolve(args.get("file_path", ""))
        old_str = str(args.get("old_str", ""))
        new_str = str(args.get("new_str", ""))
        lines = [f"文件：{path}", f"替换 old_str（{len(old_str)} 字符）-> new_str（{len(new_str)} 字符）"]
        try:
            current = path.read_text(encoding="utf-8", errors="replace")
            if old_str and old_str in current:
                updated = current.replace(old_str, new_str, -1 if args.get("replace_all") else 1)
                lines.append(_unified_diff(current, updated, str(args.get("file_path", ""))))
            else:
                lines.append(f"\n- {old_str}\n+ {new_str}\n\n（目标文本未在文件中找到，工具执行时会报错）")
        except OSError:
            lines.append(f"\n- {old_str}\n+ {new_str}")
        return "\n".join(lines)
    if name == "write_file":
        path = resolve(args.get("file_path", ""))
        content = str(args.get("content", ""))
        lines = [f"文件：{path}"]
        try:
            if path.exists():
                current = path.read_text(encoding="utf-8", errors="replace")
                lines.append(_unified_diff(current, content, str(args.get("file_path", ""))))
            else:
                lines.append(f"新建文件（{len(content)} 字符）")
                lines.append(content[:2000] + ("\n...（已截断）" if len(content) > 2000 else ""))
        except OSError:
            lines.append(f"覆盖写入（{len(content)} 字符）")
        return "\n".join(lines)
    if name == "delete":
        path = resolve(args.get("file_path", ""))
        kind = "递归删除目录" if args.get("recursive") else "删除"
        return f"操作：{kind}\n目标：{path}"
    return f"{name}\n{args}"


async def _wait_cancel(cancel_event) -> None:
    while not cancel_event.is_set():
        await asyncio.sleep(0.05)


async def _ask_approval(request: ApprovalRequest, hooks: RunHooks) -> Decision:
    """在工具调用线程/事件循环里等待用户审批，同时响应取消"""
    approve_task = asyncio.create_task(asyncio.to_thread(hooks.approve, request))
    cancel_task = asyncio.create_task(_wait_cancel(hooks.cancel_event))
    try:
        done, _ = await asyncio.wait({approve_task, cancel_task}, return_when=asyncio.FIRST_COMPLETED)
        if approve_task in done:
            decision = approve_task.result()
            return Decision(decision) if not isinstance(decision, Decision) else decision
        approve_task.cancel()
        raise TurnCancelled("cancelled while waiting for approval")
    finally:
        if not cancel_task.done():
            cancel_task.cancel()


def build_graph(model, workspace, hooks: RunHooks, *, tool_list=None, tool_map=None, prompt_builder=None):
    """构建本轮使用的 Agent 图；model / workspace / hooks / 工具集都通过闭包捕获

    - tool_list / tool_map 缺省用全局 tools / tools_map；子Agent 传入获授的子集
    - prompt_builder(summary, todos, workspace, snapshots) 缺省用 build_system_prompt
    """
    active_tools = tools if tool_list is None else tool_list
    active_map = tools_map if tool_map is None else tool_map
    model_with_tools = model.bind_tools(active_tools)

    async def llm_call(state: dict):
        """大模型决定是否调用工具（每次调用前先保证上下文不超阈值）"""

        steering = [HumanMessage(content=text) for text in (hooks.steer() if hooks.steer is not None else [])]
        with workspace_scope(workspace):
            todos = state.get("todos", [])
            snapshots = list(state.get("context_snapshots") or [])
            openspec_text = state.get("openspec", "") or ""

            def render_prompt(active_summary: str, active_snapshots: list[str], active_notices=()) -> str:
                if prompt_builder is not None:
                    text = prompt_builder(active_summary, todos, workspace, active_snapshots)
                else:
                    text = build_system_prompt(
                        active_summary, todos, workspace, active_snapshots, openspec=openspec_text
                    )
                if active_notices:
                    text += "\n\n待处理通知：\n" + "\n\n".join(active_notices)
                return text

            # 压缩判定传不含摘要/通知的基础 prompt：摘要单独作为 estimate_input_tokens 的一部分，避免重复计数
            base_prompt = render_prompt("", snapshots)
            summary, summarized, summarized_ids, context, new_snapshots = await compact(
                state["messages"],
                state.get("summary", ""),
                state.get("summarized", 0),
                state.get("summarized_ids", frozenset()),
                model=model,
                bus=hooks.bus,
                system_prompt=base_prompt,
                tool_schema_tokens=tool_schema_tokens(),
                session_id=state.get("session_id", ""),
                turn_id=hooks.bus.turn_id,
            )
            if new_snapshots:
                snapshots = (snapshots + new_snapshots)[-CONTEXT_SNAPSHOT_KEEP:]
            context = ensure_tool_pairs(context)  # 兜底：补悬空 tool_calls 的占位响应
            if steering:
                context = context + steering

        if hooks.cancel_event.is_set():
            raise TurnCancelled("cancelled before model call")

        # 通知在取消检查之后、真正发起模型调用之前取出；调用成功后才确认，失败/取消则释放回待投递队列
        notices: list[str] = []
        if hooks.notices is not None:
            notices = list(hooks.notices() or [])
        if notices:
            with workspace_scope(workspace):
                prompt_text = render_prompt(summary, snapshots, notices)
        else:
            with workspace_scope(workspace):
                prompt_text = render_prompt(summary, snapshots)
        prompt = [SystemMessage(content=prompt_text)] + context
        input_estimate = estimate_messages_tokens(prompt)

        message_id = uuid.uuid4().hex
        acc = None
        try:
            async for chunk in model_with_tools.astream(prompt):
                if hooks.cancel_event.is_set():
                    raise TurnCancelled("cancelled during model call")
                acc = chunk if acc is None else acc + chunk
                text = _chunk_text(chunk)
                if text:
                    hooks.partial.append(text)
                    hooks.bus.emit(Token, text=text, message_id=message_id)
            reply = _finalize_reply(acc)
            if notices and hooks.on_notices_delivered is not None:
                hooks.on_notices_delivered()
                notices = []
            if hooks.on_usage is not None:
                usage = getattr(reply, "usage_metadata", None)
                usage = usage if isinstance(usage, dict) else {}
                try:
                    usage_input = int(usage.get("input_tokens") or 0)
                    usage_output = int(usage.get("output_tokens") or 0)
                except (TypeError, ValueError):
                    usage_input = usage_output = 0
                output_estimate = estimate_tokens(_chunk_text(reply))
                try:
                    hooks.on_usage(input_estimate, output_estimate, usage_input, usage_output)
                except Exception:
                    pass
        except BaseException:
            if notices and hooks.on_notices_released is not None:
                hooks.on_notices_released()
            raise
        hooks.bus.emit(MessageComplete, message=message_to_dict(reply))
        return {
            "messages": [*steering, reply],
            "llm_calls": state.get("llm_calls", 0) + 1,
            "summary": summary,
            "summarized": summarized,
            "summarized_ids": summarized_ids,
            "context_snapshots": snapshots,
        }

    async def tool_node(state: dict):
        """执行工具调用：危险工具先审批，工具失败回传错误 ToolMessage"""

        result = []
        todos = None  # write_todos 成功时用它整体覆盖 state 里的计划
        with workspace_scope(workspace):
            for tool_call in state["messages"][-1].tool_calls:
                if hooks.cancel_event.is_set():
                    raise TurnCancelled("cancelled before tool call")

                name = tool_call.get("name", "")
                args = tool_call.get("args") or {}
                call_id = tool_call.get("id") or ""
                hooks.bus.emit(ToolStarted, call_id=call_id, name=name, args=args, task_id=hooks.task_id)

                if name not in active_map:
                    observation = f"Error: tool {name!r} is not available to this agent"
                    result.append(ToolMessage(content=observation, tool_call_id=call_id))
                    hooks.bus.emit(
                        ToolFinished,
                        call_id=call_id,
                        name=name,
                        content=observation,
                        elapsed_ms=0.0,
                        ok=False,
                        denied=False,
                        offloaded_path="",
                        full_output_tokens=0,
                        task_id=hooks.task_id,
                    )
                    continue

                denied = False
                if name in DANGEROUS_TOOLS and name not in hooks.always_allowed:
                    request = ApprovalRequest(
                        turn_id=hooks.bus.turn_id,
                        request_id=uuid.uuid4().hex,
                        name=name,
                        args=args,
                        preview=make_preview(name, args, workspace),
                        task_id=hooks.task_id,
                    )
                    auto_approved = False
                    if hooks.auto_approve is not None:
                        try:
                            auto_approved = bool(hooks.auto_approve(request))
                        except Exception:
                            auto_approved = False
                    if not auto_approved:
                        hooks.bus.emit(
                            ApprovalRequested,
                            request_id=request.request_id,
                            name=name,
                            args=args,
                            preview=request.preview,
                            task_id=hooks.task_id,
                        )
                        decision = await _ask_approval(request, hooks)
                        if decision == Decision.DENY:
                            denied = True
                        elif decision == Decision.ALWAYS_ALLOW:
                            hooks.always_allowed.add(name)
                        elif decision == Decision.CANCELLED:
                            raise TurnCancelled("cancelled during approval")

                start = time.perf_counter()
                ok = True
                offloaded_path = ""
                full_tokens = 0
                if denied:
                    observation = DENIED_TOOL_RESULT.format(name=name)
                    ok = False
                else:
                    async def _invoke_tool():
                        if name == "bash":
                            return await run_bash_async(args.get("cmd", ""), hooks.cancel_event)
                        tool = active_map[name]
                        if getattr(tool, "coroutine", None) is not None:
                            return await tool.ainvoke(args)
                        return await asyncio.to_thread(tool.invoke, args)

                    call_token = current_tool_call_id.set(call_id)
                    try:
                        if hooks.write_lock is not None and name in WRITE_TOOLS:
                            async with hooks.write_lock:
                                observation = await _invoke_tool()
                        else:
                            observation = await _invoke_tool()
                    except TurnCancelled:
                        raise
                    except Exception as e:
                        # 工具执行失败也必须回传一条 ToolMessage，否则会留下悬空的 tool_call
                        observation = f"Error: tool {name!r} failed: {type(e).__name__}: {e}"
                        ok = False
                    else:
                        if name == "write_todos":
                            # 校验通过才覆盖，校验失败时保留原计划（与工具返回的 Error 一致）
                            normalized, error = normalize_todos(args.get("todos"))
                            if not error:
                                todos = normalized
                        if isinstance(observation, str) and observation.startswith("Error:"):
                            ok = False
                    finally:
                        current_tool_call_id.reset(call_token)
                # 输出过大就落盘：上下文里只留路径 + 概述 + 前几行，原文留在工作区可查。
                # 放在 ok 判定之后（成功/失败/被拒绝三条路径都走这里），
                # 否则超长的错误输出被包成摘要后不再以 "Error:" 开头，会被误判成成功
                observation, offloaded_path, full_tokens = maybe_offload_tool_output(
                    name, args, observation, call_id
                )
                elapsed_ms = (time.perf_counter() - start) * 1000

                result.append(ToolMessage(content=str(observation), tool_call_id=call_id))
                hooks.bus.emit(
                    ToolFinished,
                    call_id=call_id,
                    name=name,
                    content=str(observation),
                    elapsed_ms=elapsed_ms,
                    ok=ok,
                    denied=denied,
                    offloaded_path=offloaded_path,
                    full_output_tokens=full_tokens,
                    task_id=hooks.task_id,
                )

        update: dict = {"messages": result}
        if todos is not None:
            update["todos"] = todos
            hooks.bus.emit(TodosUpdated, todos=todos)
        limit = int(state.get("max_turns") or 0)
        llm_calls = int(state.get("llm_calls") or 0)
        if limit > 0 and llm_calls >= limit:
            # 工具结果已回传（消息配对完整），此时结束激活并发出可见提示
            hooks.bus.emit(MaxTurnsReached, limit=limit, llm_calls=llm_calls)
        return update

    def should_continue(state: TinyCoderState) -> Literal["tool_node", END]:
        """根据大模型是否有工具调用决定 Agent 是继续运行还是结束"""

        last_message = state["messages"][-1]
        if last_message.tool_calls:
            return "tool_node"
        return END

    def after_tools(state: TinyCoderState) -> Literal["llm_call", END]:
        """工具执行完后的路由：到达 max_turns 就结束本次激活，不再发起下一次模型调用"""
        limit = int(state.get("max_turns") or 0)
        if limit > 0 and int(state.get("llm_calls") or 0) >= limit:
            return END
        return "llm_call"

    builder = StateGraph(TinyCoderState)
    builder.add_node("llm_call", llm_call)
    builder.add_node("tool_node", tool_node)
    builder.add_edge(START, "llm_call")
    builder.add_conditional_edges("llm_call", should_continue, {"tool_node": "tool_node", END: END})
    builder.add_conditional_edges("tool_node", after_tools, {"llm_call": "llm_call", END: END})
    return builder.compile()
