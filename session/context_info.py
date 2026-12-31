"""上下文占用估算：与压缩触发同口径，每个组成部分只计一次（供界面/会话状态展示复用）。

不依赖 GUI 框架，可单独测试。
"""

from integrations import openspec
from engine import window as window_mod
from engine.graph import tool_schema_tokens
from engine.prompt import build_system_prompt
from engine.tokens import estimate_input_tokens, estimate_tokens
from engine.workspace import workspace_scope


def context_usage(state, workspace=None) -> dict:
    """估算当前会话的输入占用（基础 system prompt + 摘要 + 工具 schema + 窗口消息）"""

    todos = list(getattr(state, "todos", None) or [])
    snapshots = list(getattr(state, "context_snapshots", None) or [])
    summary = getattr(state, "summary", "") or ""
    messages = list(getattr(state, "messages", None) or [])

    base_prompt = ""
    if workspace:
        try:
            with workspace_scope(workspace):
                # 与 run_turn 同口径：OpenSpec 段落也算进 system prompt（render_context 有 TTL 缓存）
                openspec_text = openspec.render_context(workspace)
                base_prompt = build_system_prompt("", todos, workspace, snapshots, openspec=openspec_text)
        except Exception:
            base_prompt = ""

    used = estimate_input_tokens(
        system_prompt=base_prompt,
        tool_schema_tokens=tool_schema_tokens(),
        summary=summary,
        messages=messages,
    )
    window = window_mod.MAX_INPUT_TOKENS
    return {
        "used_tokens": used,
        "window_tokens": window,
        "percent": (used / window * 100) if window else 0.0,
        "trigger_tokens": window_mod.trigger_tokens(),
        "trigger_ratio": window_mod.CONTEXT_TRIGGER_RATIO,
        "message_count": len(messages),
        "summary_tokens": estimate_tokens(summary),
        "snapshots": snapshots,
    }
