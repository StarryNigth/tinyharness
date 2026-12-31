"""会话窗口与自动摘要：块边界裁剪、token 预算、摘要调用与轮末折叠。

预算一律以 token 计（`engine/tokens.py` 估算）：
- 输入占用达到 `CONTEXT_TRIGGER_RATIO`（80% 窗口）才触发压缩；
- 压缩目标水位是 `CONTEXT_TARGET_RATIO`（50% 窗口）；
- 压缩前先把被移出窗口的原文落盘（`context/llm_context/`），路径随事件与 prompt 传递。

纯逻辑（除了摘要本身要调用模型），不直接打印——通过 EventBus 发出事件。
"""

from langchain_core.messages import AnyMessage, HumanMessage, SystemMessage, ToolMessage

from config.config import (
    CONTEXT_TARGET_RATIO,
    CONTEXT_TRIGGER_RATIO,
    ENABLE_SUMMARY,
    MAX_HISTORY_TOKENS,
    MAX_HISTORY_TURNS,
    MAX_INPUT_TOKENS,
    MAX_SUMMARY_INPUT_TOKENS,
    MAX_SUMMARY_TOKENS,
    SUMMARY_MIN_INPUT_TOKENS,
    SUMMARY_OUTPUT_MARGIN_TOKENS,
    SUMMARY_PER_MESSAGE_MAX_TOKENS,
    SUMMARY_PER_MESSAGE_MIN_TOKENS,
    SUMMARY_PROMPT,
)
from engine.context_store import dump_llm_context
from engine.events import CompactionNotice, SummaryFailed, SummaryUpdated
from engine.tokens import estimate_input_tokens, estimate_message_tokens, estimate_messages_tokens, estimate_tokens

SUMMARY_TAG = "internal:summary"


def trigger_tokens() -> int:
    """压缩触发线：窗口的 80%"""
    return int(MAX_INPUT_TOKENS * CONTEXT_TRIGGER_RATIO)


def target_tokens() -> int:
    """压缩目标水位：窗口的 50%"""
    return int(MAX_INPUT_TOKENS * CONTEXT_TARGET_RATIO)


def _message_tokens(message: AnyMessage) -> int:
    """一条消息占用的上下文 tokens（正文 + 工具调用参数 + 固定开销）"""
    return estimate_message_tokens(message)


def _block_tokens(block: list[AnyMessage]) -> int:
    return sum(_message_tokens(m) for m in block)


def total_tokens(messages: list[AnyMessage]) -> int:
    """会话窗口占用的总 tokens（供上下文状态面板展示）"""
    return _block_tokens(list(messages))


def _blocks(messages: list[AnyMessage]) -> list[list[AnyMessage]]:
    """把消息切成「原子块」：带 tool_calls 的 AIMessage 和它的 ToolMessage 结果绑成一块。

    裁剪只允许发生在块与块之间，所以送进模型的上下文里永远不会出现
    「有 tool_calls 却没有结果」或「有结果却没有对应 tool_calls」的残缺组合——那会让 API 报错。
    """

    blocks: list[list[AnyMessage]] = []
    i, total = 0, len(messages)
    while i < total:
        message = messages[i]
        block = [message]
        i += 1
        if getattr(message, "tool_calls", None):
            # 紧随其后的 ToolMessage 都是这次工具调用的结果，全部归入同一块
            while i < total and isinstance(messages[i], ToolMessage):
                block.append(messages[i])
                i += 1
        blocks.append(block)
    return blocks


def _turns(messages: list[AnyMessage]) -> list[list[AnyMessage]]:
    """按 HumanMessage 把历史切成轮"""

    starts = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
    if not starts:
        return [list(messages)] if messages else []

    bounds = starts + [len(messages)]
    turns = [list(messages[bounds[i] : bounds[i + 1]]) for i in range(len(bounds) - 1)]
    if starts[0] > 0:  # 兜底：切片可能从半轮中间开始，别把这段丢了
        turns.insert(0, list(messages[: starts[0]]))
    return turns


def _split_history(
    messages: list[AnyMessage],
    max_tokens: int | None = None,
    max_turns: int | None = None,
) -> tuple[list[AnyMessage], list[AnyMessage], list[AnyMessage]]:
    """滑动窗口：切成 (被丢掉的旧轮次前缀, 最新一轮内部被丢掉的块, 保留下来继续喂给模型的消息)。

    规则：总量不超过 max_tokens（默认 MAX_HISTORY_TOKENS）；max_turns 为 0/None 时不限制轮数。
    最新一轮一定保留；如果它自己就超预算，则在本轮内部按原子块从旧到新丢，
    但开头的 HumanMessage 和最后一条消息（本轮结论）必须留下。

    注意第二种丢弃不连续（夹在保留的消息之间），所以单独返回，不能把它算进前缀游标。
    """

    max_tokens = MAX_HISTORY_TOKENS if max_tokens is None else max_tokens
    max_turns = MAX_HISTORY_TURNS if max_turns is None else max_turns

    turns = _turns(messages)
    if not turns:
        return [], [], []

    latest, older = turns[-1], turns[:-1]
    kept_latest, dropped_in_latest = list(latest), []

    if len(latest) > 1 and _block_tokens(latest) > max_tokens:
        blocks = _blocks(latest)
        if len(blocks) > 2:
            head, middle, tail = blocks[0], blocks[1:-1], blocks[-1]
            kept_blocks = [tail]
            size = _block_tokens(head) + _block_tokens(tail)
            for index, block in enumerate(reversed(middle)):
                if size + _block_tokens(block) > max_tokens:
                    cut = len(middle) - index  # 比它更旧的块一起丢
                    dropped_in_latest = [m for b in middle[:cut] for m in b]
                    break
                kept_blocks.append(block)
                size += _block_tokens(block)
            kept_blocks.reverse()
            kept_latest = head + [m for b in kept_blocks for m in b]

    kept_turns = [kept_latest]
    size = _block_tokens(kept_latest)
    for turn in reversed(older):
        if (max_turns and len(kept_turns) >= max_turns) or size + _block_tokens(turn) > max_tokens:
            break
        kept_turns.append(turn)
        size += _block_tokens(turn)
    kept_turns.reverse()

    kept = [m for turn in kept_turns for m in turn]
    cut = len(messages) - len(kept) - len(dropped_in_latest)  # 被丢掉的旧轮次条数
    return list(messages[:cut]), dropped_in_latest, kept


def split_history(messages: list[AnyMessage]) -> tuple[list[AnyMessage], list[AnyMessage]]:
    """滑动窗口：(要被挤出去的全部旧消息, 保留下来继续喂给模型的新对话)"""

    prefix, dropped_in_latest, kept = _split_history(messages)
    return prefix + dropped_in_latest, kept


def _per_message_limit(count: int, total: int = MAX_SUMMARY_INPUT_TOKENS) -> int:
    """按预算和消息条数自适应算出单条消息的截断长度（tokens），带上下限。"""

    if count <= 0:
        return SUMMARY_PER_MESSAGE_MAX_TOKENS
    return max(SUMMARY_PER_MESSAGE_MIN_TOKENS, min(SUMMARY_PER_MESSAGE_MAX_TOKENS, total // count))


def _render_one_for_summary(message: AnyMessage, limit: int) -> str:
    text = str(message.content).strip()
    tool_calls = getattr(message, "tool_calls", None) or []
    if tool_calls:
        text += "\n[调用工具] " + "; ".join(f"{c['name']}({c['args']})" for c in tool_calls)
    if isinstance(message, ToolMessage):
        text = f"[{message.tool_call_id} 的结果] " + text
    if estimate_tokens(text) > limit:
        text = text[:max(1, limit)] + " ..."  # 中文约 1 字符 1 token，按字符截是保守上限
    return f"{getattr(message, 'type', 'message')}: {text}"


def _render_for_summary(
    messages: list[AnyMessage],
    per_message: int | None = None,
    total: int = MAX_SUMMARY_INPUT_TOKENS,
) -> str:
    """把消息压成纯文本供摘要使用：单条按预算截断，整体超预算时保留靠后的部分"""

    limit = per_message or _per_message_limit(len(messages), total)
    lines = [_render_one_for_summary(m, limit) for m in messages]

    # 从最后一条往前累计，超预算就丢掉更早的
    picked: list[str] = []
    used = 0
    for line in reversed(lines):
        cost = estimate_tokens(line) + 1
        if used + cost > total:
            break
        picked.append(line)
        used += cost
    picked.reverse()

    rendered = "\n\n".join(picked)
    if len(picked) < len(lines):
        rendered = "..." + rendered
    return rendered


async def summarize(previous: str, dropped: list[AnyMessage], model) -> tuple[str, str | None]:
    """把「已有摘要 + 刚被窗口挤掉的一批对话」合并成新摘要。

    返回 (摘要, 错误信息)。失败时原样退回旧摘要（错误信息非空），不抛异常。
    摘要调用带 internal:summary 标签，方便调用方区分内部调用。
    """

    if not ENABLE_SUMMARY:
        return previous, None

    head = f"已有摘要：\n{previous}" if previous else ""
    budget = max(SUMMARY_MIN_INPUT_TOKENS, MAX_SUMMARY_INPUT_TOKENS - estimate_tokens(head))
    parts = []
    if head:
        parts.append(head)
    parts.append(f"刚被移出窗口的对话：\n{_render_for_summary(dropped, total=budget)}")

    # 让模型自己收着写，硬截断只兜底
    target = max(1000, MAX_SUMMARY_TOKENS - SUMMARY_OUTPUT_MARGIN_TOKENS)
    try:
        reply = await model.ainvoke(
            [
                SystemMessage(content=SUMMARY_PROMPT.format(limit=target)),
                HumanMessage(content="\n\n".join(parts)),
            ],
            config={"tags": [SUMMARY_TAG]},
        )
    except Exception as e:
        return previous, str(e)

    text = str(reply.content).strip()
    if not text:
        return previous, None
    if estimate_tokens(text) <= MAX_SUMMARY_TOKENS:
        return text, None
    return text[:MAX_SUMMARY_TOKENS] + "...", None


def _snapshot_reason(used: int, dropped_count: int) -> str:
    return (
        f"输入估算 {used:,} tokens，达到 {MAX_INPUT_TOKENS:,} 窗口的 "
        f"{used / MAX_INPUT_TOKENS:.0%}（触发线 {CONTEXT_TRIGGER_RATIO:.0%}），"
        f"压缩移出 {dropped_count} 条消息"
    )


async def _fold(
    messages: list[AnyMessage],
    summary: str,
    summarized: int,
    summarized_ids: set[int] | frozenset[int],
    *,
    model,
    bus,
    system_prompt: str,
    tool_schema_tokens: int,
    session_id: str,
    turn_id: str,
) -> tuple[str, int, frozenset[int], list[AnyMessage], list[str]]:
    """compact 与 fold_after_turn 共用的核心：80% 触发 → 落盘快照 → 摘要 → 事件。

    返回 (摘要, 新的前缀游标, 已移出窗口的消息 id 集合, 保留的窗口消息, 本次生成的快照路径)。
    """

    items = list(messages)
    done = set(summarized_ids)
    rest = items[summarized:]
    live = [m for m in rest if id(m) not in done]

    used = estimate_input_tokens(
        system_prompt=system_prompt,
        tool_schema_tokens=tool_schema_tokens,
        summary=summary,
        messages=live,
    )
    if used < trigger_tokens():  # 没到 80%：不动窗口、不调摘要模型
        return summary, summarized, frozenset(done), live, []

    prefix, dropped_in_latest, kept = _split_history(rest, max_tokens=target_tokens())
    dropped = prefix + dropped_in_latest
    new_dropped = [m for m in dropped if id(m) not in done]
    done.update(id(m) for m in dropped)
    next_summarized = summarized + len(prefix)

    if not new_dropped:
        return summary, next_summarized, frozenset(done), kept, []

    # 先把原文落盘（摘要失败也不至于把原文弄丢），再调模型压缩
    snapshot_path = dump_llm_context(
        new_dropped,
        reason=_snapshot_reason(used, len(new_dropped)),
        session_id=session_id,
        turn_id=turn_id or getattr(bus, "turn_id", ""),
        tokens_before=used,
    )
    snapshots = [snapshot_path] if snapshot_path else []

    if ENABLE_SUMMARY:
        summary, error = await summarize(summary, new_dropped, model)
        after = estimate_input_tokens(
            system_prompt=system_prompt,
            tool_schema_tokens=tool_schema_tokens,
            summary=summary,
            messages=kept,
        )
        if bus is not None:
            bus.emit(
                CompactionNotice,
                summarized_count=len(new_dropped),
                summary_enabled=True,
                snapshot_path=snapshot_path,
                tokens_before=used,
                tokens_after=after,
            )
            if error:
                bus.emit(SummaryFailed, error=error)
            else:
                bus.emit(SummaryUpdated, summary=summary)
    else:
        if bus is not None:
            bus.emit(
                CompactionNotice,
                dropped_count=len(new_dropped),
                summary_enabled=False,
                snapshot_path=snapshot_path,
                tokens_before=used,
                tokens_after=estimate_input_tokens(
                    system_prompt=system_prompt,
                    tool_schema_tokens=tool_schema_tokens,
                    summary=summary,
                    messages=kept,
                ),
            )
    return summary, next_summarized, frozenset(done), kept, snapshots


async def compact(
    messages: list[AnyMessage],
    summary: str = "",
    summarized: int = 0,
    summarized_ids: set[int] | frozenset[int] = frozenset(),
    *,
    model,
    bus=None,
    system_prompt: str = "",
    tool_schema_tokens: int = 0,
    session_id: str = "",
    turn_id: str = "",
) -> tuple[str, int, frozenset[int], list[AnyMessage], list[str]]:
    """模型调用前检查上下文占用：达到窗口 80% 才压缩。

    返回 (新摘要, 已移出窗口的连续前缀条数, 已移出窗口的消息 id 集合, 本次实际送给模型的消息, 快照路径)。
    用 summarized 记录已经压缩过的前缀、summarized_ids 记录所有已移出窗口的消息，
    所以一轮里多次模型调用也不会重复摘要同一批消息。
    """

    return await _fold(
        messages,
        summary,
        summarized,
        summarized_ids,
        model=model,
        bus=bus,
        system_prompt=system_prompt,
        tool_schema_tokens=tool_schema_tokens,
        session_id=session_id,
        turn_id=turn_id,
    )


async def fold_after_turn(
    messages: list[AnyMessage],
    summary: str,
    summarized: int,
    summarized_ids: set[int] | frozenset[int],
    *,
    model,
    bus=None,
    system_prompt: str = "",
    tool_schema_tokens: int = 0,
    session_id: str = "",
    turn_id: str = "",
) -> tuple[list[AnyMessage], str, list[str]]:
    """本轮结束后再检查一次占用，达到 80% 就把窗口外的旧对话折叠进摘要（原文落盘）。

    返回 (保留的历史, 新摘要, 本次生成的快照路径)；中途已经压缩过的部分不会重复摘要。
    """

    summary, _summarized, _ids, kept, snapshots = await _fold(
        messages,
        summary,
        summarized,
        summarized_ids,
        model=model,
        bus=bus,
        system_prompt=system_prompt,
        tool_schema_tokens=tool_schema_tokens,
        session_id=session_id,
        turn_id=turn_id,
    )
    return kept, summary, snapshots
