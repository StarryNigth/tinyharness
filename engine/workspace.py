"""工作区作用域：工具、记忆库、会话存储与上下文产物按工作区解析，不依赖进程 CWD。

用 ContextVar 而不是 os.chdir（进程级全局、会与 Qt 文件对话框和后台线程互相干扰）。
没有设置工作区时回退到当前进程 CWD（终端模式兼容）。
"""

import pathlib
from contextlib import contextmanager
from contextvars import ContextVar

from config.config import (
    CONTEXT_DIR_NAME,
    LLM_CONTEXT_DIR_NAME,
    MEMORY_DIR,
    SESSION_DIR_NAME,
    TOOLS_CONTEXT_DIR_NAME,
)

current_workspace: ContextVar[pathlib.Path | None] = ContextVar("current_workspace", default=None)


@contextmanager
def workspace_scope(path):
    """在 with 块内把当前工作区设为 path（同一线程内即时生效）"""
    token = current_workspace.set(pathlib.Path(path).resolve())
    try:
        yield
    finally:
        current_workspace.reset(token)


def get_workspace() -> pathlib.Path:
    ws = current_workspace.get()
    return ws if ws is not None else pathlib.Path.cwd()


def resolve(path) -> pathlib.Path:
    """相对路径按当前工作区解析；绝对路径原样返回"""
    p = pathlib.Path(path)
    return p if p.is_absolute() else get_workspace() / p


def memory_dir() -> pathlib.Path:
    return get_workspace() / MEMORY_DIR


def memory_file() -> pathlib.Path:
    return memory_dir() / "memory.md"


def sessions_dir() -> pathlib.Path:
    return get_workspace() / MEMORY_DIR / SESSION_DIR_NAME


# ---------------------------------------------------------------- 上下文产物目录（<工作区>/context/）


def context_dir() -> pathlib.Path:
    """上下文产物根目录：<工作区>/context"""
    return get_workspace() / CONTEXT_DIR_NAME


def tools_context_dir() -> pathlib.Path:
    """超限工具输出的落盘目录：<工作区>/context/tools_context"""
    return get_workspace() / TOOLS_CONTEXT_DIR_NAME


def llm_context_dir() -> pathlib.Path:
    """压缩前原文快照的落盘目录：<工作区>/context/llm_context"""
    return get_workspace() / LLM_CONTEXT_DIR_NAME
