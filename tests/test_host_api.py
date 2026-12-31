"""桌面端 Host API 测试：认证、设置、工作区/会话、记忆库/上下文、轮次/SSE/取消、审批、命令、状态与子进程握手。"""

import asyncio
import json
import os
import pathlib
import subprocess
import sys
import urllib.request

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from config.settings import load_settings
from host.server import create_app
from host.service import HostError, HostService, TurnBusy
from tests.fake_model import FakeModel, RouterModel, ai_tool

TOKEN = "test-desktop-token"
HEADERS = {"X-TinyCoder-Desktop-Token": TOKEN}
ROOT = pathlib.Path(__file__).resolve().parent.parent


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # 避免读到项目 .env
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_URL", raising=False)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    settings_path = tmp_path / "config.json"
    ws = tmp_path / "workspace"
    ws.mkdir()
    holder = {"model": FakeModel()}
    svc = HostService(settings_path=settings_path, model_factory=lambda s: holder["model"])
    app = create_app(token=TOKEN, service=svc)
    client = TestClient(app)
    return {
        "tmp": tmp_path,
        "settings_path": settings_path,
        "ws": ws,
        "holder": holder,
        "svc": svc,
        "client": client,
        "app": app,
    }


def _drain(queue):
    items = []
    while not queue.empty():
        items.append(queue.get_nowait())
    return items


async def _flush(rounds: int = 10):
    for _ in range(rounds):
        await asyncio.sleep(0)


async def _collect_until_turn_finished(queue: asyncio.Queue, timeout: float = 5.0):
    """从队列里收集事件直到 turn_finished（含）。"""
    collected = []
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        remaining = deadline - loop.time()
        assert remaining > 0, f"等待 turn_finished 超时，已收到：{[e['type'] for e in collected]}"
        event = await asyncio.wait_for(queue.get(), timeout=remaining)
        collected.append(event)
        if event["type"] == "turn_finished":
            return collected


async def _wait_activation_idle(svc, timeout: float = 5.0):
    """等待会话主循环回到空闲（排队消息/当前激活都处理完）。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        sl = svc._session_loop
        if sl is not None and not sl.is_running and not sl.queued_messages():
            await asyncio.sleep(0.01)
            if not sl.is_running and not sl.queued_messages():
                return
        assert loop.time() < deadline, "等待激活结束超时"
        await asyncio.sleep(0.01)


async def _wait_running(svc, timeout: float = 5.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not svc.is_running:
        assert loop.time() < deadline, "等待激活开始超时"
        await asyncio.sleep(0.005)
    return svc._session_loop.current_turn_id


async def _next_turn_started(queue, timeout: float = 5.0):
    return await _wait_queue_event(queue, lambda e: e["type"] == "turn_started", timeout=timeout)


# ---------------------------------------------------------------- 认证 / 健康


def test_auth_requires_token(env):
    client = env["client"]
    assert client.get("/api/health").status_code == 401
    assert client.get("/api/bootstrap").status_code == 401
    assert client.get("/api/health", headers={"X-TinyCoder-Desktop-Token": "wrong"}).status_code == 401
    ok = client.get("/api/health", headers=HEADERS)
    assert ok.status_code == 200 and ok.json()["ok"] is True


def test_auth_accepts_cookie(env):
    client = env["client"]
    client.cookies.set("tinycoder-desktop-session", TOKEN)
    assert client.get("/api/health").status_code == 200


def test_host_subprocess_ready_line_and_exit():
    env_vars = os.environ.copy()
    env_vars["TINYCODER_HOST_TOKEN"] = "sub-token"
    proc = subprocess.Popen(
        [sys.executable, "-m", "host"],
        cwd=str(ROOT),
        env=env_vars,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        line = proc.stdout.readline()
        data = json.loads(line)
        assert data["event"] == "ready" and isinstance(data["port"], int) and data["port"] > 0
        base = f"http://127.0.0.1:{data['port']}"
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(base + "/api/health", timeout=5)
        assert err.value.code == 401
        req = urllib.request.Request(base + "/api/health", headers={"X-TinyCoder-Desktop-Token": "sub-token"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert json.loads(resp.read())["ok"] is True
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
    assert proc.returncode == 0


def test_subprocess_requires_token_env():
    env_vars = os.environ.copy()
    env_vars.pop("TINYCODER_HOST_TOKEN", None)
    proc = subprocess.run(
        [sys.executable, "-m", "host"],
        cwd=str(ROOT),
        env=env_vars,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert proc.returncode == 2
    assert "TINYCODER_HOST_TOKEN" in proc.stderr


# ---------------------------------------------------------------- 设置 / bootstrap


def test_bootstrap_and_settings_roundtrip(env):
    client = env["client"]
    boot = client.get("/api/bootstrap", headers=HEADERS).json()
    assert boot["settings"]["has_api_key"] is False
    assert [c["name"] for c in boot["commands"]][0] == "/help"
    assert boot["permission_labels"]["ask"] == "每次询问"

    resp = client.put(
        "/api/settings",
        headers=HEADERS,
        json={
            "api_key": "sk-test",
            "api_url": "https://example.test",
            "model_name": "my-model",
            "search_api_key": "tv-1",
            "theme": "dark",
            "approval_mode": "auto",
        },
    )
    assert resp.status_code == 200
    settings = resp.json()["settings"]
    assert settings["model_name"] == "my-model"
    assert settings["theme"] == "dark"
    assert settings["approval_mode"] == "auto"
    assert settings["has_api_key"] is True

    saved = load_settings(env["settings_path"])
    assert saved.api_key == "sk-test"
    assert saved.theme == "dark"
    assert saved.approval_mode == "auto"

    # 重启后仍在
    fresh = HostService(settings_path=env["settings_path"])
    payload = fresh.settings_payload()
    assert payload["api_key"] == "sk-test"
    assert payload["model_name"] == "my-model"
    assert fresh.approval_mode == "auto"


def test_settings_environment_fallback(env, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env")
    monkeypatch.setenv("DEEPSEEK_API_URL", "https://env.test")
    svc = HostService(settings_path=env["settings_path"])
    payload = svc.settings_payload()
    assert payload["api_key"] == "sk-env"
    assert payload["api_url"] == "https://env.test"
    assert payload["has_api_key"] is True


def test_settings_invalid_values_fall_back(env):
    client = env["client"]
    resp = client.put(
        "/api/settings",
        headers=HEADERS,
        json={"theme": "nonsense", "approval_mode": "weird"},
    )
    settings = resp.json()["settings"]
    assert settings["theme"] == "system"
    assert settings["approval_mode"] == "ask"


# ---------------------------------------------------------------- 工作区 / 会话 / 记忆 / 上下文


def test_workspace_open_and_sessions_lifecycle(env):
    client = env["client"]
    ws = str(env["ws"])

    opened = client.post("/api/workspaces/open", headers=HEADERS, json={"path": ws})
    assert opened.status_code == 200
    data = opened.json()
    assert data["workspace"] == ws
    first_id = data["session"]["id"]
    assert (env["ws"] / ".tinycoder" / "sessions" / f"{first_id}.json").is_file()
    assert data["settings"]["recent_workspaces"][0] == ws

    created = client.post("/api/sessions", headers=HEADERS).json()
    second_id = created["session"]["id"]
    assert second_id != first_id
    ids = [s["id"] for s in client.get("/api/sessions", headers=HEADERS).json()["sessions"]]
    assert {first_id, second_id} <= set(ids)

    switched = client.get(f"/api/sessions/{first_id}", headers=HEADERS).json()
    assert switched["session"]["id"] == first_id

    deleted = client.delete(f"/api/sessions/{second_id}", headers=HEADERS).json()
    ids = [s["id"] for s in deleted["sessions"]]
    assert second_id not in ids and first_id in ids

    # 删除当前会话后自动创建新会话
    after_delete_current = client.delete(f"/api/sessions/{first_id}", headers=HEADERS).json()
    assert after_delete_current["session"]["id"] not in (first_id, second_id)


def test_workspace_missing_and_corrupt_session(env):
    client = env["client"]
    bad = client.post("/api/workspaces/open", headers=HEADERS, json={"path": str(env["tmp"] / "nope")})
    assert bad.status_code == 400

    ws = str(env["ws"])
    client.post("/api/workspaces/open", headers=HEADERS, json={"path": ws})
    sessions_dir = env["ws"] / ".tinycoder" / "sessions"
    (sessions_dir / "broken.json").write_text("{not json", encoding="utf-8")
    listing = client.get("/api/sessions", headers=HEADERS).json()
    assert any("broken.json" in w for w in listing["warnings"])
    assert listing["sessions"]


def test_memory_and_context(env):
    client = env["client"]
    ws = str(env["ws"])
    client.post("/api/workspaces/open", headers=HEADERS, json={"path": ws})

    empty = client.get("/api/memory", headers=HEADERS).json()
    assert empty["content"] == ""
    saved = client.put("/api/memory", headers=HEADERS, json={"content": "# 记忆\n- 约定 A\n"}).json()
    assert "约定 A" in saved["content"]
    assert "约定 A" in (env["ws"] / ".tinycoder" / "memory.md").read_text(encoding="utf-8")

    ctx = client.get("/api/context", headers=HEADERS).json()
    assert ctx["message_count"] == 0
    assert ctx["window_tokens"] == ctx["window_tokens"] > 0
    assert ctx["summary_enabled"] is True
    assert ctx["used_tokens"] >= 0


def test_clear_session_keeps_memory(env):
    client = env["client"]
    ws = str(env["ws"])
    opened = client.post("/api/workspaces/open", headers=HEADERS, json={"path": ws}).json()
    sid = opened["session"]["id"]
    client.put("/api/memory", headers=HEADERS, json={"content": "keep me"})
    cleared = client.post(f"/api/sessions/{sid}/clear", headers=HEADERS).json()
    assert cleared["session"]["messages"] == []
    assert cleared["session"]["summary"] == ""
    assert cleared["session"]["todos"] == []
    assert cleared["session"]["id"] == sid
    assert client.get("/api/memory", headers=HEADERS).json()["content"] == "keep me"


# ---------------------------------------------------------------- 命令


def test_command_catalog_and_execution(env):
    client = env["client"]
    ws = str(env["ws"])
    client.post("/api/workspaces/open", headers=HEADERS, json={"path": ws})

    boot = client.get("/api/bootstrap", headers=HEADERS).json()
    names = [c["name"] for c in boot["commands"]]
    assert names == ["/help", "/clear", "/todos", "/summary", "/history", "/memory", "/openspec", "/settings"]

    help_res = client.post("/api/commands/run", headers=HEADERS, json={"name": "/help"}).json()
    assert help_res["kind"] == "notice" and "可用斜杠命令" in help_res["text"]

    todos = client.post("/api/commands/run", headers=HEADERS, json={"name": "/todos"}).json()
    assert todos["kind"] == "notice"

    summary = client.post("/api/commands/run", headers=HEADERS, json={"name": "/summary"}).json()
    assert "暂无摘要" in summary["text"]

    history = client.post("/api/commands/run", headers=HEADERS, json={"name": "/history"}).json()
    assert "会话窗口" in history["text"] and "tokens" in history["text"]

    assert client.post("/api/commands/run", headers=HEADERS, json={"name": "/memory"}).json() == {
        "kind": "open_tab",
        "tab": "memory",
    }
    assert client.post("/api/commands/run", headers=HEADERS, json={"name": "/settings"}).json() == {
        "kind": "open_tab",
        "tab": "settings",
    }
    assert client.post("/api/commands/run", headers=HEADERS, json={"name": "/clear"}).json()["kind"] == "clear"
    openspec_res = client.post("/api/commands/run", headers=HEADERS, json={"name": "/openspec"}).json()
    assert openspec_res["kind"] == "notice" and openspec_res["text"].strip()

    unknown = client.post("/api/commands/run", headers=HEADERS, json={"name": "/nope"})
    assert unknown.status_code == 404


# ---------------------------------------------------------------- 状态


def test_status_reports_key_and_running(env):
    client = env["client"]
    status = client.get("/api/status", headers=HEADERS).json()
    assert status["has_api_key"] is False
    assert status["running"] is False
    client.put("/api/settings", headers=HEADERS, json={"api_key": "sk-test"})
    status = client.get("/api/status", headers=HEADERS).json()
    assert status["has_api_key"] is True


# ---------------------------------------------------------------- 轮次 / SSE / 取消


def test_turn_streams_events_and_persists(env):
    svc = env["svc"]
    svc.open_workspace(str(env["ws"]))
    env["holder"]["model"] = FakeModel(responses=[AIMessage(content="你好世界")])

    async def scenario():
        svc.set_loop(asyncio.get_running_loop())
        queue = svc.subscribe()
        started = await svc.start_turn("嗨")
        assert started["session_id"] == svc.state.id
        assert started["queued"] is False
        assert started["message_id"]
        turn_started = await _next_turn_started(queue)
        turn_id = turn_started["turn_id"]
        assert turn_started["payload"] == {
            "session_id": svc.state.id,
            "reason": "user_message",
            "message_id": started["message_id"],
        }
        events = await _collect_until_turn_finished(queue)
        await _wait_activation_idle(svc)
        return turn_id, [turn_started, *events]

    turn_id, events = asyncio.run(scenario())
    types = [e["type"] for e in events]
    assert types[0] == "turn_started" and types[-1] == "turn_finished"
    assert all(e["turn_id"] == turn_id for e in events if e["type"] != "model_changed")
    tokens = "".join(e["payload"]["text"] for e in events if e["type"] == "Token")
    assert tokens == "你好世界"
    assert "MessageComplete" in types and "TurnCompleted" in types
    seqs = [e["seq"] for e in events if e["type"] == "Token"]
    assert seqs == sorted(seqs) and len(seqs) >= 1

    finished = events[-1]["payload"]
    assert finished["cancelled"] is False and finished["error"] == ""
    state = finished["state"]
    assert [m["type"] for m in state["messages"]] == ["human", "ai"]
    assert state["messages"][-1]["content"] == "你好世界"
    assert state["title"] == "新会话"

    # 会话已落盘
    repo_dir = env["ws"] / ".tinycoder" / "sessions"
    files = list(repo_dir.glob("*.json"))
    assert files
    data = json.loads(files[0].read_text(encoding="utf-8"))
    assert data["messages"][-1]["data"]["content"] == "你好世界"


def test_queued_message_accepted_while_running_and_runs_in_order(env):
    svc = env["svc"]
    svc.open_workspace(str(env["ws"]))

    def responder(messages):
        text = _last_human_text(messages)
        if text == "第一轮":
            return AIMessage(content="答复一")
        if text == "第二轮":
            return AIMessage(content="答复二")
        return AIMessage(content="ok")

    env["holder"]["model"] = RouterModel(responder=responder, delay=0.25)

    async def scenario():
        svc.set_loop(asyncio.get_running_loop())
        queue = svc.subscribe()
        first = await svc.start_turn("第一轮")
        t1 = await _next_turn_started(queue)
        assert t1["payload"]["message_id"] == first["message_id"]
        await _wait_running(svc)
        second = await svc.start_turn("第二轮")
        assert second["queued"] is True and second["message_id"]
        # 运行中不并发启动第二个激活
        assert len([m for m in svc._session_loop.queued_messages() if m.text == "第二轮"]) == 1
        events = await _collect_until_turn_finished(queue)
        t2 = await _next_turn_started(queue)
        assert t2["turn_id"] != t1["turn_id"]
        assert t2["payload"]["reason"] == "user_message"
        assert t2["payload"]["message_id"] == second["message_id"]
        events2 = await _collect_until_turn_finished(queue)
        await _wait_activation_idle(svc)
        return t1, events, t2, events2

    t1, events, t2, events2 = asyncio.run(scenario())
    assert events[-1]["payload"]["cancelled"] is False
    assert events2[-1]["payload"]["cancelled"] is False
    assert [m["type"] for m in events2[-1]["payload"]["state"]["messages"]] == [
        "human",
        "ai",
        "human",
        "ai",
    ]
    contents = [m["content"] for m in events2[-1]["payload"]["state"]["messages"]]
    assert contents == ["第一轮", "答复一", "第二轮", "答复二"]


def test_cancel_turn_rolls_back_and_reports_cancelled(env):
    svc = env["svc"]
    svc.open_workspace(str(env["ws"]))
    env["holder"]["model"] = FakeModel(responses=[AIMessage(content="很长很长的回复")], delay=2.0)

    async def scenario():
        svc.set_loop(asyncio.get_running_loop())
        queue = svc.subscribe()
        await svc.start_turn("要取消的话")
        turn_started = await _next_turn_started(queue)
        turn_id = turn_started["turn_id"]
        await asyncio.sleep(0.1)
        assert svc.cancel_turn(turn_id) is True
        events = await _collect_until_turn_finished(queue)
        await _wait_activation_idle(svc)
        return events

    events = asyncio.run(scenario())
    types = [e["type"] for e in events]
    assert "TurnCancelledEvent" in types
    finished = events[-1]["payload"]
    assert finished["cancelled"] is True
    # 取消回滚本轮用户输入
    assert finished["state"]["messages"] == []
    assert svc.state is not None and svc.state.messages == []
    # 循环仍存活，可接受下一条消息
    assert svc._session_loop is not None and not svc._session_loop.closed


def test_turn_requires_api_key(env):
    svc = HostService(settings_path=env["settings_path"])
    svc.open_workspace(str(env["ws"]))

    async def scenario():
        with pytest.raises(HostError):
            await svc.start_turn("你好")

    asyncio.run(scenario())


# ---------------------------------------------------------------- 审批 / 权限


def _delegated_write_model(file_path: str, content: str, final: str = "完成"):
    """主模型只负责 delegate_task，implementer 子Agent负责 write_file"""

    def responder(messages):
        role = _sub_role(messages)
        if role == "main":
            if _last_message_type(messages) == "tool":
                return AIMessage(content="已派发")
            return ai_tool(
                "delegate_task",
                {"role": "implementer", "goal": f"写 {file_path}"},
                call_id="c-main-del-write",
            )
        if role == "implementer":
            if _last_message_type(messages) == "tool":
                return AIMessage(content=final)
            return ai_tool("write_file", {"file_path": file_path, "content": content}, call_id="c-sub-write")
        return AIMessage(content="ok")

    return RouterModel(responder=responder)


def test_approval_allow_executes_and_deny_returns_refusal(env):
    svc = env["svc"]
    ws = str(env["ws"])
    svc.open_workspace(ws)
    svc.update_settings({"api_key": "sk-test", "approval_mode": "ask"})

    async def run_with_decision(decision: str):
        svc.model_factory = lambda s: _delegated_write_model("note.txt", "hello")
        svc.set_loop(asyncio.get_running_loop())
        queue = svc.subscribe()
        await svc.start_turn("写文件")
        collected = []
        request_id = None
        saw_turn = saw_delegation = False
        deadline = asyncio.get_running_loop().time() + 6
        while not (saw_turn and saw_delegation):
            remaining = deadline - asyncio.get_running_loop().time()
            assert remaining > 0, "等待事件超时"
            event = await asyncio.wait_for(queue.get(), timeout=remaining)
            collected.append(event)
            if event["type"] == "ApprovalRequested":
                request_id = event["payload"]["request_id"]
                assert event["payload"]["name"] == "write_file"
                assert "note.txt" in event["payload"]["preview"]
                assert event["payload"]["task_id"]
                svc.resolve_approval(request_id, decision)
            if event["type"] == "turn_finished":
                saw_turn = True
            if event["type"] == "DelegationFinished":
                saw_delegation = True
        await _wait_activation_idle(svc)
        return request_id, collected

    # 拒绝：不写文件、子Agent的 ToolFinished.denied，并收到拒绝结果
    target = env["ws"] / "note.txt"
    req_id, denied_events = asyncio.run(run_with_decision("deny"))
    assert req_id
    tool_finished = [e for e in denied_events if e["type"] == "ToolFinished" and e["payload"]["name"] == "write_file"]
    assert len(tool_finished) == 1
    assert tool_finished[0]["payload"]["denied"] is True
    assert "拒绝" in tool_finished[0]["payload"]["content"]
    assert not target.exists()

    # 允许：执行并写出文件
    req_id, allowed_events = asyncio.run(run_with_decision("allow"))
    assert req_id
    tool_finished = [e for e in allowed_events if e["type"] == "ToolFinished" and e["payload"]["name"] == "write_file"]
    assert len(tool_finished) == 1
    assert tool_finished[0]["payload"]["ok"] is True and tool_finished[0]["payload"]["denied"] is False
    assert target.read_text(encoding="utf-8") == "hello"


def test_auto_mode_skips_approval_and_workspace_mode_rules(env):
    svc = env["svc"]
    ws = str(env["ws"])
    svc.open_workspace(ws)
    svc.update_settings({"api_key": "sk-test", "approval_mode": "auto"})

    async def run(file_path: str, content: str):
        svc.model_factory = lambda s: _delegated_write_model(file_path, content)
        svc.set_loop(asyncio.get_running_loop())
        queue = svc.subscribe()
        await svc.start_turn("写文件")
        collected = []
        saw_approval = False
        saw_turn = saw_delegation = False
        deadline = asyncio.get_running_loop().time() + 6
        while not (saw_turn and saw_delegation):
            remaining = deadline - asyncio.get_running_loop().time()
            assert remaining > 0, "等待事件超时"
            event = await asyncio.wait_for(queue.get(), timeout=remaining)
            collected.append(event)
            if event["type"] == "ApprovalRequested":
                saw_approval = True
                assert event["payload"]["name"] == "write_file"
                svc.resolve_approval(event["payload"]["request_id"], "deny")
            if event["type"] == "turn_finished":
                saw_turn = True
            if event["type"] == "DelegationFinished":
                saw_delegation = True
        await _wait_activation_idle(svc)
        return saw_approval, collected

    # auto：不产生 ApprovalRequested，直接写文件
    saw_approval, events = asyncio.run(run("auto.txt", "x"))
    assert saw_approval is False and not any(e["type"] == "ApprovalRequested" for e in events)
    assert (env["ws"] / "auto.txt").read_text(encoding="utf-8") == "x"

    # workspace 模式：工作区内自动放行
    svc.update_settings({"approval_mode": "workspace"})
    saw_approval, events = asyncio.run(run("inside.txt", "y"))
    assert saw_approval is False
    assert (env["ws"] / "inside.txt").exists()

    # workspace 模式：工作区外路径仍需要审批（用拒绝结束）
    outside = env["tmp"] / "outside.txt"
    saw_approval, events = asyncio.run(run(str(outside), "z"))
    assert saw_approval is True and any(e["type"] == "ApprovalRequested" for e in events)
    assert not outside.exists()


def test_cancel_resolves_pending_approval(env):
    svc = env["svc"]
    svc.open_workspace(str(env["ws"]))
    svc.update_settings({"api_key": "sk-test", "approval_mode": "ask"})
    svc.model_factory = lambda s: _delegated_write_model("x.txt", "x")

    async def scenario():
        svc.set_loop(asyncio.get_running_loop())
        queue = svc.subscribe()
        await svc.start_turn("写文件")
        task_id = None
        request_id = None
        deadline = asyncio.get_running_loop().time() + 5
        while task_id is None:
            remaining = deadline - asyncio.get_running_loop().time()
            assert remaining > 0, "等待审批超时"
            event = await asyncio.wait_for(queue.get(), timeout=remaining)
            if event["type"] == "ApprovalRequested":
                task_id = event["payload"]["task_id"]
                request_id = event["payload"]["request_id"]
                assert task_id
                svc._runtime.cancel(task_id)
        records = svc._runtime.records()
        for _ in range(300):
            record = next(r for r in records if r["task_id"] == task_id)
            if record["status"] == "cancelled":
                break
            await asyncio.sleep(0.01)
        await _wait_activation_idle(svc)
        return task_id, request_id

    task_id, request_id = asyncio.run(scenario())
    assert not (env["ws"] / "x.txt").exists()
    record = next(r for r in svc._runtime.records() if r["task_id"] == task_id)
    assert record["status"] == "cancelled"
    with svc._lock:
        assert request_id not in svc._pending_approvals


def test_approval_http_endpoint_and_early_decision(env):
    client = env["client"]
    # 早到的决定会被暂存，不报 404
    resp = client.post("/api/approvals/req-early", headers=HEADERS, json={"decision": "allow"})
    assert resp.status_code == 200
    bad = client.post("/api/approvals/req-bad", headers=HEADERS, json={"decision": "nope"})
    assert bad.status_code == 400


# ---------------------------------------------------------------- 模型变更流（model_changed）


def _model_changes(events):
    return [e for e in events if e.get("type") == "model_changed"]


def test_bootstrap_and_snapshots_include_revision(env):
    client = env["client"]
    ws = str(env["ws"])
    boot = client.get("/api/bootstrap", headers=HEADERS).json()
    assert isinstance(boot["revision"], int) and boot["revision"] >= 0
    assert set(boot["status"]) == {"running", "turn_id", "session_id"}

    opened = client.post("/api/workspaces/open", headers=HEADERS, json={"path": ws}).json()
    assert opened["revision"] > boot["revision"]
    listing = client.get("/api/sessions", headers=HEADERS).json()
    assert listing["revision"] >= opened["revision"]
    after = client.get("/api/bootstrap", headers=HEADERS).json()
    assert after["revision"] >= listing["revision"]


def test_model_changed_on_settings_and_memory_writes(env):
    svc = env["svc"]
    svc.open_workspace(str(env["ws"]))

    async def scenario():
        svc.set_loop(asyncio.get_running_loop())
        queue = svc.subscribe()
        before = svc.model.revision
        svc.update_settings({"theme": "dark", "model_name": "m2"})
        svc.write_memory("# 记忆\n- 约定 A\n")
        await _flush()
        return before, _drain(queue)

    before, events = asyncio.run(scenario())
    changes = _model_changes(events)
    assert [c["revision"] for c in changes] == [before + 1, before + 2]
    assert changes[0]["changes"]["settings"]["theme"] == "dark"
    assert changes[0]["changes"]["settings"]["model_name"] == "m2"
    assert changes[1]["changes"]["memory"] == "# 记忆\n- 约定 A\n"
    assert set(changes[1]["changes"]) <= {"memory", "context"}


def test_model_changed_fans_out_to_all_subscribers(env):
    svc = env["svc"]
    svc.open_workspace(str(env["ws"]))

    async def scenario():
        svc.set_loop(asyncio.get_running_loop())
        first, second = svc.subscribe(), svc.subscribe()
        svc.update_settings({"theme": "light"})
        await _flush()
        return _drain(first), _drain(second)

    first_events, second_events = asyncio.run(scenario())
    first_change = _model_changes(first_events)[0]
    second_change = _model_changes(second_events)[0]
    assert first_change["revision"] == second_change["revision"]
    assert first_change["changes"] == second_change["changes"]
    assert first_change["changes"]["settings"]["theme"] == "light"


def test_model_changed_on_session_operations(env):
    svc = env["svc"]
    svc.open_workspace(str(env["ws"]))

    async def scenario():
        svc.set_loop(asyncio.get_running_loop())
        queue = svc.subscribe()
        created = svc.new_session()
        await _flush()
        new_events = _drain(queue)
        svc.clear_session(created["session"]["id"])
        await _flush()
        clear_events = _drain(queue)
        return created, new_events, clear_events

    created, new_events, clear_events = asyncio.run(scenario())
    new_changes = _model_changes(new_events)
    assert new_changes and new_changes[-1]["changes"]["session"]["id"] == created["session"]["id"]
    assert "sessions" in new_changes[-1]["changes"]
    assert "workspace" not in new_changes[-1]["changes"]
    clear_changes = _model_changes(clear_events)
    assert clear_changes and clear_changes[-1]["changes"]["session"]["id"] == created["session"]["id"]
    assert clear_changes[-1]["changes"]["session"]["messages"] == []


def test_in_turn_todos_memory_and_context_are_pushed(env):
    svc = env["svc"]
    svc.open_workspace(str(env["ws"]))
    svc.update_settings({"api_key": "sk-test", "approval_mode": "auto"})
    todo = {"name": "步骤一", "description": "做点什么", "status": "正在进行"}
    env["holder"]["model"] = FakeModel(
        responses=[
            ai_tool("write_todos", {"todos": [todo]}, call_id="c-todo"),
            ai_tool("remember", {"content": "用户的偏好是简短回答"}, call_id="c-mem"),
            AIMessage(content="都做完了"),
        ]
    )

    async def scenario():
        svc.set_loop(asyncio.get_running_loop())
        queue = svc.subscribe()
        before = svc.model.revision
        await svc.start_turn("开始")
        events = await _collect_until_turn_finished(queue)
        await _wait_activation_idle(svc)
        return before, events

    before, events = asyncio.run(scenario())
    changes = _model_changes(events)
    assert [c["revision"] for c in changes] == list(range(before + 1, before + 1 + len(changes)))

    # 启动时发布 status running=True
    running = [c for c in changes if c["changes"].get("status", {}).get("running") is True]
    assert len(running) == 1 and running[0]["revision"] == before + 1

    # 待办更新在轮内推送进 session 切片
    todo_changes = [c for c in changes if "todos" in (c["changes"].get("session") or {})]
    assert todo_changes and todo_changes[0]["changes"]["session"]["todos"][0]["name"] == "步骤一"

    # remember 写入工作区记忆库后推送 memory 切片（不依赖前端按工具名补拉）
    memory_changes = [c for c in changes if "memory" in c["changes"]]
    assert memory_changes and "用户的偏好是简短回答" in memory_changes[-1]["changes"]["memory"]

    # 轮内会重新计算并推送 context 切片
    assert sum(1 for c in changes if "context" in c["changes"]) >= 1

    # 轮次结束前发布最终会话与 running=False，且全部模型帧都在 turn_finished 之前
    final = changes[-1]
    assert final["changes"]["status"]["running"] is False
    assert final["changes"]["session"]["messages"][-1]["content"] == "都做完了"
    assert final["changes"]["context"]["message_count"] >= 2

    types = [e["type"] for e in events]
    assert types[-1] == "turn_finished"
    finished_at = types.index("turn_finished")
    assert all(e["type"] != "model_changed" for e in events[finished_at:])
    assert events[-1]["payload"]["revision"] == final["revision"]


def test_memory_edit_by_non_remember_tool_is_pushed(env):
    svc = env["svc"]
    svc.open_workspace(str(env["ws"]))
    svc.update_settings({"api_key": "sk-test", "approval_mode": "auto"})
    memory_file = env["ws"] / ".tinycoder" / "memory.md"
    memory_file.parent.mkdir(parents=True, exist_ok=True)
    memory_file.write_text("# Memory\n\n- 旧约定\n", encoding="utf-8")
    svc.write_memory(memory_file.read_text(encoding="utf-8"))

    def responder(messages):
        role = _sub_role(messages)
        if role == "main":
            if _last_message_type(messages) == "tool":
                return AIMessage(content="已派发")
            return ai_tool(
                "delegate_task",
                {"role": "implementer", "goal": "修改记忆库"},
                call_id="c-mem-del",
            )
        if role == "implementer":
            if _last_message_type(messages) == "tool":
                return AIMessage(content="改好了")
            return ai_tool(
                "edit_file",
                {"file_path": ".tinycoder/memory.md", "old_str": "旧约定", "new_str": "新约定"},
                call_id="c-edit",
            )
        return AIMessage(content="ok")

    svc.model_factory = lambda s: RouterModel(responder=responder)

    async def scenario():
        svc.set_loop(asyncio.get_running_loop())
        queue = svc.subscribe()
        await svc.start_turn("改一下记忆")
        events = []
        saw_turn = saw_delegation = False
        deadline = asyncio.get_running_loop().time() + 6
        while not (saw_turn and saw_delegation):
            remaining = deadline - asyncio.get_running_loop().time()
            assert remaining > 0, "等待事件超时"
            event = await asyncio.wait_for(queue.get(), timeout=remaining)
            events.append(event)
            if event["type"] == "turn_finished":
                saw_turn = True
            if event["type"] == "DelegationFinished":
                saw_delegation = True
        await _wait_activation_idle(svc)
        return events

    events = asyncio.run(scenario())
    memory_changes = [c for c in _model_changes(events) if "memory" in c["changes"]]
    assert memory_changes and "新约定" in memory_changes[-1]["changes"]["memory"]


def _sub_role(messages):
    system_text = str(messages[0].content) if messages else ""
    for role in ("researcher", "implementer", "verifier", "spec-writer"):
        if f"子Agent「{role}」" in system_text:
            return role
    if "主Agent（总控）" in system_text:
        return "main"
    return "unknown"


def _last_message_type(messages):
    return str(getattr(messages[-1], "type", "")) if messages else ""


def _last_human_text(messages):
    for message in reversed(messages):
        if str(getattr(message, "type", "")) == "human":
            return str(getattr(message, "content", ""))
    return ""


async def _wait_queue_event(queue, predicate, timeout=5.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        remaining = deadline - loop.time()
        assert remaining > 0, "等待事件超时"
        event = await asyncio.wait_for(queue.get(), timeout=remaining)
        if predicate(event):
            return event


def test_host_delegated_turn_publishes_events_and_snapshots(env):
    svc = env["svc"]
    svc.open_workspace(str(env["ws"]))
    svc.update_settings({"api_key": "sk-test", "approval_mode": "auto"})
    (env["ws"] / "a.txt").write_text("x\n", encoding="utf-8")

    def responder(messages):
        role = _sub_role(messages)
        if role == "main":
            if _last_message_type(messages) == "tool":
                return AIMessage(content="已委派")
            return ai_tool("delegate_task", {"role": "researcher", "goal": "读 a.txt"}, call_id="c-m-del")
        if role == "researcher":
            return AIMessage(content="调研结果摘要")
        return AIMessage(content="ok")

    svc.model_factory = lambda s: RouterModel(responder=responder)

    async def scenario():
        svc.set_loop(asyncio.get_running_loop())
        queue = svc.subscribe()
        await svc.start_turn("调研")
        events = []
        turn_done = False
        delegation_done = False
        deadline = asyncio.get_running_loop().time() + 6
        while not (turn_done and delegation_done):
            remaining = deadline - asyncio.get_running_loop().time()
            assert remaining > 0, f"等待超时：{[e['type'] for e in events]}"
            event = await asyncio.wait_for(queue.get(), timeout=remaining)
            events.append(event)
            if event["type"] == "turn_finished":
                turn_done = True
            if event["type"] == "DelegationFinished":
                delegation_done = True
        await _wait_activation_idle(svc)
        return events

    events = asyncio.run(scenario())
    types = [e["type"] for e in events]
    assert "DelegationCreated" in types and "DelegationUpdated" in types and "DelegationFinished" in types
    finished = [e for e in events if e["type"] == "DelegationFinished"][0]
    assert finished["payload"]["status"] == "completed"
    assert finished["payload"]["result_summary"] == "调研结果摘要"
    assert finished["payload"]["task_id"]

    payload = svc.workspace_payload()
    assert payload["session"]["delegations"][0]["status"] == "completed"
    assert payload["session"]["delegations"][0]["role"] == "researcher"
    boot = svc.bootstrap()
    assert boot["session"]["delegations"][0]["result"]["summary"] == "调研结果摘要"

    files = list((env["ws"] / ".tinycoder" / "sessions").glob("*.json"))
    assert files
    saved = json.loads(files[0].read_text(encoding="utf-8"))
    assert saved["delegations"][0]["status"] == "completed"


def test_host_second_turn_and_cancel_main_leave_delegation_approval_pending(env):
    svc = env["svc"]
    svc.open_workspace(str(env["ws"]))
    svc.update_settings({"api_key": "sk-test", "approval_mode": "ask"})

    def responder(messages):
        role = _sub_role(messages)
        if role == "main":
            system_text = str(messages[0].content) if messages else ""
            if "<task-notification>" in system_text:
                return AIMessage(content="收到后台结果")
            user_text = _last_human_text(messages)
            if "继续聊" in user_text:
                return AIMessage(content="继续回复")
            if _last_message_type(messages) == "tool":
                return AIMessage(content="已派发")
            return ai_tool(
                "start_delegation",
                {"role": "implementer", "goal": "写 note.txt"},
                call_id="c-m-del2",
            )
        if role == "implementer":
            if _last_message_type(messages) == "tool":
                return AIMessage(content="写完了")
            return ai_tool("write_file", {"file_path": "note.txt", "content": "hello"}, call_id="c-sub-write")
        return AIMessage(content="ok")

    svc.model_factory = lambda s: RouterModel(responder=responder, delay=0.1)

    async def scenario():
        svc.set_loop(asyncio.get_running_loop())
        queue = svc.subscribe()
        await svc.start_turn("写文件")
        approval_event = None
        saw_turn = saw_created = False
        deadline = asyncio.get_running_loop().time() + 6
        while not (saw_turn and approval_event is not None):
            remaining = deadline - asyncio.get_running_loop().time()
            assert remaining > 0, "等待初始激活与审批超时"
            event = await asyncio.wait_for(queue.get(), timeout=remaining)
            if event["type"] == "ApprovalRequested":
                approval_event = event
            elif event["type"] == "turn_finished":
                saw_turn = True
            elif event["type"] == "DelegationCreated":
                saw_created = True
        assert saw_created
        await _wait_activation_idle(svc)
        payload = approval_event["payload"]
        assert payload["name"] == "write_file" and payload["task_id"]
        task_id = payload["task_id"]

        # 主轮次结束后，后台委派仍在等审批；此时可以开启新的主轮次
        queue2 = svc.subscribe()
        second = await svc.start_turn("继续聊")
        assert second["message_id"] and second["queued"] is False
        ts2 = await _next_turn_started(queue2)
        assert ts2["payload"]["message_id"] == second["message_id"]
        await asyncio.sleep(0.03)
        assert svc.cancel_turn(ts2["turn_id"]) is True
        fin2 = await _wait_queue_event(queue2, lambda e: e["type"] == "turn_finished")
        assert fin2["payload"]["cancelled"] is True
        await _wait_activation_idle(svc)

        # 取消主轮次不影响后台委派与其挂起审批
        status = next(r for r in svc._runtime.records() if r["task_id"] == task_id)["status"]
        assert status in ("waiting_approval", "running")
        with svc._lock:
            assert payload["request_id"] in svc._pending_approvals
            assert svc._pending_approvals[payload["request_id"]][0] == task_id

        # 审批通过后子Agent继续并完成，通知自动唤醒主循环产生回复
        assert svc.resolve_approval(payload["request_id"], "allow") is True
        ts3 = await _next_turn_started(queue2, timeout=6)
        assert ts3["payload"]["reason"] == "delegation_notification"
        assert ts3["payload"]["message_id"] == ""
        fin3 = await _wait_queue_event(queue2, lambda e: e["type"] == "turn_finished", timeout=6)
        assert fin3["payload"]["cancelled"] is False and fin3["payload"]["error"] == ""
        assert fin3["payload"]["state"]["messages"][-1]["content"] == "收到后台结果"
        await _wait_activation_idle(svc)
        return task_id

    task_id = asyncio.run(scenario())
    assert (env["ws"] / "note.txt").read_text(encoding="utf-8") == "hello"
    record = next(r for r in svc._runtime.records() if r["task_id"] == task_id)
    assert record["status"] == "completed"
    assert record["result"]["summary"] == "写完了"


def test_host_cancel_delegation_resolves_its_pending_approval(env):
    svc = env["svc"]
    svc.open_workspace(str(env["ws"]))
    svc.update_settings({"api_key": "sk-test", "approval_mode": "ask"})

    def responder(messages):
        role = _sub_role(messages)
        if role == "main":
            system_text = str(messages[0].content) if messages else ""
            if "<task-notification>" in system_text:
                return AIMessage(content="已收到取消通知")
            if _last_message_type(messages) == "tool":
                return AIMessage(content="已派发")
            return ai_tool("start_delegation", {"role": "implementer", "goal": "写 block.txt"}, call_id="c-m-del3")
        if role == "implementer":
            return ai_tool("write_file", {"file_path": "block.txt", "content": "x"}, call_id="c-sub-block")
        return AIMessage(content="ok")

    svc.model_factory = lambda s: RouterModel(responder=responder)

    async def scenario():
        svc.set_loop(asyncio.get_running_loop())
        queue = svc.subscribe()
        await svc.start_turn("写文件")
        approval_event = None
        saw_turn = False
        deadline = asyncio.get_running_loop().time() + 5
        while not (saw_turn and approval_event is not None):
            remaining = deadline - asyncio.get_running_loop().time()
            assert remaining > 0, "等待初始激活与审批超时"
            event = await asyncio.wait_for(queue.get(), timeout=remaining)
            if event["type"] == "ApprovalRequested":
                approval_event = event
            elif event["type"] == "turn_finished":
                saw_turn = True
        await _wait_activation_idle(svc)
        task_id = approval_event["payload"]["task_id"]
        assert task_id
        queue2 = svc.subscribe()
        svc._runtime.cancel(task_id)
        for _ in range(300):
            record = next(r for r in svc._runtime.records() if r["task_id"] == task_id)
            if record["status"] == "cancelled":
                break
            await asyncio.sleep(0.01)
        ts = await _next_turn_started(queue2, timeout=5)
        assert ts["payload"]["reason"] == "delegation_notification"
        await _wait_queue_event(queue2, lambda e: e["type"] == "turn_finished", timeout=5)
        await _wait_activation_idle(svc)
        return task_id

    task_id = asyncio.run(scenario())
    assert not (env["ws"] / "block.txt").exists()
    record = next(r for r in svc._runtime.records() if r["task_id"] == task_id)
    assert record["status"] == "cancelled"
    with svc._lock:
        assert not svc._pending_approvals


def _slow_delegation_model():
    def responder(messages):
        return AIMessage(content="慢结论")

    return RouterModel(responder=responder, delay=1.0)


def test_host_clear_session_cancels_and_removes_delegations(env):
    svc = env["svc"]
    opened = svc.open_workspace(str(env["ws"]))
    session_id = opened["session"]["id"]

    async def scenario():
        svc.set_loop(asyncio.get_running_loop())
        svc._runtime.bind_model(_slow_delegation_model())
        svc._runtime.delegate("researcher", "慢任务")
        await asyncio.sleep(0.05)
        return svc.clear_session(session_id)

    cleared = asyncio.run(scenario())
    assert cleared["session"]["delegations"] == []
    saved_file = env["ws"] / ".tinycoder" / "sessions" / f"{session_id}.json"
    saved = json.loads(saved_file.read_text(encoding="utf-8"))
    assert saved["delegations"] == []
    assert svc._runtime.records() == []


def test_host_switch_delete_and_shutdown_cancel_delegations(env, tmp_path):
    svc = env["svc"]
    ws = env["ws"]
    opened = svc.open_workspace(str(ws))
    old_session_id = opened["session"]["id"]
    old_file = ws / ".tinycoder" / "sessions" / f"{old_session_id}.json"

    async def switch_scenario():
        svc.set_loop(asyncio.get_running_loop())
        svc._runtime.bind_model(_slow_delegation_model())
        svc._runtime.delegate("researcher", "慢任务一")
        await asyncio.sleep(0.05)
        payload = svc.new_session()
        return payload

    new_payload = asyncio.run(switch_scenario())
    assert new_payload["session"]["id"] != old_session_id
    saved = json.loads(old_file.read_text(encoding="utf-8"))
    assert saved["delegations"][0]["status"] == "cancelled"

    # delete 当前会话：取消活动委派并删除会话文件
    current_id = new_payload["session"]["id"]

    async def delete_scenario():
        svc._runtime.bind_model(_slow_delegation_model())
        svc._runtime.delegate("researcher", "慢任务二")
        await asyncio.sleep(0.05)
        return svc.delete_session(current_id)

    deleted = asyncio.run(delete_scenario())
    assert deleted["session"]["id"] != current_id
    assert not (ws / ".tinycoder" / "sessions" / f"{current_id}.json").exists()

    # open_workspace 切换工作区：旧会话委派取消并持久化
    ws2 = tmp_path / "workspace2"
    ws2.mkdir()

    async def open_other_workspace():
        svc._runtime.bind_model(_slow_delegation_model())
        svc._runtime.delegate("researcher", "慢任务三")
        await asyncio.sleep(0.05)
        return svc.open_workspace(str(ws2))

    opened2 = asyncio.run(open_other_workspace())
    assert opened2["workspace"] == str(ws2)
    # 上一个会话文件（在 ws 下）应有 cancelled 记录；从 ws 目录查找
    for path in (ws / ".tinycoder" / "sessions").glob("*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("delegations"):
            # 旧会话委派均为 cancelled（新删除场景产生的文件可能无 delegations）
            assert all(rec["status"] in ("cancelled", "completed", "failed") for rec in data["delegations"])

    # shutdown 取消 ws2 当前活动委派并保存
    ws2_session = opened2["session"]["id"]

    async def shutdown_scenario():
        svc._runtime.bind_model(_slow_delegation_model())
        svc._runtime.delegate("researcher", "慢任务四")
        await asyncio.sleep(0.05)
        svc.shutdown()

    asyncio.run(shutdown_scenario())
    saved2 = json.loads((ws2 / ".tinycoder" / "sessions" / f"{ws2_session}.json").read_text(encoding="utf-8"))
    assert saved2["delegations"][0]["status"] == "cancelled"
    assert svc._runtime is None


# ---------------------------------------------------------------- 会话主循环 / 队列 / 通知激活


def test_cancel_activation_preserves_queued_message_and_loop(env):
    svc = env["svc"]
    svc.open_workspace(str(env["ws"]))

    def responder(messages):
        return AIMessage(content="答复二" if _last_human_text(messages) == "二" else "慢一")

    env["holder"]["model"] = RouterModel(responder=responder, delay=0.35)

    async def scenario():
        svc.set_loop(asyncio.get_running_loop())
        queue = svc.subscribe()
        first = await svc.start_turn("一")
        t1 = await _next_turn_started(queue)
        assert t1["payload"]["message_id"] == first["message_id"]
        await _wait_running(svc)
        second = await svc.start_turn("二")
        assert second["queued"] is True
        await asyncio.sleep(0.03)
        assert svc.cancel_turn(t1["turn_id"]) is True

        events = await _collect_until_turn_finished(queue)
        assert events[-1]["payload"]["cancelled"] is True
        t2 = await _next_turn_started(queue)
        assert t2["payload"]["reason"] == "user_message"
        assert t2["payload"]["message_id"] == second["message_id"]
        events2 = await _collect_until_turn_finished(queue)
        await _wait_activation_idle(svc)
        return t1, t2, events2

    t1, t2, events2 = asyncio.run(scenario())
    assert t2["turn_id"] != t1["turn_id"]
    finished = events2[-1]["payload"]
    assert finished["cancelled"] is False and finished["error"] == ""
    assert [m["content"] for m in finished["state"]["messages"]] == ["二", "答复二"]
    assert svc._session_loop is not None and not svc._session_loop.closed


def test_cancel_activation_cancels_sync_child_and_resolves_approval(env):
    svc = env["svc"]
    svc.open_workspace(str(env["ws"]))
    svc.update_settings({"api_key": "sk-test", "approval_mode": "ask"})

    def responder(messages):
        role = _sub_role(messages)
        if role == "main":
            if _last_message_type(messages) == "tool":
                return AIMessage(content="已委派")
            return ai_tool(
                "delegate_task",
                {"role": "implementer", "goal": "写 sync-cancel.txt"},
                call_id="c-sync-cancel",
            )
        if role == "implementer":
            return ai_tool(
                "write_file",
                {"file_path": "sync-cancel.txt", "content": "x"},
                call_id="c-sub-write-sync",
            )
        return AIMessage(content="ok")

    svc.model_factory = lambda s: RouterModel(responder=responder)

    async def scenario():
        svc.set_loop(asyncio.get_running_loop())
        queue = svc.subscribe()
        await svc.start_turn("写文件")
        turn_started = await _next_turn_started(queue)
        approval = await _wait_queue_event(queue, lambda e: e["type"] == "ApprovalRequested", timeout=5)
        assert approval["payload"]["name"] == "write_file"
        child_task_id = approval["payload"]["task_id"]
        assert child_task_id
        assert svc.cancel_turn(turn_started["turn_id"]) is True
        finished = await _wait_queue_event(queue, lambda e: e["type"] == "turn_finished", timeout=5)
        await _wait_activation_idle(svc)
        return child_task_id, finished

    child_task_id, finished = asyncio.run(scenario())
    assert finished["payload"]["cancelled"] is True
    assert finished["payload"]["state"]["messages"] == []
    assert not (env["ws"] / "sync-cancel.txt").exists()
    record = next(r for r in svc._runtime.records() if r["task_id"] == child_task_id)
    assert record["mode"] == "sync" and record["status"] == "cancelled"
    with svc._lock:
        assert not svc._pending_approvals
    assert svc._session_loop is not None and not svc._session_loop.closed


def test_session_transitions_destroy_loops_and_create_fresh_ones(env):
    svc = env["svc"]
    ws = env["ws"]
    svc.open_workspace(str(ws))

    async def scenario():
        svc.set_loop(asyncio.get_running_loop())
        await asyncio.sleep(0.01)
        first_loop = svc._session_loop
        first_runtime = svc._runtime
        assert first_loop is not None and first_loop._task is not None
        first_runtime._pending_notifications.append({"id": "n1", "task_id": "t1"})
        created = svc.new_session()
        assert first_loop.closed is True
        assert first_runtime._closed is True
        assert first_runtime._pending_notifications == []
        assert svc._session_loop is not first_loop and not svc._session_loop.closed
        assert svc._session_loop.session_id == created["session"]["id"]
        await asyncio.sleep(0.01)

        second_loop = svc._session_loop
        cleared = svc.clear_session(created["session"]["id"])
        assert second_loop.closed is True
        assert cleared["session"]["messages"] == []
        assert svc._session_loop is not second_loop and not svc._session_loop.closed
        await asyncio.sleep(0.01)

        third_loop = svc._session_loop
        deleted = svc.delete_session(created["session"]["id"])
        assert third_loop.closed is True
        assert svc._session_loop is not third_loop and not svc._session_loop.closed
        assert deleted["session"]["id"] != created["session"]["id"]
        await asyncio.sleep(0.01)

        fourth_loop = svc._session_loop
        ws2 = env["tmp"] / "workspace2"
        ws2.mkdir()
        svc.open_workspace(str(ws2))
        assert fourth_loop.closed is True
        fifth_loop = svc._session_loop
        assert fifth_loop is not fourth_loop and not fifth_loop.closed
        await asyncio.sleep(0.01)

        svc.shutdown()
        assert fifth_loop.closed is True
        assert svc._session_loop is None and svc._runtime is None

    asyncio.run(scenario())


def test_shutdown_cancels_active_activation_and_loop_terminates(env):
    svc = env["svc"]
    svc.open_workspace(str(env["ws"]))
    env["holder"]["model"] = FakeModel(responses=[AIMessage(content="慢回答")], delay=2.0)

    async def scenario():
        svc.set_loop(asyncio.get_running_loop())
        await svc.start_turn("慢任务")
        await _wait_running(svc)
        loop = svc._session_loop
        svc.shutdown()
        assert loop.closed is True
        assert svc._session_loop is None
        await asyncio.sleep(0.05)
        assert loop._task is None
        return True

    assert asyncio.run(scenario()) is True


# ---------------------------------------------------------------- 工作区树 / 模型配置 / 标题生成


async def _wait_for(predicate, timeout: float = 5.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        assert loop.time() < deadline, "等待条件超时"
        await asyncio.sleep(0.01)
    return True


def test_workspace_tree_isolation_and_cross_workspace_operations(env):
    client = env["client"]
    ws_a = env["ws"]
    ws_b = env["tmp"] / "workspace_b"
    ws_b.mkdir()

    opened_a = client.post("/api/workspaces/open", headers=HEADERS, json={"path": str(ws_a)}).json()
    a_session = opened_a["session"]["id"]
    assert opened_a["workspace"] == str(ws_a)
    tree = opened_a["workspace_sessions"]
    assert any(group["workspace"] == str(ws_a) and any(s["id"] == a_session for s in group["sessions"]) for group in tree)

    # 在 A 活动时于 B 新建会话：B 成为活动工作区，文件落在 B，列表只含 B 的会话
    created_b = client.post("/api/sessions", headers=HEADERS, json={"workspace": str(ws_b)}).json()
    b_session = created_b["session"]["id"]
    assert created_b["workspace"] == str(ws_b)
    assert created_b["session"]["workspace"] == str(ws_b)
    assert (ws_b / ".tinycoder" / "sessions" / f"{b_session}.json").is_file()
    assert [s["id"] for s in created_b["sessions"]] == [b_session]
    assert all(s["workspace"] == str(ws_b) for s in created_b["sessions"])
    tree = {group["workspace"]: group for group in created_b["workspace_sessions"]}
    assert set(tree) == {str(ws_a), str(ws_b)}
    assert [s["id"] for s in tree[str(ws_a)]["sessions"]] == [a_session]
    assert [s["id"] for s in tree[str(ws_b)]["sessions"]] == [b_session]
    assert tree[str(ws_a)]["name"] and tree[str(ws_b)]["name"]

    # 切回 A 只列 A 会话
    reopened_a = client.post("/api/workspaces/open", headers=HEADERS, json={"path": str(ws_a)}).json()
    assert [s["id"] for s in reopened_a["sessions"]] == [a_session]
    assert reopened_a["session"]["workspace"] == str(ws_a)

    # 在 A 打不开属于 B 的会话
    cross = client.post(
        "/api/workspaces/open", headers=HEADERS, json={"path": str(ws_a), "session_id": b_session}
    )
    assert cross.status_code == 404
    # 打开 B 并指定会话 id
    opened_b = client.post(
        "/api/workspaces/open", headers=HEADERS, json={"path": str(ws_b), "session_id": b_session}
    ).json()
    assert opened_b["workspace"] == str(ws_b) and opened_b["session"]["id"] == b_session

    # 删除非活动工作区 A 的会话：不影响 B 当前会话，A 文件与树同步消失
    deleted = client.delete(f"/api/sessions/{a_session}?workspace={ws_a}", headers=HEADERS).json()
    assert deleted["workspace"] == str(ws_b) and deleted["session"]["id"] == b_session
    assert not (ws_a / ".tinycoder" / "sessions" / f"{a_session}.json").exists()
    tree_after = {g["workspace"]: g for g in deleted["workspace_sessions"]}
    assert tree_after[str(ws_a)]["sessions"] == []
    assert [s["id"] for s in tree_after[str(ws_b)]["sessions"]] == [b_session]


def test_workspace_tree_model_changed_on_mutations(env):
    svc = env["svc"]
    ws = str(env["ws"])
    svc.open_workspace(ws)

    async def scenario():
        svc.set_loop(asyncio.get_running_loop())
        queue = svc.subscribe()
        created = svc.new_session()
        await asyncio.sleep(0.02)
        new_events = _drain(queue)
        deleted = svc.delete_session(created["session"]["id"])
        await asyncio.sleep(0.02)
        del_events = _drain(queue)
        return created, new_events, deleted, del_events

    created, new_events, deleted, del_events = asyncio.run(scenario())
    created_changes = _model_changes(new_events)
    assert any("workspace_sessions" in c["changes"] for c in created_changes)
    last_ws = [c for c in created_changes if "workspace_sessions" in c["changes"]][-1]["changes"]["workspace_sessions"]
    assert any(s["id"] == created["session"]["id"] for g in last_ws for s in g["sessions"])
    del_changes = _model_changes(del_events)
    assert any("workspace_sessions" in c["changes"] for c in del_changes)
    deleted_tree = [c for c in del_changes if "workspace_sessions" in c["changes"]][-1]["changes"]["workspace_sessions"]
    assert all(s["id"] != created["session"]["id"] for g in deleted_tree for s in g["sessions"])


def test_host_model_profile_settings_roundtrip_and_validation(env):
    client = env["client"]
    resp = client.put(
        "/api/settings",
        headers=HEADERS,
        json={
            "models": [
                {"id": "p1", "model_name": "deepseek-chat", "api_key": "sk-1", "base_url": "https://a.test", "reasoning_effort": "low"},
                {"id": "p2", "model_name": "gpt-4o-mini", "api_key": "sk-2", "base_url": "https://b.test", "reasoning_effort": "high"},
            ],
            "active_model_id": "p2",
        },
    )
    assert resp.status_code == 200
    settings = resp.json()["settings"]
    assert [p["id"] for p in settings["models"]] == ["p1", "p2"]
    assert settings["active_model_id"] == "p2"
    assert settings["has_api_key"] is True
    # 旧版镜像字段指向活动配置
    assert settings["api_key"] == "sk-2" and settings["model_name"] == "gpt-4o-mini" and settings["api_url"] == "https://b.test"

    fresh = HostService(settings_path=env["settings_path"])
    payload = fresh.settings_payload()
    assert payload["active_model_id"] == "p2"
    assert payload["models"][1]["reasoning_effort"] == "high"

    # 非法推理等级回退 default；缺失/重复 id 被补齐为唯一 id
    normalized = client.put(
        "/api/settings",
        headers=HEADERS,
        json={
            "models": [
                {"model_name": "deepseek-chat", "api_key": "sk", "reasoning_effort": "turbo"},
                {"id": "dup", "model_name": "m2", "api_key": "k2", "reasoning_effort": "medium"},
                {"id": "dup", "model_name": "m3", "api_key": "k3", "reasoning_effort": "low"},
            ]
        },
    ).json()["settings"]
    ids = [p["id"] for p in normalized["models"]]
    assert len(ids) == 3 and len(set(ids)) == 3 and all(ids)
    assert normalized["models"][0]["reasoning_effort"] == "default"

    # 旧版单模型字段更新当前活动配置
    legacy = client.put(
        "/api/settings",
        headers=HEADERS,
        json={"api_key": "sk-legacy", "api_url": "https://legacy.test", "model_name": "deepseek-chat"},
    ).json()["settings"]
    active = next(p for p in legacy["models"] if p["id"] == legacy["active_model_id"])
    assert active["api_key"] == "sk-legacy"
    assert active["base_url"] == "https://legacy.test"
    assert active["model_name"] == "deepseek-chat"
    assert legacy["has_api_key"] is True

    # 清空所有模型：不再有可用凭据
    emptied = client.put(
        "/api/settings", headers=HEADERS, json={"models": [], "active_model_id": ""}
    ).json()["settings"]
    assert emptied["has_api_key"] is False


def test_host_generates_session_title_after_first_successful_turn(env):
    svc = env["svc"]
    svc.open_workspace(str(env["ws"]))
    svc.update_settings({"api_key": "sk-test", "approval_mode": "auto"})

    def responder(messages):
        system_text = str(messages[0].content) if messages else ""
        if "简短标题" in system_text:
            return AIMessage(content="《登录 bug 修复》")
        return AIMessage(content="已处理")

    created = {"count": 0}

    def factory(settings):
        created["count"] += 1
        return RouterModel(responder=responder)

    svc.model_factory = factory

    async def scenario():
        svc.set_loop(asyncio.get_running_loop())
        queue = svc.subscribe()
        await svc.start_turn("帮我修一下登录页的 bug")
        turn_started = await _next_turn_started(queue)
        events = await _collect_until_turn_finished(queue)
        await _wait_activation_idle(svc)
        await _wait_for(lambda: svc.state is not None and svc.state.title == "登录 bug 修复")
        await asyncio.sleep(0.02)
        return turn_started, events, _drain(queue)

    turn_started, events, later_events = asyncio.run(scenario())
    finished = events[-1]["payload"]
    assert finished["state"]["title"] == "新会话"  # 激活结束时标题尚未生成
    assert svc.state.title == "登录 bug 修复"
    assert svc.model.get("session")["title"] == "登录 bug 修复"
    # 会话文件与工作区树都持久化了标题
    session_file = env["ws"] / ".tinycoder" / "sessions" / f"{svc.state.id}.json"
    saved = json.loads(session_file.read_text(encoding="utf-8"))
    assert saved["title"] == "登录 bug 修复"
    tree = svc.model.get("workspace_sessions")
    assert any(
        s["id"] == svc.state.id and s["title"] == "登录 bug 修复"
        for group in tree
        for s in group["sessions"]
    )
    title_changes = [
        c
        for c in _model_changes(later_events)
        if (c["changes"].get("session") or {}).get("title") == "登录 bug 修复"
    ]
    assert title_changes, "标题生成后应推送 session 切片更新"
    assert any("workspace_sessions" in c["changes"] for c in title_changes)


def test_host_title_generation_failure_keeps_untitled(env):
    svc = env["svc"]
    svc.open_workspace(str(env["ws"]))
    svc.update_settings({"api_key": "sk-test", "approval_mode": "auto"})

    def responder(messages):
        system_text = str(messages[0].content) if messages else ""
        if "简短标题" in system_text:
            raise RuntimeError("title boom")
        return AIMessage(content="正常回答")

    svc.model_factory = lambda settings: RouterModel(responder=responder)

    async def scenario():
        svc.set_loop(asyncio.get_running_loop())
        await svc.start_turn("第一条问题")
        await _wait_activation_idle(svc)
        await asyncio.sleep(0.15)
        return svc.state

    state = asyncio.run(scenario())
    assert state is not None and state.messages[-1].content == "正常回答"
    assert state.title == ""
    assert svc.model.get("session")["title"] == "新会话"
    saved = json.loads(
        (env["ws"] / ".tinycoder" / "sessions" / f"{state.id}.json").read_text(encoding="utf-8")
    )
    assert saved["title"] == ""
