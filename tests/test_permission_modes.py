from langchain_core.messages import AIMessage

from session.permissions import PERMISSION_LABELS, is_within_workspace, make_auto_approve, normalize_mode
from engine.events import ApprovalRequest, ApprovalRequested, Decision, Hooks, ToolFinished
from engine.runner import run_turn_sync
from engine.serialization import new_session_state
from tests.fake_model import FakeModel, ai_call


def request(name, args):
    return ApprovalRequest(turn_id="t", request_id="r", name=name, args=args)


def test_labels_and_normalize():
    assert PERMISSION_LABELS == {"ask": "每次询问", "workspace": "工作区内修改", "auto": "全部自动允许"}
    assert normalize_mode("nonsense") == "ask"
    assert normalize_mode("auto") == "auto"


def test_workspace_mode_allows_writes_inside_workspace(tmp_path):
    sub = tmp_path / "sub"
    sub.mkdir()
    auto = make_auto_approve("workspace", tmp_path)
    assert auto(request("write_file", {"file_path": "a.txt", "content": "1"})) is True
    assert auto(request("edit_file", {"file_path": "sub/b.py", "old_str": "a", "new_str": "b"})) is True
    assert auto(request("delete", {"file_path": "a.txt"})) is True


def test_workspace_mode_prompts_for_outside_and_invalid_paths(tmp_path):
    other = tmp_path.parent / "outside.txt"
    auto = make_auto_approve("workspace", tmp_path)
    assert auto(request("write_file", {"file_path": "../outside.txt", "content": "1"})) is False
    assert auto(request("write_file", {"file_path": str(other), "content": "1"})) is False
    assert auto(request("write_file", {"content": "1"})) is False
    assert auto(request("write_file", {"file_path": "", "content": "1"})) is False
    assert auto(request("delete", {"file_path": "."})) is False
    assert auto(request("delete", {"file_path": str(tmp_path)})) is False


def test_workspace_mode_never_auto_allows_bash(tmp_path):
    auto = make_auto_approve("workspace", tmp_path)
    assert auto(request("bash", {"cmd": "echo hi"})) is False


def test_ask_and_auto_modes(tmp_path):
    ask = make_auto_approve("ask", tmp_path)
    auto = make_auto_approve("auto", tmp_path)
    assert ask(request("write_file", {"file_path": "a.txt", "content": "1"})) is False
    assert ask(request("bash", {"cmd": "echo hi"})) is False
    assert auto(request("bash", {"cmd": "echo hi"})) is True
    assert auto(request("delete", {"file_path": "../x"})) is True


def test_mode_callback_is_read_per_call(tmp_path):
    current = {"mode": "ask"}
    auto = make_auto_approve(lambda: current["mode"], tmp_path)
    assert auto(request("write_file", {"file_path": "a.txt", "content": "1"})) is False
    current["mode"] = "workspace"
    assert auto(request("write_file", {"file_path": "a.txt", "content": "1"})) is True
    current["mode"] = "auto"
    assert auto(request("bash", {"cmd": "echo hi"})) is True


def test_is_within_workspace_strict(tmp_path):
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    assert is_within_workspace("a.txt", tmp_path) is True
    assert is_within_workspace(".", tmp_path) is False
    assert is_within_workspace("..", tmp_path) is False
    assert is_within_workspace("", tmp_path) is False


def test_workspace_mode_engine_integration(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    prompts = []

    def approve(req):
        prompts.append((req.name, req.args.get("file_path")))
        return Decision.DENY

    events = []
    result = run_turn_sync(
        new_session_state(workspace),
        "写文件",
        FakeModel(
            responses=[
                ai_call("write_file", {"file_path": "inside.txt", "content": "ok"}, call_id="c1"),
                ai_call("write_file", {"file_path": str(outside), "content": "no"}, call_id="c2"),
                ai_call("bash", {"cmd": "echo hi"}, call_id="c3"),
                AIMessage(content="完成"),
            ]
        ),
        workspace,
        Hooks(
            sink=events.append,
            approve=approve,
            auto_approve=make_auto_approve("workspace", workspace),
        ),
    )
    assert result.error == ""
    assert (workspace / "inside.txt").read_text(encoding="utf-8") == "ok"
    assert not outside.exists()
    requested = [e.name for e in events if isinstance(e, ApprovalRequested)]
    assert requested == ["write_file", "bash"]
    assert prompts == [("write_file", str(outside)), ("bash", None)]
    finished = {e.call_id: e.ok for e in events if isinstance(e, ToolFinished)}
    assert finished["c1"] is True and finished["c2"] is False and finished["c3"] is False
