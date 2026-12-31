"""会话级持久主循环：用户消息队列 + 子Agent通知队列的单一消费者。

一个打开的会话对应一个 SessionLoop；循环等待事件并串行执行激活（activation）：
- 用户消息优先；队列为空但存在待投递通知时自动发起 delegation_notification 激活
- 每次激活只跑一次 run_turn，激活结束后循环回到等待，不因委派完成或激活结束而退出
- 用户停止只取消当前激活（cancel_event），排队消息与待投递通知保留
- 会话/工作区切换或进程退出时 close() 销毁循环并清理队列
"""

import asyncio
import threading
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

REASON_USER_MESSAGE = "user_message"
REASON_DELEGATION_NOTIFICATION = "delegation_notification"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class QueuedUserMessage:
    message_id: str
    text: str
    submitted_at: str = field(default_factory=_now)


@dataclass
class Activation:
    """一次激活的上下文：由循环创建并传给 run_activation 回调"""

    turn_id: str
    reason: str
    user_text: str | None = None
    message_id: str = ""
    cancel_event: threading.Event = field(default_factory=threading.Event)


class SessionLoop:
    """单个会话的持久主循环。"""

    def __init__(
        self,
        session_id: str,
        runtime=None,
        run_activation: Callable[[Activation], Awaitable[Any]] | None = None,
        *,
        emit_event: Callable[[dict], None] | None = None,
        on_idle: Callable[[], None] | None = None,
    ):
        self.session_id = str(session_id or "")
        self.runtime = runtime
        self._run_activation = run_activation
        self._emit_event = emit_event
        self._on_idle = on_idle
        self._user_queue: deque[QueuedUserMessage] = deque()
        self._wake_event = asyncio.Event()
        self._closed = False
        self._paused = False
        self._running = False
        self._current_turn_id = ""
        self._current_cancel_event: threading.Event | None = None
        self._task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        if self.runtime is not None and hasattr(self.runtime, "set_wake_callback"):
            try:
                self.runtime.set_wake_callback(self.notify)
            except Exception:
                pass

    # ------------------------------------------------------------ 状态
    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def current_turn_id(self) -> str:
        return self._current_turn_id if self._running else ""

    @property
    def current_cancel_event(self) -> threading.Event | None:
        return self._current_cancel_event if self._running else None

    def queued_messages(self) -> list[QueuedUserMessage]:
        return list(self._user_queue)

    def has_pending_notifications(self) -> bool:
        if self.runtime is None or not hasattr(self.runtime, "has_pending_notifications"):
            return False
        try:
            return bool(self.runtime.has_pending_notifications())
        except Exception:
            return False

    # ------------------------------------------------------------ 队列
    def _signal_wake(self) -> None:
        loop = self._loop
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if loop is not None and loop.is_running() and running is not loop:
            loop.call_soon_threadsafe(self._wake_event.set)
        else:
            self._wake_event.set()

    def _append_message(self, item: QueuedUserMessage) -> None:
        if self._closed:
            return
        self._paused = False
        self._user_queue.append(item)
        self._wake_event.set()

    def submit_user_message(self, text: str) -> str:
        """提交一条用户消息（FIFO）；激活运行期间也接受，立即返回 message_id"""
        item = QueuedUserMessage(message_id=uuid.uuid4().hex, text=str(text or ""))
        loop = self._loop
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if loop is not None and loop.is_running() and running is not loop:
            loop.call_soon_threadsafe(self._append_message, item)
        else:
            self._append_message(item)
        return item.message_id

    def requeue_front(self, text: str, message_id: str = "") -> None:
        """把一条用户消息放回队首（如缺少凭据导致激活无法启动时保留待处理消息）"""
        if self._closed:
            return
        self._user_queue.appendleft(
            QueuedUserMessage(message_id=message_id or uuid.uuid4().hex, text=str(text or ""))
        )

    def pause(self) -> None:
        """暂停消费队列（缺少凭据等无法继续的情形），保留队列与待投递通知"""
        self._paused = True

    def resume(self) -> None:
        """恢复消费队列并唤醒循环"""
        self._paused = False
        if not self._closed:
            self._signal_wake()

    def notify(self) -> None:
        """运行时通知到达（线程安全）：唤醒等待中的循环"""
        self._signal_wake()

    def cancel_current(self) -> bool:
        """取消当前激活（用户 Stop）：只设置取消事件，不丢弃排队消息与待投递通知"""
        event = self._current_cancel_event
        if not self._running or event is None:
            return False
        event.set()
        return True

    # ------------------------------------------------------------ 生命周期
    def start(self) -> asyncio.Task:
        if self._closed:
            raise RuntimeError("SessionLoop 已关闭")
        if self._task is not None and not self._task.done():
            return self._task
        self._loop = asyncio.get_running_loop()
        self._wake_event = asyncio.Event()
        self._task = asyncio.create_task(self.run())
        return self._task

    async def run(self) -> None:
        """主循环：一次只跑一个激活；空闲时等待 wake_event，不发起任何模型调用"""
        self._loop = asyncio.get_running_loop()
        try:
            while not self._closed:
                if self._paused:
                    self._wake_event.clear()
                    if self._closed:
                        break
                    if not self._paused:
                        continue
                    await self._wake_event.wait()
                    continue
                activation: Activation | None = None
                if self._user_queue:
                    item = self._user_queue.popleft()
                    activation = Activation(
                        turn_id=uuid.uuid4().hex,
                        reason=REASON_USER_MESSAGE,
                        user_text=item.text,
                        message_id=item.message_id,
                    )
                elif self.has_pending_notifications():
                    activation = Activation(
                        turn_id=uuid.uuid4().hex,
                        reason=REASON_DELEGATION_NOTIFICATION,
                    )
                else:
                    self._wake_event.clear()
                    # 清理事件后重查一次，避免 notify/提交发生在检查与 wait 之间
                    if self._closed:
                        break
                    if self._user_queue or self.has_pending_notifications():
                        continue
                    await self._wake_event.wait()
                    continue
                await self._execute(activation)
        except asyncio.CancelledError:
            event = self._current_cancel_event
            if event is not None:
                event.set()
            raise

    async def _execute(self, activation: Activation) -> None:
        self._running = True
        self._current_turn_id = activation.turn_id
        self._current_cancel_event = activation.cancel_event
        try:
            if self._run_activation is not None:
                await self._run_activation(activation)
        except asyncio.CancelledError:
            activation.cancel_event.set()
            raise
        except Exception as exc:  # 激活异常不能杀死会话循环
            message = f"{type(exc).__name__}: {exc}"
            if self._emit_event is not None:
                try:
                    self._emit_event(
                        {
                            "type": "ErrorEvent",
                            "turn_id": activation.turn_id,
                            "seq": 0,
                            "payload": {"message": message},
                        }
                    )
                except Exception:
                    pass
        finally:
            self._running = False
            self._current_turn_id = ""
            self._current_cancel_event = None
            if not self._closed and self._on_idle is not None:
                try:
                    self._on_idle()
                except Exception:
                    pass

    def _begin_close(self, *, clear_queues: bool) -> asyncio.Task | None:
        self._closed = True
        event = self._current_cancel_event
        if event is not None:
            event.set()
        try:
            self._wake_event.set()
        except Exception:
            pass
        task = self._task
        self._task = None
        self._running = False
        self._current_turn_id = ""
        self._current_cancel_event = None
        if clear_queues:
            self._user_queue.clear()
            if self.runtime is not None and hasattr(self.runtime, "clear_pending_notifications"):
                try:
                    self.runtime.clear_pending_notifications()
                except Exception:
                    pass
        if self.runtime is not None and hasattr(self.runtime, "set_wake_callback"):
            try:
                self.runtime.set_wake_callback(None)
            except Exception:
                pass
        return task

    def close_now(self, *, clear_queues: bool = True) -> None:
        """同步销毁（Host 同步会话切换方法使用）：取消任务但不阻塞等待"""
        task = self._begin_close(clear_queues=clear_queues)
        if task is not None and not task.done():
            task.cancel()

    async def close(self, *, clear_queues: bool = True) -> None:
        """销毁循环：取消当前激活/同步子Agent，清理队列，解绑运行时唤醒回调"""
        task = self._begin_close(clear_queues=clear_queues)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except BaseException:
                pass
