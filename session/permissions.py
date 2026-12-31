"""桌面端权限模式：把 approval_mode + 工作区转成引擎的 auto_approve 谓词。

不依赖 Qt，可单独测试。
"""

import os
import pathlib

from engine.events import ApprovalRequest
from engine.workspace import resolve, workspace_scope

PERMISSION_LABELS = {
    "ask": "每次询问",
    "workspace": "工作区内修改",
    "auto": "全部自动允许",
}
LABEL_TO_MODE = {label: mode for mode, label in PERMISSION_LABELS.items()}

# 「工作区内修改」模式只自动放行这些以文件路径为目标的写操作；bash 始终询问
WORKSPACE_WRITE_TOOLS = {"write_file", "edit_file", "delete"}


def normalize_mode(mode) -> str:
    return mode if mode in PERMISSION_LABELS else "ask"


def _resolve_target(file_path, workspace) -> pathlib.Path | None:
    if not isinstance(file_path, str) or not file_path.strip():
        return None
    try:
        with workspace_scope(workspace):
            return resolve(file_path).resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def is_within_workspace(file_path, workspace) -> bool:
    """解析后的目标路径是否严格位于工作区根内（不含工作区根目录本身）"""
    try:
        root = pathlib.Path(workspace).resolve()
    except (OSError, TypeError, ValueError):
        return False
    target = _resolve_target(file_path, workspace)
    if target is None:
        return False
    root_key = os.path.normcase(str(root))
    target_key = os.path.normcase(str(target))
    if target_key == root_key:
        return False
    return target_key.startswith(root_key.rstrip("\\/") + os.sep)


def make_auto_approve(approval_mode, workspace):
    """构造 Hooks.auto_approve 谓词；approval_mode 可以是字符串或返回当前模式的回调"""

    def auto_approve(request: ApprovalRequest) -> bool:
        mode = approval_mode() if callable(approval_mode) else approval_mode
        mode = normalize_mode(mode)
        if mode == "auto":
            return True
        if mode != "workspace":
            return False
        if request.name not in WORKSPACE_WRITE_TOOLS:
            return False
        args = request.args if isinstance(request.args, dict) else {}
        return is_within_workspace(args.get("file_path", ""), workspace)

    return auto_approve
