"""上下文产物落盘：超限工具输出（context/tools_context/）与压缩前原文快照（context/llm_context/）。

两个入口：
- ``maybe_offload_tool_output()``：工具输出超过 TOOL_OUTPUT_TOKEN_LIMIT（20000 tokens）时写盘，
  上下文里只留「路径 + 一句概述 + 前 10 行」，模型需要全文时用 read_file 按路径分段读。
- ``dump_llm_context()``：上下文占用到窗口 80% 触发压缩时，把这次被移出窗口的消息原文
  写成 Markdown 快照，路径进事件 / system prompt / 面板，确保「压缩 ≠ 丢信息」。

目录都相对当前工作区（engine/workspace.py 的 get_workspace()），所以按工作区隔离。
写盘失败不抛异常：宁可降级返回文本，也不能中断 Agent 循环。
"""

import json
import pathlib
from datetime import datetime, timezone

from langchain_core.messages import ToolMessage

from config.config import (
    TOOL_OUTPUT_HARD_MAX_CHARS,
    TOOL_OUTPUT_PREVIEW_LINE_CHARS,
    TOOL_OUTPUT_PREVIEW_LINES,
    TOOL_OUTPUT_TOKEN_LIMIT,
)
from engine.tokens import estimate_messages_tokens, estimate_tool_output_tokens
from engine.workspace import get_workspace, llm_context_dir, tools_context_dir

PREVIEW_LINE_SEP = "|"


def _clip(text: str, limit: int) -> str:
    one_line = " ".join(str(text).split())
    return one_line if len(one_line) <= limit else one_line[:limit] + "..."


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _unique_path(directory: pathlib.Path, stem: str, suffix: str) -> pathlib.Path:
    """同名文件已存在时追加 -2、-3……，避免同一秒内两次落盘互相覆盖"""
    target = directory / f"{stem}{suffix}"
    index = 2
    while target.exists():
        target = directory / f"{stem}-{index}{suffix}"
        index += 1
    return target


def _relative(path: pathlib.Path) -> str:
    """相对工作区的 POSIX 路径（模型直接喂给 read_file 就能读）"""
    try:
        return path.relative_to(get_workspace()).as_posix()
    except ValueError:
        return path.as_posix()


def _arg_brief(args, limit: int = 80) -> str:
    """把工具参数压成一行，用于概述"""
    if not isinstance(args, dict) or not args:
        return ""
    parts = []
    for key, value in args.items():
        parts.append(f"{key}={_clip(value, 60) if not isinstance(value, (dict, list)) else _clip(json.dumps(value, ensure_ascii=False, default=str), 60)}")
    return _clip(" ".join(parts), limit)


# ---------------------------------------------------------------- 需求二：工具输出落盘


def summarize_tool_output(name: str, args, text: str, tokens: int) -> str:
    """一句概述（确定性模板，不调模型）：工具名 + 关键参数 + 规模 + 首行/末行"""

    lines = text.splitlines()
    head = _clip(lines[0], 80) if lines else ""
    tail = _clip(lines[-1], 80) if len(lines) > 1 else ""
    brief = _arg_brief(args)
    subject = f"{name} {brief}".strip()
    parts = [f"{subject} 输出 {len(lines)} 行（约 {tokens:,} tokens）"]
    if head:
        parts.append(f"首行「{head}」")
    if tail:
        parts.append(f"末行「{tail}」")
    return "，".join(parts) + "。"


def render_offloaded_output(rel_path: str, name: str, args, text: str, tokens: int) -> str:
    """落盘后回给模型的 ToolMessage 内容：路径 + 一句概述 + 前 10 行 + 读取提示"""

    lines = text.splitlines()
    preview = lines[:TOOL_OUTPUT_PREVIEW_LINES]

    out = [
        f"[工具输出过大，已落盘] 约 {tokens:,} tokens / {len(lines)} 行",
        f"路径：{rel_path}",
        f"概述：{summarize_tool_output(name, args, text, tokens)}",
        f"前 {len(preview)} 行：",
    ]
    for index, line in enumerate(preview, 1):
        out.append(f"{index}{PREVIEW_LINE_SEP} {_clip(line, TOOL_OUTPUT_PREVIEW_LINE_CHARS)}")
    if len(lines) > len(preview):
        out.append(f"...（还有 {len(lines) - len(preview)} 行未展示）")
    out.append(
        f'需要完整内容时用 read_file(file_path="{rel_path}", offset=1, limit=300) 分段读取。'
    )
    return "\n".join(out)


def _capped_body(text: str) -> tuple[str, bool]:
    """落盘前的绝对字符上限：防止失控命令把内存/磁盘打爆"""
    if len(text) <= TOOL_OUTPUT_HARD_MAX_CHARS:
        return text, False
    return text[:TOOL_OUTPUT_HARD_MAX_CHARS], True


def _offload_header(name: str, args, tokens: int, lines: int, truncated: bool) -> str:
    stamp = datetime.now(timezone.utc).isoformat()
    return (
        "# tinycoder 工具输出落盘（原文）\n"
        f"# 工具：{name}\n"
        f"# 参数：{_arg_brief(args) or '（无）'}\n"
        f"# 时间：{stamp}\n"
        f"# 规模：约 {tokens:,} tokens / {lines} 行\n"
        f"# 原始输出{'已按 TOOL_OUTPUT_HARD_MAX_CHARS 截断' if truncated else '完整保留'}\n"
        "\n"
    )


def maybe_offload_tool_output(name: str, args, text, call_id: str = "") -> tuple[str, str, int]:
    """工具输出超限就落盘。

    返回 (回给模型的 ToolMessage 内容, 落盘文件相对路径或 "", 原始输出估算 tokens)。
    没超限时原样返回 (原文, "", tokens)，行为与落盘功能引入前一致。
    """

    raw = text if isinstance(text, str) else str(text)
    tokens = estimate_tool_output_tokens(raw)
    if tokens <= TOOL_OUTPUT_TOKEN_LIMIT:
        return raw, "", tokens

    body, truncated = _capped_body(raw)
    lines = raw.count("\n") + 1 if raw else 0
    stem = f"{name}_{_stamp()}_{(call_id or 'nocall')[:8]}"
    target = _unique_path(tools_context_dir(), stem, ".txt")

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            _offload_header(name, args, tokens, lines, truncated) + body,
            encoding="utf-8",
            newline="\n",
        )
    except OSError as e:  # 落盘失败也不能把原文塞回上下文，否则必然撑爆窗口
        preview = render_offloaded_output("(落盘失败)", name, args, raw, tokens)
        return (
            f"Error: 工具输出过大（约 {tokens:,} tokens）且落盘失败：{type(e).__name__}: {e}\n{preview}",
            "",
            tokens,
        )

    rel = _relative(target)
    return render_offloaded_output(rel, name, args, raw, tokens), rel, tokens


# ---------------------------------------------------------------- 需求三：压缩前原文快照


def _render_tool_calls(message) -> str:
    calls = getattr(message, "tool_calls", None) or []
    lines = []
    for call in calls:
        name = call.get("name", "")
        args = call.get("args") or {}
        if isinstance(args, dict):
            rendered = ", ".join(
                f'{key}={json.dumps(value, ensure_ascii=False, default=str)}' for key, value in args.items()
            )
        else:
            rendered = str(args)
        lines.append(f"{name}({rendered})")
    return "\n".join(lines)


def render_snapshot_message(index: int, message) -> str:
    """把一条消息还原成 Markdown 片段（原文不截断，保留 tool_calls 与 tool_call_id）"""

    kind = getattr(message, "type", "message")
    heading = {"human": "human", "ai": "ai", "tool": "tool", "system": "system"}.get(kind, str(kind))
    if getattr(message, "tool_calls", None):
        heading += "（tool_calls）"
    if isinstance(message, ToolMessage):
        heading += f"（tool_call_id={getattr(message, 'tool_call_id', '')}）"

    body = str(getattr(message, "content", "") or "")
    parts = [f"## {index}. {heading}"]
    if getattr(message, "tool_calls", None):
        parts.append(_render_tool_calls(message))
    if body:
        parts.append(body)
    return "\n\n".join(parts)


def dump_llm_context(
    messages,
    *,
    reason: str = "",
    session_id: str = "",
    turn_id: str = "",
    tokens_before: int = 0,
) -> str:
    """把这次被移出窗口的消息原文写成 Markdown 快照，返回相对工作区路径（失败返回 ""）"""

    items = list(messages or [])
    if not items:
        return ""

    tokens = estimate_messages_tokens(items)
    header = [
        "# 上下文快照",
        "",
        f"- 时间：{datetime.now(timezone.utc).isoformat()}",
        f"- session_id：{session_id or '（未知）'}",
        f"- turn_id：{turn_id or '（未知）'}",
        f"- 触发原因：{reason or '上下文占用达到触发线，压缩移出窗口'}",
        f"- 本次移出窗口的消息：{len(items)} 条（估算 {tokens:,} tokens）",
    ]
    if tokens_before:
        header.append(f"- 压缩前输入估算：{tokens_before:,} tokens")

    body = "\n\n---\n\n".join(render_snapshot_message(i, m) for i, m in enumerate(items, 1))
    stem = f"{(session_id or 'session')[:8]}-{_stamp()}"
    target = _unique_path(llm_context_dir(), stem, ".md")

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n".join(header) + "\n\n---\n\n" + body + "\n", encoding="utf-8", newline="\n")
    except OSError:
        return ""
    return _relative(target)
