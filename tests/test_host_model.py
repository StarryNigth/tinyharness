"""Host 权威模型（AppModel）单元测试：切片补丁、revision 单调、快照隔离与并发发布顺序。"""

import threading

import pytest

from host.model import AppModel


def test_update_publishes_only_changed_slices():
    events = []
    model = AppModel(publish=events.append)

    changes = model.update(workspace="ws", memory="m1")
    assert set(changes) == {"workspace", "memory"}
    assert model.revision == 1
    assert events == [
        {"type": "model_changed", "revision": 1, "changes": {"workspace": "ws", "memory": "m1"}}
    ]

    # 值未变：不递增 revision、不广播
    assert model.update(workspace="ws", memory="m1") == {}
    assert model.revision == 1
    assert len(events) == 1

    # 只发布变化的那一个切片
    changes = model.update(workspace="ws", memory="m2")
    assert changes == {"memory": "m2"}
    assert events[-1]["revision"] == 2
    assert events[-1]["changes"] == {"memory": "m2"}


def test_patch_session_shallow_merges_and_keeps_other_fields():
    events = []
    model = AppModel(publish=events.append)
    model.update(session={"id": "s1", "messages": [], "todos": [], "summary": ""})

    model.patch_session({"todos": [{"name": "a", "description": "", "status": "未完成"}]})
    _, state = model.snapshot()
    assert state["session"]["id"] == "s1"
    assert state["session"]["messages"] == []
    assert state["session"]["todos"][0]["name"] == "a"
    assert events[-1]["changes"]["session"] == state["session"]


def test_patch_session_starts_from_none():
    events = []
    model = AppModel(publish=events.append)
    model.patch_session({"id": "s1", "todos": []})
    _, state = model.snapshot()
    assert state["session"] == {"id": "s1", "todos": []}
    assert events[-1]["changes"] == {"session": {"id": "s1", "todos": []}}


def test_snapshot_is_isolated_copy():
    model = AppModel()
    model.update(workspace="ws", session={"id": "s1", "todos": []})
    revision, state = model.snapshot()
    state["workspace"] = "hacked"
    state["session"]["todos"].append({"name": "x"})

    again_revision, again = model.snapshot()
    assert again_revision == revision == 1
    assert again["workspace"] == "ws"
    assert again["session"]["todos"] == []


def test_unknown_slice_raises():
    model = AppModel()
    with pytest.raises(KeyError):
        model.update(nope=1)


def test_concurrent_updates_publish_monotonic_revisions_in_order():
    revisions = []
    lock = threading.Lock()

    def publish(event):
        with lock:
            revisions.append(event["revision"])

    model = AppModel(publish=publish)

    def worker(index):
        for n in range(50):
            model.update(status={"running": False, "turn_id": f"{index}-{n}", "session_id": ""})

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert revisions == list(range(1, 201))
    assert model.revision == 200
