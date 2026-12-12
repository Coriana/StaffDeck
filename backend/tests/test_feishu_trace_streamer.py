from __future__ import annotations

import time
from types import SimpleNamespace

from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.channels.adapters.feishu import FeishuPermanentError
from app.channels.feishu_trace import FeishuTraceStreamer, _SinkEvent, is_feishu_trace_enabled
from app.db.models import Skill, Tenant, Tool


def _binding(channel: str = "feishu", config: dict | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        id="chan_feishu",
        tenant_id="tenant_a",
        channel=channel,
        config_json=config if config is not None else {},
    )


class FakeAdapter:
    def __init__(self, *, fail_create: bool = False, fail_update: bool = False) -> None:
        self.create_calls: list[dict] = []
        self.update_calls: list[dict] = []
        self.fail_create = fail_create
        self.fail_update = fail_update

    def create_card(self, binding, target, card_json, *, idempotency_key) -> str:
        self.create_calls.append(
            {"binding": binding, "target": target, "card": card_json, "key": idempotency_key}
        )
        if self.fail_create:
            raise FeishuPermanentError("create failed")
        return "om_card_123"

    def update_card(self, binding, message_id, card_json) -> None:
        self.update_calls.append(
            {"binding": binding, "message_id": message_id, "card": card_json}
        )
        if self.fail_update:
            raise FeishuPermanentError("update failed")


def _make_streamer(
    *,
    adapter: FakeAdapter | None = None,
    min_update_interval: float = 0.0,
    compact_sop: bool = False,
) -> FeishuTraceStreamer:
    return FeishuTraceStreamer(
        _binding(),
        {"message_id": "om_source"},
        "turn_1",
        adapter=adapter or FakeAdapter(),
        min_update_interval=min_update_interval,
        compact_sop=compact_sop,
    )


def _wait_for_card(streamer: FeishuTraceStreamer, timeout: float = 1.0) -> None:
    """Wait for the background worker to finish the card creation attempt."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if streamer._card_created:
            return
        time.sleep(0.005)


def _wait_for_updates(adapter: FakeAdapter, count: int, timeout: float = 2.0) -> None:
    """Wait for the requested number of card updates."""
    deadline = time.monotonic() + timeout
    while len(adapter.update_calls) < count and time.monotonic() < deadline:
        time.sleep(0.005)


def _wait_for_worker_done(streamer: FeishuTraceStreamer, timeout: float = 2.0) -> None:
    """Wait for the worker to drain its queue and exit."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        worker = streamer._worker
        if worker is None or not worker.is_alive():
            return
        time.sleep(0.005)


def _wait_for_card_containing(adapter: FakeAdapter, *needles: str, timeout: float = 2.0) -> dict:
    """Wait for a single card containing every keyword, accounting for batched updates."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for call in reversed(adapter.update_calls):
            card = call["card"]
            joined = "\n".join(el["text"]["content"] for el in card["elements"])
            if all(needle in joined for needle in needles):
                return card
        time.sleep(0.005)
    raise AssertionError(f"card containing {needles} not found within {timeout}s")


def test_start_creates_card_and_saves_message_id() -> None:
    adapter = FakeAdapter()
    streamer = _make_streamer(adapter=adapter)
    streamer.start()
    _wait_for_card(streamer)
    streamer.finish()
    _wait_for_worker_done(streamer)
    assert streamer._message_id == "om_card_123"
    assert len(adapter.create_calls) == 1
    call = adapter.create_calls[0]
    assert call["key"] == "feishu-trace:chan_feishu:turn_1"
    assert call["target"] == {"message_id": "om_source"}
    header = call["card"]["header"]
    assert "Thinking…" in header["title"]["content"]


def test_start_failure_does_not_raise_and_disables_updates() -> None:
    adapter = FakeAdapter(fail_create=True)
    streamer = _make_streamer(adapter=adapter)
    streamer.start()
    _wait_for_card(streamer)
    streamer.on_event("step_result", {"turn_id": "turn_1", "reply": "ok"})
    streamer.finish()
    _wait_for_worker_done(streamer)
    assert len(adapter.update_calls) == 0


def test_on_event_renders_line_and_patches_card() -> None:
    adapter = FakeAdapter()
    streamer = _make_streamer(adapter=adapter)
    streamer.start()
    _wait_for_card(streamer)

    streamer.on_event(
        "router_decision_created",
        {"turn_id": "turn_1", "user_intent": "Refund", "reason": "Match refunds SOP"},
    )
    streamer.finish()
    _wait_for_worker_done(streamer)

    assert len(adapter.update_calls) >= 1
    last_card = adapter.update_calls[-1]["card"]
    elements = last_card["elements"]
    texts = [el["text"]["content"] for el in elements]
    assert any("Determine Intent" in t for t in texts)
    assert last_card["header"]["template"] == "green"


def test_throttle_merges_rapid_events() -> None:
    adapter = FakeAdapter()
    streamer = _make_streamer(adapter=adapter, min_update_interval=10.0)
    streamer.start()
    _wait_for_card(streamer)

    streamer.on_event("router_decision_created", {"turn_id": "t1"})
    streamer.on_event("step_result", {"turn_id": "t1", "next_step_id": "s2"})
    streamer.on_event("tool_call_started", {"turn_id": "t1", "name": "lookup"})

    throttled_updates = len(adapter.update_calls)
    assert throttled_updates <= 1

    streamer.finish()
    _wait_for_worker_done(streamer)
    final_updates = len(adapter.update_calls)
    assert final_updates > throttled_updates
    last_card = adapter.update_calls[-1]["card"]
    elements = last_card["elements"]
    assert len(elements) >= 2


def test_update_failure_does_not_raise() -> None:
    adapter = FakeAdapter(fail_update=True)
    streamer = _make_streamer(adapter=adapter)
    streamer.start()
    _wait_for_card(streamer)
    streamer.on_event("router_decision_created", {"turn_id": "t1"})
    streamer.finish()
    _wait_for_worker_done(streamer)


def test_finish_marks_running_lines_completed() -> None:
    adapter = FakeAdapter()
    streamer = _make_streamer(adapter=adapter)
    streamer.start()
    _wait_for_card(streamer)
    streamer.on_event("tool_call_started", {"turn_id": "t1", "name": "lookup"})
    streamer.finish()
    _wait_for_worker_done(streamer)

    last_card = adapter.update_calls[-1]["card"]
    assert last_card["header"]["template"] == "green"


def test_abort_marks_failed_state() -> None:
    adapter = FakeAdapter()
    streamer = _make_streamer(adapter=adapter)
    streamer.start()
    _wait_for_card(streamer)
    streamer.on_event("tool_call_started", {"turn_id": "t1", "name": "lookup"})
    streamer.abort("boom")
    _wait_for_worker_done(streamer)

    last_card = adapter.update_calls[-1]["card"]
    assert last_card["header"]["template"] == "red"


def test_on_event_after_finish_is_ignored() -> None:
    adapter = FakeAdapter()
    streamer = _make_streamer(adapter=adapter)
    streamer.start()
    _wait_for_card(streamer)
    streamer.finish()
    _wait_for_worker_done(streamer)
    updates_before = len(adapter.update_calls)
    streamer.on_event("step_result", {"turn_id": "t1"})
    assert len(adapter.update_calls) == updates_before


def test_sink_event_construction() -> None:
    event = _SinkEvent("step_result", {"turn_id": "t1", "reply": "ok"})
    assert event.event_type == "step_result"
    assert event.payload_json["turn_id"] == "t1"
    assert event.id == "t1"


def test_is_feishu_trace_enabled() -> None:
    assert is_feishu_trace_enabled(_binding(channel="feishu")) is True
    assert is_feishu_trace_enabled(_binding(channel="wechat")) is False
    assert is_feishu_trace_enabled(_binding(channel="feishu", config={"trace_enabled": False})) is False
    assert is_feishu_trace_enabled(None) is False


def test_on_event_does_not_block_when_card_not_created() -> None:
    """Events must not block the agent loop while Feishu creates the card."""
    adapter = FakeAdapter()
    streamer = _make_streamer(adapter=adapter, min_update_interval=0.0)
    streamer.start()
    # Send an event immediately, before card creation finishes.
    streamer.on_event("router_decision_created", {"turn_id": "t1"})
    streamer.on_event("step_result", {"turn_id": "t1"})
    streamer.finish()
    _wait_for_worker_done(streamer)
    assert len(adapter.create_calls) == 1
    # The worker must flush the buffered event after creating the card.
    assert len(adapter.update_calls) >= 1
    last_card = adapter.update_calls[-1]["card"]
    assert last_card["header"]["template"] == "green"


def test_finish_before_card_created_still_sends_final_state() -> None:
    """A short turn that finishes before card creation still sends the final state."""
    adapter = FakeAdapter()
    streamer = _make_streamer(adapter=adapter)
    streamer.start()
    streamer.on_event("router_decision_created", {"turn_id": "t1"})
    streamer.finish()
    _wait_for_worker_done(streamer)
    assert len(adapter.create_calls) == 1
    assert len(adapter.update_calls) >= 1
    last_card = adapter.update_calls[-1]["card"]
    assert last_card["header"]["template"] == "green"


class _SlowAdapter(FakeAdapter):
    """Simulate latency during card creation and updates."""

    def __init__(self, *, delay: float, fail_create: bool = False, fail_update: bool = False) -> None:
        super().__init__(fail_create=fail_create, fail_update=fail_update)
        self.delay = delay

    def create_card(self, binding, target, card_json, *, idempotency_key) -> str:
        time.sleep(self.delay)
        return super().create_card(binding, target, card_json, idempotency_key=idempotency_key)

    def update_card(self, binding, message_id, card_json) -> None:
        time.sleep(self.delay)
        super().update_card(binding, message_id, card_json)


def test_finish_does_not_block_on_slow_network() -> None:
    """A slow Feishu update must not block the caller of finish."""
    adapter = _SlowAdapter(delay=2.0)
    streamer = _make_streamer(adapter=adapter)
    streamer.start()
    _wait_for_card(streamer)
    # The final update takes two seconds on the worker.
    start = time.monotonic()
    streamer.finish()
    elapsed = time.monotonic() - start
    # The caller should return before the network request completes.
    assert elapsed < 0.5, f"finish blocked for {elapsed:.2f}s"
    _wait_for_worker_done(streamer, timeout=5.0)


def test_abort_does_not_block_on_slow_network() -> None:
    """A slow Feishu update must not block the caller of abort."""
    adapter = _SlowAdapter(delay=2.0)
    streamer = _make_streamer(adapter=adapter)
    streamer.start()
    _wait_for_card(streamer)
    start = time.monotonic()
    streamer.abort("boom")
    elapsed = time.monotonic() - start
    assert elapsed < 0.5, f"abort blocked for {elapsed:.2f}s"
    _wait_for_worker_done(streamer, timeout=5.0)


def test_finish_then_worker_delivers_final_state() -> None:
    """The worker must finish delivery even if the caller has already returned."""
    adapter = FakeAdapter()
    streamer = _make_streamer(adapter=adapter)
    streamer.start()
    _wait_for_card(streamer)
    streamer.on_event("tool_call_started", {"turn_id": "t1", "name": "lookup"})
    streamer.finish()
    # The terminal state may still be queued.
    _wait_for_worker_done(streamer)
    assert len(adapter.update_calls) >= 1
    last_card = adapter.update_calls[-1]["card"]
    assert last_card["header"]["template"] == "green"


def _card_texts(adapter: FakeAdapter) -> str:
    card = adapter.update_calls[-1]["card"]
    return "\n".join(el["text"]["content"] for el in card["elements"])


def test_card_renders_readable_step_and_status_labels() -> None:
    """Show step names and status labels instead of internal IDs and codes."""
    adapter = FakeAdapter()
    streamer = FeishuTraceStreamer(
        _binding(),
        {"message_id": "om_source"},
        "turn_1",
        adapter=adapter,
        skill_names={"skill_refund": "Refund workflow"},
        step_names={
            "skill_refund": {
                "handoff_to_repair_specialist": "Transferred to the repair specialist",
                "reply_final_result": "Final feedback",
            }
        },
        compact_sop=False,
    )
    streamer.start()
    _wait_for_card(streamer)
    streamer.on_event(
        "skill_step_changed",
        {"turn_id": "t1", "to_skill_id": "skill_refund", "to_step_id": "handoff_to_repair_specialist"},
    )
    streamer.on_event(
        "task_frame_finished",
        {"turn_id": "t1", "status": "handoff", "action_count": 3},
    )
    streamer.finish()
    _wait_for_worker_done(streamer)

    joined = _card_texts(adapter)
    assert "step handoff_to_repair_specialist" not in joined
    assert "Current step: Transferred to the repair specialist" in joined
    assert "Handed off for human review" in joined
    assert "Status handoff" not in joined


def test_card_falls_back_to_readable_labels_for_unknown_step_ids() -> None:
    """Recognize common step IDs even when no display name is configured."""
    adapter = FakeAdapter()
    streamer = FeishuTraceStreamer(
        _binding(),
        {"message_id": "om_source"},
        "turn_1",
        adapter=adapter,
        skill_names={"skill_refund": "Refund workflow"},
        compact_sop=False,
    )
    streamer.start()
    _wait_for_card(streamer)
    streamer.on_event(
        "skill_step_changed",
        {"turn_id": "t1", "to_skill_id": "skill_refund", "to_step_id": "handoff_to_repair_specialist"},
    )
    streamer.on_event(
        "task_frame_started",
        {"turn_id": "t1", "kind": "sop", "step_id": "reply_final_result"},
    )
    streamer.finish()
    _wait_for_worker_done(streamer)

    joined = _card_texts(adapter)
    assert "handoff_to_repair_specialist" not in joined
    assert "Current step: Hand Off to Human" in joined
    assert "Current step: Final feedback" in joined


def test_card_renders_tool_display_names_and_readable_completion_reason() -> None:
    """Show capability names and readable completion reasons."""
    adapter = FakeAdapter()
    streamer = FeishuTraceStreamer(
        _binding(),
        {"message_id": "om_source"},
        "turn_1",
        adapter=adapter,
        skill_names={"skill_refund": "Refund workflow"},
        step_names={"skill_refund": {}},
        tool_names={"hr.balance_query": "Check Leave and Attendance"},
        compact_sop=False,
    )
    streamer.start()
    _wait_for_card(streamer)
    streamer.on_event(
        "harness_action_created",
        {"turn_id": "t1", "task_frame_id": "f1", "iteration": 1, "action": "tool", "tool_name": "hr.balance_query"},
    )
    streamer.on_event(
        "harness_tool_completed",
        {
            "turn_id": "t1",
            "task_frame_id": "f1",
            "iteration": 1,
            "tool_name": "hr.balance_query",
            "success": True,
        },
    )
    streamer.on_event(
        "harness_tool_completed",
        {
            "turn_id": "t1",
            "task_frame_id": "f1",
            "iteration": 2,
            "tool_name": "capability_describe",
            "success": True,
        },
    )
    streamer.on_event(
        "skill_completed",
        {"turn_id": "t1", "skill_id": "skill_refund", "reason": "step_completed"},
    )
    streamer.finish()
    _wait_for_worker_done(streamer)

    joined = _card_texts(adapter)
    assert "Capability call completed Check Leave and Attendance" in joined
    assert "hr.balance_query" not in joined
    assert "Capability call completed View Capability Details" in joined
    assert "capability_describe" not in joined
    assert "Completed workflow Refund workflow" in joined
    assert "step_completed" not in joined
    assert "All steps completed" in joined


def test_streamer_uses_names_from_the_current_composition() -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Tenant(id="tenant_a", name="Demo"))
        db.add(
            Skill(
                tenant_id="tenant_a",
                skill_id="skill_refund",
                name="Unrelated local refund workflow",
                content_json={
                    "nodes": [
                        {"node_id": "collect_order_info", "name": "Unrelated local step"},
                        {"node_id": "reply_final_result", "name": "Final feedback"},
                    ]
                },
            )
        )
        db.add(
            Tool(
                tenant_id="tenant_a",
                name="hr.balance_query",
                display_name="Unrelated local tool",
                description="Check leave balances and attendance records.",
                tool_type="http",
                method="POST",
                url="https://example.com/api/hr/balance_query",
            )
        )
        db.commit()

        adapter = FakeAdapter()
        streamer = FeishuTraceStreamer(
            _binding(),
            {"message_id": "om_source"},
            "turn_1",
            adapter=adapter,
            db=db,
            compact_sop=False,
        )
        streamer.start()
        _wait_for_card(streamer)
        streamer.on_event(
            "composition_snapshot_compiled",
            {
                "turn_id": "t1",
                "trace_names": {
                    "skills": {"skill_refund": "Refund workflow"},
                    "steps": {"skill_refund": {"collect_order_info": "Collect order information"}},
                    "tools": {"hr.balance_query": "Check Leave and Attendance"},
                },
            },
        )
        streamer.on_event(
            "skill_step_changed",
            {"turn_id": "t1", "to_skill_id": "skill_refund", "to_step_id": "collect_order_info"},
        )
        streamer.on_event(
            "task_frame_finished",
            {"turn_id": "t1", "status": "completed", "action_count": 2},
        )
        streamer.on_event(
            "harness_tool_completed",
            {
                "turn_id": "t1",
                "task_frame_id": "f1",
                "iteration": 1,
                "tool_name": "hr.balance_query",
                "success": True,
            },
        )
        streamer.finish()
        _wait_for_worker_done(streamer)

        joined = _card_texts(adapter)
        assert "Unrelated local" not in joined
        assert "Refund workflow" in joined
        assert "Current step: Collect order information" in joined
        assert "collect_order_info" not in joined
        assert "Task completed" in joined
        assert "Capability call completed Check Leave and Attendance" in joined
        assert "hr.balance_query" not in joined


# Compact SOP progress cards


def _make_compact_streamer(
    *,
    adapter: FakeAdapter | None = None,
    min_update_interval: float = 0.0,
    binding=None,
    compact_sop: bool | None = True,
) -> FeishuTraceStreamer:
    return FeishuTraceStreamer(
        binding or _binding(),
        {"message_id": "om_source"},
        "turn_1",
        adapter=adapter or FakeAdapter(),
        skill_names={"skill_pc": "Computer troubleshooting"},
        step_names={"skill_pc": {"collect_info": "Collecting information on computer failures", "reply": "Share the result"}},
        min_update_interval=min_update_interval,
        compact_sop=compact_sop,
    )


def _run_sop_lifecycle(
    streamer: FeishuTraceStreamer, *, frame_status: str = "awaiting_user"
) -> None:
    """Simulate a turn from routing to completion or a pause for more information."""
    _run_sop_lifecycle_running(streamer)
    _finish_sop_lifecycle(streamer, frame_status=frame_status)


def _run_sop_lifecycle_running(streamer: FeishuTraceStreamer) -> None:
    """Start the workflow and emit intermediate steps."""
    streamer.on_event("stream_status", {"turn_id": "t1", "phase": "routing"})
    streamer.on_event(
        "router_decision_created",
        {
            "turn_id": "t1",
            "user_intent": "Computer will not turn on",
            "reason": "Matched the computer troubleshooting SOP",
            "target_skill_id": "skill_pc",
        },
    )
    streamer.on_event(
        "skill_started",
        {"turn_id": "t1", "to_skill_id": "skill_pc", "to_step_id": "collect_info"},
    )
    streamer.on_event(
        "skill_step_changed",
        {"turn_id": "t1", "from_skill_id": "skill_pc", "from_step_id": "collect_info",
         "to_skill_id": "skill_pc", "to_step_id": "reply"},
    )
    streamer.on_event(
        "task_frame_started",
        {"turn_id": "t1", "kind": "sop", "step_id": "collect_info"},
    )
    streamer.on_event(
        "harness_action_created",
        {"turn_id": "t1", "task_frame_id": "f1", "iteration": 1, "action": "tool",
         "tool_name": "capability_describe"},
    )


def _finish_sop_lifecycle(
    streamer: FeishuTraceStreamer, *, frame_status: str = "awaiting_user"
) -> None:
    """Finish the frame and summarize results, pausing if more input is needed."""
    streamer.on_event(
        "task_frame_finished",
        {"turn_id": "t1", "task_frame_id": "f1", "status": frame_status, "action_count": 1},
    )
    streamer.on_event(
        "harness_action_created",
        {"turn_id": "t1", "task_frame_id": "f1", "iteration": 2, "action": "finish"},
    )


def test_compact_sop_hides_intermediate_steps_while_running() -> None:
    """Compact cards replace intermediate steps with an animated status."""
    adapter = FakeAdapter()
    streamer = _make_compact_streamer(adapter=adapter)
    streamer.start()
    _wait_for_card(streamer)
    _run_sop_lifecycle_running(streamer)
    running_card = _wait_for_card_containing(adapter, "Determine Intent Computer will not turn on", "Running workflow")

    texts = [el["text"]["content"] for el in running_card["elements"]]
    joined = "\n".join(texts)
    # Keep the intent visible while the workflow runs.
    assert "Determine Intent Computer will not turn on" in joined
    assert "Matched the computer troubleshooting SOP" in joined
    assert any("Running workflow" in t for t in texts)
    assert "Starting workflow" not in joined
    assert "Advance workflow" not in joined
    assert "current step" not in joined
    assert "Current step:" not in joined
    assert "Start task execution" not in joined
    assert "Call capability" not in joined
    assert "Waiting for more information" not in joined
    assert "Actions executed: 1" not in joined
    assert "Compile task results" not in joined

    _finish_sop_lifecycle(streamer)
    streamer.finish()
    _wait_for_worker_done(streamer)


def test_compact_sop_shows_finished_after_skill_completed() -> None:
    """Show a green completion card for a successful workflow."""
    adapter = FakeAdapter()
    streamer = _make_compact_streamer(adapter=adapter)
    streamer.start()
    _wait_for_card(streamer)
    _run_sop_lifecycle(streamer)
    streamer.on_event("skill_completed", {"turn_id": "t1", "skill_id": "skill_pc", "reason": "step_completed"})
    streamer.finish()
    _wait_for_worker_done(streamer)

    last_card = adapter.update_calls[-1]["card"]
    texts = [el["text"]["content"] for el in last_card["elements"]]
    joined = "\n".join(texts)
    assert "✅ Processing complete" in joined
    assert "Running workflow" not in joined
    assert "Workflow paused" not in joined
    assert "Completed workflow" not in joined  # Replace the skill_completed event with a single summary line.
    # Keep the intent and suppress intermediate steps.
    assert "Determine Intent Computer will not turn on" in joined
    assert "Starting workflow" not in joined
    assert last_card["header"]["template"] == "green"


def test_compact_sop_awaiting_user_shows_paused_with_book_icon() -> None:
    """Waiting for user input should show a paused workflow with a stationary book."""
    adapter = FakeAdapter()
    streamer = _make_compact_streamer(adapter=adapter)
    streamer.start()
    _wait_for_card(streamer)
    _run_sop_lifecycle(streamer)  # End this frame with awaiting_user.
    streamer.finish()
    _wait_for_worker_done(streamer)

    last_card = adapter.update_calls[-1]["card"]
    texts = [el["text"]["content"] for el in last_card["elements"]]
    joined = "\n".join(texts)
    assert "📖 Workflow paused" in joined
    assert "Provide the missing information to continue." in joined
    # Pausing is distinct from completing a workflow.
    assert "Processing complete" not in joined
    assert "✅ Workflow paused" not in joined
    assert "Running workflow" not in joined
    assert "Determine Intent Computer will not turn on" in joined
    assert "Actions executed: 1" not in joined
    # The turn itself completed normally.
    assert last_card["header"]["template"] == "green"


def test_compact_sop_finish_without_completion_still_shows_finished() -> None:
    """Closing the turn without a skill_completed event still ends an unpaused workflow."""
    adapter = FakeAdapter()
    streamer = _make_compact_streamer(adapter=adapter)
    streamer.start()
    _wait_for_card(streamer)
    _run_sop_lifecycle(streamer, frame_status="completed")
    streamer.finish()
    _wait_for_worker_done(streamer)

    joined = _card_texts(adapter)
    assert "✅ Processing complete" in joined
    assert "Workflow paused" not in joined
    assert "Running workflow" not in joined


def test_compact_sop_suspended_skill_state_shows_paused() -> None:
    """A suspended skill state also pauses the animation."""
    adapter = FakeAdapter()
    streamer = _make_compact_streamer(adapter=adapter)
    streamer.start()
    _wait_for_card(streamer)
    streamer.on_event(
        "skill_started",
        {"turn_id": "t1", "to_skill_id": "skill_pc", "to_step_id": "collect_info"},
    )
    streamer.on_event(
        "skill_state",
        {
            "turn_id": "t1",
            "currentSkills": [
                {"skillId": "skill_pc", "name": "Computer troubleshooting", "state": "suspended",
                 "stepId": "collect_info"},
            ],
        },
    )
    streamer.finish()
    _wait_for_worker_done(streamer)

    joined = _card_texts(adapter)
    assert "📖 Workflow paused" in joined
    assert "Processing complete" not in joined


def test_compact_sop_resumes_animation_after_new_frame() -> None:
    """A new frame resumes the animation after a pause."""
    adapter = FakeAdapter()
    streamer = _make_compact_streamer(adapter=adapter)
    streamer.start()
    _wait_for_card(streamer)
    _run_sop_lifecycle(streamer)  # Pause the workflow.
    assert streamer._sop_paused is True
    assert streamer._should_animate() is False

    streamer.on_event(
        "task_frame_started",
        {"turn_id": "t1", "kind": "sop", "step_id": "reply"},
    )
    assert streamer._sop_paused is False
    assert streamer._should_animate() is True
    resumed_card = _wait_for_card_containing(adapter, "Running workflow")
    resumed_joined = "\n".join(el["text"]["content"] for el in resumed_card["elements"])
    assert "Workflow paused" not in resumed_joined

    streamer.finish()
    _wait_for_worker_done(streamer)
    joined = _card_texts(adapter)
    assert "✅ Processing complete" in joined


def test_compact_sop_abort_shows_unfinished() -> None:
    """An aborted workflow must remain visibly failed."""
    adapter = FakeAdapter()
    streamer = _make_compact_streamer(adapter=adapter)
    streamer.start()
    _wait_for_card(streamer)
    _run_sop_lifecycle(streamer)
    streamer.on_event(
        "error_occurred",
        {"turn_id": "t1", "code": "tool_failed", "message": "Capability call failed"},
    )
    streamer.abort("boom")
    _wait_for_worker_done(streamer)

    joined = _card_texts(adapter)
    assert "❌ Workflow failed" in joined
    last_card = adapter.update_calls[-1]["card"]
    assert last_card["header"]["template"] == "red"


def test_compact_sop_animation_rotates_frames() -> None:
    """Rotate the book icon on idle ticks even when no new event arrives."""
    adapter = FakeAdapter()
    streamer = _make_compact_streamer(adapter=adapter, min_update_interval=0.1)
    streamer.start()
    _wait_for_card(streamer)
    streamer.on_event(
        "skill_started",
        {"turn_id": "t1", "to_skill_id": "skill_pc", "to_step_id": "collect_info"},
    )
    # Allow enough time for several frames.
    _wait_for_updates(adapter, 3, timeout=3.0)
    streamer.finish()
    _wait_for_worker_done(streamer)

    frames = set()
    for call in adapter.update_calls:
        for el in call["card"]["elements"]:
            content = el["text"]["content"]
            if "Running workflow" in content:
                frames.add(content.split(" ")[0])
    assert len(frames) >= 2, f"expected rotating flip frames, got {frames}"


def test_compact_sop_animation_stops_after_finish() -> None:
    """No more animation updates should run after the worker exits."""
    adapter = FakeAdapter()
    streamer = _make_compact_streamer(adapter=adapter, min_update_interval=0.1)
    streamer.start()
    _wait_for_card(streamer)
    streamer.on_event(
        "skill_started",
        {"turn_id": "t1", "to_skill_id": "skill_pc", "to_step_id": "collect_info"},
    )
    _wait_for_updates(adapter, 1, timeout=2.0)
    streamer.finish()
    _wait_for_worker_done(streamer)
    updates_after_finish = len(adapter.update_calls)
    time.sleep(0.3)
    assert len(adapter.update_calls) == updates_after_finish


def test_compact_sop_disabled_keeps_legacy_step_lines() -> None:
    """Setting compact_sop=False retains the detailed view."""
    adapter = FakeAdapter()
    streamer = _make_compact_streamer(adapter=adapter, compact_sop=False)
    streamer.start()
    _wait_for_card(streamer)
    _run_sop_lifecycle(streamer)
    streamer.finish()
    _wait_for_worker_done(streamer)

    joined = _card_texts(adapter)
    assert "Starting workflow Computer troubleshooting" in joined
    assert "Advance workflow Computer troubleshooting" in joined
    assert "Current step: Share the result" in joined
    assert "Start task execution" in joined
    assert "Waiting for more information" in joined
    assert "Compile task results" in joined
    assert "Running workflow" not in joined


def test_compact_sop_disabled_by_binding_config() -> None:
    """A binding can disable compact cards independently of the global setting."""
    adapter = FakeAdapter()
    streamer = _make_compact_streamer(
        adapter=adapter,
        binding=_binding(config={"compact_trace": False}),
        compact_sop=None,
    )
    assert streamer._compact_sop is False
    streamer.start()
    _wait_for_card(streamer)
    _run_sop_lifecycle(streamer)
    streamer.finish()
    _wait_for_worker_done(streamer)

    joined = _card_texts(adapter)
    assert "Advance workflow Computer troubleshooting" in joined
    assert "Running workflow" not in joined
