"""会话级持久主循环测试：空闲、激活终止、排队用户消息、Stop、通知激活与清理。"""

import asyncio
import time

from engine.loop import (
    REASON_DELEGATION_NOTIFICATION,
    REASON_USER_MESSAGE,
    Activation,
    SessionLoop,
)


async def wait_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("等待条件超时")


class FakeRuntime:
    def __init__(self):
        self.pending = []
        self.cleared = 0
        self.wake_callback = None

    def has_pending_notifications(self):
        return bool(self.pending)

    def clear_pending_notifications(self):
        self.cleared += 1
        self.pending.clear()

    def set_wake_callback(self, callback):
        self.wake_callback = callback


def test_loop_waits_returns_to_idle_and_accepts_next_message():
    runtime = FakeRuntime()
    activations = []

    async def run_activation(activation: Activation):
        activations.append((activation.reason, activation.user_text, activation.message_id))

    async def scenario():
        loop = SessionLoop("s1", runtime, run_activation)
        loop.start()
        await asyncio.sleep(0.03)
        assert activations == []  # 空闲不触发任何激活/模型调用

        msg1 = loop.submit_user_message("第一条")
        await wait_until(lambda: len(activations) == 1)
        assert activations[0] == (REASON_USER_MESSAGE, "第一条", msg1)
        assert loop.is_running is False
        assert not loop._task.done()  # 循环保持存活

        msg2 = loop.submit_user_message("第二条")
        await wait_until(lambda: len(activations) == 2)
        assert activations[1] == (REASON_USER_MESSAGE, "第二条", msg2)
        await loop.close()
        assert loop.closed and loop._task is None

    asyncio.run(scenario())


def test_queued_messages_processed_fifo_one_at_a_time():
    runtime = FakeRuntime()
    activations = []
    started = asyncio.Event()
    release = asyncio.Event()

    async def run_activation(activation: Activation):
        activations.append((activation.reason, activation.user_text, activation.message_id))
        if activation.user_text == "一":
            started.set()
            await release.wait()

    async def scenario():
        loop = SessionLoop("s1", runtime, run_activation)
        loop.start()
        m1 = loop.submit_user_message("一")
        await started.wait()
        m2 = loop.submit_user_message("二")
        m3 = loop.submit_user_message("三")
        await asyncio.sleep(0.02)
        # 第一个激活运行中，不并发启动其他激活
        assert len(activations) == 1
        assert loop.is_running is True
        assert [m.message_id for m in loop.queued_messages()] == [m2, m3]
        release.set()
        await wait_until(lambda: len(activations) == 3)
        assert activations == [
            (REASON_USER_MESSAGE, "一", m1),
            (REASON_USER_MESSAGE, "二", m2),
            (REASON_USER_MESSAGE, "三", m3),
        ]
        await loop.close()

    asyncio.run(scenario())


def test_stop_cancels_current_activation_and_keeps_queue():
    runtime = FakeRuntime()
    activations = []
    cancel_seen = []
    started = asyncio.Event()

    async def run_activation(activation: Activation):
        activations.append(activation.user_text)
        if activation.user_text == "一":
            started.set()
            while not activation.cancel_event.is_set():
                await asyncio.sleep(0.01)
            cancel_seen.append(activation.turn_id)
            return
        if activation.user_text == "二":
            return

    async def scenario():
        loop = SessionLoop("s1", runtime, run_activation)
        loop.start()
        loop.submit_user_message("一")
        await started.wait()
        loop.submit_user_message("二")
        assert loop.cancel_current() is True
        await wait_until(lambda: activations == ["一", "二"])
        assert len(cancel_seen) == 1
        assert loop.cancel_current() is False  # 空闲时无当前激活
        await loop.close()

    asyncio.run(scenario())


def test_notification_wakes_idle_loop_and_user_preferred():
    runtime = FakeRuntime()
    activations = []

    async def run_activation(activation: Activation):
        activations.append((activation.reason, activation.user_text))
        # 模拟激活消费并确认通知
        runtime.pending.clear()

    async def scenario():
        loop = SessionLoop("s1", runtime, run_activation)
        loop.start()
        # 空闲时异步委派完成入队 -> 唤醒回调
        runtime.pending.append({"id": "n1", "task_id": "t1"})
        runtime.wake_callback()
        await wait_until(lambda: len(activations) == 1)
        assert activations[0] == (REASON_DELEGATION_NOTIFICATION, None)

        # 用户消息优先于待处理通知
        runtime.pending.append({"id": "n2"})
        loop.submit_user_message("用户")
        await wait_until(lambda: len(activations) == 2)
        assert activations[1] == (REASON_USER_MESSAGE, "用户")
        # 用户激活已清空通知，不应再起通知激活
        await asyncio.sleep(0.03)
        assert len(activations) == 2

        # 通知再次唤醒空闲循环
        runtime.pending.append({"id": "n3"})
        runtime.wake_callback()
        await wait_until(lambda: len(activations) == 3)
        assert activations[2] == (REASON_DELEGATION_NOTIFICATION, None)
        await loop.close()

    asyncio.run(scenario())


def test_close_cleans_queues_and_stops_loop():
    runtime = FakeRuntime()
    activations = []
    started = asyncio.Event()

    async def run_activation(activation: Activation):
        activations.append(activation.user_text)
        if activation.user_text == "阻塞":
            started.set()
            await asyncio.sleep(5)

    async def scenario():
        loop = SessionLoop("s1", runtime, run_activation)
        loop.start()
        loop.submit_user_message("阻塞")
        await started.wait()
        loop.submit_user_message("排队")
        runtime.pending.append({"id": "n1"})
        started_at = time.monotonic()
        await loop.close()
        assert time.monotonic() - started_at < 1.0
        assert loop.closed is True and loop._task is None
        assert loop.queued_messages() == []
        assert runtime.pending == [] and runtime.cleared == 1
        assert runtime.wake_callback is None
        # 关闭后不再接受新消息或触发激活
        loop.submit_user_message("关闭后")
        runtime.pending.append({"id": "n2"})
        loop.notify()
        await asyncio.sleep(0.03)
        assert activations == ["阻塞"]

    asyncio.run(scenario())
