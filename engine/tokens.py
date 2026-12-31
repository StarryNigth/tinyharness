"""token 估算：上下文预算统一用 token 计。

项目不引入 tokenizer 依赖，按字符类别粗估再乘一个安全边际（宁可高估，避免真超窗被 API 拒绝）：
中文字符约 1 token/字，其他字符约 0.25 token/字符。要更准就换掉这几个函数，接口不变。
"""

import json
import math
import re

from config.config import (
    TOKEN_ESTIMATE_MARGIN,
    TOKEN_PER_CJK_CHAR,
    TOKEN_PER_OTHER_CHAR,
    TOKENS_PER_MESSAGE_OVERHEAD,
)

# CJK 汉字、假名、谚文、全角符号与中文标点
_CJK_RE = re.compile(r"[\u2e80-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]")


def estimate_tokens(text) -> int:
    """估算一段文本的 token 数（含安全边际）；空内容返回 0"""

    if not text:
        return 0
    content = text if isinstance(text, str) else str(text)
    if not content:
        return 0
    cjk = len(_CJK_RE.findall(content))
    other = len(content) - cjk
    return math.ceil((cjk * TOKEN_PER_CJK_CHAR + other * TOKEN_PER_OTHER_CHAR) * TOKEN_ESTIMATE_MARGIN)


def estimate_message_tokens(message) -> int:
    """单条消息的估算：正文 + 固定开销 + tool_calls 参数"""

    total = TOKENS_PER_MESSAGE_OVERHEAD + estimate_tokens(getattr(message, "content", "") or "")
    tool_calls = getattr(message, "tool_calls", None) or []
    if tool_calls:
        try:
            payload = json.dumps(tool_calls, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            payload = str(tool_calls)
        total += estimate_tokens(payload)
    return total


def estimate_messages_tokens(messages) -> int:
    """一组消息的估算之和"""

    return sum(estimate_message_tokens(m) for m in (messages or []))


def estimate_tool_output_tokens(text) -> int:
    """工具输出的估算（落盘阈值判定用）"""

    return estimate_tokens(text)


def estimate_input_tokens(
    *,
    system_prompt: str = "",
    tool_schema_tokens: int = 0,
    summary: str = "",
    messages=(),
) -> int:
    """一次模型请求的输入估算：system prompt + 工具 schema + 摘要 + 窗口内消息"""

    return (
        estimate_tokens(system_prompt)
        + max(0, int(tool_schema_tokens or 0))
        + estimate_tokens(summary)
        + estimate_messages_tokens(messages)
    )
