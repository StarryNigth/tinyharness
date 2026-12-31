from langchain_core.messages import AIMessage, HumanMessage

from session.storage import SessionRepository
from engine.serialization import new_session_state
from engine.state import SessionState


def make_state(tmp_path, session_id, title, text):
    state = new_session_state(tmp_path)
    state.id = session_id
    state.title = title
    state.messages = [HumanMessage(content=text), AIMessage(content="reply")]
    state.summary = "s"
    state.todos = [{"name": "t", "description": "", "status": "未完成"}]
    return state


def test_save_load_list_delete_roundtrip(tmp_path):
    repo = SessionRepository(tmp_path)
    a = make_state(tmp_path, "sess-a", "会话 A", "你好 A")
    b = make_state(tmp_path, "sess-b", "会话 B", "你好 B")
    b.updated_at = "2099-01-01T00:00:00+00:00"
    repo.save(a)
    repo.save(b)

    assert (tmp_path / ".tinycoder" / "sessions" / "sess-a.json").is_file()
    listed = repo.list_sessions()
    assert [s.id for s in listed] == ["sess-b", "sess-a"]  # 按更新时间倒序
    loaded = repo.load("sess-a")
    assert loaded.title == "会话 A"
    assert loaded.messages[0].content == "你好 A"
    assert loaded.todos == a.todos

    repo.delete("sess-a")
    assert not (tmp_path / ".tinycoder" / "sessions" / "sess-a.json").exists()
    assert [s.id for s in repo.list_sessions()] == ["sess-b"]


def test_save_is_atomic_no_tmp_left(tmp_path):
    repo = SessionRepository(tmp_path)
    repo.save(make_state(tmp_path, "sess-a", "A", "hi"))
    files = sorted(p.name for p in repo.directory.iterdir())
    assert files == ["sess-a.json"]


def test_corrupt_file_is_skipped_with_warning(tmp_path):
    repo = SessionRepository(tmp_path)
    repo.save(make_state(tmp_path, "good", "好会话", "hi"))
    (repo.directory / "broken.json").write_text("{ broken", encoding="utf-8")
    (repo.directory / "oldver.json").write_text('{"version": 0, "messages": []}', encoding="utf-8")

    listed = repo.list_sessions()
    assert [s.id for s in listed] == ["good"]
    assert len(repo.warnings) == 2


def test_empty_workspace_lists_nothing(tmp_path):
    repo = SessionRepository(tmp_path)
    assert repo.list_sessions() == []
    assert repo.warnings == []


def test_delete_does_not_touch_memory_or_other_files(tmp_path):
    repo = SessionRepository(tmp_path)
    (tmp_path / ".tinycoder").mkdir()
    memory = tmp_path / ".tinycoder" / "memory.md"
    memory.write_text("# Memory\n\n- 重要约定\n", encoding="utf-8")
    other = tmp_path / "keep.txt"
    other.write_text("keep", encoding="utf-8")
    repo.save(make_state(tmp_path, "sess-a", "A", "hi"))
    repo.delete("sess-a")
    assert memory.read_text(encoding="utf-8") == "# Memory\n\n- 重要约定\n"
    assert other.read_text(encoding="utf-8") == "keep"


def test_safe_id_rejects_traversal(tmp_path):
    repo = SessionRepository(tmp_path)
    state = make_state(tmp_path, "sess-a", "A", "hi")
    state.id = "../evil"
    try:
        repo.save(state)
        raised = False
    except ValueError:
        raised = True
    assert raised
    try:
        repo.delete("../evil")
        raised = False
    except ValueError:
        raised = True
    assert raised
