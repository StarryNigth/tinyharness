"""会话持久化：<工作区>/.tinycoder/sessions/<id>.json。

不依赖 Qt，可单独测试。
"""

import json
import os
import pathlib
import uuid

from config.config import MEMORY_DIR, SESSION_DIR_NAME
from engine.serialization import SessionFormatError, state_from_dict, state_to_dict
from engine.state import SessionState


class SessionRepository:
    def __init__(self, workspace):
        self.workspace = pathlib.Path(workspace)
        self.directory = self.workspace / MEMORY_DIR / SESSION_DIR_NAME
        self.warnings: list[str] = []

    @staticmethod
    def _safe_id(session_id: str) -> str:
        if not session_id or any(sep in session_id for sep in ("/", "\\", "..")):
            raise ValueError(f"非法会话 id：{session_id!r}")
        return session_id

    def list_sessions(self) -> list[SessionState]:
        """列出当前工作区的会话；损坏的文件跳过并记录到 warnings"""
        self.warnings = []
        if not self.directory.is_dir():
            return []
        sessions: list[SessionState] = []
        for path in sorted(self.directory.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                sessions.append(state_from_dict(data))
            except (OSError, ValueError, SessionFormatError) as e:
                self.warnings.append(f"{path.name}: {e}")
        sessions.sort(key=lambda s: s.updated_at or "", reverse=True)
        return sessions

    def load(self, session_id: str) -> SessionState:
        path = self.directory / f"{self._safe_id(session_id)}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        return state_from_dict(data)

    def save(self, state: SessionState) -> None:
        """原子写入：先写临时文件再 os.replace"""
        if not state.id:
            state.id = uuid.uuid4().hex
        self._safe_id(state.id)
        self.directory.mkdir(parents=True, exist_ok=True)
        target = self.directory / f"{state.id}.json"
        tmp = self.directory / f"{state.id}.json.tmp"
        tmp.write_text(json.dumps(state_to_dict(state), ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, target)

    def delete(self, session_id: str) -> None:
        """只删除会话文件，不触碰工作区其他文件与记忆库"""
        path = self.directory / f"{self._safe_id(session_id)}.json"
        try:
            path.unlink()
        except FileNotFoundError:
            pass
