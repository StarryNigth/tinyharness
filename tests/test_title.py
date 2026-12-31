"""会话标题生成测试：模型摘要、清理规整与失败回退。"""

import asyncio

from langchain_core.messages import AIMessage

from engine.title import generate_title, normalize_title
from tests.fake_model import FakeModel


def test_normalize_title_trims_quotes_punctuation_and_clips():
    assert normalize_title("  「修复 登录 Bug。」  ", max_chars=16) == "修复 登录 Bug"
    assert normalize_title("“一个很长很长很长很长很长的标题”", max_chars=6) == "一个很长很长"
    assert normalize_title("   \n  ", max_chars=16) == ""


def test_generate_title_uses_model_and_handles_empty_question():
    model = FakeModel(responses=[AIMessage(content="《配置文件迁移》")])
    title = asyncio.run(generate_title(model, "  帮我把旧的配置迁移一下  ", max_chars=16))
    assert title == "配置文件迁移"
    assert model.calls and "配置" in str(model.calls[0][-1].content)
    assert asyncio.run(generate_title(model, "   ")) == ""


def test_generate_title_failure_returns_empty():
    model = FakeModel(fail_index=0)
    assert asyncio.run(generate_title(model, "问题")) == ""
