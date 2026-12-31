"""斜杠命令纯逻辑测试：命令清单、前缀匹配、解析与帮助文本渲染（不依赖 GUI 框架）。"""

from session.commands import (
    DESKTOP_COMMANDS,
    SlashCommand,
    command_token,
    match_commands,
    parse_command,
    render_command_help,
)

ALL_NAMES = [command.name for command in DESKTOP_COMMANDS]


def test_command_table_is_well_formed():
    assert ALL_NAMES[0] == "/help"
    assert all(name.startswith("/") for name in ALL_NAMES)
    assert len(set(ALL_NAMES)) == len(ALL_NAMES)  # 不重复
    assert all(command.description.strip() for command in DESKTOP_COMMANDS)
    assert {"/help", "/clear", "/memory", "/settings", "/openspec"} <= set(ALL_NAMES)


def test_command_token_only_accepts_single_slash_word():
    assert command_token("/") == "/"
    assert command_token("/cl") == "/cl"
    assert command_token("/clear") == "/clear"
    assert command_token("") is None
    assert command_token("你好") is None
    assert command_token(" /cl") is None  # 前面有空格不算
    assert command_token("/clear now") is None  # 带参数
    assert command_token("/clear\n") is None  # 多行
    assert command_token("看看 /etc/hosts") is None


def test_match_commands_filters_by_prefix():
    assert [c.name for c in match_commands("/")] == ALL_NAMES
    assert [c.name for c in match_commands("/cl")] == ["/clear"]
    assert [c.name for c in match_commands("/s")] == ["/summary", "/settings"]
    assert [c.name for c in match_commands("/SET")] == ["/settings"]  # 不区分大小写
    assert match_commands("/zzz") == []
    assert match_commands("你好") == []
    assert match_commands("/clear now") == []


def test_parse_command_requires_exact_known_name():
    assert parse_command("/clear") == SlashCommand(
        "/clear", "清空当前会话的消息、摘要与任务计划（记忆库保持不变）"
    )
    assert parse_command("  /CLEAR  ") == DESKTOP_COMMANDS[1]  # 去空白、不区分大小写
    assert parse_command("/cl") is None  # 半截不算
    assert parse_command("/clear now") is None
    assert parse_command("/zzz") is None
    assert parse_command("你好") is None
    assert parse_command("") is None


def test_render_command_help_lists_every_command_aligned():
    text = render_command_help()
    lines = text.splitlines()
    assert lines[0].startswith("可用斜杠命令")
    for command in DESKTOP_COMMANDS:
        assert any(line.strip().startswith(command.name) and command.description in line for line in lines)
    assert "Tab" in text and "Esc" in text


def test_match_commands_accepts_custom_table():
    custom = (SlashCommand("/foo", "自定义命令"),)
    assert [c.name for c in match_commands("/f", custom)] == ["/foo"]
    assert match_commands("/f", ()) == []
