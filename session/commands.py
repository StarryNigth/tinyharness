"""桌面端斜杠命令：清单、匹配与解析（纯逻辑，不依赖 Qt，可单独测试）。

终端版命令在 tinycoder.py 的 COMMAND_HELP / main() 里；桌面端有自己的清单（/exit 不适用，
多了 /settings，/memory 是打开设置里的记忆库标签页），由 MainWindow._run_command() 分发执行。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class SlashCommand:
    name: str  # 含前导 "/"，例如 "/clear"
    description: str  # 弹窗与 /help 里显示的一句说明


# 顺序即弹窗里的排列顺序：常用的放前面
DESKTOP_COMMANDS: tuple[SlashCommand, ...] = (
    SlashCommand("/help", "列出全部斜杠命令"),
    SlashCommand("/clear", "清空当前会话的消息、摘要与任务计划（记忆库保持不变）"),
    SlashCommand("/todos", "查看当前任务计划（write_todos 维护的待办清单）"),
    SlashCommand("/summary", "查看被挤出窗口的旧对话摘要"),
    SlashCommand("/history", "查看会话窗口规模（消息条数、估算 tokens、占窗口百分比）"),
    SlashCommand("/memory", "打开设置里的记忆库标签页"),
    SlashCommand("/openspec", "查看 OpenSpec 状态（根目录、变更、规格、校验结果）"),
    SlashCommand("/settings", "打开设置对话框"),
)


def command_token(text: str) -> str | None:
    """输入里正在打的命令词（如 "/cl"）。

    只有整段输入是「以 / 开头、不含空白」的单个词时才算命令场景，其它一律返回 None
    （带参数、多行、普通消息都不弹补全）。
    """
    if not text or not text.startswith("/"):
        return None
    if any(ch.isspace() for ch in text):
        return None
    return text


def match_commands(text: str, commands: tuple[SlashCommand, ...] = DESKTOP_COMMANDS) -> list[SlashCommand]:
    """按前缀匹配候选命令（不区分大小写）；不是命令场景时返回空列表"""
    token = command_token(text)
    if token is None:
        return []
    prefix = token.lower()
    return [command for command in commands if command.name.lower().startswith(prefix)]


def parse_command(text: str, commands: tuple[SlashCommand, ...] = DESKTOP_COMMANDS) -> SlashCommand | None:
    """整段输入正好是一条已知命令时返回它（去首尾空白、不区分大小写），否则返回 None"""
    token = command_token((text or "").strip())
    if token is None:
        return None
    lowered = token.lower()
    for command in commands:
        if command.name.lower() == lowered:
            return command
    return None


def render_command_help(commands: tuple[SlashCommand, ...] = DESKTOP_COMMANDS) -> str:
    """命令清单文本（/help 的结果）：对齐命令名与说明"""
    width = max(len(command.name) for command in commands)
    lines = ["可用斜杠命令（在输入框里输入 / 会自动弹出候选）："]
    lines += [f"  {command.name.ljust(width)}  {command.description}" for command in commands]
    lines.append("直接输入其它内容即与助手对话；Esc 关闭候选弹窗，Tab / Enter 补全。")
    return "\n".join(lines)
