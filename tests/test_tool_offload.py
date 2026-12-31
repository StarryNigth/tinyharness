"""需求二/三的引擎级用例：工具输出超限落盘、压缩快照与路径注入、会话字段持久化。"""

import engine.graph as graph_mod
from engine.events import CompactionNotice, Hooks, ToolFinished
from engine.runner import run_turn_sync
from engine.serialization import new_session_state, state_from_dict, state_to_dict
from engine.tokens import estimate_tool_output_tokens
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from tests.fake_model import FakeModel, ai_call

BIG_LINE = "中" * 1000  # 每行约 1.1k tokens


def write_big_file(tmp_path, name="big.txt", lines=20):
    path = tmp_path / name
    path.write_text("\n".join(f"{i}\t{BIG_LINE}" for i in range(lines)), encoding="utf-8")
    return path


# ---------------------------------------------------------------- 需求二：工具输出落盘


def test_big_tool_output_is_offloaded_in_agent_loop(tmp_path):
    write_big_file(tmp_path)
    state = new_session_state(tmp_path)
    model = FakeModel(responses=[ai_call("read_file", {"file_path": "big.txt"}), AIMessage(content="读完了")])
    events = []
    result = run_turn_sync(state, "看下 big.txt", model, tmp_path, Hooks(sink=events.append))

    assert result.error == ""
    tool_messages = [m for m in result.state.messages if isinstance(m, ToolMessage)]
    assert len(tool_messages) == 1
    content = tool_messages[0].content

    # 上下文里只有路径 + 概述 + 前 10 行
    assert content.startswith("[工具输出过大，已落盘]")
    assert "路径：context/tools_context/read_file_" in content
    assert "概述：" in content and "前 10 行：" in content
    assert len(content) < 4000

    # 原文在工作区里，完整可读
    files = list((tmp_path / "context" / "tools_context").glob("read_file_*.txt"))
    assert len(files) == 1
    saved = files[0].read_text(encoding="utf-8")
    assert "0\t" in saved and BIG_LINE in saved
    assert estimate_tool_output_tokens(saved) > 20_000
    assert content.split("路径：", 1)[1].splitlines()[0] == files[0].relative_to(tmp_path).as_posix()

    # 事件带上落盘路径，模型看到的是摘要而不是原文
    finished = [e for e in events if isinstance(e, ToolFinished)][0]
    assert finished.offloaded_path.endswith(files[0].name)
    assert finished.full_output_tokens > 20_000
    assert finished.ok is True
    assert any(
        isinstance(m, ToolMessage) and m.content == content for m in model.calls[1]
    )
    assert not any(isinstance(m, ToolMessage) and BIG_LINE in m.content for m in model.calls[1])
    assert result.state.messages[-1].content == "读完了"


def test_small_tool_output_is_not_offloaded(tmp_path):
    (tmp_path / "small.txt").write_text("hello\nworld", encoding="utf-8")
    state = new_session_state(tmp_path)
    model = FakeModel(responses=[ai_call("read_file", {"file_path": "small.txt"}), AIMessage(content="ok")])
    events = []
    result = run_turn_sync(state, "看下 small.txt", model, tmp_path, Hooks(sink=events.append))

    tool_messages = [m for m in result.state.messages if isinstance(m, ToolMessage)]
    assert "hello" in tool_messages[0].content
    assert "已落盘" not in tool_messages[0].content
    assert not (tmp_path / "context").exists()
    assert [e for e in events if isinstance(e, ToolFinished)][0].offloaded_path == ""


def test_failed_tool_stays_failed_even_when_offloaded(tmp_path, monkeypatch):
    """ok 判定必须在落盘之前，否则超长的错误输出会被误判成成功"""

    class BoomTool:
        def invoke(self, _args):
            raise RuntimeError("boom " + "中" * 20000)

    monkeypatch.setitem(graph_mod.tools_map, "boom_tool", BoomTool())
    state = new_session_state(tmp_path)
    model = FakeModel(responses=[ai_call("boom_tool", {}), AIMessage(content="恢复")])
    events = []
    result = run_turn_sync(state, "试一下", model, tmp_path, Hooks(sink=events.append))

    assert result.error == ""
    finished = [e for e in events if isinstance(e, ToolFinished)][0]
    assert finished.ok is False
    assert finished.offloaded_path
    content = [m for m in result.state.messages if isinstance(m, ToolMessage)][0].content
    assert "Error: tool 'boom_tool' failed" in content  # 错误信息在预览行里仍然可见
    assert result.state.messages[-1].content == "恢复"


# ---------------------------------------------------------------- 需求三：压缩快照 + 路径注入


def test_compaction_writes_snapshot_and_path_reaches_system_prompt(tmp_path, monkeypatch):
    import engine.window as window

    monkeypatch.setattr(window, "MAX_INPUT_TOKENS", 120)  # 触发线 96 tokens
    state = new_session_state(tmp_path)
    state.messages = [
        HumanMessage(content="旧问题一"),
        AIMessage(content="旧回答" * 20),
        HumanMessage(content="旧问题二"),
        AIMessage(content="旧回答二" * 20),
    ]
    model = FakeModel(responses=[AIMessage(content="要点摘要"), AIMessage(content="新回答")])
    events = []
    result = run_turn_sync(state, "新问题", model, tmp_path, Hooks(sink=events.append))

    # 快照落盘：被移出窗口的原文在里面
    assert result.state.context_snapshots
    snapshot = result.state.context_snapshots[0]
    assert snapshot.startswith("context/llm_context/")
    text = (tmp_path / snapshot).read_text(encoding="utf-8")
    assert "上下文快照" in text and "旧问题一" in text and "旧回答" * 20 in text

    # 事件里有快照路径与压缩前后的估算
    notice = [e for e in events if isinstance(e, CompactionNotice)][0]
    assert notice.snapshot_path == snapshot
    assert notice.tokens_before > 0
    assert notice.summarized_count == 4

    # 下一次请求的 system prompt 带上快照路径，模型可以自己 read_file 查阅
    system_prompt = model.calls[1][0]
    assert isinstance(system_prompt, SystemMessage)
    assert "更早对话的原文快照" in system_prompt.content
    assert snapshot in system_prompt.content
    assert "要点摘要" in system_prompt.content


def test_snapshot_paths_are_capped_in_prompt(tmp_path):
    from config.config import CONTEXT_SNAPSHOT_PROMPT_LIMIT
    from engine.prompt import build_system_prompt

    paths = [f"context/llm_context/s{i}.md" for i in range(10)]
    prompt = build_system_prompt("摘要", [], tmp_path, paths)
    listed = [line for line in prompt.splitlines() if line.startswith("- context/llm_context/")]
    assert len(listed) == CONTEXT_SNAPSHOT_PROMPT_LIMIT
    assert listed[-1].endswith("s9.md")  # 只列最近的几条


def test_prompt_shows_snapshot_paths_even_without_summary(tmp_path):
    from engine.prompt import build_system_prompt

    prompt = build_system_prompt("", [], tmp_path, ["context/llm_context/x.md"])
    assert "context/llm_context/x.md" in prompt


# ---------------------------------------------------------------- 会话字段持久化


def test_session_round_trip_keeps_snapshots(tmp_path):
    state = new_session_state(tmp_path)
    state.messages = [HumanMessage(content="hi"), AIMessage(content="hello")]
    state.summary = "摘要"
    state.context_snapshots = ["context/llm_context/a.md", "context/llm_context/b.md"]

    restored = state_from_dict(state_to_dict(state))
    assert restored.context_snapshots == state.context_snapshots


def test_legacy_session_without_snapshots_field_loads(tmp_path):
    state = new_session_state(tmp_path)
    data = state_to_dict(state)
    data.pop("context_snapshots")  # 旧版本会话文件没有这个字段
    restored = state_from_dict(data)
    assert restored.context_snapshots == []
