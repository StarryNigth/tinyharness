"""最近工作区列表的规范化：去重、最近优先、限量与失效目录清理。

不依赖 Qt，可单独测试。
"""

import os
import pathlib

from config.settings import RECENT_WORKSPACES_MAX


def _key(path) -> str:
    """路径比较键：解析后按平台大小写规则归一（Windows 大小写不敏感）"""
    try:
        resolved = pathlib.Path(path).expanduser().resolve()
    except OSError:
        resolved = pathlib.Path(path)
    return os.path.normcase(str(resolved))


def add_workspace(paths, path, *, max_entries: int = RECENT_WORKSPACES_MAX) -> list[str]:
    """把 path 放到列表最前（按路径键去重、限量），不检查目录是否存在"""
    text = str(path).strip()
    if not text:
        return list(paths or [])[:max_entries]
    key = _key(text)
    rest = [p for p in (paths or []) if isinstance(p, str) and p.strip() and _key(p) != key]
    return ([text] + rest)[:max_entries]


def normalize_workspaces(
    paths,
    *,
    max_entries: int = RECENT_WORKSPACES_MAX,
    drop_missing: bool = True,
    current=None,
) -> list[str]:
    """规范化最近工作区列表：可选的当前工作区排最前，去重、保留最近 N 个、丢掉不存在的目录"""
    items = [str(p).strip() for p in (paths or []) if isinstance(p, str) and str(p).strip()]
    if current:
        items = add_workspace(items, current, max_entries=max(len(items) + 1, max_entries))
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        key = _key(item)
        if key in seen:
            continue
        if drop_missing and not pathlib.Path(item).is_dir():
            continue
        seen.add(key)
        result.append(item)
        if len(result) >= max_entries:
            break
    return result
