"""tinycoder 的全部工具：本地文件/命令工具、联网搜索、OpenSpec、记忆库、任务计划。

配置（限额、路径、状态常量）来自 config/config.py；相对路径按当前工作区解析（engine/workspace.py）。
主流程在 cli/app.py 与 engine/。
"""

import asyncio
import ctypes
import fnmatch
import html
import json
import locale
import os
import pathlib
import re
import shutil
import signal
import subprocess
import urllib.parse
import urllib.request
from typing import TypedDict

from langchain.tools import tool

from integrations import openspec
from config.config import (
    IGNORED_DIRS,
    MAX_READ_CHARS,
    MAX_RESULTS,
    MEMORY_DIR,
    MEMORY_FILE,
    TODO_ACTIVE,
    TODO_DONE,
    TODO_FAILED,
    TODO_MAX_ITEMS,
    TODO_PENDING,
    TODO_STATUS_ALIASES,
    TODO_STATUSES,
    WEB_SEARCH_ENDPOINTS,
    WEB_SEARCH_MAX_CHARS,
    WEB_SEARCH_MAX_RESULTS,
    WEB_SEARCH_MAX_RESULTS_LIMIT,
    WEB_SEARCH_PROVIDER,
    WEB_SEARCH_SNIPPET_CHARS,
    WEB_SEARCH_TIMEOUT,
    WEB_SEARCH_USER_AGENT,
)
from config.settings import resolve_search_key
from engine.events import TurnCancelled
from engine.workspace import get_workspace, memory_dir, memory_file, resolve


def _decode(data: bytes) -> str:
    """Decode command output across Windows code pages and WSL UTF-16 output"""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff") or data.count(b"\x00") > len(data) // 4:
        return data.decode("utf-16", errors="replace")

    encodings = ["utf-8"]
    if os.name == "nt":
        encodings.append(f"cp{ctypes.windll.kernel32.GetOEMCP()}")
    encodings.append(locale.getpreferredencoding(False))

    for encoding in encodings:
        try:
            return data.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode(encodings[-1], errors="replace")


def _shell_kwargs() -> dict:
    """让子进程自成一个进程组，取消时可以整棵进程树一起终止"""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _kill_process_tree(proc) -> None:
    if proc.returncode is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=10,
            )
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


async def _wait_cancel(cancel_event) -> None:
    """轮询 cancel_event（threading.Event 没有原生 async wait）"""
    while not cancel_event.is_set():
        await asyncio.sleep(0.05)


async def run_bash_async(cmd: str, cancel_event=None, timeout: float = 30.0) -> str:
    """可取消的 bash 执行：超时或取消时终止整棵进程树"""
    if cancel_event is not None and cancel_event.is_set():
        raise TurnCancelled("cancelled before bash")
    proc = await asyncio.create_subprocess_shell(
        cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(get_workspace()),
        **_shell_kwargs(),
    )
    comm = asyncio.create_task(proc.communicate())
    canceller = asyncio.create_task(_wait_cancel(cancel_event)) if cancel_event is not None else None
    try:
        waiters = {comm} | ({canceller} if canceller is not None else set())
        done, _ = await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        if comm in done:
            out, err = comm.result()
            return _decode((out or b"") + (err or b"")).strip() or "(empty)"

        _kill_process_tree(proc)
        if canceller is not None and canceller in done:
            raise TurnCancelled("bash cancelled")
        # 超时：进程已被终止，等管道关闭拿回剩余输出
        try:
            out, err = await asyncio.wait_for(comm, timeout=5)
        except Exception:
            out, err = b"", b""
        data = (out or b"") + (err or b"") + b"\n(timed out after 30s)"
        return _decode(data).strip() or "(empty)"
    except asyncio.CancelledError:
        _kill_process_tree(proc)
        raise
    finally:
        if canceller is not None and not canceller.done():
            canceller.cancel()


@tool
def bash(cmd: str):
    """Run shell command"""
    try:
        proc = subprocess.run(cmd, shell=True, capture_output=True, timeout=30, cwd=str(get_workspace()))
        data = proc.stdout + proc.stderr
    except subprocess.TimeoutExpired as e:
        data = (e.stdout or b"") + (e.stderr or b"") + b"\n(timed out after 30s)"
    return _decode(data).strip() or "(empty)"


@tool
def read_file(file_path: str, offset: int = 1, limit: int = 300):
    """Read a text file and return its content with line numbers"""
    path = resolve(file_path)
    if not path.exists():
        return f"Error: file not found: {file_path}"

    if path.is_dir():
        return f"Error: {file_path} is a directory"

    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except OSError as e:
        return f"Error: cannot read {file_path}: {e}"

    offset = max(1, offset)
    limit = max(1, limit)
    start = offset - 1
    total = len(lines)

    if start >= total:
        return f"Error: offset {offset} is out of range, file has {total} lines"

    selected = lines[start : start + limit]
    if not selected:
        return "(empty file)"

    numbered = [f"{start + i + 1}\t{line.rstrip()}" for i, line in enumerate(selected)]
    content = "\n".join(numbered)

    if len(content) > MAX_READ_CHARS:
        content = content[:MAX_READ_CHARS] + f"\n... (truncated at {MAX_READ_CHARS} characters)"
    elif start + len(selected) < total:
        remaining = total - (start + len(selected))
        content += f"\n... ({remaining} more lines, total {total} lines)"

    return content


@tool
def write_file(file_path: str, content: str):
    """Create or overwrite a text file and write the given content into it"""
    path = resolve(file_path)
    try:
        os.makedirs(path.parent, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
    except OSError as e:
        return f"Error: cannot write {file_path}: {e}"
    return f"Wrote {len(content)} characters to {file_path}"


@tool
def edit_file(file_path: str, old_str: str, new_str: str, replace_all: bool = False):
    """Replace old_str with new_str; old_str must match exactly and be unique unless replace_all"""
    path = resolve(file_path)
    if not path.is_file():
        return f"Error: file not found: {file_path}"

    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
    except OSError as e:
        return f"Error: cannot read {file_path}: {e}"

    count = content.count(old_str)
    if count == 0:
        return f"Error: old_str not found in {file_path}"
    if count > 1 and not replace_all:
        return f"Error: old_str matches {count} places in {file_path}, add more context or set replace_all=True"

    replacements = count if replace_all else 1
    new_content = content.replace(old_str, new_str, -1 if replace_all else 1)
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(new_content)
    except OSError as e:
        return f"Error: cannot write {file_path}: {e}"
    return f"Replaced {replacements} occurrence(s) in {file_path}"


@tool
def grep(pattern: str, path: str = ".", include: str = "*"):
    """Search text files for lines matching a regex, e.g. grep("def main", ".", "*.py")"""
    try:
        regex = re.compile(pattern)
    except re.error as e:
        return f"Error: invalid regex: {e}"
    resolved = resolve(path)
    if not resolved.exists():
        return f"Error: path not found: {path}"

    walker = (
        [(os.path.dirname(str(resolved)), [], [os.path.basename(str(resolved))])]
        if resolved.is_file()
        else os.walk(resolved)
    )
    matches = []
    for root, dirs, files in walker:
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS]
        for name in fnmatch.filter(files, include):
            file_path = os.path.join(root, name)
            try:
                with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                    for lineno, line in enumerate(f, 1):
                        if regex.search(line):
                            matches.append(f"{file_path}:{lineno}: {line.rstrip()}")
                            if len(matches) >= MAX_RESULTS:
                                return "\n".join(matches) + f"\n... (stopped at {MAX_RESULTS} matches)"
            except OSError:
                continue
    return "\n".join(matches) or "(no matches)"


@tool
def glob(pattern: str, path: str = "."):
    """Find file paths matching a glob pattern, e.g. glob("**/*.py", ".")"""
    resolved = resolve(path)
    if not resolved.is_dir():
        return f"Error: directory not found: {path}"

    matches = sorted(
        str(p) for p in pathlib.Path(resolved).glob(pattern) if p.is_file() and not IGNORED_DIRS.intersection(p.parts)
    )
    if not matches:
        return "(no matches)"
    if len(matches) > MAX_RESULTS:
        return "\n".join(matches[:MAX_RESULTS]) + f"\n... ({len(matches)} files, showing first {MAX_RESULTS})"
    return "\n".join(matches)


@tool
def delete(file_path: str, recursive: bool = False):
    """Delete a file, or a directory when recursive=True"""
    target = resolve(file_path)
    if not target.exists():
        return f"Error: path not found: {file_path}"
    if os.path.abspath(str(target)) == os.path.abspath(str(get_workspace())):
        return "Error: refusing to delete the current working directory"

    try:
        if target.is_dir():
            if recursive:
                shutil.rmtree(target)
            else:
                os.rmdir(target)
        else:
            os.remove(target)
    except OSError as e:
        return f"Error: cannot delete {file_path}: {e}"
    return f"Deleted {file_path}"


# ---------------------------------------------------------------- 联网搜索（web_search）

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_DDG_RESULT_RE = re.compile(
    r'<a\s[^>]*class="[^"]*result__a[^"]*"[^>]*>.*?</a>',
    re.IGNORECASE | re.DOTALL,
)
_DDG_SNIPPET_RE = re.compile(
    r'class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</(?:a|div|span)>',
    re.IGNORECASE | re.DOTALL,
)
_HREF_RE = re.compile(r'href="([^"]+)"', re.IGNORECASE)


def _strip_html(fragment: str) -> str:
    """去掉标签并还原 HTML 实体（搜索结果里常有 <b> 高亮）"""
    return " ".join(html.unescape(_HTML_TAG_RE.sub(" ", fragment)).split())


def _http_request(url: str, data: bytes | None, headers: dict) -> str:
    """发一个 HTTP 请求并解码响应文本（只在 web_search 内部使用）"""
    request = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    with urllib.request.urlopen(request, timeout=WEB_SEARCH_TIMEOUT) as response:
        charset = response.headers.get_content_charset() or "utf-8"
        return response.read().decode(charset, errors="replace")


def _clean_ddg_url(href: str) -> str:
    """DuckDuckGo 的结果链接常是 //duckduckgo.com/l/?uddg=<真实地址>，还原成真实地址"""
    if href.startswith("//"):
        href = "https:" + href
    parsed = urllib.parse.urlparse(href)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        target = urllib.parse.parse_qs(parsed.query).get("uddg")
        if target:
            return urllib.parse.unquote(target[0])
    return href


def _parse_duckduckgo(page: str, limit: int) -> list[dict]:
    """从 DuckDuckGo HTML 版结果页里抠出 (title, url, snippet)"""
    snippets = [_strip_html(s) for s in _DDG_SNIPPET_RE.findall(page)]
    results: list[dict] = []
    for index, anchor in enumerate(_DDG_RESULT_RE.findall(page)[:limit]):
        href = _HREF_RE.search(anchor)
        title = _strip_html(anchor)
        if not href or not title:
            continue
        results.append(
            {
                "title": title,
                "url": _clean_ddg_url(href.group(1)),
                "snippet": snippets[index] if index < len(snippets) else "",
            }
        )
    return results


def _duckduckgo_search(query: str, limit: int) -> list[dict]:
    body = urllib.parse.urlencode({"q": query, "kl": "wt-wt"}).encode("utf-8")
    headers = {
        "User-Agent": WEB_SEARCH_USER_AGENT,
        "Content-Type": "application/x-www-form-urlencoded",
    }
    page = _http_request(WEB_SEARCH_ENDPOINTS["duckduckgo"], body, headers)
    return _parse_duckduckgo(page, limit)


def _tavily_search(query: str, limit: int, api_key: str) -> list[dict]:
    payload = json.dumps(
        {"api_key": api_key, "query": query, "max_results": limit, "search_depth": "basic"}
    ).encode("utf-8")
    headers = {"User-Agent": WEB_SEARCH_USER_AGENT, "Content-Type": "application/json"}
    data = json.loads(_http_request(WEB_SEARCH_ENDPOINTS["tavily"], payload, headers))
    results = []
    for item in (data.get("results") or [])[:limit]:
        if not isinstance(item, dict):
            continue
        results.append(
            {
                "title": str(item.get("title") or "").strip(),
                "url": str(item.get("url") or "").strip(),
                "snippet": str(item.get("content") or "").strip(),
            }
        )
    return results


def resolve_search_provider(api_key: str = "") -> str:
    """决定这次用哪个后端：auto = 有密钥用 tavily，否则 DuckDuckGo"""
    provider = (WEB_SEARCH_PROVIDER or "auto").strip().lower()
    if provider in ("", "auto"):
        return "tavily" if api_key else "duckduckgo"
    return provider if provider in WEB_SEARCH_ENDPOINTS else "duckduckgo"


def render_search_results(query: str, provider: str, results: list[dict]) -> str:
    """把搜索结果渲染成给模型看的纯文本（带序号、标题、URL、摘要），整体超长时截断"""
    if not results:
        return f"（web_search 没有找到 {query} 的结果，可以换个关键词再试）"

    lines = [f"web_search（{provider}）{query} 的前 {len(results)} 条结果："]
    for index, item in enumerate(results, 1):
        snippet = item.get("snippet") or ""
        if len(snippet) > WEB_SEARCH_SNIPPET_CHARS:
            snippet = snippet[:WEB_SEARCH_SNIPPET_CHARS] + "..."
        lines.append(f"{index}. {item.get('title') or '(无标题)'}\n   {item.get('url') or ''}")
        if snippet:
            lines.append(f"   {snippet}")
    text = "\n".join(lines)
    if len(text) > WEB_SEARCH_MAX_CHARS:
        text = text[:WEB_SEARCH_MAX_CHARS] + f"\n...(结果过长，已截断到 {WEB_SEARCH_MAX_CHARS} 字符)"
    return text


@tool
def web_search(query: str, max_results: int = WEB_SEARCH_MAX_RESULTS):
    """联网搜索：按关键词搜索互联网，返回若干条结果的标题、URL 与摘要。

    用于查最新信息——库/工具的当前版本与用法、报错的解决方案、文档与新闻。
    引用搜索结果时请把 URL 一并告诉用户；只看摘要不够时可以再搜一次更具体的关键词。"""
    text = str(query or "").strip()
    if not text:
        return "Error: query 不能为空"
    try:
        limit = int(WEB_SEARCH_MAX_RESULTS if max_results is None else max_results)
    except (TypeError, ValueError):
        return f"Error: max_results 必须是整数，收到 {max_results!r}"
    limit = max(1, min(limit, WEB_SEARCH_MAX_RESULTS_LIMIT))

    api_key = resolve_search_key()
    provider = resolve_search_provider(api_key)
    try:
        if provider == "tavily":
            results = _tavily_search(text, limit, api_key)
        else:
            results = _duckduckgo_search(text, limit)
    except Exception as e:  # 网络/解析/JSON 错误都回传给模型，不中断循环
        return f"Error: web_search failed ({provider}): {type(e).__name__}: {e}"
    return render_search_results(text, provider, results)


# ---------------------------------------------------------------- OpenSpec（只读，走 openspec CLI）


@tool
def openspec_list(specs: bool = False):
    """列出当前项目的 OpenSpec 清单：默认是活动变更（含任务完成度），specs=True 时是已有规格（含需求条数）。

    只读操作，免审批。看某个变更/规格的具体需求与场景用 openspec_show，校验用 openspec_validate。
    工作区不是 OpenSpec 项目或没装 CLI 时返回 Error: 文本。"""
    try:
        if specs:
            items, error = openspec.list_specs()
            return f"Error: {error}" if error else openspec.render_specs(items)
        items, error = openspec.list_changes()
        return f"Error: {error}" if error else openspec.render_changes(items)
    except Exception as e:  # 工具失败只回传错误文本，不中断 Agent 循环
        return f"Error: openspec_list failed: {type(e).__name__}: {e}"


@tool
def openspec_show(name: str):
    """查看一个 OpenSpec 变更或规格的详情（需求与 WHEN/THEN 场景），name 是变更名或 spec id。

    只读操作，免审批。先看清单用 openspec_list（变更）或 openspec_list(specs=True)（规格）。"""
    try:
        data, error = openspec.show_item(name)
        return f"Error: {error}" if error else openspec.render_show(data, str(name or "").strip())
    except Exception as e:
        return f"Error: openspec_show failed: {type(e).__name__}: {e}"


@tool
def openspec_validate(name: str = ""):
    """校验 OpenSpec 变更与规格的格式是否合规（不给 name 校验全部，给了只校验它），返回通过数与问题列表。

    只读操作，免审批。写完 proposal / specs / design / tasks 后跑它确认没问题。"""
    try:
        if str(name or "").strip():
            data, error = openspec.validate_item(name)
        else:
            data, error = openspec.validate_all()
        return f"Error: {error}" if error else openspec.render_validate(data)
    except Exception as e:
        return f"Error: openspec_validate failed: {type(e).__name__}: {e}"


@tool
def openspec_instructions(artifact: str = "proposal", change: str = ""):
    """查看某个 OpenSpec artifact 该写什么、写到哪个路径：artifact 取 proposal / specs / design / tasks。

    只读操作，免审批。写变更文档前先问它，能拿到所需章节与格式要求；change 是变更名（proposal 建议填）。"""
    try:
        data, error = openspec.instructions(artifact, change)
        return f"Error: {error}" if error else openspec.render_instructions(data)
    except Exception as e:
        return f"Error: openspec_instructions failed: {type(e).__name__}: {e}"


# ---------------------------------------------------------------- 记忆库（Markdown）


def _clip(text: str, limit: int = 80) -> str:
    return text if len(text) <= limit else text[:limit] + "..."


def load_memory() -> str:
    """读取当前工作区记忆库全文（每次调用前重新读盘，全量注入 system prompt，不截断）"""
    try:
        return memory_file().read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


@tool
def remember(content: str):
    """把一条长期有效的记忆追加到 .tinycoder/memory.md（用户偏好、项目约定、已确认的结论）"""
    entry = "- " + " ".join(content.split())
    target = memory_file()

    try:
        existing = ""
        if target.is_file():
            existing = target.read_text(encoding="utf-8", errors="replace")
        if entry in existing.splitlines():
            return f"Already remembered: {_clip(entry)}"

        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "a", encoding="utf-8", newline="\n") as f:
            if not existing.strip():
                f.write("# Memory\n\n")
            elif not existing.endswith("\n"):
                f.write("\n")
            f.write(entry + "\n")
    except OSError as e:
        return f"Error: cannot write {MEMORY_FILE}: {e}"
    return f"Remembered: {_clip(entry)}"


# ---------------------------------------------------------------- 任务计划（write_todos）


class TodoItem(TypedDict, total=False):
    name: str  # 任务名称（唯一标识一项任务）
    description: str  # 任务描述：做什么、做到什么程度
    status: str  # 任务状态：未完成 / 正在进行 / 已完成 / 失败


def _normalize_todo_status(value) -> str:
    text = str(value or "").strip()
    if text in TODO_STATUSES:
        return text
    return TODO_STATUS_ALIASES.get(text.lower(), TODO_PENDING)


def normalize_todos(raw) -> tuple[list[dict], str]:
    """把模型给的待办列表规整成 [{name, description, status}]，返回 (列表, 错误信息)"""

    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as e:
            return [], f"todos 不是合法 JSON：{e}"
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return [], "todos 必须是任务数组：[{name, description, status}]"
    if len(raw) > TODO_MAX_ITEMS:
        return [], f"任务太多（{len(raw)} 项），请合并到 {TODO_MAX_ITEMS} 项以内"

    todos: list[dict] = []
    seen: set[str] = set()
    for index, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            return [], f"第 {index} 项不是对象，需要 {{name, description, status}} 三个字段"
        name = str(item.get("name") or "").strip()
        if not name:
            return [], f"第 {index} 项缺少 name（任务名称不能为空）"
        if name in seen:
            return [], f"第 {index} 项任务名称重复：{name}（name 用来标识任务，必须唯一）"
        seen.add(name)
        todos.append(
            {
                "name": name,
                "description": str(item.get("description") or "").strip(),
                "status": _normalize_todo_status(item.get("status")),
            }
        )
    return todos, ""


def render_todos(todos: list[dict] | None) -> str:
    """把任务计划渲染成给模型 / 用户看的清单"""

    todos = todos or []
    if not todos:
        return "（当前没有任务计划）"

    markers = {
        TODO_PENDING: "○",
        TODO_ACTIVE: "~",
        TODO_DONE: "✓",
        TODO_FAILED: "×",
    }
    counts = {s: sum(1 for t in todos if t["status"] == s) for s in TODO_STATUSES}
    lines = [
        f"任务计划（共 {len(todos)} 项：✓ {counts[TODO_DONE]} 已完成 / "
        f"~ {counts[TODO_ACTIVE]} 正在进行 / × {counts[TODO_FAILED]} 失败 / "
        f"○ {counts[TODO_PENDING]} 未完成）"
    ]
    for index, todo in enumerate(todos, 1):
        line = f"{index}. {markers.get(todo['status'], '○')} {todo['name']}"
        if todo["description"]:
            line += f" —— {todo['description']}"
        lines.append(f"{line}（{todo['status']}）")
    return "\n".join(lines)


@tool
def write_todos(todos: list[TodoItem]):
    """制定或更新任务计划（待办清单）：整体覆盖当前计划，每次都要传完整列表，不要只传变化的项。

    每项含三个字段：name（任务名称，唯一）、description（任务描述）、
    status（未完成 / 正在进行 / 已完成 / 失败）。
    用法：多步骤任务先用它列出计划再动手；每完成一步立刻重新调用它，把刚做完的改成「已完成」、
    下一项改成「正在进行」；某步失败或受阻时把该项标成「失败」并继续处理其余步骤；
    需要新增、拆分、调整或删除任务时同样重新规划并覆盖写入。
    计划存在对话状态里并每轮注入 system prompt，所以可以随时暂停、续做。"""
    normalized, error = normalize_todos(todos)
    if error:
        return f"Error: {error}（当前计划未改动）"
    return render_todos(normalized)


# ---------------------------------------------------------------- 工具注册表

tools = [
    bash,
    read_file,
    write_file,
    edit_file,
    grep,
    glob,
    delete,
    web_search,
    openspec_list,
    openspec_show,
    openspec_validate,
    openspec_instructions,
    remember,
    write_todos,
]

tools_map = {tool.name: tool for tool in tools}
