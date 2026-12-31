"""Host 的权威模型（单一事实来源）：切片级状态 + 单调递增 revision + model_changed 广播。

切片的取值必须是可 JSON 序列化的结构（与 SSE 约定一致）：
- ``session``: serialize_state() 的结果或 None；局部更新用 patch_session() 浅合并
- ``sessions``: [session_summary(...)] 列表
- ``workspace``: str
- ``warnings``: list[str]
- ``memory``: str
- ``context``: context_payload() 的结果或 None
- ``settings``: settings_payload() 的结果
- ``status``: {"running", "turn_id", "session_id"}

应用变更、revision 自增与发布都在同一把锁内完成，保证多线程（事件循环 / 工具线程）
下广播顺序与 revision 顺序一致。
"""

import copy
import threading

SLICES = (
    "workspace",
    "session",
    "sessions",
    "workspace_sessions",
    "warnings",
    "memory",
    "context",
    "settings",
    "status",
)


def _default_state() -> dict:
    return {
        "workspace": "",
        "session": None,
        "sessions": [],
        "workspace_sessions": [],
        "warnings": [],
        "memory": "",
        "context": None,
        "settings": None,
        "status": {"running": False, "turn_id": "", "session_id": ""},
    }


class AppModel:
    def __init__(self, publish=None):
        self._lock = threading.Lock()
        self._revision = 0
        self._state = _default_state()
        self._publish = publish

    @property
    def revision(self) -> int:
        with self._lock:
            return self._revision

    def snapshot(self) -> tuple[int, dict]:
        """完整状态快照 (revision, state) 的副本，调用方修改不会影响模型"""
        with self._lock:
            return self._revision, copy.deepcopy(self._state)

    def get(self, slice_name: str):
        with self._lock:
            return copy.deepcopy(self._state[slice_name])

    def update(self, **slices) -> dict:
        """写入若干切片（值未变的切片忽略），返回本次实际发布的 changes

        没有变化时不递增 revision、不广播，返回空 dict。
        """
        with self._lock:
            return self._commit_locked(slices)

    def patch_session(self, patch: dict) -> dict:
        """把 session 切片的局部字段浅合并进当前会话（当前没有会话时以 patch 为起点）"""
        with self._lock:
            current = self._state["session"]
            merged = dict(patch) if current is None else {**current, **patch}
            return self._commit_locked({"session": merged})

    def _commit_locked(self, slices: dict) -> dict:
        changes: dict = {}
        for key, value in slices.items():
            if key not in self._state:
                raise KeyError(f"unknown model slice: {key}")
            if value is None and self._state[key] is None:
                continue
            if self._state[key] != value:
                stored = copy.deepcopy(value)
                self._state[key] = stored
                changes[key] = copy.deepcopy(value)
        if not changes:
            return {}
        self._revision += 1
        event = {"type": "model_changed", "revision": self._revision, "changes": copy.deepcopy(changes)}
        if self._publish is not None:
            self._publish(event)
        return changes
