import asyncio

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

import engine.window as window
from tests.fake_model import FakeModel


def ai_call(call_id="c1"):
    return AIMessage(
        content="",
        tool_calls=[{"name": "read_file", "args": {"file_path": "a"}, "id": call_id, "type": "tool_call"}],
    )


class Bus:
    def __init__(self):
        self.seen = []

    def emit(self, cls, **fields):
        self.seen.append((cls, fields))


def shrink_window(monkeypatch, tokens):
    """把窗口压到 tokens 那么小，方便用几条短消息就触发 80% 压缩"""

    monkeypatch.setattr(window, "MAX_INPUT_TOKENS", tokens)


def test_blocks_bind_tool_calls_with_results():
    messages = [HumanMessage(content="q"), ai_call("c1"), ToolMessage(content="r1", tool_call_id="c1"), AIMessage(content="done")]
    blocks = window._blocks(messages)
    assert len(blocks) == 3
    assert len(blocks[1]) == 2
    assert blocks[1][1].tool_call_id == "c1"


def test_split_history_never_splits_block():
    messages = [
        HumanMessage(content="old turn"),
        AIMessage(content="old reply"),
        HumanMessage(content="new"),
        ai_call("c1"),
        ToolMessage(content="x" * 200, tool_call_id="c1"),
        AIMessage(content="final"),
    ]
    prefix, dropped_in_latest, kept = window._split_history(messages, max_tokens=60, max_turns=1)
    dropped = prefix + dropped_in_latest
    # 只保留最新一轮；最新一轮内部块从旧到新丢弃，但 Human 开头与最后一条必须留下
    kept_ids = {m.tool_call_id for m in kept if isinstance(m, ToolMessage)}
    ai_calls = [m for m in kept if isinstance(m, AIMessage) and m.tool_calls]
    # 凡是保留下来的 tool_calls 都必须有对应 ToolMessage，反之亦然
    assert len(ai_calls) == len(kept_ids) == 0
    assert kept[0].content == "new"
    assert kept[-1].content == "final"
    assert isinstance(dropped[0], HumanMessage)


def test_split_history_keeps_whole_block_when_it_fits():
    messages = [
        HumanMessage(content="new"),
        ai_call("c1"),
        ToolMessage(content="short", tool_call_id="c1"),
        AIMessage(content="final"),
    ]
    prefix, dropped_in_latest, kept = window._split_history(messages, max_tokens=1000, max_turns=1)
    assert prefix == [] and dropped_in_latest == []
    assert len(kept) == 4


def test_split_history_without_turn_limit_keeps_all_turns_that_fit():
    messages = [HumanMessage(content=f"q{i}") for i in range(40)]
    _prefix, _dropped, kept = window._split_history(messages, max_tokens=10**6, max_turns=0)
    assert len(kept) == 40  # max_turns=0 表示不限轮数


def test_total_tokens_counts_cjk_heavier_than_ascii():
    cjk = window.total_tokens([HumanMessage(content="中文" * 50)])
    ascii_only = window.total_tokens([HumanMessage(content="ab" * 50)])
    assert cjk > ascii_only


def test_render_for_summary_respects_total_budget():
    messages = [HumanMessage(content=str(i) + "x" * 500) for i in range(10)]
    rendered = window._render_for_summary(messages, total=1000)
    from engine.tokens import estimate_tokens

    assert estimate_tokens(rendered) <= 1003
    assert rendered.startswith("...")
    # 保留靠后的内容：最后几条完整保留，最早的被丢掉
    assert "9" + "x" * 500 in rendered
    assert "8" + "x" * 500 in rendered
    assert "0" + "x" * 500 not in rendered
    assert "1" + "x" * 500 not in rendered


def test_summarize_uses_model_and_returns_new_summary():
    model = FakeModel(responses=[AIMessage(content="要点摘要")])
    summary, error = asyncio.run(window.summarize("old", [HumanMessage(content="hi")], model))
    assert error is None
    assert summary == "要点摘要"
    assert len(model.calls) == 1


def test_summarize_failure_keeps_previous():
    model = FakeModel(fail_index=0)
    summary, error = asyncio.run(window.summarize("old summary", [HumanMessage(content="hi")], model))
    assert summary == "old summary"
    assert "fake failure" in error


def test_summarize_disabled_returns_previous(monkeypatch):
    monkeypatch.setattr(window, "ENABLE_SUMMARY", False)
    model = FakeModel(responses=[AIMessage(content="不应调用")])
    summary, error = asyncio.run(window.summarize("old", [HumanMessage(content="x")], model))
    assert summary == "old"
    assert error is None
    assert model.calls == []


def test_compact_does_nothing_below_trigger_ratio(monkeypatch):
    """占用没到 80%：不裁剪、不调摘要模型、不落盘（这是与旧版「超预算就切」的关键差异）"""

    shrink_window(monkeypatch, 100_000)
    model = FakeModel(responses=[AIMessage(content="不应调用")])
    bus = Bus()
    messages = [HumanMessage(content="t1"), AIMessage(content="a" * 100), HumanMessage(content="t2"), AIMessage(content="b" * 100)]
    summary, summarized, ids, kept, snapshots = asyncio.run(
        window.compact(messages, "", 0, frozenset(), model=model, bus=bus)
    )
    assert summary == "" and summarized == 0 and ids == frozenset()
    assert len(kept) == 4
    assert snapshots == []
    assert model.calls == []
    assert bus.seen == []


def test_compact_summarizes_once_and_emits_events(monkeypatch, tmp_path):
    from engine.workspace import workspace_scope

    shrink_window(monkeypatch, 80)  # 触发线 64 tokens，目标水位 40 tokens
    model = FakeModel(responses=[AIMessage(content="摘要结果")])
    bus = Bus()

    messages = [
        HumanMessage(content="t1"),
        AIMessage(content="a" * 100),
        HumanMessage(content="t2"),
        AIMessage(content="b" * 100),
        HumanMessage(content="t3"),
        AIMessage(content="current"),
    ]
    with workspace_scope(tmp_path):
        summary, summarized, ids, kept, snapshots = asyncio.run(
            window.compact(messages, "", 0, frozenset(), model=model, bus=bus, session_id="sess1234abcd")
        )
    assert summary == "摘要结果"
    assert summarized == 4  # t1、t2 两轮被挤出（连续前缀）
    assert [m.content for m in kept] == ["t3", "current"]
    assert len(model.calls) == 1
    classes = [c for c, _ in bus.seen]
    assert window.CompactionNotice in classes
    assert window.SummaryUpdated in classes

    # 快照落盘：被移出窗口的原文写进 <workspace>/context/llm_context/，路径事件里也有
    assert len(snapshots) == 1 and snapshots[0].startswith("context/llm_context/")
    snapshot = tmp_path / snapshots[0]
    text = snapshot.read_text(encoding="utf-8")
    assert "旧" not in text  # 快照里装的是被移出窗口的原文
    assert "a" * 100 in text and "b" * 100 in text
    notice = [f for c, f in bus.seen if c is window.CompactionNotice][0]
    assert notice["snapshot_path"] == snapshots[0]
    assert notice["tokens_before"] > 0 and notice["tokens_after"] <= notice["tokens_before"]

    # 同一批消息再次 compact 不会重复摘要
    with workspace_scope(tmp_path):
        summary2, summarized2, ids2, kept2, snapshots2 = asyncio.run(
            window.compact(messages, summary, summarized, ids, model=model, bus=Bus(), session_id="sess1234abcd")
        )
    assert len(model.calls) == 1
    assert summary2 == summary
    assert snapshots2 == []


def test_compact_without_summary_emits_dropped_notice(monkeypatch, tmp_path):
    from engine.workspace import workspace_scope

    monkeypatch.setattr(window, "ENABLE_SUMMARY", False)
    shrink_window(monkeypatch, 50)  # 触发线 40 tokens，目标水位 25 tokens
    model = FakeModel()
    bus = Bus()
    messages = [
        HumanMessage(content="t1"),
        AIMessage(content="a" * 100),
        HumanMessage(content="t2"),
        AIMessage(content="current"),
    ]
    with workspace_scope(tmp_path):
        summary, summarized, ids, kept, snapshots = asyncio.run(
            window.compact(messages, "", 0, frozenset(), model=model, bus=bus)
        )
    assert model.calls == []
    assert [c for c, _ in bus.seen] == [window.CompactionNotice]
    assert bus.seen[0][1]["summary_enabled"] is False
    assert [m.content for m in kept] == ["t2", "current"]
    # 摘要关了也要落盘快照：原文不能被悄悄丢掉
    assert len(snapshots) == 1
    assert (tmp_path / snapshots[0]).exists()


def test_fold_after_turn_skips_already_summarized(monkeypatch, tmp_path):
    from engine.workspace import workspace_scope

    shrink_window(monkeypatch, 80)
    model = FakeModel(responses=[AIMessage(content="摘要")])
    messages = [
        HumanMessage(content="t1"),
        AIMessage(content="a" * 100),
        HumanMessage(content="t2"),
        AIMessage(content="b" * 100),
        HumanMessage(content="t3"),
        AIMessage(content="current"),
    ]
    # 模拟本轮中途 compact 已经把前 4 条摘要掉
    with workspace_scope(tmp_path):
        summary, summarized, ids, kept, _snapshots = asyncio.run(
            window.compact(messages, "", 0, frozenset(), model=model, session_id="sess1234abcd")
        )
        history, final_summary, snapshots = asyncio.run(
            window.fold_after_turn(
                messages, summary, summarized, ids, model=model, session_id="sess1234abcd"
            )
        )
    assert len(model.calls) == 1  # 没有重复摘要
    assert final_summary == "摘要"
    assert [m.content for m in history] == ["t3", "current"]
    assert snapshots == []  # 也没有重复落盘


def test_fold_after_turn_summarizes_overflow_from_final_reply(monkeypatch, tmp_path):
    from engine.workspace import workspace_scope

    shrink_window(monkeypatch, 80)
    model = FakeModel(responses=[AIMessage(content="新摘要")])
    messages = [
        HumanMessage(content="t1"),
        AIMessage(content="a" * 100),
        HumanMessage(content="t2"),
        AIMessage(content="b" * 100),
    ]
    with workspace_scope(tmp_path):
        history, summary, snapshots = asyncio.run(
            window.fold_after_turn(messages, "旧", 0, frozenset(), model=model, session_id="sess1234abcd")
        )
    assert summary == "新摘要"
    assert [m.content for m in history] == ["t2", "b" * 100]
    assert len(snapshots) == 1
    text = (tmp_path / snapshots[0]).read_text(encoding="utf-8")
    assert "a" * 100 in text  # 被折出去的旧对话原文留在快照里


def test_fold_after_turn_does_nothing_below_trigger(monkeypatch, tmp_path):
    from engine.workspace import workspace_scope

    shrink_window(monkeypatch, 100_000)
    model = FakeModel(responses=[AIMessage(content="不应调用")])
    messages = [HumanMessage(content="t1"), AIMessage(content="t2")]
    with workspace_scope(tmp_path):
        history, summary, snapshots = asyncio.run(
            window.fold_after_turn(messages, "旧摘要", 0, frozenset(), model=model)
        )
    assert summary == "旧摘要"
    assert [m.content for m in history] == ["t1", "t2"]
    assert snapshots == []
    assert model.calls == []
    assert not (tmp_path / "context").exists()


def test_compact_counts_each_input_component_once(monkeypatch, tmp_path):
    """tokens_before 应等于 基础 system prompt + 摘要 + 工具 schema + 消息，摘要只算一次"""
    from engine.tokens import estimate_input_tokens
    from engine.workspace import workspace_scope

    shrink_window(monkeypatch, 80)
    model = FakeModel(responses=[AIMessage(content="摘要")])
    bus = Bus()
    summary = "旧摘要" * 10
    base_prompt = "BASE_PROMPT"
    messages = [
        HumanMessage(content="t1"),
        AIMessage(content="a" * 100),
        HumanMessage(content="t2"),
        AIMessage(content="current"),
    ]
    with workspace_scope(tmp_path):
        asyncio.run(
            window.compact(
                messages,
                summary,
                0,
                frozenset(),
                model=model,
                bus=bus,
                system_prompt=base_prompt,
                tool_schema_tokens=12,
            )
        )
    notice = [f for c, f in bus.seen if c is window.CompactionNotice][0]
    expected = estimate_input_tokens(
        system_prompt=base_prompt,
        tool_schema_tokens=12,
        summary=summary,
        messages=messages,
    )
    assert notice["tokens_before"] == expected
    # 没有重复把摘要再算一次
    assert notice["tokens_before"] < expected + window.estimate_tokens(summary)

