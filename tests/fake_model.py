"""测试用假聊天模型：按脚本返回 AIMessage，支持流式分块、延迟与失败注入。"""

import asyncio
import json

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from pydantic import Field, PrivateAttr


def ai_tool(name: str, args: dict, call_id: str = "call_1", content: str = "") -> AIMessage:
    return AIMessage(
        content=content,
        tool_calls=[{"name": name, "args": args, "id": call_id, "type": "tool_call"}],
    )


ai_call = ai_tool


class FakeModel(BaseChatModel):
    responses: list = Field(default_factory=list)
    calls: list = Field(default_factory=list)
    delay: float = 0.0  # 流式开始前的延迟（模拟模型生成中）
    stream_delay: float = 0.0  # 每个分块之间的延迟
    fail_index: int | None = None  # 第 N 次调用抛错
    fail_message: str = "fake failure"
    _idx: int = PrivateAttr(default=0)

    @property
    def _llm_type(self) -> str:
        return "fake"

    def bind_tools(self, tools, **kwargs):
        return self

    def _next(self, messages):
        idx = self._idx
        self._idx += 1
        self.calls.append(messages)
        if self.fail_index == idx:
            raise RuntimeError(self.fail_message)
        if idx < len(self.responses):
            response = self.responses[idx]
            return response(messages) if callable(response) else response
        return AIMessage(content="ok")

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        return ChatResult(generations=[ChatGeneration(message=self._next(messages))])

    async def _astream(self, messages, stop=None, run_manager=None, **kwargs):
        if self.delay:
            await asyncio.sleep(self.delay)
        response = self._next(messages)
        content = response.content if isinstance(response.content, str) else str(response.content)
        if content:
            step = max(1, len(content) // 3)
            for start in range(0, len(content), step):
                if self.stream_delay:
                    await asyncio.sleep(self.stream_delay)
                yield ChatGenerationChunk(message=AIMessageChunk(content=content[start : start + step], id=response.id))
        if response.tool_calls:
            tool_call_chunks = [
                {
                    "name": tc["name"],
                    "args": json.dumps(tc.get("args") or {}, ensure_ascii=False),
                    "id": tc.get("id"),
                    "index": i,
                    "type": "tool_call_chunk",
                }
                for i, tc in enumerate(response.tool_calls)
            ]
            yield ChatGenerationChunk(message=AIMessageChunk(content="", tool_call_chunks=tool_call_chunks, id=response.id))
        if not content and not response.tool_calls:
            yield ChatGenerationChunk(message=AIMessageChunk(content="", id=response.id))


class RouterModel(FakeModel):
    """按传入消息动态决定回复的假模型（可按系统提示里的角色分流主Agent/子Agent）"""

    responder: object = None

    def _next(self, messages):
        self.calls.append(messages)
        if callable(self.responder):
            return self.responder(messages)
        return AIMessage(content="ok")

