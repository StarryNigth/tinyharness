import engine.events as events
from engine.events import EventBus, EVENT_TYPES, Token


def test_all_event_types_instantiate_with_seq_and_turn_id():
    assert len(EVENT_TYPES) == 17
    for cls in EVENT_TYPES:
        event = cls(turn_id="t1", seq=1)
        assert event.turn_id == "t1"
        assert event.seq == 1


def test_event_fields_present():
    assert Token(turn_id="t", seq=1, text="hi", message_id="m").text == "hi"
    assert events.ToolFinished(turn_id="t", seq=1, call_id="c", name="bash", content="x", elapsed_ms=1.5, ok=False).ok is False
    assert events.ApprovalRequested(turn_id="t", seq=1, request_id="r", name="bash", args={"cmd": "ls"}, preview="p").name == "bash"
    assert events.CompactionNotice(turn_id="t", seq=1, summarized_count=3, summary_enabled=True).summarized_count == 3
    assert events.TodosUpdated(turn_id="t", seq=1, todos=[{"name": "a"}]).todos[0]["name"] == "a"
    assert events.SummaryFailed(turn_id="t", seq=1, error="boom").error == "boom"
    assert events.ErrorEvent(turn_id="t", seq=1, message="bad").message == "bad"
    assert events.DelegationCreated(turn_id="t", seq=1, task_id="x", role="researcher").role == "researcher"
    assert events.DelegationUpdated(turn_id="t", seq=1, task_id="x", instructions="补充").instructions == "补充"
    assert events.DelegationFinished(turn_id="t", seq=1, task_id="x", status="completed").status == "completed"
    assert events.MaxTurnsReached(turn_id="t", seq=1, limit=5, llm_calls=5).limit == 5
    assert events.DelegationCreated(turn_id="t", seq=1, task_id="x", call_id="c1", mode="sync").mode == "sync"
    progress = events.DelegationProgress(
        turn_id="t", seq=1, task_id="x", status="running", elapsed_ms=12.5, tokens_estimated=34
    )
    assert progress.tokens_estimated == 34 and progress.tokens_final is False
    finished = events.DelegationFinished(turn_id="t", seq=1, task_id="x", tokens_input=10, tokens_output=20, tokens_final=True)
    assert finished.tokens_input == 10 and finished.tokens_final is True
    assert events.ToolFinished(turn_id="t", seq=1, task_id="sub-1").task_id == "sub-1"


def test_event_bus_fills_turn_id_and_monotonic_seq():
    seen = []
    bus = EventBus("turn-x", sink=seen.append)
    bus.emit(Token, text="a", message_id="m")
    bus.emit(Token, text="b", message_id="m")
    bus.emit(events.TurnCompleted, state=None)
    assert [e.seq for e in seen] == [1, 2, 3]
    assert all(e.turn_id == "turn-x" for e in seen)
    assert [e.text for e in seen[:2]] == ["a", "b"]
