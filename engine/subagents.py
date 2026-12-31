"""父子 Agent 委派运行时：角色配置、最小授权、隔离上下文、异步执行、生命周期与结果回流。

设计要点（见 openspec/changes/add-subagent-framework/design.md）：
- 主 Agent 只绑定编排工具：write_todos、remember、delegate_task/update_delegation/cancel_delegation/list_delegations
- 每个委派是独立子 Agent 实例：自己的 SessionState（消息/摘要/局部计划）、cancel_event、EventBus 与状态记录
- 子 Agent 异步运行（asyncio task），主 Agent 的主轮次照常结束；结果摘要进入待处理通知，在下一次主 Agent 模型调用时注入
- 写工具通过每个工作区一把 asyncio.Lock 串行化；审批请求带上 task_id 便于归属与取消
- 委派记录持久化进 SessionState.delegations；重启后非终态记录按 failed(interrupted) 恢复且不自动恢复执行
"""

import asyncio
import copy
import json
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone

from langchain_core.tools import StructuredTool

from engine.events import (
    ApprovalRequested,
    DelegationCreated,
    DelegationFinished,
    DelegationProgress,
    DelegationUpdated,
    EventBus,
    Hooks,
    MessageComplete,
    Token,
    ToolFinished,
    ToolStarted,
    current_tool_call_id,
)
from engine.prompt import build_role_prompt
from engine.runner import run_turn
from engine.serialization import normalize_delegation, normalize_notification
from engine.state import (
    DELEGATION_TERMINAL_STATUSES,
    SessionState,
    TurnResult,
)
from engine.tokens import estimate_tokens
from tools import remember, tools_map, write_todos

RESULT_SUMMARY_MAX_CHARS = 4000
DELEGATION_TOOL_NAMES = frozenset(
    {
        "delegate_task",
        "start_delegation",
        "update_delegation",
        "cancel_delegation",
        "list_delegations",
    }
)


@dataclass(frozen=True)
class RoleProfile:
    name: str
    description: str
    core_tools: tuple[str, ...]
    optional_tools: tuple[str, ...]
    system_prompt: str

    @property
    def allowed_tools(self) -> tuple[str, ...]:
        return self.core_tools + self.optional_tools


ROLE_PROFILES: dict[str, RoleProfile] = {
    "researcher": RoleProfile(
        name="researcher",
        description="只读调研子Agent：探索代码库、查资料、定位实现与规格",
        core_tools=("read_file", "grep", "glob", "web_search"),
        optional_tools=("openspec_list", "openspec_show", "openspec_validate"),
        system_prompt=(
            "你负责只读调研：用 read_file / grep / glob 探索工作区代码与结构，"
            "需要最新外部信息时用 web_search 联网搜索并给出来源 URL；"
            "任务涉及 OpenSpec 时可用获授的 openspec_list / openspec_show / openspec_validate 查看规格。\n"
            "不要修改任何文件。请在结论中给出关键文件与行号、要点摘要、外部链接与未决问题。"
        ),
    ),
    "implementer": RoleProfile(
        name="implementer",
        description="编码实现子Agent：按任务简报读写/修改工作区文件",
        core_tools=("read_file", "grep", "glob", "write_file", "edit_file"),
        optional_tools=("delete", "bash", "write_todos"),
        system_prompt=(
            "你负责实现任务：阅读相关代码后用 write_file / edit_file 修改文件"
            "（获授时可使用 delete / bash / write_todos）。只改动任务范围内必要的文件，保持现有代码风格。\n"
            "完成后汇报：改动文件清单、变更摘要、执行过的命令、未决问题或需要主Agent注意的风险。"
        ),
    ),
    "verifier": RoleProfile(
        name="verifier",
        description="验证子Agent：运行测试/类型检查/构建，复现问题与评审改动",
        core_tools=("bash", "read_file", "grep", "glob"),
        optional_tools=("write_file", "edit_file", "openspec_validate"),
        system_prompt=(
            "你负责验证：用 bash 运行测试、类型检查或构建，或阅读代码复现问题、评审改动；"
            "仅在任务明确要求时编辑测试文件（需获授 write_file / edit_file）。\n"
            "请汇报执行的命令与结果、失败详情或复现步骤、对照需求的通过/失败结论与风险遗漏。"
        ),
    ),
    "spec-writer": RoleProfile(
        name="spec-writer",
        description="OpenSpec 规格文档子Agent：编写与维护变更文档与规格",
        core_tools=(
            "openspec_list",
            "openspec_show",
            "openspec_validate",
            "openspec_instructions",
            "read_file",
            "grep",
            "glob",
            "write_file",
            "edit_file",
        ),
        optional_tools=("bash",),
        system_prompt=(
            "你负责 OpenSpec 文档：用 openspec_list / openspec_show / openspec_instructions 了解现状与写作要求，"
            "在 openspec/ 下用 write_file / edit_file 编写或更新 proposal / specs / design / tasks，"
            "并用 openspec_validate 校验（获授 bash 时可执行 openspec CLI 的校验/归档命令）。\n"
            "完成后汇报创建/修改的路径、规格增量要点与校验结果。"
        ),
    ),
}


def validate_grant(role: str, tools: list[str] | None) -> tuple[RoleProfile | None, list[str], str]:
    """校验角色与工具授权，返回 (profile, 授予的工具列表, 错误信息)"""
    name = str(role or "").strip()
    profile = ROLE_PROFILES.get(name)
    if profile is None:
        return None, [], f"未知的子Agent角色：{name}（可用：{', '.join(ROLE_PROFILES)}）"
    if tools is None:
        return profile, list(profile.core_tools), ""
    if not isinstance(tools, (list, tuple)):
        return profile, [], "tools 必须是工具名数组"
    granted: list[str] = []
    for item in tools:
        tool_name = str(item or "").strip()
        if not tool_name:
            continue
        if tool_name in DELEGATION_TOOL_NAMES:
            return profile, [], f"子Agent 不能获得委派工具：{tool_name}"
        if tool_name not in profile.allowed_tools:
            return profile, [], (
                f"角色 {profile.name} 不允许使用工具：{tool_name}（可用：{', '.join(profile.allowed_tools)}）"
            )
        if tool_name not in granted:
            granted.append(tool_name)
    if not granted:
        return profile, [], "tools 不能为空：至少授予一个角色允许的工具"
    return profile, granted, ""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clip(text: str, limit: int = RESULT_SUMMARY_MAX_CHARS) -> str:
    text = str(text or "")
    if len(text) <= limit:
        return text
    return text[:limit] + "..."


def _content_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                parts.append(str(block.get("text", "")))
        return "".join(parts)
    return str(content or "")


def result_summary_of(result: TurnResult) -> str:
    """从 TurnResult 提取交给主Agent的结果摘要（最后一条有内容的 AI 回复；取消时用 partial）"""
    if result.cancelled:
        return _clip(str(result.partial or "").strip())
    if result.error:
        return ""
    for message in reversed(result.state.messages):
        if getattr(message, "type", "") == "ai":
            text = _content_text(getattr(message, "content", "")).strip()
            if text:
                return _clip(text)
    return ""


def render_delegation_notification(item: dict) -> str:
    """把一条待投递通知渲染为注入主Agent系统提示的 <task-notification> 块"""
    lines = [
        "<task-notification>",
        f"task_id={item.get('task_id', '')} role={item.get('role', '')} "
        f"title={item.get('title') or '（无标题）'} status={item.get('status', '')}",
    ]
    summary = str(item.get("summary") or "").strip()
    if summary:
        lines.append(f"summary：{summary}")
    error = str(item.get("error") or "").strip()
    if error:
        lines.append(f"error：{error}")
    lines.append("</task-notification>")
    return "\n".join(lines)


def format_result_digest(record: dict) -> str:
    """同步委派返回给主模型的工具结果摘要（状态 + 摘要 + 错误）"""
    task_id = record.get("task_id", "")
    role = record.get("role", "")
    title = record.get("title") or "（无标题）"
    status = record.get("status", "")
    result = record.get("result") if isinstance(record.get("result"), dict) else {}
    summary = str(result.get("summary") or "").strip()
    error = str(record.get("error") or "").strip()
    lines = [f"子Agent任务 {task_id}（{role}｜{title}）已结束：{status}"]
    if summary:
        lines.append(f"结果摘要：{summary}")
    if error:
        lines.append(f"错误：{error}")
    return "\n".join(lines)


PROGRESS_THROTTLE_SECONDS = 0.2


def _args_summary(args) -> str:
    """把工具参数压成一行摘要（持久化到步骤时间线，不含完整输出）"""
    if not isinstance(args, dict) or not args:
        return ""
    preferred = ("cmd", "file_path", "path", "name", "pattern", "goal", "role")
    for key in preferred:
        value = args.get(key)
        if isinstance(value, (str, int, float)) and str(value):
            text = f"{key}={value}"
            return text[:120] + ("…" if len(text) > 120 else "")
    key, value = next(iter(args.items()))
    if isinstance(value, str):
        rendered = value
    else:
        try:
            rendered = json.dumps(value, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            rendered = str(value)
    text = f"{key}={rendered}"
    return text[:120] + ("…" if len(text) > 120 else "")


@dataclass
class _Delegation:
    task_id: str
    role: str
    title: str
    goal: str
    tools: list[str]
    status: str = "queued"
    created_at: str = ""
    updated_at: str = ""
    result: dict | None = None
    error: str = ""
    call_id: str = ""
    mode: str = "async"
    elapsed_ms: float = 0.0
    tokens_estimated: int = 0
    tokens_input: int = 0
    tokens_output: int = 0
    tokens_final: bool = False
    steps: list[dict] = field(default_factory=list)
    # 运行时字段（不持久化）
    messages: list = field(default_factory=list)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    task: object | None = None
    pending_inputs: list[str] = field(default_factory=list)
    started_mono: float | None = None
    completed_estimate: int = 0
    streamed_estimate: int = 0
    usage_input_sum: int = 0
    usage_output_sum: int = 0
    usage_seen: bool = False
    last_progress_mono: float = 0.0

    def record(self) -> dict:
        return {
            "task_id": self.task_id,
            "role": self.role,
            "title": self.title,
            "goal": self.goal,
            "tools": list(self.tools),
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "result": copy.deepcopy(self.result) if isinstance(self.result, dict) else None,
            "error": self.error,
            "call_id": self.call_id,
            "mode": self.mode,
            "elapsed_ms": float(self.elapsed_ms),
            "tokens_estimated": int(self.tokens_estimated),
            "tokens_input": int(self.tokens_input),
            "tokens_output": int(self.tokens_output),
            "tokens_final": bool(self.tokens_final),
            "steps": copy.deepcopy(self.steps),
        }


class SubagentRuntime:
    """单个会话/工作区作用域内的子Agent运行时（可跨多个主轮次存活）"""

    def __init__(
        self,
        session_id: str,
        workspace,
        *,
        approve=None,
        auto_approve=None,
        sanitize=None,
        event_sink=None,
        on_change=None,
        cancel_approvals=None,
        model=None,
    ):
        self.session_id = str(session_id or "")
        self.workspace = str(workspace) if workspace else ""
        self._approve = approve
        self._auto_approve = auto_approve
        self._sanitize = sanitize
        self._event_sink = event_sink
        self._on_change = on_change
        self._cancel_approvals = cancel_approvals
        self._model = model
        self._lock = threading.RLock()
        self._writes_lock = threading.Lock()
        self._workspace_locks: dict[str, asyncio.Lock] = {}
        self._records: dict[str, _Delegation] = {}
        self._buses: dict[str, EventBus] = {}
        self._pending_notifications: list[dict] = []
        self._in_flight_notifications: list[dict] | None = None
        self._in_flight_token = ""
        self._wake_callback = None
        self._closed = False
        self._loop: asyncio.AbstractEventLoop | None = None

    # ------------------------------------------------------------ 循环 / 模型绑定
    def set_loop(self, loop: asyncio.AbstractEventLoop | None) -> None:
        self._loop = loop

    def bind_model(self, model) -> None:
        """主轮次开始时绑定当轮模型并记录事件循环"""
        self._model = model
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            pass

    def set_wake_callback(self, callback) -> None:
        """设置异步委派完成入队通知时的唤醒回调（SessionLoop 使用）"""
        self._wake_callback = callback

    def _invoke_wake(self) -> None:
        callback = self._wake_callback
        if callback is None or self._closed:
            return
        loop = self._loop
        try:
            if loop is not None and loop.is_running():
                loop.call_soon_threadsafe(callback)
            else:
                callback()
        except Exception:
            pass

    # ------------------------------------------------------------ 内部：事件 / 持久化钩子
    def _bus_for(self, task_id: str) -> EventBus:
        bus = self._buses.get(task_id)
        if bus is None:
            bus = EventBus(task_id, self._handle_engine_event)
            self._buses[task_id] = bus
        return bus

    def _emit(self, bus_id: str, event_cls: type, **fields) -> None:
        with self._lock:
            bus = self._bus_for(bus_id)
            bus.emit(event_cls, **fields)

    def _handle_engine_event(self, event) -> None:
        task_id = getattr(event, "task_id", "") or getattr(event, "turn_id", "")
        with self._lock:
            delegation = self._records.get(task_id)
        if delegation is not None:
            if isinstance(event, Token):
                with self._lock:
                    if delegation.status not in DELEGATION_TERMINAL_STATUSES:
                        delegation.streamed_estimate += estimate_tokens(getattr(event, "text", "") or "")
                self._emit_progress(delegation)
            elif isinstance(event, ToolStarted):
                self._on_subagent_tool_started(delegation, event)
            elif isinstance(event, ToolFinished):
                self._on_subagent_tool_finished(delegation, event)
        if isinstance(event, ApprovalRequested):
            self._set_runtime_status(task_id, "waiting_approval", allowed_from=("running",))
        elif isinstance(event, (ToolFinished, MessageComplete)):
            self._set_runtime_status(task_id, "running", allowed_from=("waiting_approval",))
        sink = self._event_sink
        if sink is not None and not self._closed:
            try:
                sink(event)
            except Exception:
                pass

    def _set_runtime_status(self, task_id: str, status: str, allowed_from: tuple[str, ...]) -> None:
        changed_delegation = None
        with self._lock:
            delegation = self._records.get(task_id)
            if delegation is not None and delegation.status in allowed_from:
                delegation.status = status
                delegation.updated_at = _now()
                changed_delegation = delegation
        if changed_delegation is not None:
            self._notify_change()
            self._emit_progress(changed_delegation, force=True)

    # ------------------------------------------------------------ 进度遥测（时间线 / token / 耗时）
    def _live_elapsed_ms(self, delegation: _Delegation) -> float:
        if delegation.started_mono is not None and delegation.status not in DELEGATION_TERMINAL_STATUSES:
            return max(delegation.elapsed_ms, (time.monotonic() - delegation.started_mono) * 1000.0)
        return float(delegation.elapsed_ms)

    def _emit_progress(self, delegation: _Delegation, *, force: bool = False) -> None:
        if delegation.status in DELEGATION_TERMINAL_STATUSES:
            return
        now = time.monotonic()
        if not force and (now - delegation.last_progress_mono) < PROGRESS_THROTTLE_SECONDS:
            return
        delegation.last_progress_mono = now
        elapsed_ms = self._live_elapsed_ms(delegation)
        with self._lock:
            estimated = delegation.completed_estimate + delegation.streamed_estimate
            delegation.tokens_estimated = max(delegation.tokens_estimated, estimated)
            delegation.elapsed_ms = elapsed_ms
            tokens_estimated = delegation.tokens_estimated
            tokens_input = delegation.usage_input_sum if delegation.usage_seen else 0
            tokens_output = delegation.usage_output_sum if delegation.usage_seen else 0
            role, title, status = delegation.role, delegation.title, delegation.status
        self._emit(
            delegation.task_id,
            DelegationProgress,
            task_id=delegation.task_id,
            role=role,
            title=title,
            status=status,
            elapsed_ms=elapsed_ms,
            tokens_estimated=tokens_estimated,
            tokens_input=tokens_input,
            tokens_output=tokens_output,
            tokens_final=False,
        )

    def _make_usage_callback(self, task_id: str):
        def on_usage(input_estimate: int, output_estimate: int, usage_input: int, usage_output: int) -> None:
            with self._lock:
                delegation = self._records.get(task_id)
                if delegation is None or delegation.status in DELEGATION_TERMINAL_STATUSES:
                    return
                delegation.completed_estimate += max(0, int(input_estimate)) + max(0, int(output_estimate))
                delegation.streamed_estimate = 0
                if usage_input or usage_output:
                    delegation.usage_input_sum += max(0, int(usage_input))
                    delegation.usage_output_sum += max(0, int(usage_output))
                    delegation.usage_seen = True
                delegation.tokens_estimated = max(
                    delegation.tokens_estimated, delegation.completed_estimate
                )
            self._emit_progress(delegation, force=True)

        return on_usage

    def _on_subagent_tool_started(self, delegation: _Delegation, event: ToolStarted) -> None:
        with self._lock:
            if delegation.status in DELEGATION_TERMINAL_STATUSES:
                return
            delegation.steps.append(
                {
                    "call_id": str(event.call_id or ""),
                    "name": str(event.name or ""),
                    "args_summary": _args_summary(event.args),
                    "status": "running",
                    "elapsed_ms": 0.0,
                    "ok": True,
                    "denied": False,
                }
            )
        self._emit_progress(delegation, force=True)
        self._notify_change()

    def _on_subagent_tool_finished(self, delegation: _Delegation, event: ToolFinished) -> None:
        call_id = str(event.call_id or "")
        with self._lock:
            if delegation.status in DELEGATION_TERMINAL_STATUSES:
                return
            target = None
            for step in reversed(delegation.steps):
                if step.get("call_id") == call_id and step.get("status") == "running":
                    target = step
                    break
            if target is None:
                target = {
                    "call_id": call_id,
                    "name": str(event.name or ""),
                    "args_summary": "",
                    "status": "done",
                    "elapsed_ms": 0.0,
                    "ok": True,
                    "denied": False,
                }
                delegation.steps.append(target)
            target["status"] = "done"
            target["name"] = str(event.name or target.get("name") or "")
            target["elapsed_ms"] = float(event.elapsed_ms or 0.0)
            target["ok"] = bool(event.ok)
            target["denied"] = bool(event.denied)
        self._emit_progress(delegation, force=True)
        self._notify_change()

    def _notify_change(self) -> None:
        callback = self._on_change
        if callback is None or self._closed:
            return
        try:
            callback(self.export_records())
        except Exception:
            pass

    def _write_lock_for(self, workspace: str) -> asyncio.Lock:
        key = str(workspace or "")
        with self._writes_lock:
            lock = self._workspace_locks.get(key)
            if lock is None:
                lock = asyncio.Lock()
                self._workspace_locks[key] = lock
            return lock

    # ------------------------------------------------------------ 委派管理（线程安全，供主Agent工具调用）
    def _create_delegation(
        self,
        role: str,
        goal: str,
        title: str = "",
        tools: list[str] | None = None,
        *,
        mode: str = "async",
        call_id: str | None = None,
    ) -> tuple[_Delegation | None, str]:
        profile, granted, error = validate_grant(role, tools)
        if error or profile is None:
            return None, error
        goal_text = str(goal or "").strip()
        if not goal_text:
            return None, "goal 不能为空（说明要交给子Agent完成的任务）"
        task_id = uuid.uuid4().hex[:12]
        now = _now()
        title_text = str(title or "").strip() or goal_text[:40]
        resolved_call_id = str(call_id) if call_id is not None else current_tool_call_id.get()
        delegation = _Delegation(
            task_id=task_id,
            role=profile.name,
            title=title_text,
            goal=goal_text,
            tools=granted,
            status="queued",
            created_at=now,
            updated_at=now,
            call_id=resolved_call_id,
            mode="sync" if mode == "sync" else "async",
        )
        with self._lock:
            self._records[task_id] = delegation
        self._emit(
            task_id,
            DelegationCreated,
            task_id=task_id,
            role=profile.name,
            title=title_text,
            goal=goal_text,
            tools=granted,
            status="queued",
            call_id=delegation.call_id,
            mode=delegation.mode,
            created_at=now,
        )
        self._notify_change()
        return delegation, ""

    def delegate(
        self,
        role: str,
        goal: str,
        title: str = "",
        tools: list[str] | None = None,
        *,
        call_id: str | None = None,
    ) -> str:
        delegation, error = self._create_delegation(
            role, goal, title, tools, mode="async", call_id=call_id
        )
        if delegation is None:
            return f"Error: {error}"
        try:
            self._schedule(delegation)
        except Exception as exc:
            self._finish(delegation, "failed", "", f"无法启动子Agent：{exc}")
            return f"Error: 无法启动子Agent：{exc}"
        profile_name = delegation.role
        task_id = delegation.task_id
        return (
            f"已创建子Agent任务 {task_id}（角色：{profile_name}，状态：queued），子Agent在后台异步执行。"
            "完成后会以 <task-notification> 通知主循环；可用 list_delegations 查看状态与结果、"
            "update_delegation 追加指令、cancel_delegation 取消。"
        )

    async def run_and_wait(
        self,
        role: str,
        goal: str,
        title: str = "",
        tools: list[str] | None = None,
        *,
        call_id: str | None = None,
    ) -> str:
        """同步委派：启动子Agent并等待其结束，返回结果摘要文本（失败/取消也返回摘要，不向主循环抛错）"""
        delegation, error = self._create_delegation(
            role, goal, title, tools, mode="sync", call_id=call_id
        )
        if delegation is None:
            return f"Error: {error}"
        try:
            task = self._start_task_now(delegation)
        except Exception as exc:
            self._finish(delegation, "failed", "", f"无法启动子Agent：{exc}")
            return self._digest_for(delegation.task_id)
        try:
            await task
        except asyncio.CancelledError:
            self._cancel_sync_child(delegation)
            raise
        return self._digest_for(delegation.task_id)

    def _digest_for(self, task_id: str) -> str:
        with self._lock:
            delegation = self._records.get(task_id)
            record = delegation.record() if delegation is not None else None
        if record is None:
            return f"Error: 未找到子Agent任务：{task_id}"
        return format_result_digest(record)

    def _cancel_approvals_for(self, task_id: str) -> None:
        cancel_approvals = self._cancel_approvals
        if cancel_approvals is not None:
            try:
                cancel_approvals(task_id)
            except Exception:
                pass

    def _cancel_sync_child(self, delegation: _Delegation) -> None:
        """取消同步委派的子Agent并解挂其审批，立即收敛为 cancelled 记录"""
        delegation.cancel_event.set()
        self._cancel_approvals_for(delegation.task_id)
        task = delegation.task
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()
        if delegation.status not in DELEGATION_TERMINAL_STATUSES:
            self._finish(delegation, "cancelled", "", "已取消")

    def _start_task_now(self, delegation: _Delegation) -> asyncio.Task:
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            pass
        task = asyncio.create_task(self._run(delegation))
        with self._lock:
            delegation.task = task
        return task

    def _schedule(self, delegation: _Delegation) -> None:
        loop = self._loop
        if loop is None or not loop.is_running():
            raise RuntimeError("SubagentRuntime 未绑定运行中的事件循环")
        task_id = delegation.task_id

        def start() -> None:
            if delegation.status in DELEGATION_TERMINAL_STATUSES:
                return
            task = asyncio.create_task(self._run(delegation))
            with self._lock:
                delegation.task = task

        loop.call_soon_threadsafe(start)

    def update(self, task_id: str, instructions: str) -> str:
        text = str(instructions or "").strip()
        if not text:
            return "Error: instructions 不能为空（说明要追加给子Agent的新指令）"
        role = title = status = ""
        with self._lock:
            delegation = self._records.get(str(task_id or "").strip())
            if delegation is None:
                return f"Error: 未找到子Agent任务：{task_id}"
            if delegation.status in DELEGATION_TERMINAL_STATUSES:
                return f"Error: 子Agent任务 {task_id} 已结束（{delegation.status}），不能更新"
            delegation.goal = f"{delegation.goal}\n[更新指令] {text}"
            delegation.pending_inputs.append(text)
            delegation.updated_at = _now()
            role, title, status = delegation.role, delegation.title, delegation.status
        self._emit(
            task_id,
            DelegationUpdated,
            task_id=task_id,
            role=role,
            title=title,
            status=status,
            instructions=text,
        )
        self._notify_change()
        return f"已更新子Agent任务 {task_id} 的指令（将在其下一次模型调用前送达）。"

    def cancel(self, task_id: str) -> str:
        key = str(task_id or "").strip()
        with self._lock:
            delegation = self._records.get(key)
            if delegation is None:
                return f"Error: 未找到子Agent任务：{task_id}"
            if delegation.status in DELEGATION_TERMINAL_STATUSES:
                return f"Error: 子Agent任务 {task_id} 已结束（{delegation.status}），不能取消"
            delegation.cancel_event.set()
            was_queued = delegation.status == "queued"
        self._cancel_approvals_for(key)
        if was_queued:
            self._finish(delegation, "cancelled", "", "已取消")
        return f"已请求取消子Agent任务 {task_id}。"

    def list_delegations(self) -> str:
        with self._lock:
            items = list(self._records.values())
        if not items:
            return "（当前没有子Agent任务）"
        lines = []
        for delegation in sorted(items, key=lambda d: d.created_at):
            result = delegation.result or {}
            summary = _clip(str(result.get("summary") or ""), 200)
            line = (
                f"- {delegation.task_id} [{delegation.status}] {delegation.role}｜"
                f"{delegation.title or '（无标题）'}｜工具：{','.join(delegation.tools) or '无'}"
            )
            if summary:
                line += f"｜结果摘要：{summary}"
            if delegation.error:
                line += f"｜错误：{delegation.error}"
            lines.append(line)
        return "\n".join(lines)

    def take_notifications(self) -> list[str]:
        """把待投递通知取出到 in-flight 批次并返回渲染文本。

        - 已有 in-flight 批次时不重复取（同一模型调用的重入/第二次迭代不会重复投递）
        - 模型调用成功后调用 ack_notifications 确认；失败/取消调用 release_notifications 放回队首
        """
        with self._lock:
            if self._in_flight_notifications is not None:
                return []
            if not self._pending_notifications:
                return []
            self._in_flight_notifications = list(self._pending_notifications)
            self._pending_notifications.clear()
            self._in_flight_token = uuid.uuid4().hex
            in_flight = list(self._in_flight_notifications)
        return [render_delegation_notification(item) for item in in_flight]

    def ack_notifications(self, token: str | None = None) -> None:
        """确认 in-flight 通知已成功送达模型：永久移除并触发持久化同步"""
        with self._lock:
            if self._in_flight_notifications is None:
                return
            if token is not None and token != self._in_flight_token:
                return
            self._in_flight_notifications = None
            self._in_flight_token = ""
        self._notify_change()

    def release_notifications(self, token: str | None = None) -> None:
        """模型调用取消/失败：把 in-flight 通知放回待投递队列队首（不丢失、不重复）"""
        with self._lock:
            if self._in_flight_notifications is None:
                return
            if token is not None and token != self._in_flight_token:
                return
            released = list(self._in_flight_notifications)
            known_ids = {item.get("id") for item in self._pending_notifications}
            front = [item for item in released if item.get("id") not in known_ids]
            self._pending_notifications = front + list(self._pending_notifications)
            self._in_flight_notifications = None
            self._in_flight_token = ""
        self._notify_change()

    def has_pending_notifications(self) -> bool:
        with self._lock:
            return bool(self._pending_notifications)

    def pending_notifications_snapshot(self) -> list[dict]:
        """当前所有尚未确认送达的通知（含 in-flight 批次），按投递顺序"""
        with self._lock:
            items = list(self._pending_notifications)
            if self._in_flight_notifications:
                items = list(self._in_flight_notifications) + items
            return [copy.deepcopy(item) for item in items]

    def clear_pending_notifications(self) -> None:
        with self._lock:
            self._pending_notifications.clear()
            self._in_flight_notifications = None
            self._in_flight_token = ""
        self._notify_change()

    def export_records(self) -> list[dict]:
        with self._lock:
            return [delegation.record() for delegation in self._records.values()]

    def records(self) -> list[dict]:
        return self.export_records()

    # ------------------------------------------------------------ 状态同步 / 恢复 / 清理
    def sync_into_state(self, state: SessionState) -> SessionState:
        records = self.export_records()
        pending = self.pending_notifications_snapshot()
        if records == list(state.delegations or []) and pending == list(
            state.pending_notifications or []
        ):
            return state
        return replace(state, delegations=records, pending_notifications=pending)

    def restore_from_state(self, state: SessionState) -> None:
        with self._lock:
            self._records.clear()
            self._buses.clear()
            self._pending_notifications.clear()
            self._in_flight_notifications = None
            self._in_flight_token = ""
            for raw in state.delegations or []:
                if not isinstance(raw, dict) or not raw.get("task_id"):
                    continue
                item = normalize_delegation(raw)
                self._records[item["task_id"]] = _Delegation(
                    task_id=item["task_id"],
                    role=item["role"],
                    title=item["title"],
                    goal=item["goal"],
                    tools=list(item["tools"]),
                    status=item["status"],
                    created_at=item["created_at"],
                    updated_at=item["updated_at"],
                    result=item["result"],
                    error=item["error"],
                    call_id=str(item.get("call_id") or ""),
                    mode=str(item.get("mode") or "async"),
                    elapsed_ms=float(item.get("elapsed_ms") or 0.0),
                    tokens_estimated=int(item.get("tokens_estimated") or 0),
                    tokens_input=int(item.get("tokens_input") or 0),
                    tokens_output=int(item.get("tokens_output") or 0),
                    tokens_final=bool(item.get("tokens_final", False)),
                    steps=copy.deepcopy(item.get("steps") or []),
                )
            for raw in state.pending_notifications or []:
                if isinstance(raw, dict) and raw.get("task_id"):
                    self._pending_notifications.append(normalize_notification(raw))

    def cancel_all(self) -> None:
        with self._lock:
            active = [
                delegation
                for delegation in self._records.values()
                if delegation.status not in DELEGATION_TERMINAL_STATUSES
            ]
        for delegation in active:
            self.cancel(delegation.task_id)

    def close(self) -> None:
        """取消全部活动委派并解绑回调（会话/工作区切换、Host 退出时使用）"""
        self.cancel_all()
        with self._lock:
            active = [
                delegation
                for delegation in self._records.values()
                if delegation.status not in DELEGATION_TERMINAL_STATUSES
            ]
        for delegation in active:
            self._finish(delegation, "cancelled", "", "已取消")
        with self._lock:
            self._closed = True
            self._on_change = None
            self._event_sink = None
            self._pending_notifications.clear()
            self._in_flight_notifications = None
            self._in_flight_token = ""
            self._wake_callback = None

    # ------------------------------------------------------------ 主Agent 编排工具
    def main_tools(self) -> list:
        runtime = self

        async def delegate_task(
            role: str,
            goal: str,
            title: str = "",
            tools: list[str] | None = None,
        ) -> str:
            """同步委派：立即运行子Agent并等待其完成，返回结果摘要（status/summary/error），主Agent随后继续当前激活。

            role: researcher（只读调研/联网搜索）| implementer（改代码）| verifier（跑测试/验证）| spec-writer（OpenSpec 文档）
            goal: 任务目标、范围与验收标准（子Agent看不到主对话，必须写清楚）
            title: 可选短标题
            tools: 可选工具子集（必须在角色允许工具池内；省略则授予默认核心工具）
            """
            return await runtime.run_and_wait(role, goal, title, tools)

        def start_delegation(
            role: str,
            goal: str,
            title: str = "",
            tools: list[str] | None = None,
        ) -> str:
            """异步委派：创建子Agent任务并在后台执行，立即返回 task_id；完成后通过 <task-notification> 通知主循环。

            role: researcher（只读调研/联网搜索）| implementer（改代码）| verifier（跑测试/验证）| spec-writer（OpenSpec 文档）
            goal: 任务目标、范围与验收标准（子Agent看不到主对话，必须写清楚）
            title: 可选短标题
            tools: 可选工具子集（必须在角色允许工具池内；省略则授予默认核心工具）
            """
            return runtime.delegate(role, goal, title, tools)

        def update_delegation(task_id: str, instructions: str) -> str:
            """更新一个未结束子Agent任务的指令，在其下一次模型调用前送达。"""
            return runtime.update(task_id, instructions)

        def cancel_delegation(task_id: str) -> str:
            """取消一个未结束的子Agent任务（停止其模型输出与工具执行，挂起审批按取消处理）。"""
            return runtime.cancel(task_id)

        def list_delegations() -> str:
            """列出当前所有子Agent任务的角色、状态、授予工具与结果摘要。"""
            return runtime.list_delegations()

        return [
            write_todos,
            remember,
            StructuredTool.from_function(coroutine=delegate_task, name="delegate_task", description=delegate_task.__doc__),
            StructuredTool.from_function(
                start_delegation, name="start_delegation", description=start_delegation.__doc__
            ),
            StructuredTool.from_function(
                update_delegation, name="update_delegation", description=update_delegation.__doc__
            ),
            StructuredTool.from_function(
                cancel_delegation, name="cancel_delegation", description=cancel_delegation.__doc__
            ),
            StructuredTool.from_function(list_delegations, name="list_delegations", description=list_delegations.__doc__),
        ]

    # ------------------------------------------------------------ 子Agent 执行
    async def _run(self, delegation: _Delegation) -> None:
        if delegation.cancel_event.is_set() or delegation.status in DELEGATION_TERMINAL_STATUSES:
            self._finish(delegation, "cancelled", "", "已取消")
            return
        profile = ROLE_PROFILES[delegation.role]
        granted_tools = [tools_map[name] for name in delegation.tools if name in tools_map]
        granted_map = {tool.name: tool for tool in granted_tools}
        bus = self._bus_for(delegation.task_id)

        with self._lock:
            if delegation.status in DELEGATION_TERMINAL_STATUSES:
                return
            delegation.status = "running"
            delegation.updated_at = _now()
            delegation.started_mono = time.monotonic()
            delegation.elapsed_ms = 0.0
        self._emit(
            delegation.task_id,
            DelegationUpdated,
            task_id=delegation.task_id,
            role=delegation.role,
            title=delegation.title,
            status="running",
            instructions="",
        )
        self._notify_change()

        sub_state = SessionState(
            id=delegation.task_id,
            title=delegation.title,
            workspace=self.workspace,
            created_at=delegation.created_at,
            updated_at=delegation.created_at,
        )

        def take_steering() -> list[str]:
            with self._lock:
                items = list(delegation.pending_inputs)
                delegation.pending_inputs.clear()
            return items

        def sub_prompt(summary: str, todos, ws, snapshots) -> str:
            return build_role_prompt(profile, ws, summary=summary, todos=todos)

        hook_kwargs = {
            "cancel_event": delegation.cancel_event,
            "on_usage": self._make_usage_callback(delegation.task_id),
        }
        if self._approve is not None:
            hook_kwargs["approve"] = self._approve
        if self._auto_approve is not None:
            hook_kwargs["auto_approve"] = self._auto_approve
        if self._sanitize is not None:
            hook_kwargs["sanitize"] = self._sanitize
        hooks = Hooks(**hook_kwargs)

        try:
            result = await run_turn(
                sub_state,
                delegation.goal,
                self._model,
                self.workspace,
                hooks,
                tools=granted_tools,
                tools_map=granted_map,
                turn_id=delegation.task_id,
                bus=bus,
                task_id=delegation.task_id,
                prompt_builder=sub_prompt,
                write_lock=self._write_lock_for(self.workspace),
                steer=take_steering,
            )
        except asyncio.CancelledError:
            delegation.cancel_event.set()
            self._cancel_approvals_for(delegation.task_id)
            self._finish(delegation, "cancelled", "", "已取消")
            return
        except Exception as exc:
            self._finish(delegation, "failed", "", f"{type(exc).__name__}: {exc}")
            return

        summary = result_summary_of(result)
        if result.cancelled:
            delegation.cancel_event.set()
            self._cancel_approvals_for(delegation.task_id)
            self._finish(delegation, "cancelled", summary, "已取消")
        elif result.error:
            self._finish(delegation, "failed", summary, result.error)
        else:
            delegation.messages = list(result.state.messages)
            self._finish(delegation, "completed", summary, "")

    def _finish(self, delegation: _Delegation, status: str, summary: str, error: str) -> None:
        enqueued = False
        with self._lock:
            if delegation.status in DELEGATION_TERMINAL_STATUSES:
                return
            if delegation.started_mono is not None:
                delegation.elapsed_ms = max(
                    delegation.elapsed_ms, (time.monotonic() - delegation.started_mono) * 1000.0
                )
            estimated = delegation.completed_estimate + delegation.streamed_estimate
            delegation.tokens_estimated = max(delegation.tokens_estimated, estimated)
            if delegation.usage_seen:
                delegation.tokens_input = delegation.usage_input_sum
                delegation.tokens_output = delegation.usage_output_sum
                delegation.tokens_final = True
            else:
                delegation.tokens_input = 0
                delegation.tokens_output = 0
                delegation.tokens_final = False
            delegation.status = status
            delegation.result = {"summary": str(summary or "")}
            delegation.error = str(error or "")
            delegation.updated_at = _now()
            if delegation.mode != "sync":
                # 同步委派的结果直接作为工具结果内联返回；只有异步委派进入持久通知队列
                notification = {
                    "id": uuid.uuid4().hex,
                    "task_id": delegation.task_id,
                    "role": delegation.role,
                    "title": delegation.title,
                    "status": status,
                    "summary": str(summary or ""),
                    "error": str(error or ""),
                    "created_at": delegation.updated_at,
                }
                self._pending_notifications.append(notification)
                enqueued = True
            final_metrics = {
                "task_id": delegation.task_id,
                "role": delegation.role,
                "title": delegation.title,
                "status": status,
                "result_summary": str(summary or ""),
                "error": str(error or ""),
                "elapsed_ms": float(delegation.elapsed_ms),
                "tokens_estimated": int(delegation.tokens_estimated),
                "tokens_input": int(delegation.tokens_input),
                "tokens_output": int(delegation.tokens_output),
                "tokens_final": bool(delegation.tokens_final),
            }
        self._emit(delegation.task_id, DelegationFinished, **final_metrics)
        self._notify_change()
        if enqueued:
            self._invoke_wake()
