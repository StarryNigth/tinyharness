"""上下文产物落盘（engine/context_store.py）：超限工具输出与压缩原文快照。"""

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

import engine.context_store as store
from engine.tokens import estimate_tokens, estimate_tool_output_tokens
from engine.workspace import (
    context_dir,
    llm_context_dir,
    tools_context_dir,
    workspace_scope,
)


def big_output(tokens=25000):
    """堆出足够多 token 的中文输出（1 汉字 ≈ 1 token）"""

    line = "这是一行用来堆 token 的中文输出内容" * 3
    lines = []
    while estimate_tool_output_tokens("\n".join(lines)) <= tokens:
        lines.append(f"{len(lines)}| {line}")
    return "\n".join(lines)


def small_output():
    return "\n".join(f"line {i}" for i in range(5))


# ---------------------------------------------------------------- 目录


def test_context_dirs_live_under_workspace(tmp_path):
    (tmp_path / "ws").mkdir()
    with workspace_scope(tmp_path / "ws"):
        assert context_dir() == tmp_path / "ws" / "context"
        assert tools_context_dir() == tmp_path / "ws" / "context" / "tools_context"
        assert llm_context_dir() == tmp_path / "ws" / "context" / "llm_context"


def test_offload_is_isolated_per_workspace(tmp_path):
    ws_a, ws_b = tmp_path / "a", tmp_path / "b"
    ws_a.mkdir()
    ws_b.mkdir()
    text = big_output()
    with workspace_scope(ws_a):
        rel_a, _path = store.maybe_offload_tool_output("bash", {"cmd": "x"}, text, "call_a")[1:]
        rel_a = store.maybe_offload_tool_output("bash", {"cmd": "x"}, text, "call_a")[1]
    with workspace_scope(ws_b):
        rel_b = store.maybe_offload_tool_output("bash", {"cmd": "x"}, text, "call_b")[1]
    assert (ws_a / rel_a).exists()
    assert (ws_b / rel_b).exists()
    assert not (ws_a / rel_b).exists()


# ---------------------------------------------------------------- 工具输出落盘


def test_small_output_is_returned_unchanged(tmp_path):
    with workspace_scope(tmp_path):
        content, path, tokens = store.maybe_offload_tool_output("bash", {"cmd": "ls"}, small_output(), "c1")
    assert content == small_output()
    assert path == ""
    assert tokens > 0
    assert not (tmp_path / "context").exists()


def test_output_at_limit_is_not_offloaded_but_one_token_over_is(tmp_path, monkeypatch):
    """需求是「大于 20000 tokens」：等于阈值不落盘，多 1 个 token 就落"""

    text = big_output(tokens=200)
    tokens = estimate_tool_output_tokens(text)
    with workspace_scope(tmp_path):
        monkeypatch.setattr(store, "TOOL_OUTPUT_TOKEN_LIMIT", tokens)  # 恰好等于阈值
        content, path, _tokens = store.maybe_offload_tool_output("bash", {"cmd": "x"}, text, "c1")
        assert path == "" and content == text

        monkeypatch.setattr(store, "TOOL_OUTPUT_TOKEN_LIMIT", tokens - 1)  # 差 1 个 token
        _content, path, _tokens = store.maybe_offload_tool_output("bash", {"cmd": "x"}, text, "c2")
        assert path.startswith("context/tools_context/")


def test_big_output_is_offloaded_with_summary_path_and_preview(tmp_path):
    text = big_output()
    tokens = estimate_tool_output_tokens(text)
    assert tokens > 20_000
    with workspace_scope(tmp_path):
        content, path, reported = store.maybe_offload_tool_output("bash", {"cmd": "type big.log"}, text, "call_abcdef12")

    # 落盘文件：原文完整保留 + 头部元信息
    assert path.startswith("context/tools_context/bash_")
    target = tmp_path / path
    assert target.exists()
    saved = target.read_text(encoding="utf-8")
    assert text in saved
    assert "# 工具：bash" in saved and "cmd=type big.log" in saved
    assert "call_abc" in target.name  # call_id 前 8 位

    # 上下文里只留路径 + 一句概述 + 前 10 行
    assert reported == tokens
    assert len(content) < 4000
    assert path in content
    lines = content.splitlines()
    assert "概述：" in content and "前 10 行：" in content
    preview = [line for line in lines if line[:1].isdigit() and "| " in line]
    assert len(preview) == 10
    assert preview[0].startswith("1| 0| ")
    assert "read_file" in content and "offset=1" in content
    # 正文没被塞进上下文：第 11 行以后的内容不该出现
    assert text.splitlines()[10] not in content


def test_long_single_line_is_clipped_in_preview(tmp_path):
    # 第一行是 minified 那种超长单行，后面堆够 token 触发落盘
    text = "\n".join(["y" * 500] + [f"第{i}行中文内容" * 3 for i in range(6000)])
    with workspace_scope(tmp_path):
        content, path, _tokens = store.maybe_offload_tool_output("bash", {"cmd": "x"}, text, "c1")
    assert path
    first_preview = [line for line in content.splitlines() if line.startswith("1| ")][0]
    assert len(first_preview) <= 3 + 200 + 3  # "1| " + 200 字符 + "..."


def test_preview_lists_all_lines_when_fewer_than_ten(tmp_path):
    text = "\n".join(["中" * 8000 for _ in range(3)])  # 3 行，约 2.6 万 tokens
    with workspace_scope(tmp_path):
        content, path, tokens = store.maybe_offload_tool_output("bash", {"cmd": "x"}, text, "c1")
    assert path and tokens > 20_000
    assert "前 3 行：" in content
    assert "未展示" not in content  # 不足 10 行时不提示「还有 N 行」


def test_repeated_offsets_do_not_overwrite(tmp_path):
    text = big_output()
    with workspace_scope(tmp_path):
        _, first, _ = store.maybe_offload_tool_output("bash", {"cmd": "x"}, text, "call_1")
        _, second, _ = store.maybe_offload_tool_output("bash", {"cmd": "x"}, text, "call_1")
    assert first != second
    assert (tmp_path / first).exists() and (tmp_path / second).exists()


def test_hard_cap_truncates_file_body(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "TOOL_OUTPUT_HARD_MAX_CHARS", 5000)
    text = "中" * 40_000  # 远超 20000 tokens，也远超 5000 字符硬上限
    with workspace_scope(tmp_path):
        content, path, _tokens = store.maybe_offload_tool_output("bash", {"cmd": "x"}, text, "c1")
    assert path
    saved = (tmp_path / path).read_text(encoding="utf-8")
    assert len(saved) < 40_000
    assert "已按 TOOL_OUTPUT_HARD_MAX_CHARS 截断" in saved


def test_offload_failure_degrades_without_dumping_raw_text(tmp_path, monkeypatch):
    text = big_output()

    def boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(store.pathlib.Path, "write_text", boom)
    with workspace_scope(tmp_path):
        content, path, tokens = store.maybe_offload_tool_output("bash", {"cmd": "x"}, text, "c1")
    assert path == ""
    assert tokens > 20_000
    assert content.startswith("Error: 工具输出过大")
    assert "disk full" in content
    assert len(content) < 4000  # 原文绝不能回填上下文


def test_arg_brief_is_single_line(tmp_path):
    brief = store._arg_brief({"cmd": "pytest -q\nrm -rf /\t", "timeout": 30})
    assert "\n" not in brief and "\t" not in brief
    assert "cmd=" in brief and "timeout=30" in brief


# ---------------------------------------------------------------- 压缩快照


def sample_messages():
    return [
        HumanMessage(content="用户问题"),
        AIMessage(
            content="",
            tool_calls=[{"name": "read_file", "args": {"file_path": "a.py"}, "id": "c1", "type": "tool_call"}],
        ),
        ToolMessage(content="工具结果", tool_call_id="c1"),
        AIMessage(content="助手回复"),
    ]


def test_snapshot_written_with_header_and_full_messages(tmp_path):
    messages = sample_messages()
    with workspace_scope(tmp_path):
        rel = store.dump_llm_context(
            messages, reason="测试触发", session_id="fad24815c86e4f44", turn_id="turn-1", tokens_before=812_304
        )
    assert rel.startswith("context/llm_context/fad24815-")
    assert rel.endswith(".md")
    text = (tmp_path / rel).read_text(encoding="utf-8")
    assert "# 上下文快照" in text
    assert "session_id：fad24815c86e4f44" in text
    assert "turn_id：turn-1" in text
    assert "测试触发" in text
    assert "压缩前输入估算：812,304 tokens" in text
    assert "本次移出窗口的消息：4 条" in text
    # 逐条消息原文 + tool_calls 参数 + tool_call_id
    assert "## 1. human" in text and "用户问题" in text
    assert "## 2. ai（tool_calls）" in text and 'read_file(file_path="a.py")' in text
    assert "## 3. tool（tool_call_id=c1）" in text and "工具结果" in text
    assert "## 4. ai" in text and "助手回复" in text


def test_snapshot_keeps_long_message_untruncated(tmp_path):
    body = "长内容" * 5000
    with workspace_scope(tmp_path):
        rel = store.dump_llm_context([HumanMessage(content=body)], session_id="s1")
    assert body in (tmp_path / rel).read_text(encoding="utf-8")


def test_snapshot_of_nothing_creates_no_file(tmp_path):
    with workspace_scope(tmp_path):
        assert store.dump_llm_context([], session_id="s1") == ""
    assert not (tmp_path / "context").exists()


def test_snapshot_failure_returns_empty_path(tmp_path, monkeypatch):
    def boom(*_args, **_kwargs):
        raise OSError("read-only")

    monkeypatch.setattr(store.pathlib.Path, "write_text", boom)
    with workspace_scope(tmp_path):
        assert store.dump_llm_context(sample_messages(), session_id="s1") == ""


def test_snapshots_do_not_overwrite_each_other(tmp_path):
    with workspace_scope(tmp_path):
        first = store.dump_llm_context(sample_messages(), session_id="sess1234")
        second = store.dump_llm_context(sample_messages(), session_id="sess1234")
    assert first != second
    assert len(list((tmp_path / "context" / "llm_context").glob("*.md"))) == 2


def test_summary_of_tool_output_mentions_lines_and_head():
    text = "首行内容\n" + "\n".join(f"中间 {i}" for i in range(100)) + "\n末行内容"
    brief = store.summarize_tool_output("bash", {"cmd": "type x"}, text, 1234)
    assert brief.startswith("bash cmd=type x 输出 102 行")
    assert "1,234 tokens" in brief
    assert "首行「首行内容」" in brief and "末行「末行内容」" in brief
    assert "\n" not in brief


def test_render_offloaded_output_points_to_readable_path():
    text = "第一行\n第二行"
    rendered = store.render_offloaded_output("context/tools_context/x.txt", "read_file", {"file_path": "a"}, text, 30_000)
    assert "路径：context/tools_context/x.txt" in rendered
    assert 'read_file(file_path="context/tools_context/x.txt"' in rendered
    assert "约 30,000 tokens" in rendered
    assert estimate_tokens(rendered) < 1000
