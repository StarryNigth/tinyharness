"""OpenSpec 集成的单元测试：假 CLI + 纯渲染函数 + 降级路径 + prompt / 引擎注入。

全部离线：用 tests 里现写的假 CLI 脚本替换 OPENSPEC_CLI，不依赖本机是否装了 openspec。
"""

import json
import sys

import pytest
from langchain_core.messages import AIMessage

from integrations import openspec
from engine.prompt import build_system_prompt
from engine.runner import run_turn_sync
from engine.serialization import new_session_state
from engine.workspace import workspace_scope
from tests.fake_model import FakeModel, ai_call
from tools import openspec_instructions, openspec_list, openspec_show, openspec_validate, tools, tools_map

# ---------------------------------------------------------------- 假 CLI 与样例数据

FAKE_CLI_SCRIPT = '''\
import json
import os
import sys
import time

PAYLOADS = __PAYLOADS__
MODE = __MODE__
LOG = __LOG__

args = sys.argv[1:]
with open(LOG, "a", encoding="utf-8") as handle:
    handle.write(json.dumps({"args": args, "cwd": os.getcwd()}, ensure_ascii=False) + "\\n")

if MODE == "sleep":
    time.sleep(5)
if MODE == "crash":
    sys.stderr.write("boom: openspec 起不来\\n")
    sys.exit(3)
if MODE == "garbage":
    print("not json at all")
    sys.exit(0)


def emit(payload, code=0):
    print(json.dumps(payload, ensure_ascii=False))
    sys.exit(code)


def unknown(name):
    emit({"status": [{"severity": "error", "code": "unknown_item", "message": "Unknown item " + repr(name)}]}, 1)


if args[:2] == ["list", "--json"]:
    emit(PAYLOADS["changes"])
if args[:3] == ["list", "--specs", "--json"]:
    emit(PAYLOADS["specs"])
if args and args[0] == "show":
    name = args[1] if len(args) > 1 else ""
    if name in PAYLOADS["show"]:
        emit(PAYLOADS["show"][name])
    unknown(name)
if args and args[0] == "validate":
    if "--all" in args:
        emit(PAYLOADS["validate_all"])
    name = args[1] if len(args) > 1 else ""
    if name in PAYLOADS["validate"]:
        emit(PAYLOADS["validate"][name])
    unknown(name)
if args and args[0] == "status":
    change = args[args.index("--change") + 1] if "--change" in args else ""
    if change in PAYLOADS["status"]:
        emit(PAYLOADS["status"][change])
    unknown(change)
if args and args[0] == "instructions":
    emit(PAYLOADS["instructions"])
emit({"status": [{"severity": "error", "code": "bad_args", "message": "unexpected args"}]}, 2)
'''

CHANGE_DONE = {
    "name": "redesign-desktop-ui",
    "completedTasks": 22,
    "totalTasks": 22,
    "lastModified": "2026-12-30T05:15:43.841Z",
    "status": "complete",
}
CHANGE_ACTIVE = {
    "name": "add-openspec-integration",
    "completedTasks": 3,
    "totalTasks": 9,
    "lastModified": "2026-12-31T08:00:00.000Z",
    "status": "in-progress",
}
CHANGE_NO_TASKS = {"name": "draft-idea", "completedTasks": 0, "totalTasks": 0, "lastModified": "", "status": "draft"}
SPEC_ITEM = {"id": "agent-engine", "requirementCount": 5}

SHOW_CHANGE = {
    "id": "add-openspec-integration",
    "title": "add-openspec-integration",
    "deltaCount": 2,
    "deltas": [
        {
            "spec": "openspec-workflow",
            "operation": "ADDED",
            "description": "Add requirement: …",
            "requirement": {
                "name": "Read OpenSpec state",
                "text": "The agent SHALL expose the project's OpenSpec changes and specs as read-only tools.",
                "scenarios": [
                    {"name": "List changes", "rawText": "- **WHEN** the model calls openspec_list\n- **THEN** …"},
                    {"name": "Not a project", "rawText": "- **WHEN** there is no openspec/ dir\n- **THEN** …"},
                ],
            },
        },
        {
            "spec": "desktop-chat",
            "operation": "MODIFIED",
            "requirement": {"name": "Composer card", "text": "…", "scenarios": []},
        },
    ],
}

SHOW_SPEC = {
    "id": "agent-engine",
    "title": "agent-engine",
    "overview": "Defines how the TinyCoder agent engine behaves.",
    "requirementCount": 2,
    "requirements": [
        {
            "name": "Structured event stream",
            "text": "The engine SHALL report all runtime activity as structured events.",
            "scenarios": [
                {"name": "Tool call events", "rawText": "- **WHEN** a tool runs\n- **THEN** events are emitted"},
            ],
        },
        {
            "name": "Many scenarios",
            "text": "A requirement with more scenarios than the render limit.",
            "scenarios": [
                {"name": f"Scenario {i}", "rawText": f"- **WHEN** case {i}\n- **THEN** ok"} for i in range(1, 10)
            ],
        },
    ],
}

VALIDATE_OK = {
    "items": [
        {"id": "agent-engine", "type": "spec", "valid": True, "issues": []},
        {"id": "add-openspec-integration", "type": "change", "valid": True, "issues": []},
    ],
    "summary": {"totals": {"items": 2, "passed": 2, "failed": 0}},
}

VALIDATE_BAD = {
    "items": [
        {"id": "agent-engine", "type": "spec", "valid": True, "issues": []},
        {
            "id": "add-openspec-integration",
            "type": "change",
            "valid": False,
            "issues": [{"message": "Change must have at least one delta", "path": "specs"}],
        },
    ],
    "summary": {"totals": {"items": 2, "passed": 1, "failed": 1}},
}

STATUS_PAYLOAD = {
    "changeName": "add-openspec-integration",
    "schemaName": "spec-driven",
    "isComplete": False,
    "artifacts": [
        {"id": "proposal", "outputPath": "proposal.md", "status": "done"},
        {"id": "tasks", "outputPath": "tasks.md", "status": "ready"},
    ],
    "nextSteps": ["Write the specs delta"],
}

INSTRUCTIONS_PAYLOAD = {
    "changeName": "add-openspec-integration",
    "artifactId": "proposal",
    "schemaName": "spec-driven",
    "outputPath": "proposal.md",
    "existingOutputPaths": ["openspec/changes/add-openspec-integration/proposal.md"],
    "description": "Initial proposal document",
    "instruction": "Sections: Why, What Changes, Capabilities, Impact.",
}

PAYLOADS = {
    "changes": {"changes": [CHANGE_ACTIVE, CHANGE_DONE], "root": {"path": ".", "source": "nearest"}},
    "specs": {"specs": [SPEC_ITEM, {"id": "desktop-chat", "requirementCount": 6}], "root": {}},
    "show": {"add-openspec-integration": SHOW_CHANGE, "agent-engine": SHOW_SPEC},
    "validate_all": VALIDATE_OK,
    "validate": {"agent-engine": VALIDATE_OK},
    "status": {"add-openspec-integration": STATUS_PAYLOAD},
    "instructions": INSTRUCTIONS_PAYLOAD,
}


@pytest.fixture(autouse=True)
def no_real_cli(monkeypatch):
    """默认把 OPENSPEC_CLI 指向不存在的命令，保证测试不会真去起本机的 openspec"""
    monkeypatch.setattr(openspec, "OPENSPEC_CLI", "definitely-not-a-real-cli-binary")
    openspec.clear_cache()
    yield
    openspec.clear_cache()


@pytest.fixture
def project(tmp_path):
    """一个（假的）OpenSpec 项目：只有目录结构，内容由假 CLI 提供"""
    root = tmp_path / "proj"
    (root / "openspec" / "specs" / "agent-engine").mkdir(parents=True)
    (root / "openspec" / "changes" / "add-openspec-integration").mkdir(parents=True)
    (root / "openspec" / "config.yaml").write_text("schema: spec-driven\n", encoding="utf-8")
    (root / "src" / "deep" / "nested").mkdir(parents=True)
    return root


def install_fake_cli(tmp_path, monkeypatch, project, *, mode="ok", payloads=None):
    """把 OPENSPEC_CLI 指向一个按 argv 吐脚本化 JSON 的假 CLI，返回调用日志路径"""
    script = tmp_path / "fake_openspec_cli.py"
    log = tmp_path / "fake_openspec_cli.log"
    script.write_text(
        FAKE_CLI_SCRIPT.replace("__PAYLOADS__", repr(PAYLOADS if payloads is None else payloads))
        .replace("__MODE__", repr(mode))
        .replace("__LOG__", repr(str(log))),
        encoding="utf-8",
    )
    monkeypatch.setattr(openspec, "OPENSPEC_CLI", f'"{sys.executable}" "{script}"')
    openspec.clear_cache()
    return log


def cli_calls(log) -> list[dict]:
    """假 CLI 的调用记录：[{"args": [...], "cwd": "..."}]"""
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def cli_args(log) -> list[str]:
    return [" ".join(call["args"]) for call in cli_calls(log)]


# ---------------------------------------------------------------- 根目录发现与 CLI 解析


def test_find_root_walks_up_from_nested_workspace(project):
    assert openspec.find_root(project) == project.resolve()
    assert openspec.find_root(project / "src" / "deep" / "nested") == project.resolve()


def test_find_root_returns_none_outside_openspec_project(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert openspec.find_root(plain) is None


def test_cli_command_resolves_executable(tmp_path, monkeypatch):
    script = tmp_path / "fake-cli.py"
    script.write_text("print('{}')\n", encoding="utf-8")
    monkeypatch.setattr(openspec, "OPENSPEC_CLI", f'"{sys.executable}" "{script}" --flag')
    command = openspec.cli_command()
    assert command is not None
    assert command[0] == sys.executable
    assert command[1:] == [str(script), "--flag"]


def test_cli_command_returns_none_when_missing():
    assert openspec.cli_command() is None


def test_cli_command_handles_blank_setting(monkeypatch):
    monkeypatch.setattr(openspec, "OPENSPEC_CLI", "   ")
    assert openspec.cli_command() is None


# ---------------------------------------------------------------- 取数据（假 CLI）


def test_list_changes_and_specs_via_fake_cli(project, tmp_path, monkeypatch):
    install_fake_cli(tmp_path, monkeypatch, project)
    changes, error = openspec.list_changes(project)
    assert error == ""
    assert [c["name"] for c in changes] == ["add-openspec-integration", "redesign-desktop-ui"]
    specs, error = openspec.list_specs(project)
    assert error == ""
    assert specs[0] == SPEC_ITEM


def test_list_results_are_cached_until_ttl(project, tmp_path, monkeypatch):
    log = install_fake_cli(tmp_path, monkeypatch, project)
    openspec.list_changes(project)
    openspec.list_changes(project)
    assert cli_args(log) == ["list --json"]

    openspec.clear_cache()
    openspec.list_changes(project)
    assert cli_args(log) == ["list --json", "list --json"]


def test_cli_runs_in_project_root_even_from_nested_workspace(project, tmp_path, monkeypatch):
    """子目录里的工作区：CLI 的 cwd 落到项目根，这样 openspec 才能解析到同一个 root"""
    log = install_fake_cli(tmp_path, monkeypatch, project)
    openspec.list_changes(project / "src" / "deep" / "nested")
    calls = cli_calls(log)
    assert len(calls) == 1
    assert calls[0]["cwd"] == str(project.resolve())


def test_show_validate_status_instructions_via_fake_cli(project, tmp_path, monkeypatch):
    install_fake_cli(tmp_path, monkeypatch, project)
    data, error = openspec.show_item("add-openspec-integration", project)
    assert error == "" and len(data["deltas"]) == 2

    data, error = openspec.validate_all(project)
    assert error == "" and data["summary"]["totals"]["passed"] == 2

    data, error = openspec.validate_item("agent-engine", project)
    assert error == "" and data["items"]

    data, error = openspec.change_status("add-openspec-integration", project)
    assert error == "" and data["artifacts"][1]["status"] == "ready"

    data, error = openspec.instructions("proposal", "add-openspec-integration", project)
    assert error == "" and data["outputPath"] == "proposal.md"


def test_blank_names_are_rejected_before_calling_cli(project):
    assert "不能为空" in openspec.show_item("", project)[1]
    assert "不能为空" in openspec.change_status("  ", project)[1]
    assert "不能为空" in openspec.instructions("", project)[1]


# ---------------------------------------------------------------- 降级路径


def test_missing_cli_returns_error_text(project):
    ok, text = openspec.run_cli(["list", "--json"], project)
    assert ok is False
    assert "找不到 OpenSpec CLI" in text and "npm install -g @fission-ai/openspec" in text


def test_not_an_openspec_project_returns_error(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    changes, error = openspec.list_changes(plain)
    assert changes == [] and "openspec/ 目录" in error
    assert openspec.render_context(plain) == ""
    assert "不是 OpenSpec 项目" in openspec.render_overview(plain)


def test_unknown_item_error_uses_cli_json_message(project, tmp_path, monkeypatch):
    install_fake_cli(tmp_path, monkeypatch, project)
    data, error = openspec.show_item("no-such-item", project)
    assert data == {}
    assert "Unknown item 'no-such-item'" in error and "openspec show no-such-item --json 失败" in error


def test_nonzero_exit_without_json_uses_stderr(project, tmp_path, monkeypatch):
    install_fake_cli(tmp_path, monkeypatch, project, mode="crash")
    ok, text = openspec.run_cli(["list", "--json"], project)
    assert ok is False and "boom: openspec 起不来" in text


def test_non_json_output_is_reported_not_raised(project, tmp_path, monkeypatch):
    install_fake_cli(tmp_path, monkeypatch, project, mode="garbage")
    data, error = openspec._run_json(["list", "--json"], project)
    assert data is None and "不是合法 JSON" in error


def test_timeout_is_reported_not_raised(project, tmp_path, monkeypatch):
    install_fake_cli(tmp_path, monkeypatch, project, mode="sleep")
    ok, text = openspec.run_cli(["list", "--json"], project, timeout=0.2)
    assert ok is False and "超时" in text


def test_render_context_empty_when_cli_missing(project):
    assert openspec.render_context(project) == ""


def test_render_overview_reports_missing_cli(project):
    assert "找不到 OpenSpec CLI" in openspec.render_overview(project)


# ---------------------------------------------------------------- 纯渲染


def test_render_changes_marks_complete_active_and_no_tasks():
    text = openspec.render_changes([CHANGE_ACTIVE, CHANGE_DONE, CHANGE_NO_TASKS])
    assert "OpenSpec 活动变更（openspec/changes/，共 3 个）" in text
    assert "add-openspec-integration" in text and "[进行中] 3/9 任务" in text
    assert "redesign-desktop-ui" in text and "[已完成] 22/22 任务" in text
    assert "2026-12-30 05:15" in text  # lastModified 去掉 T 与毫秒
    assert "draft-idea" in text and "[未写任务] 无任务清单" in text


def test_render_changes_empty_list_text():
    text = openspec.render_changes([])
    assert "没有活动变更" in text and "archive/" in text


def test_render_specs_lists_ids_and_counts():
    text = openspec.render_specs([SPEC_ITEM, {"id": "desktop-chat", "requirementCount": 6}])
    assert "共 2 个" in text
    assert "- agent-engine（5 条需求）" in text
    assert "- desktop-chat（6 条需求）" in text
    assert "没有规格" in openspec.render_specs([])


def test_render_show_change_lists_deltas_and_scenarios():
    text = openspec.render_show(SHOW_CHANGE)
    assert "OpenSpec 变更 add-openspec-integration（2 个 delta，涉及 2 个 spec）" in text
    assert "[ADDED] openspec-workflow / Read OpenSpec state" in text
    assert "[MODIFIED] desktop-chat / Composer card" in text
    assert "· List changes：- **WHEN** the model calls openspec_list" in text


def test_render_show_spec_limits_scenarios_per_requirement():
    text = openspec.render_show(SHOW_SPEC)
    assert "OpenSpec 规格 agent-engine（2 条需求）" in text
    assert "概述：Defines how the TinyCoder agent engine behaves." in text
    assert "· Scenario 1：" in text
    assert "· Scenario 6：" in text
    assert "· Scenario 7：" not in text
    assert "还有 3 个场景" in text


def test_render_show_falls_back_to_json_for_unknown_shape():
    text = openspec.render_show({"weird": "shape"})
    assert '"weird"' in text


def test_render_validate_all_pass():
    text = openspec.render_validate(VALIDATE_OK)
    assert "OpenSpec 校验：2 项，通过 2，失败 0" in text
    assert "- spec agent-engine：通过" in text
    assert "- change add-openspec-integration：通过" in text


def test_render_validate_lists_issues():
    text = openspec.render_validate(VALIDATE_BAD)
    assert "通过 1，失败 1" in text
    assert "- change add-openspec-integration：失败" in text
    assert "! Change must have at least one delta（specs）" in text


def test_render_status_and_instructions():
    status_text = openspec.render_status(STATUS_PAYLOAD)
    assert "OpenSpec 变更 add-openspec-integration 的产物状态（schema spec-driven）" in status_text
    assert "- proposal（proposal.md）：done" in status_text
    assert "- tasks（tasks.md）：ready" in status_text
    assert "下一步：Write the specs delta" in status_text

    instructions_text = openspec.render_instructions(INSTRUCTIONS_PAYLOAD)
    assert "artifact=proposal" in instructions_text
    assert "输出路径：proposal.md" in instructions_text
    assert "已存在：openspec/changes/add-openspec-integration/proposal.md" in instructions_text
    assert "Sections: Why, What Changes, Capabilities, Impact." in instructions_text


def test_render_clips_at_max_chars(monkeypatch):
    monkeypatch.setattr(openspec, "OPENSPEC_MAX_CHARS", 60)
    text = openspec.render_changes([CHANGE_ACTIVE, CHANGE_DONE, CHANGE_NO_TASKS])
    assert f"已截断到 {60} 字符" in text
    assert len(text.split("\n...(已截断")[0]) <= 60


def test_clip_custom_limit():
    assert openspec._clip("0123456789", 4).startswith("0123")
    assert "已截断到 4 字符" in openspec._clip("0123456789", 4)
    assert openspec._clip("0123456789", 99) == "0123456789"


def test_render_context_mentions_changes_specs_and_flow(project, tmp_path, monkeypatch):
    install_fake_cli(tmp_path, monkeypatch, project)
    text = openspec.render_context(project)
    assert f"根目录 {project.resolve()}" in text
    assert "活动变更（openspec/changes/）：add-openspec-integration（3/9 任务）、redesign-desktop-ui（22/22 任务）" in text
    assert "已有规格（openspec/specs/）：agent-engine（5 条需求）、desktop-chat（6 条需求）" in text
    assert "proposal.md" in text and "openspec archive" in text
    assert "openspec_list / openspec_show / openspec_validate" in text
    assert len(text) <= openspec.OPENSPEC_PROMPT_CHARS


def test_render_context_respects_switch(project, tmp_path, monkeypatch):
    install_fake_cli(tmp_path, monkeypatch, project)
    monkeypatch.setattr(openspec, "OPENSPEC_PROMPT_ENABLED", False)
    assert openspec.render_context(project) == ""


def test_render_overview_includes_root_changes_specs_validation(project, tmp_path, monkeypatch):
    install_fake_cli(tmp_path, monkeypatch, project)
    text = openspec.render_overview(project)
    assert f"OpenSpec 根目录：{project.resolve()}" in text
    assert "redesign-desktop-ui" in text and "已完成" in text
    assert "agent-engine（5 条需求）" in text
    assert "OpenSpec 校验：2 项，通过 2，失败 0" in text


# ---------------------------------------------------------------- 工具层


def test_openspec_tools_registered_and_read_only():
    names = {t.name for t in tools}
    assert {"openspec_list", "openspec_show", "openspec_validate", "openspec_instructions"} <= names
    from config.config import DANGEROUS_TOOLS

    assert not ({"openspec_list", "openspec_show", "openspec_validate", "openspec_instructions"} & DANGEROUS_TOOLS)
    assert tools_map["openspec_list"] is openspec_list


def test_tools_return_rendered_text_in_openspec_project(project, tmp_path, monkeypatch):
    install_fake_cli(tmp_path, monkeypatch, project)
    with workspace_scope(project):
        assert "OpenSpec 活动变更" in openspec_list.invoke({})
        assert "OpenSpec 规格" in openspec_list.invoke({"specs": True})
        assert "OpenSpec 变更 add-openspec-integration" in openspec_show.invoke({"name": "add-openspec-integration"})
        assert "OpenSpec 校验：2 项" in openspec_validate.invoke({})
        assert "通过 2" in openspec_validate.invoke({"name": "agent-engine"})
        assert "artifact=proposal" in openspec_instructions.invoke({"artifact": "proposal", "change": "x"})


def test_tools_return_error_text_not_exceptions(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with workspace_scope(plain):
        for text in (
            openspec_list.invoke({}),
            openspec_list.invoke({"specs": True}),
            openspec_show.invoke({"name": "agent-engine"}),
            openspec_validate.invoke({}),
            openspec_instructions.invoke({"artifact": "proposal"}),
        ):
            assert text.startswith("Error: ")
            assert "openspec/ 目录" in text or "OpenSpec CLI" in text


def test_tools_survive_unexpected_exceptions(monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("surprise")

    monkeypatch.setattr(openspec, "list_changes", boom)
    monkeypatch.setattr(openspec, "show_item", boom)
    monkeypatch.setattr(openspec, "validate_all", boom)
    monkeypatch.setattr(openspec, "instructions", boom)
    assert openspec_list.invoke({}).startswith("Error: openspec_list failed: RuntimeError: surprise")
    assert openspec_show.invoke({"name": "x"}).startswith("Error: openspec_show failed")
    assert openspec_validate.invoke({}).startswith("Error: openspec_validate failed")
    assert openspec_instructions.invoke({}).startswith("Error: openspec_instructions failed")


# ---------------------------------------------------------------- prompt 注入


def test_prompt_unchanged_when_openspec_block_is_empty(tmp_path):
    base = build_system_prompt("", [], tmp_path)
    assert base == build_system_prompt("", [], tmp_path, openspec="")
    assert "OpenSpec" not in base


def test_prompt_places_openspec_between_snapshots_and_todos(tmp_path):
    prompt = build_system_prompt(
        "摘要",
        [],
        tmp_path,
        ["context/llm_context/x.md"],
        openspec="本项目用 OpenSpec 做规格驱动开发（测试用段落）",
    )
    assert "本项目用 OpenSpec 做规格驱动开发（测试用段落）" in prompt
    assert prompt.index("context/llm_context/x.md") < prompt.index("本项目用 OpenSpec") < prompt.index("任务计划")


def test_prompt_gets_real_openspec_context_from_project(project, tmp_path, monkeypatch):
    install_fake_cli(tmp_path, monkeypatch, project)
    context = openspec.render_context(project)
    prompt = build_system_prompt("", [], project, openspec=context)
    assert "add-openspec-integration（3/9 任务）" in prompt
    assert "agent-engine（5 条需求）" in prompt


# ---------------------------------------------------------------- 引擎注入


def test_run_turn_computes_openspec_context_once_per_turn(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    seen: list = []

    def fake_render_context(workspace=None):
        seen.append(workspace)
        return "本项目用 OpenSpec（一次算好的段落）"

    monkeypatch.setattr(openspec, "render_context", fake_render_context)
    state = new_session_state(tmp_path)
    model = FakeModel(responses=[ai_call("read_file", {"file_path": "a.txt"}), AIMessage(content="读完了")])
    result = run_turn_sync(state, "看看 a.txt", model, tmp_path)

    assert result.error == "" and not result.cancelled
    assert len(seen) == 1  # 两次模型调用 + 轮末折叠，只算一次
    assert len(model.calls) == 2
    for call in model.calls:
        system = call[0]
        assert system.type == "system"
        assert "本项目用 OpenSpec（一次算好的段落）" in system.content


def test_run_turn_survives_openspec_failure(tmp_path, monkeypatch):
    def boom(workspace=None):
        raise RuntimeError("cli exploded")

    monkeypatch.setattr(openspec, "render_context", boom)
    state = new_session_state(tmp_path)
    model = FakeModel(responses=[AIMessage(content="照样工作")])
    result = run_turn_sync(state, "你好", model, tmp_path)
    assert result.error == ""
    assert result.state.messages[-1].content == "照样工作"
    assert "OpenSpec" not in model.calls[0][0].content


def test_desktop_context_usage_counts_openspec_block(tmp_path, monkeypatch):
    from session.context_info import context_usage

    state = new_session_state(tmp_path)
    monkeypatch.setattr(openspec, "render_context", lambda workspace=None: "")
    baseline = context_usage(state, tmp_path)["used_tokens"]
    monkeypatch.setattr(openspec, "render_context", lambda workspace=None: "OpenSpec 上下文段落" * 20)
    with_block = context_usage(state, tmp_path)["used_tokens"]
    assert with_block > baseline


# ---------------------------------------------------------------- 终端命令


def test_terminal_help_lists_openspec_command():
    from cli import app as tinycoder

    assert "/openspec" in tinycoder.COMMAND_HELP
    assert "OpenSpec" in tinycoder.COMMAND_HELP["/openspec"]
