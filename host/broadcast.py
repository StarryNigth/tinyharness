"""Host 事件广播：把事件分发给所有 SSE 订阅队列，兼容引擎线程与事件循环线程的发布。"""

import asyncio


class EventBroadcaster:
    """多订阅者的事件扇出。

    - subscribe()/unsubscribe() 由事件循环线程调用
    - publish() 可在任意线程调用：有运行中的事件循环时用 call_soon_threadsafe，否则直接入队
    """

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue] = set()
        self._loop: asyncio.AbstractEventLoop | None = None

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue()
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subscribers.discard(queue)

    @staticmethod
    def _put(queue: asyncio.Queue, event: dict) -> None:
        queue.put_nowait(event)

    def publish(self, event: dict) -> None:
        loop = self._loop
        if loop is None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
        for queue in list(self._subscribers):
            try:
                if loop is not None and loop.is_running():
                    loop.call_soon_threadsafe(self._put, queue, event)
                else:
                    self._put(queue, event)
            except Exception:
                pass
