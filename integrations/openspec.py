"""OpenSpec 集成（只读）：发现 openspec 根目录、调用 openspec CLI（--json 输出）、渲染成给模型 / 终端看的文本。

- 依赖只有标准库 + 已安装的 `openspec` CLI（npm 包 @fission-ai/openspec），不引入新的 Python 依赖
- 只调用只读子命令：list / list --specs / show / validate / status / instructions；
  写提案、写 spec、archive 仍由模型用 write_file / edit_file、用户用 bash 完成（照旧受审批与快照约束）
- 降级原则：CLI 缺失、工作区没有 openspec/、超时、非零退出、JSON 解析失败一律返回错误文本，不抛异常
- 渲染函数（render_*）只吃 dict / list、返回文本，是纯函数，便于单测；整体按 OPENSPEC_MAX_CHARS 截断
"""

import json
import locale
import pathlib
import shlex
import shutil
import subprocess
import time

from config.config import (
    OPENSPEC_CACHE_TTL,
    OPENSPEC_CLI,
    OPENSPEC_DIR_NAME,
    OPENSPEC_MAX_CHARS,
    OPENSPEC_PROMPT_CHARS,
    OPENSPEC_PROMPT_ENABLED,
    OPENSPEC_PROMPT_ITEMS,
    OPENSPEC_SCENARIO_CHARS,
    OPENSPEC_SCENARIO_LIMIT,
    OPENSPEC_TIMEOUT,
)
from engine.workspace import get_workspace

# 列出变更 / 规格的结果缓存：CLI 是 node 脚本，一次 1~2 秒，UI 刷新和每轮 prompt 都不该反复起
_CACHE: dict[str, dict] = {}


def _clip(text: str, limit: int | None = None) -> str:
    limit = OPENSPEC_MAX_CHARS if limit is None else limit
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...(已截断到 {limit} 字符：完整内容用 read_file 看 openspec/ 下的原文件)"


def _decode(data: bytes) -> str:
    """--json 输出是 UTF-8；Windows 上的非 JSON 报错可能是本地代码页，按 utf-8 → 本地编码依次试"""
    raw = data or b""
    for encoding in ("utf-8", locale.getpreferredencoding(False)):
        try:
            return raw.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


# ---------------------------------------------------------------- 根目录发现


def find_root(workspace=None) -> pathlib.Path | None:
    """从工作区向上找最近的 OpenSpec 项目根（含 openspec/{config.yaml,specs,changes} 的目录）"""
    start = pathlib.Path(workspace) if workspace is not None else get_workspace()
    try:
        start = start.resolve()
    except OSError:
        return None

    for candidate in (start, *start.parents):
        directory = candidate / OPENSPEC_DIR_NAME
        if directory.is_dir() and any(
            (directory / name).exists() for name in ("config.yaml", "specs", "changes")
        ):
            return candidate
    return None


# ---------------------------------------------------------------- CLI 调用


def cli_command() -> list[str] | None:
    """解析 OPENSPEC_CLI 成 argv：第一个词用 shutil.which 找（Windows 上是 openspec.CMD）"""
    try:
        parts = shlex.split(OPENSPEC_CLI or "")
    except ValueError:
        parts = []
    if not parts:
        return None
    resolved = shutil.which(parts[0])
    if not resolved:
        return None
    return [resolved, *parts[1:]]


def _error_text(args: list[str], out: str, err: str) -> str:
    """从 CLI 的错误输出里抠出人话：优先 JSON 里的 status[].message，其次 stderr / stdout 首行"""
    command = " ".join(args)
    messages = _status_messages(out)
    if messages:
        return f"openspec {command} 失败：{'；'.join(messages)}"
    lines = [line.strip() for line in (err.strip() or out.strip()).splitlines() if line.strip()]
    detail = lines[0][:300] if lines else "（没有输出）"
    return f"openspec {command} 失败：{detail}"


def _status_messages(text: str) -> list[str]:
    """CLI 失败时把错误写在 stdout 的 JSON 里：{"status": [{"severity","code","message"}]}"""
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(payload, dict):
        return []
    messages = [
        str(item.get("message") or item.get("code") or "").strip()
        for item in payload.get("status") or []
        if isinstance(item, dict)
    ]
    return [m for m in messages if m]


def run_cli(args: list[str], workspace=None, timeout: float | None = None) -> tuple[bool, str]:
    """调用 openspec CLI，返回 (是否成功, 标准输出 / 错误文本)"""
    command = cli_command()
    if command is None:
        return False, (
            f"找不到 OpenSpec CLI（{OPENSPEC_CLI}）：请先安装 `npm install -g @fission-ai/openspec`，"
            "或改 config/config.py 的 OPENSPEC_CLI"
        )

    root = find_root(workspace)
    cwd = str(root or (workspace if workspace is not None else get_workspace()))
    limit = OPENSPEC_TIMEOUT if timeout is None else timeout
    try:
        proc = subprocess.run(
            [*command, *args],
            cwd=cwd,
            capture_output=True,
            timeout=limit,
        )
    except subprocess.TimeoutExpired:
        return False, f"openspec {' '.join(args)} 超时（{limit} 秒）"
    except OSError as e:
        return False, f"无法启动 OpenSpec CLI（{' '.join(command)}）：{e}"

    out = _decode(proc.stdout)
    err = _decode(proc.stderr)
    if proc.returncode == 0:
        return True, out
    return False, _error_text(args, out, err)


def _run_json(args: list[str], workspace=None) -> tuple[dict | None, str]:
    """跑一个 --json 子命令并解析成 dict"""
    ok, text = run_cli(args, workspace)
    if not ok:
        return None, text
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as e:
        return None, f"openspec {' '.join(args)} 的输出不是合法 JSON：{e}"
    if not isinstance(payload, dict):
        return None, f"openspec {' '.join(args)} 的输出不是 JSON 对象：{type(payload).__name__}"
    return payload, ""


def clear_cache() -> None:
    """清掉 list_changes / list_specs 的结果缓存（测试和 CLI 之外改动 openspec/ 后用）"""
    _CACHE.clear()


def _cached(kind: str, args: list[str], workspace=None) -> tuple[dict | None, str]:
    """带 TTL 缓存的 --json 调用：TTL 内不重复起 node"""
    root = find_root(workspace)
    if root is None:
        where = pathlib.Path(workspace) if workspace is not None else get_workspace()
        return None, f"当前工作区（{where}）没有 {OPENSPEC_DIR_NAME}/ 目录：这不是一个 OpenSpec 项目"

    key = f"{root}|{kind}"
    now = time.time()
    entry = _CACHE.get(key)
    if entry is not None and now - entry["at"] < OPENSPEC_CACHE_TTL:
        return entry["data"], entry["error"]

    data, error = _run_json(args, workspace)
    _CACHE[key] = {"at": now, "data": data, "error": error}
    return data, error


# ---------------------------------------------------------------- 取数据（返回 (数据, 错误文本)）


def list_changes(workspace=None) -> tuple[list[dict], str]:
    """活动变更列表（不含已归档的 archive/）"""
    data, error = _cached("changes", ["list", "--json"], workspace)
    if error:
        return [], error
    changes = [item for item in data.get("changes") or [] if isinstance(item, dict)]
    return changes, ""


def list_specs(workspace=None) -> tuple[list[dict], str]:
    """主规格列表（openspec/specs/）"""
    data, error = _cached("specs", ["list", "--specs", "--json"], workspace)
    if error:
        return [], error
    specs = [item for item in data.get("specs") or [] if isinstance(item, dict)]
    return specs, ""


def show_item(name: str, workspace=None) -> tuple[dict, str]:
    """看某个 change 或 spec 的详情（带场景原文）"""
    item = str(name or "").strip()
    if not item:
        return {}, "name 不能为空（要么是变更名，要么是 spec id）"
    data, error = _run_json(["show", item, "--json"], workspace)
    return ({} if error else data), error


def validate_all(workspace=None) -> tuple[dict, str]:
    """校验全部变更与规格：openspec validate --all --json"""
    data, error = _run_json(["validate", "--all", "--json"], workspace)
    return ({} if error else data), error


def validate_item(name: str, workspace=None) -> tuple[dict, str]:
    """校验单个 change 或 spec"""
    item = str(name or "").strip()
    if not item:
        return {}, "name 不能为空（要么是变更名，要么是 spec id）"
    data, error = _run_json(["validate", item, "--json"], workspace)
    return ({} if error else data), error


def change_status(change: str, workspace=None) -> tuple[dict, str]:
    """某个变更的产物（proposal / specs / design / tasks）完成状态"""
    item = str(change or "").strip()
    if not item:
        return {}, "change 不能为空"
    data, error = _run_json(["status", "--change", item, "--json"], workspace)
    return ({} if error else data), error


def instructions(artifact: str, change: str = "", workspace=None) -> tuple[dict, str]:
    """某个 artifact（proposal / specs / design / tasks）该写什么、写到哪个路径"""
    name = str(artifact or "").strip()
    if not name:
        return {}, "artifact 不能为空（proposal / specs / design / tasks / apply / archive）"
    args = ["instructions", name]
    if change:
        args += ["--change", str(change).strip()]
    args.append("--json")
    data, error = _run_json(args, workspace)
    return ({} if error else data), error


# ---------------------------------------------------------------- 渲染（纯函数）


def _progress(change: dict) -> str:
    total = change.get("totalTasks") or 0
    done = change.get("completedTasks") or 0
    if not total:
        return "无任务清单"
    return f"{done}/{total} 任务"


def _last_modified(change: dict) -> str:
    stamp = str(change.get("lastModified") or "")
    return stamp[:16].replace("T", " ") if stamp else ""


def render_changes(changes: list[dict]) -> str:
    """活动变更清单"""
    if not changes:
        return "（当前没有活动变更：openspec/changes/ 为空，已完成的变更在 openspec/changes/archive/）"

    lines = [f"OpenSpec 活动变更（openspec/changes/，共 {len(changes)} 个）："]
    for change in changes:
        name = str(change.get("name") or "(未命名)")
        total = change.get("totalTasks") or 0
        done = change.get("completedTasks") or 0
        if total and done >= total:
            state = "已完成"
        elif total:
            state = "进行中"
        else:
            state = "未写任务"
        line = f"- {name}　[{state}] {_progress(change)}"
        stamp = _last_modified(change)
        if stamp:
            line += f"，最近修改 {stamp}"
        lines.append(line)
    lines.append("细节用 openspec_show(name=\"<变更名>\")，校验用 openspec_validate()")
    return _clip("\n".join(lines))


def render_specs(specs: list[dict]) -> str:
    """主规格清单"""
    if not specs:
        return "（openspec/specs/ 里还没有规格：写第一个变更并 archive 后才会生成主规格）"

    lines = [f"OpenSpec 规格（openspec/specs/，共 {len(specs)} 个）："]
    for spec in specs:
        spec_id = str(spec.get("id") or "(未命名)")
        count = spec.get("requirementCount")
        suffix = f"（{count} 条需求）" if count is not None else ""
        lines.append(f"- {spec_id}{suffix}")
    lines.append("细节用 openspec_show(name=\"<spec-id>\")")
    return _clip("\n".join(lines))


def _render_scenarios(scenarios: list, indent: str = "    ") -> list[str]:
    lines: list[str] = []
    for scenario in (scenarios or [])[:OPENSPEC_SCENARIO_LIMIT]:
        if not isinstance(scenario, dict):
            continue
        title = str(scenario.get("name") or "").strip()
        raw = " ".join(str(scenario.get("rawText") or "").split())
        if len(raw) > OPENSPEC_SCENARIO_CHARS:
            raw = raw[:OPENSPEC_SCENARIO_CHARS] + "..."
        if title or raw:
            lines.append(f"{indent}· {title}：{raw}".rstrip("："))
    rest = len(scenarios or []) - OPENSPEC_SCENARIO_LIMIT
    if rest > 0:
        lines.append(f"{indent}…（还有 {rest} 个场景，见原文件或 openspec_show 后再看）")
    return lines


def _render_requirement(name: str, text: str, scenarios: list) -> list[str]:
    lines = [f"- {name}：{' '.join(str(text or '').split())}".rstrip("：")]
    lines.extend(_render_scenarios(scenarios))
    return lines


def render_show(data: dict, name: str = "") -> str:
    """change（deltas）或 spec（requirements）的详情"""
    if not data:
        return "（没有内容）"

    deltas = data.get("deltas")
    if isinstance(deltas, list):  # change
        title = str(data.get("id") or name or "(未命名变更)")
        lines = [f"OpenSpec 变更 {title}（{len(deltas)} 个 delta，涉及 {len({d.get('spec') for d in deltas if isinstance(d, dict)})} 个 spec）："]
        for delta in deltas:
            if not isinstance(delta, dict):
                continue
            requirement = delta.get("requirement") if isinstance(delta.get("requirement"), dict) else {}
            req_name = str(requirement.get("name") or "(未命名需求)")
            lines.append(
                f"- [{delta.get('operation') or '?'}] {delta.get('spec') or '?'} / {req_name}："
                f"{' '.join(str(requirement.get('text') or delta.get('description') or '').split())}"
            )
            lines.extend(_render_scenarios(requirement.get("scenarios")))
        return _clip("\n".join(lines))

    requirements = data.get("requirements")
    if isinstance(requirements, list):  # spec
        spec_id = str(data.get("id") or name or "(未命名规格)")
        lines = [f"OpenSpec 规格 {spec_id}（{len(requirements)} 条需求）："]
        overview = " ".join(str(data.get("overview") or "").split())
        if overview:
            lines.append(f"概述：{overview}")
        for index, requirement in enumerate(requirements, 1):
            if not isinstance(requirement, dict):
                continue
            lines.extend(
                _render_requirement(
                    f"{index}. {requirement.get('name') or '(未命名需求)'}",
                    requirement.get("text") or "",
                    requirement.get("scenarios") or [],
                )
            )
        return _clip("\n".join(lines))

    return _clip(json.dumps(data, ensure_ascii=False, indent=2)[:OPENSPEC_MAX_CHARS])


def render_validate(data: dict) -> str:
    """校验结果汇总 + 逐项问题"""
    items = [item for item in data.get("items") or [] if isinstance(item, dict)]
    summary = (data.get("summary") or {}).get("totals") or {}
    total = summary.get("items", len(items))
    passed = summary.get("passed", sum(1 for i in items if i.get("valid")))
    failed = summary.get("failed", sum(1 for i in items if not i.get("valid")))

    lines = [f"OpenSpec 校验：{total} 项，通过 {passed}，失败 {failed}"]
    for item in items:
        item_id = str(item.get("id") or "(未命名)")
        kind = str(item.get("type") or "item")
        mark = "通过" if item.get("valid") else "失败"
        lines.append(f"- {kind} {item_id}：{mark}")
        for issue in item.get("issues") or []:
            if isinstance(issue, dict):
                text = str(issue.get("message") or issue.get("code") or "")
                where = str(issue.get("path") or "").strip()
                lines.append(f"    ! {text}" + (f"（{where}）" if where else ""))
            else:
                lines.append(f"    ! {issue}")
    if not items:
        lines.append("（没有任何变更或规格可校验）")
    return _clip("\n".join(lines))


def render_status(data: dict) -> str:
    """变更的产物完成状态"""
    change = str(data.get("changeName") or "")
    schema = str(data.get("schemaName") or "")
    lines = [f"OpenSpec 变更 {change} 的产物状态（schema {schema}）："]
    for artifact in data.get("artifacts") or []:
        if not isinstance(artifact, dict):
            continue
        lines.append(
            f"- {artifact.get('id') or '?'}（{artifact.get('outputPath') or '?'}）：{artifact.get('status') or '?'}"
        )
    for step in data.get("nextSteps") or []:
        lines.append(f"下一步：{step}")
    return _clip("\n".join(lines))


def render_instructions(data: dict) -> str:
    """artifact 的写作要求"""
    lines = [f"OpenSpec 写作指引（artifact={data.get('artifactId') or '?'}，schema={data.get('schemaName') or '?'}）："]
    if data.get("outputPath"):
        lines.append(f"输出路径：{data.get('outputPath')}")
    for path in data.get("existingOutputPaths") or []:
        lines.append(f"已存在：{path}")
    if data.get("description"):
        lines.append(f"用途：{data.get('description')}")
    if data.get("instruction"):
        lines.append(str(data.get("instruction")).strip())
    return _clip("\n".join(lines))


# ---------------------------------------------------------------- 组合视图


def render_overview(workspace=None) -> str:
    """终端 /openspec 命令用：根目录 + 活动变更 + 规格 + 校验结果"""
    root = find_root(workspace)
    if root is None:
        where = pathlib.Path(workspace) if workspace is not None else get_workspace()
        return f"（{where} 下没有 {OPENSPEC_DIR_NAME}/ 目录：当前工作区不是 OpenSpec 项目）"

    command = cli_command()
    if command is None:
        return (
            f"Error: 找不到 OpenSpec CLI（{OPENSPEC_CLI}）：请先安装 `npm install -g @fission-ai/openspec`，"
            "或改 config/config.py 的 OPENSPEC_CLI"
        )

    changes, changes_error = list_changes(workspace)
    specs, specs_error = list_specs(workspace)
    validated, validate_error = validate_all(workspace)

    blocks = [f"OpenSpec 根目录：{root}"]
    blocks.append(f"Error: {changes_error}" if changes_error else render_changes(changes))
    blocks.append(f"Error: {specs_error}" if specs_error else render_specs(specs))
    blocks.append(f"Error: {validate_error}" if validate_error else render_validate(validated))
    return "\n\n".join(blocks)


def render_context(workspace=None) -> str:
    """给 system prompt 用的紧凑段落；不是 OpenSpec 项目 / 关了开关 / CLI 不可用时返回空串"""
    if not OPENSPEC_PROMPT_ENABLED:
        return ""
    root = find_root(workspace)
    if root is None or cli_command() is None:
        return ""

    changes, changes_error = list_changes(workspace)
    specs, specs_error = list_specs(workspace)
    if changes_error and specs_error:
        return ""

    lines = [f"本项目用 OpenSpec 做规格驱动开发（根目录 {root}，里面是 specs/ 与 changes/）："]
    if changes:
        shown = changes[:OPENSPEC_PROMPT_ITEMS]
        items = "、".join(f"{c.get('name')}（{_progress(c)}）" for c in shown)
        more = f" 等 {len(changes)} 个" if len(changes) > len(shown) else ""
        lines.append(f"- 活动变更（openspec/changes/）：{items}{more}")
    elif not changes_error:
        lines.append("- 当前没有活动变更（openspec/changes/）")
    if specs:
        shown = specs[:OPENSPEC_PROMPT_ITEMS]
        items = "、".join(f"{s.get('id')}（{s.get('requirementCount', '?')} 条需求）" for s in shown)
        more = f" 等 {len(specs)} 个" if len(specs) > len(shown) else ""
        lines.append(f"- 已有规格（openspec/specs/）：{items}{more}")
    lines.append(
        "- 新增功能或改需求先写变更：openspec/changes/<name>/ 下 proposal.md（Why / What Changes / "
        "Capabilities / Impact）、specs/<capability>/spec.md（## ADDED|MODIFIED|REMOVED Requirements + "
        "#### Scenario: WHEN/THEN）、design.md、tasks.md；按 tasks.md 实现并勾选，"
        "完成后用 bash 跑 openspec validate <name> 与 openspec archive <name> -y（归档会合并进 openspec/specs/）"
    )
    lines.append("- 读现状用 openspec_list / openspec_show / openspec_validate；写文件仍用 write_file / edit_file")
    return _clip("\n".join(lines), OPENSPEC_PROMPT_CHARS)
