import os

from engine.workspace import workspace_scope
from tools import delete, glob, grep, load_memory, read_file, remember


def test_remember_writes_to_each_workspace_separately(tmp_path):
    ws_a = tmp_path / "a"
    ws_b = tmp_path / "b"
    ws_a.mkdir()
    ws_b.mkdir()
    with workspace_scope(ws_a):
        remember.invoke({"content": "A 的约定"})
    with workspace_scope(ws_b):
        remember.invoke({"content": "B 的约定"})

    assert "A 的约定" in (ws_a / ".tinycoder" / "memory.md").read_text(encoding="utf-8")
    assert "B 的约定" in (ws_b / ".tinycoder" / "memory.md").read_text(encoding="utf-8")
    assert "B 的约定" not in (ws_a / ".tinycoder" / "memory.md").read_text(encoding="utf-8")


def test_load_memory_uses_workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    with workspace_scope(ws):
        remember.invoke({"content": "记住我"})
    with workspace_scope(ws):
        assert "记住我" in load_memory()
    other = tmp_path / "other"
    other.mkdir()
    with workspace_scope(other):
        assert load_memory() == ""


def test_read_file_relative_to_workspace_not_process_cwd(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("workspace-content", encoding="utf-8")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / "a.txt").write_text("cwd-content", encoding="utf-8")
    monkeypatch.chdir(cwd)
    with workspace_scope(ws):
        result = read_file.invoke({"file_path": "a.txt"})
    assert "workspace-content" in result
    assert "cwd-content" not in result


def test_grep_and_glob_default_path_is_workspace(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "x.py").write_text("def target():\n    pass\n", encoding="utf-8")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    (cwd / "y.py").write_text("def target(): pass", encoding="utf-8")
    monkeypatch.chdir(cwd)
    with workspace_scope(ws):
        grep_result = grep.invoke({"pattern": "def target", "path": ".", "include": "*.py"})
        glob_result = glob.invoke({"pattern": "**/*.py", "path": "."})
    assert str(ws) in grep_result and "y.py" not in grep_result
    assert "x.py" in glob_result and "y.py" not in glob_result


def test_delete_refuses_workspace_directory(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    with workspace_scope(ws):
        result = delete.invoke({"file_path": ".", "recursive": True})
        result_abs = delete.invoke({"file_path": str(ws), "recursive": True})
    assert result.startswith("Error: refusing to delete")
    assert result_abs.startswith("Error: refusing to delete")
    assert ws.exists()


def test_delete_removes_file_inside_workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "tmp.txt").write_text("x", encoding="utf-8")
    with workspace_scope(ws):
        result = delete.invoke({"file_path": "tmp.txt"})
    assert result == "Deleted tmp.txt"
    assert not (ws / "tmp.txt").exists()


def test_no_workspace_context_falls_back_to_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    remember.invoke({"content": "CLI 兼容"})
    assert "CLI 兼容" in (tmp_path / ".tinycoder" / "memory.md").read_text(encoding="utf-8")
    assert os.path.exists(tmp_path / ".tinycoder" / "memory.md")
