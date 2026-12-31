"""会话标题生成：用模型把用户的第一条问题概括成短标题（失败回退为空串，由 UI 显示「新会话」）。"""

import re

from langchain_core.messages import HumanMessage, SystemMessage

TITLE_SYSTEM_PROMPT = (
    "你负责给编程助手的会话起一个简短标题：根据用户的第一条问题概括主题，"
    "使用用户的语言，不超过 {max_chars} 个字符；不要引号、书名号、句号或解释，只输出标题本身。"
)

_STRIP_CHARS = " \t\r\n\"'“”‘’「」『』《》`*.。！？!?:：;；"


def _content_text(content) -> str:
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


def normalize_title(raw, max_chars: int = 16) -> str:
    """清理模型输出：合并空白、去掉首尾引号/标点并截断到 max_chars"""
    text = " ".join(_content_text(raw).split())
    text = text.strip(_STRIP_CHARS)
    if not text:
        return ""
    limit = max(1, int(max_chars or 16))
    if len(text) > limit:
        text = text[:limit].rstrip(_STRIP_CHARS)
    return text


async def generate_title(model, first_question: str, *, max_chars: int = 16) -> str:
    """让模型根据首条用户问题生成标题；任何异常或空结果返回空串"""
    question = " ".join(str(first_question or "").split())
    if not question:
        return ""
    prompt = [
        SystemMessage(content=TITLE_SYSTEM_PROMPT.format(max_chars=max_chars)),
        HumanMessage(content=question),
    ]
    try:
        response = await model.ainvoke(prompt, config={"tags": ["internal:title"]})
    except Exception:
        return ""
    return normalize_title(getattr(response, "content", response), max_chars=max_chars)
