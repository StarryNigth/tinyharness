"""引擎事件与运行钩子：替代 print 的结构化事件流。"""

import threading
from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

# 当前正在执行的主Agent工具调用 id（供委派运行时记录 call_id，与 UI 的委派卡片关联）
current_tool_call_id: ContextVar[str] = ContextVar("current_tool_call_id", default="")


class TurnCancelled(Exception):
    """当前轮被用户取消（在工具执行、审批等待等步骤中抛出）"""


class Decision(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    ALWAYS_ALLOW = "always_allow"
    CANCELLED = "cancelled"


@dataclass
class ApprovalRequest:
    turn_id: str
    request_id: str
    name: str
    args: dict
    preview: str = ""
    task_id: str = ""  # 发起调用的子Agent任务 id；主Agent/无子Agent时为空串


# ---------------------------------------------------------------- 事件


@dataclass
class EngineEvent:
    turn_id: str
    seq: int


@dataclass
class Token(EngineEvent):
    text: str = ""
    message_id: str = ""


@dataclass
class MessageComplete(EngineEvent):
    message: dict = field(default_factory=dict)  # message_to_dict 序列化后的 AIMessage


@dataclass
class ToolStarted(EngineEvent):
    call_id: str = ""
    name: str = ""
    args: dict = field(default_factory=dict)
    task_id: str = ""  # 子Agent任务 id；主Agent/无子Agent时为空串


@dataclass
class ToolFinished(EngineEvent):
    call_id: str = ""
    name: str = ""
    content: str = ""
    elapsed_ms: float = 0.0
    ok: bool = True
    denied: bool = False
    offloaded_path: str = ""  # 输出过大已落盘时的文件路径（相对工作区）
    full_output_tokens: int = 0  # 工具原始输出的估算 tokens
    task_id: str = ""  # 子Agent任务 id；主Agent/无子Agent时为空串


@dataclass
class ApprovalRequested(EngineEvent):
    request_id: str = ""
    name: str = ""
    args: dict = field(default_factory=dict)
    preview: str = ""
    task_id: str = ""


@dataclass
class TodosUpdated(EngineEvent):
    todos: list[dict] = field(default_factory=list)


@dataclass
class CompactionNotice(EngineEvent):
    summarized_count: int = 0
    dropped_count: int = 0
    summary_enabled: bool = True
    snapshot_path: str = ""  # 被移出窗口的原文快照（相对工作区），写盘失败时为空
    tokens_before: int = 0  # 压缩前的输入估算
    tokens_after: int = 0  # 压缩后的输入估算


@dataclass
class SummaryUpdated(EngineEvent):
    summary: str = ""


@dataclass
class SummaryFailed(EngineEvent):
    error: str = ""


@dataclass
class ErrorEvent(EngineEvent):
    message: str = ""


@dataclass
class MaxTurnsReached(EngineEvent):
    limit: int = 0
    llm_calls: int = 0


@dataclass
class TurnCompleted(EngineEvent):
    state: Any = None  # SessionState


@dataclass
class TurnCancelledEvent(EngineEvent):
    state: Any = None  # SessionState
    reason: str = ""


@dataclass
class DelegationCreated(EngineEvent):
    task_id: str = ""
    role: str = ""
    title: str = ""
    goal: str = ""
    tools: list[str] = field(default_factory=list)
    status: str = "queued"
    call_id: str = ""
    mode: str = "async"
    created_at: str = ""


@dataclass
class DelegationUpdated(EngineEvent):
    task_id: str = ""
    role: str = ""
    title: str = ""
    status: str = ""
    instructions: str = ""


@dataclass
class DelegationProgress(EngineEvent):
    task_id: str = ""
    role: str = ""
    title: str = ""
    status: str = ""
    elapsed_ms: float = 0.0
    tokens_estimated: int = 0
    tokens_input: int = 0
    tokens_output: int = 0
    tokens_final: bool = False


@dataclass
class DelegationFinished(EngineEvent):
    task_id: str = ""
    role: str = ""
    title: str = ""
    status: str = ""
    result_summary: str = ""
    error: str = ""
    elapsed_ms: float = 0.0
    tokens_estimated: int = 0
    tokens_input: int = 0
    tokens_output: int = 0
    tokens_final: bool = False


EVENT_TYPES = (
    Token,
    MessageComplete,
    ToolStarted,
    ToolFinished,
    ApprovalRequested,
    TodosUpdated,
    CompactionNotice,
    SummaryUpdated,
    SummaryFailed,
    ErrorEvent,
    MaxTurnsReached,
    TurnCompleted,
    TurnCancelledEvent,
    DelegationCreated,
    DelegationUpdated,
    DelegationProgress,
    DelegationFinished,
)


class EventBus:
    """为当前轮的事件统一填写 turn_id 与单调递增的 seq"""

    def __init__(self, turn_id: str, sink: Callable | None = None):
        self.turn_id = turn_id
        self._sink = sink
        self._seq = 0

    def emit(self, event_cls: type, **fields):
        self._seq += 1
        event = event_cls(turn_id=self.turn_id, seq=self._seq, **fields)
        if self._sink is not None:
            self._sink(event)
        return event


# ---------------------------------------------------------------- 钩子


def _always_allow(request: ApprovalRequest) -> Decision:
    return Decision.ALLOW


@dataclass
class Hooks:
    """调用方（终端 / 桌面控制器 / 测试）提供给引擎的回调"""

    sink: Callable[[EngineEvent], None] | None = None
    approve: Callable[[ApprovalRequest], Decision] = _always_allow
    cancel_event: threading.Event | None = None
    sanitize: Callable[[str], str] | None = None  # 错误信息脱敏（替换掉 API Key）
    # 自动放行策略：返回 True 的危险工具调用直接执行，不发 ApprovalRequested、不等审批
    auto_approve: Callable[[ApprovalRequest], bool] | None = None
    # 每次模型调用完成后回报：（输入估算、输出估算、真实输入 tokens、真实输出 tokens）
    on_usage: Callable[[int, int, int, int], None] | None = None


@dataclass
class RunHooks:
    """引擎内部（graph 节点里）使用的运行上下文"""

    bus: EventBus
    approve: Callable[[ApprovalRequest], Decision] = _always_allow
    cancel_event: threading.Event = field(default_factory=threading.Event)
    always_allowed: set[str] = field(default_factory=set)
    partial: list[str] = field(default_factory=list)  # 已流式发出的助手文本
    auto_approve: Callable[[ApprovalRequest], bool] | None = None
    task_id: str = ""  # 子Agent任务 id；主Agent/无子Agent时为空串
    write_lock: Any = None  # asyncio.Lock | None：写工具（写/改/删/bash）串行化
    steer: Callable[[], list[str]] | None = None  # 每次模型调用前取回追加指令
    notices: Callable[[], list[str]] | None = None  # 每次模型调用前取回系统提示通知（可能为待确认批次）
    on_notices_delivered: Callable[[], None] | None = None  # 模型调用成功后确认通知已送达
    on_notices_released: Callable[[], None] | None = None  # 模型调用失败/取消时释放通知回待投递队列
    on_usage: Callable[[int, int, int, int], None] | None = None  # 每次模型调用后回报 token 用量
