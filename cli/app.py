"""tinycoder 终端入口：Agent 引擎在 engine/，工具在 tools/，配置在 config/config.py。

运行方式：`python -m cli`。主 Agent 负责规划/委派/与用户交流；每个会话由一个持久
SessionLoop 驱动：用户输入进入 FIFO 队列，异步子 Agent 完成通知会自动唤醒主循环并
打印主 Agent 的汇总回复；输入在激活运行期间仍可继续排队。
"""

import asyncio
import pathlib
import sys

from langchain_core.messages import ToolMessage, messages_from_dict

from config.config import CONTEXT_TRIGGER_RATIO, ENABLE_SUMMARY, MAX_INPUT_TOKENS, MEMORY_FILE
from config.settings import MissingCredentialsError, build_model, resolve_settings
from engine.events import (
    CompactionNotice,
    Decision,
    DelegationCreated,
    DelegationFinished,
    DelegationUpdated,
    Hooks,
    MaxTurnsReached,
    MessageComplete,
    SummaryFailed,
    ToolFinished,
)
from engine.loop import Activation, SessionLoop
from engine.runner import run_turn
from engine.serialization import new_session_state
from engine.subagents import SubagentRuntime
from engine.tokens import estimate_tokens
from engine.window import total_tokens
from engine.workspace import workspace_scope
from integrations import openspec
from tools import load_memory, render_todos

COMMAND_HELP = {
    "/help": "显示这份帮助（别名 /h、/?）",
    "/memory": f"查看长期记忆库全文（{MEMORY_FILE}）",
    "/summary": "查看被挤出窗口的旧对话摘要",
    "/todos": "查看当前任务计划（write_todos 维护的待办清单）",
    "/history": "查看会话窗口规模（消息条数、估算 tokens、占窗口百分比、摘要长度）",
    "/openspec": "查看 OpenSpec 状态（根目录、活动变更、规格、校验结果）",
    "/clear": "清空会话窗口、摘要与任务计划（记忆库保持不变）",
    "/exit": "退出（同 /quit）",
}


def print_help():
    width = max(len(c) for c in COMMAND_HELP)
    print("可用命令：")
    for command, desc in COMMAND_HELP.items():
        print(f"  {command.ljust(width)}  {desc}")
    print("直接输入内容即与助手对话（回车提交，Ctrl+C / Ctrl+D 退出）。")


def format_delegation_notice(event) -> str | None:
    """把委派生命周期事件格式化成终端提示文本（非委派事件返回 None）"""
    if isinstance(event, DelegationCreated):
        tools = ",".join(event.tools) or "无"
        return f"[子Agent] 已创建 {event.task_id}（{event.role}｜{event.title or '（无标题）'}）工具：{tools}"
    if isinstance(event, DelegationUpdated):
        if event.instructions:
            return (
                f"[子Agent] 更新 {event.task_id}（{event.role}｜{event.title or '（无标题）'}）"
                f"状态：{event.status}，指令：{event.instructions}"
            )
        return f"[子Agent] {event.task_id}（{event.role}｜{event.title or '（无标题）'}）状态：{event.status}"
    if isinstance(event, DelegationFinished):
        extra = f"，错误：{event.error}" if event.error else ""
        return (
            f"[子Agent] 完成 {event.task_id}（{event.role}｜{event.title or '（无标题）'}）"
            f"状态：{event.status}{extra}"
        )
    return None


def print_delegation_event(event) -> None:
    """委派运行时的事件回调：只打印生命周期提示，屏蔽子Agent内部 token/工具刷屏"""
    notice = format_delegation_notice(event)
    if notice:
        print(notice)


class TerminalPrinter:
    """把引擎事件映射回终端输出（与原 REPL 的打印保持一致）"""

    def __init__(self):
        self.messages = []

    def __call__(self, event):
        if isinstance(event, MessageComplete):
            self.messages.append(messages_from_dict([event.message])[0])
        elif isinstance(event, ToolFinished):
            self.messages.append(ToolMessage(content=event.content, tool_call_id=event.call_id))
            if event.offloaded_path:
                print(f"({event.name} 输出约 {event.full_output_tokens:,} tokens，已落盘：{event.offloaded_path})")
        elif isinstance(event, CompactionNotice):
            tail = f"，原文快照：{event.snapshot_path}" if event.snapshot_path else ""
            if event.summary_enabled:
                print(
                    f"(上下文占用约 {event.tokens_before:,} tokens：{event.summarized_count} 条旧消息已压缩进摘要{tail})"
                )
            else:
                print(
                    f"(上下文占用约 {event.tokens_before:,} tokens：{event.dropped_count} 条旧消息已丢弃，"
                    f"摘要功能已关闭{tail})"
                )
        elif isinstance(event, SummaryFailed):
            print(f"(摘要失败，沿用原摘要继续：{event.error})")
        elif isinstance(event, MaxTurnsReached):
            print(
                f"(本次激活已达到最大模型调用次数 {event.limit} 轮，已停止；"
                "会话循环仍在等待下一条消息或通知)"
            )


async def _read_line(prompt: str = "> ") -> str:
    """在线程里阻塞读取一行输入，让事件循环继续驱动主循环激活与后台子Agent"""
    return await asyncio.to_thread(input, prompt)


async def main_async(*, model=None, workspace=None, state=None, settings=None) -> None:
    settings = settings if settings is not None else resolve_settings()
    if model is None:
        try:
            model = build_model(settings)
        except MissingCredentialsError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)

    ws = workspace if workspace is not None else pathlib.Path.cwd()
    holder = {"state": state if state is not None else new_session_state(ws)}
    runtime = SubagentRuntime(
        holder["state"].id,
        ws,
        approve=lambda request: Decision.ALLOW,
        event_sink=print_delegation_event,
    )
    runtime.set_loop(asyncio.get_running_loop())
    api_key = str(getattr(settings, "api_key", "") or "")

    def sanitize(message: str) -> str:
        if api_key:
            return str(message).replace(api_key, "***")
        return str(message)

    async def run_activation(activation: Activation) -> None:
        printer = TerminalPrinter()
        hooks = Hooks(
            sink=printer,
            approve=lambda request: Decision.ALLOW,
            cancel_event=activation.cancel_event,
            sanitize=sanitize,
        )
        result = await run_turn(
            holder["state"],
            activation.user_text,
            model,
            ws,
            hooks,
            runtime=runtime,
        )
        holder["state"] = runtime.sync_into_state(result.state)
        if result.error:
            print(f"Error: {result.error}")
            return
        if result.cancelled:
            if result.partial:
                print(result.partial)
            return
        for message in printer.messages:
            message.pretty_print()

    session_loop = SessionLoop(
        holder["state"].id,
        runtime,
        run_activation,
        emit_event=lambda event: None,
    )

    def handle_command(command: str) -> None:
        if command in ("/help", "/h", "/?"):
            print_help()
            return
        if command == "/clear":
            session_loop.cancel_current()
            runtime.cancel_all()
            state_obj = holder["state"]
            state_obj.messages.clear()
            state_obj.summary = ""
            state_obj.todos = []
            state_obj.context_snapshots.clear()
            state_obj.delegations = []
            state_obj.pending_notifications = []
            runtime.clear_pending_notifications()
            print("(会话窗口、摘要、任务计划与委派记录已清空，记忆库保持不变)")
            return
        if command == "/openspec":
            print(openspec.render_overview(ws))
            return
        if command == "/todos":
            print(render_todos(holder["state"].todos))
            return
        if command == "/memory":
            with workspace_scope(ws):
                print(load_memory() or f"（{MEMORY_FILE} 为空，可用 remember 记录）")
            return
        if command == "/summary":
            if not ENABLE_SUMMARY:
                print("（摘要功能已关闭：ENABLE_SUMMARY = False，窗口外的旧消息直接丢弃）")
                return
            print(holder["state"].summary or "（暂无摘要）")
            return
        if command == "/history":
            state_obj = holder["state"]
            used = total_tokens(state_obj.messages)
            percent = used / MAX_INPUT_TOKENS * 100 if MAX_INPUT_TOKENS else 0.0
            print(
                f"(会话窗口：{len(state_obj.messages)} 条消息，约 {used:,} tokens，"
                f"占 {MAX_INPUT_TOKENS:,} 窗口的 {percent:.1f}%（{CONTEXT_TRIGGER_RATIO:.0%} 触发压缩），"
                f"摘要 {estimate_tokens(state_obj.summary):,} tokens)"
            )
            if state_obj.context_snapshots:
                print(f"(最近原文快照：{state_obj.context_snapshots[-1]})")
            return
        print(f"未知命令：{command}（输入 /help 查看可用命令）")

    session_loop.start()

    async def reader() -> None:
        try:
            while True:
                try:
                    query = await _read_line("> ")
                except (EOFError, KeyboardInterrupt):
                    print()
                    break
                command = query.strip()
                if command in ("/exit", "/quit"):
                    break
                if command.startswith("/"):
                    handle_command(command)
                    continue
                if not command:
                    continue
                session_loop.submit_user_message(query)
        finally:
            await session_loop.close()

    reader_task = asyncio.create_task(reader())
    try:
        await reader_task
    finally:
        await session_loop.close()
        runtime.close()


def main():
    asyncio.run(main_async())


if __name__ == "__main__":
    main()
