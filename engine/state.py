"""引擎的数据结构：会话状态与轮次结果。"""

from dataclasses import dataclass, field
from typing import Any

from langchain_core.messages import AnyMessage

DELEGATION_STATUSES = ("queued", "running", "waiting_approval", "completed", "failed", "cancelled")
DELEGATION_ACTIVE_STATUSES = ("queued", "running", "waiting_approval")
DELEGATION_TERMINAL_STATUSES = ("completed", "failed", "cancelled")
DELEGATION_INTERRUPTED_ERROR = "interrupted"


@dataclass
class SessionState:
    """一轮之外持久化/交给 UI 的会话状态（不含轮内游标 summarized*）。"""

    id: str = ""
    title: str = ""
    workspace: str = ""
    created_at: str = ""
    updated_at: str = ""
    messages: list[AnyMessage] = field(default_factory=list)
    summary: str = ""
    todos: list[dict] = field(default_factory=list)
    context_snapshots: list[str] = field(default_factory=list)  # 压缩快照路径（相对工作区，最近的在后）
    delegations: list[dict] = field(default_factory=list)  # 子Agent委派记录（元数据与结果，不含子Agent内部对话）
    pending_notifications: list[dict] = field(default_factory=list)  # 待投递给主Agent的异步委派结果通知（持久化）


@dataclass
class TurnResult:
    """一次 run_turn 的结果：最终状态，以及是否被取消 / 是否出错。"""

    state: SessionState
    cancelled: bool = False
    error: str = ""
    partial: str = ""  # 取消时已经流式输出的部分助手文本（仅供 UI 展示，不入状态）
