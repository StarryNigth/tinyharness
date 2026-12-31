import pathlib

from engine.prompt import build_system_prompt
from engine.workspace import get_workspace, memory_file, resolve, workspace_scope
from tools import load_memory, remember


def test_workspace_scope_sets_context_and_restores():
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        with workspace_scope(d):
            assert get_workspace() == pathlib.Path(d).resolve()
            assert resolve("a.txt") == pathlib.Path(d).resolve() / "a.txt"
            assert memory_file() == pathlib.Path(d).resolve() / ".tinycoder" / "memory.md"
    assert get_workspace() == pathlib.Path.cwd()


def test_resolve_keeps_absolute_paths(tmp_path):
    absolute = tmp_path / "abs.txt"
    with workspace_scope(tmp_path / "ws"):
        assert resolve(absolute) == absolute


def test_prompt_contains_workspace_and_its_memory(tmp_path):
    ws_a = tmp_path / "a"
    ws_b = tmp_path / "b"
    ws_a.mkdir()
    ws_b.mkdir()
    with workspace_scope(ws_a):
        remember.invoke({"content": "项目 A 用 tabs 缩进"})
    with workspace_scope(ws_b):
        remember.invoke({"content": "项目 B 用空格缩进"})

    prompt_a = build_system_prompt(workspace=ws_a)
    prompt_b = build_system_prompt(workspace=ws_b)
    assert str(ws_a.resolve()) in prompt_a
    assert "项目 A 用 tabs 缩进" in prompt_a
    assert "项目 B 用空格缩进" not in prompt_a
    assert "项目 B 用空格缩进" in prompt_b
    assert "任务计划" in prompt_a


def test_prompt_marks_missing_memory_empty(tmp_path):
    prompt = build_system_prompt(workspace=tmp_path)
    assert "（空）" in prompt


def test_load_memory_reads_selected_workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / ".tinycoder").mkdir()
    (ws / ".tinycoder" / "memory.md").write_text("# Memory\n\n- 记住这个", encoding="utf-8")
    with workspace_scope(ws):
        assert "记住这个" in load_memory()


def test_orchestrator_prompt_section_only_for_main(tmp_path):
    from engine.prompt import build_role_prompt
    from types import SimpleNamespace

    base = build_system_prompt(workspace=tmp_path)
    main = build_system_prompt(workspace=tmp_path, orchestrator=True)
    assert "delegate_task" not in base
    assert "delegate_task" in main and "主Agent" in main

    profile = SimpleNamespace(name="researcher", description="只读调研", system_prompt="只使用只读工具。")
    role_prompt = build_role_prompt(profile, workspace=tmp_path)
    assert "researcher" in role_prompt and "只使用只读工具" in role_prompt
    assert str(tmp_path.resolve()) in role_prompt
    assert "当前记忆库" not in role_prompt and "任务计划（用 write_todos" not in role_prompt
