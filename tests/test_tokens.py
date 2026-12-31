"""token 估算层（engine/tokens.py）的用例：估算比例、消息开销、输入合计。"""

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from config.config import (
    CONTEXT_TARGET_RATIO,
    CONTEXT_TRIGGER_RATIO,
    MAX_INPUT_TOKENS,
    TOKEN_ESTIMATE_MARGIN,
)
from engine.tokens import (
    estimate_input_tokens,
    estimate_message_tokens,
    estimate_messages_tokens,
    estimate_tokens,
    estimate_tool_output_tokens,
)


def test_empty_text_costs_nothing():
    assert estimate_tokens("") == 0
    assert estimate_tokens(None) == 0
    assert estimate_messages_tokens([]) == 0


def test_cjk_is_about_one_token_per_char_and_ascii_a_quarter():
    cjk = estimate_tokens("中" * 100)
    ascii_only = estimate_tokens("a" * 100)
    assert cjk > ascii_only
    # 100 个汉字约 100 tokens（含 1.1 安全边际），100 个 ASCII 约 25 tokens
    assert 100 <= cjk <= 120
    assert 25 <= ascii_only <= 30
    assert TOKEN_ESTIMATE_MARGIN > 1  # 估算刻意偏高，避免真超窗


def test_estimate_is_deterministic_and_monotonic():
    text = "上下文管理优化：把字符预算改成 token 预算。"
    assert estimate_tokens(text) == estimate_tokens(text)
    assert estimate_tokens(text * 2) > estimate_tokens(text)


def test_message_includes_fixed_overhead():
    bare = estimate_message_tokens(HumanMessage(content=""))
    assert bare > 0  # 每条消息都有 role / 分隔符开销
    assert estimate_message_tokens(HumanMessage(content="hi")) > bare


def test_message_counts_tool_call_arguments():
    without_calls = estimate_message_tokens(AIMessage(content="hi"))
    with_calls = estimate_message_tokens(
        AIMessage(
            content="hi",
            tool_calls=[
                {
                    "name": "read_file",
                    "args": {"file_path": "config/config.py", "offset": 1, "limit": 300},
                    "id": "c1",
                    "type": "tool_call",
                }
            ],
        )
    )
    assert with_calls > without_calls


def test_messages_sum_counts_every_message():
    messages = [
        HumanMessage(content="问题"),
        AIMessage(content="回答"),
        ToolMessage(content="结果", tool_call_id="c1"),
    ]
    assert estimate_messages_tokens(messages) == sum(estimate_message_tokens(m) for m in messages)


def test_estimate_input_tokens_adds_all_four_parts():
    messages = [HumanMessage(content="hi")]
    base = estimate_input_tokens(messages=messages)
    assert estimate_input_tokens(system_prompt="系统提示", messages=messages) > base
    assert estimate_input_tokens(summary="旧对话摘要", messages=messages) > base
    assert estimate_input_tokens(tool_schema_tokens=1183, messages=messages) == base + 1183
    total = estimate_input_tokens(
        system_prompt="系统提示", tool_schema_tokens=10, summary="摘要", messages=messages
    )
    assert total == (
        estimate_tokens("系统提示") + 10 + estimate_tokens("摘要") + estimate_messages_tokens(messages)
    )


def test_tool_output_estimate_matches_text_estimate():
    body = "x" * 4000
    assert estimate_tool_output_tokens(body) == estimate_tokens(body)


def test_window_constants_are_consistent():
    """1M 输入窗口：触发线 80%、目标水位 50%，且目标水位低于触发线"""

    assert MAX_INPUT_TOKENS == 1_000_000
    assert 0 < CONTEXT_TARGET_RATIO < CONTEXT_TRIGGER_RATIO < 1
    assert CONTEXT_TRIGGER_RATIO == 0.8
