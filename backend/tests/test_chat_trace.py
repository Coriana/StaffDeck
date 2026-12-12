from datetime import datetime, timedelta

from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.api.chat import (
    _build_turn_traces,
    _event_trace_lines,
    _events_after_cursor,
    _format_scheduled_task_schedule,
    _harness_event_trace_line,
    _message_turn_ids_from_events,
    _persist_chat_turn_cancelled,
    _persist_chat_turn_interrupted,
    _relay_event_payload,
    _resolve_step_label,
    list_chat_session_spans,
    message_read,
)
from app.channels.feishu_trace import _SinkEvent
import app.core.cancellation as cancellation_module
from app.core.cancellation import is_chat_turn_cancelled
from app.db.models import (
    AgentEvent,
    ChatSession,
    HarnessTurnRecord,
    KnowledgeConcept,
    Message,
    Tenant,
    User,
)
from app.observability.event_log import EventLog


def test_task_frame_finished_keeps_switched_sop_name_while_awaiting_user() -> None:
    line = _harness_event_trace_line(
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="task_frame_finished",
            payload_json={
                "task_frame_id": "task_purchase",
                "kind": "sop",
                "skill_id": "skill_purchase_001",
                "skill_name": "Purchase flow",
                "step_id": "collect_user_name",
                "status": "awaiting_user",
                "action_count": 1,
            },
        )
    )

    assert line == {
        "id": "harness_frame_task_purchase",
        "kind": "skill",
        "text": "Waiting for user input: Purchase flow",
        "detail": "Status awaiting_user · Step collect_user_name · Actions executed: 1",
        "state": "running",
    }


def test_event_log_binds_all_execution_events_to_current_turn() -> None:
    with _test_db() as db:
        events = EventLog(db)
        events.bind_turn("msg_user", "client_turn")

        event = events.record(
            "tenant_demo",
            "session_test",
            "step_agent_result_created",
            {"reply": "Please add a reason for refund"},
        )

        assert event.payload_json == {
            "reply": "Please add a reason for refund",
            "turn_id": "msg_user",
            "user_message_id": "msg_user",
            "client_turn_id": "client_turn",
        }


def test_session_spans_endpoint_returns_internal_spans_without_relaying_them() -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        user = User(
            id="user_demo",
            tenant_id="tenant_demo",
            username="demo",
            password_hash="hashed",
        )
        db.add(user)
        db.add(
            ChatSession(
                id="session_test",
                tenant_id="tenant_demo",
                user_id=user.id,
            )
        )
        db.add(
            AgentEvent(
                id="evt_span",
                tenant_id="tenant_demo",
                session_id="session_test",
                event_type="llm_call_finished",
                payload_json={
                    "span_id": "span_demo",
                    "operation": "router.scene",
                    "duration_ms": 123.4,
                },
            )
        )
        db.add(
            AgentEvent(
                id="evt_business",
                tenant_id="tenant_demo",
                session_id="session_test",
                event_type="router_decision_created",
                payload_json={"decision": "answer_only"},
            )
        )
        db.commit()

        spans = list_chat_session_spans(
            "session_test",
            tenant_id="tenant_demo",
            current_user=user,
            db=db,
        )
        relayed = _events_after_cursor(db, "tenant_demo", "session_test", None)

    assert len(spans) == 1
    assert spans[0]["operation"] == "router.scene"
    assert spans[0]["duration_ms"] == 123.4
    assert [event.event_type for event in relayed] == ["router_decision_created"]


def test_turn_trace_uses_router_skill_hint_when_events_have_turn_id() -> None:
    started_at = datetime(2026, 6, 5, 6, 35, 4)
    messages = [
        Message(
            id="msg_user",
            tenant_id="tenant_demo",
            session_id="session_test",
            role="user",
            content="Place an order for A2 but ship A3.",
            created_at=started_at,
        )
    ]
    events = [
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="user_message_received",
            payload_json={"message_id": "msg_user", "message": "Place an order for A2 but ship A3."},
            created_at=started_at,
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="router_decision_created",
            payload_json={
                "decision": "continue_active",
                "target_skill_id": "skill_purchase_001",
                "target_step_id": "confirm_purchase",
                "user_intent": "Place an order",
                "reason": "Continue the purchase",
                "user_message_id": "msg_user",
            },
            created_at=started_at + timedelta(seconds=1),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="skill_step_changed",
            payload_json={
                "from_step_id": "confirm_purchase",
                "to_step_id": "end",
                "user_message_id": "msg_user",
            },
            created_at=started_at + timedelta(seconds=2),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="assistant_message_created",
            payload_json={"user_message_id": "msg_user", "reply": "Completed"},
            created_at=started_at + timedelta(seconds=3),
        ),
    ]

    traces = _build_turn_traces(messages, events, {"skill_purchase_001": "Purchase flow"})

    skill_lines = [
        line
        for line in traces[0]["lines"]
        if line["kind"] == "skill" and "Purchase flow" in line["text"]
    ]
    assert skill_lines
    assert skill_lines[0]["text"] == "Advance SOP Purchase flow"
    assert skill_lines[0]["detail"] == "step end"
    router_line = next(line for line in traces[0]["lines"] if line["id"] == "decision_router")
    assert router_line["icon"] == "judge"
    assert skill_lines[0]["icon"] == "advance"


def test_turn_trace_recovers_persisted_skill_state_for_current_turn() -> None:
    started_at = datetime(2026, 7, 14, 9, 57, 4)
    messages = [
        Message(
            id="msg_user",
            tenant_id="tenant_demo",
            session_id="session_test",
            role="user",
            content="Check the weather, then buy it a1",
            created_at=started_at,
        )
    ]
    events = [
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="user_message_received",
            payload_json={"message_id": "msg_user", "message": "Check the weather, then buy it a1"},
            created_at=started_at,
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="skill_state",
            payload_json={
                "activeSkillId": "skill_purchase_001",
                "activeStepId": "collect_user_name",
                "currentSkills": [
                    {
                        "skillId": "skill_purchase_001",
                        "name": "Purchase flow",
                        "stepId": "collect_user_name",
                        "state": "active",
                    },
                    {
                        "skillId": "skill_weather_001",
                        "name": "Weather query process",
                        "stepId": "collect_city",
                        "state": "pending",
                    },
                ],
                "runtimeDecision": "start_new_task",
                "user_message_id": "msg_user",
                "turn_id": "msg_user",
            },
            created_at=started_at + timedelta(seconds=1),
        ),
    ]

    traces = _build_turn_traces(messages, events, {"skill_purchase_001": "Purchase flow"})

    skill_lines = [line for line in traces[0]["lines"] if line["kind"] == "skill"]
    assert skill_lines[0]["id"] == "skill_state_skill_purchase_001_active_collect_user_name"
    assert skill_lines[0]["text"] == "Select SOP Purchase flow"
    assert skill_lines[0]["detail"] == "Current step: collect_user_name"
    assert skill_lines[1]["id"] == "skill_state_skill_weather_001_pending_collect_city"
    assert skill_lines[1]["text"] == "Queued SOP Weather query process"


def test_turn_trace_merges_skill_started_with_matching_state_snapshot() -> None:
    started_at = datetime(2026, 7, 15, 13, 44, 11)
    messages = [
        Message(
            id="msg_user",
            tenant_id="tenant_demo",
            session_id="session_test",
            role="user",
            content="I need you to get me a status check for this month",
            created_at=started_at,
        )
    ]
    events = [
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="user_message_received",
            payload_json={"message_id": "msg_user", "message": "I need you to get me a status check for this month"},
            created_at=started_at,
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="skill_started",
            payload_json={
                "decision": "start_new_task",
                "to_skill_id": "skill_expense_quota_query",
                "to_step_id": "node_collect_info",
                "turn_id": "msg_user",
            },
            created_at=started_at + timedelta(seconds=1),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="skill_state",
            payload_json={
                "runtimeDecision": "start_new_task",
                "currentSkills": [
                    {
                        "skillId": "skill_expense_quota_query",
                        "name": "Check Expense Allowance",
                        "stepId": "node_collect_info",
                        "state": "active",
                    }
                ],
                "turn_id": "msg_user",
            },
            created_at=started_at + timedelta(seconds=2),
        ),
    ]

    traces = _build_turn_traces(
        messages,
        events,
        {"skill_expense_quota_query": "Check Expense Allowance"},
    )

    skill_lines = [line for line in traces[0]["lines"] if line["kind"] == "skill"]
    assert skill_lines == [
        {
            "id": "skill_state_skill_expense_quota_query_active_node_collect_info",
            "kind": "skill",
            "text": "Select SOP Check Expense Allowance",
            "detail": "Current step: node_collect_info",
            "state": "running",
            "icon": "advance",
        }
    ]


def test_turn_trace_uses_live_stream_ids_for_persisted_status_events() -> None:
    started_at = datetime(2026, 7, 15, 14, 10, 0)
    messages = [
        Message(
            id="msg_user",
            tenant_id="tenant_demo",
            session_id="session_test",
            role="user",
            content="Requiring reimbursement amounts",
            created_at=started_at,
        )
    ]
    events = [
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="user_message_received",
            payload_json={"message_id": "msg_user", "message": "Requiring reimbursement amounts"},
            created_at=started_at,
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="stream_status",
            payload_json={"phase": "stepping", "text": "Thinking", "turn_id": "msg_user"},
            created_at=started_at + timedelta(seconds=1),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="stream_status",
            payload_json={"phase": "reflecting", "text": "Review", "turn_id": "msg_user"},
            created_at=started_at + timedelta(seconds=2),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="stream_status",
            payload_json={"phase": "knowledge", "text": "Searching the knowledge base", "turn_id": "msg_user"},
            created_at=started_at + timedelta(seconds=3),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="stream_status",
            payload_json={
                "phase": "tool",
                "text": "Calling tool",
                "tool_name": "expense.quota_query",
                "tool_call_id": "call_1",
                "turn_id": "msg_user",
            },
            created_at=started_at + timedelta(seconds=4),
        ),
    ]

    traces = _build_turn_traces(messages, events, {})

    assert [line["id"] for line in traces[0]["lines"]] == [
        "decision_stepping_main",
        "reflection",
        "knowledge_lookup",
        "tool_call_1",
    ]


def test_turn_trace_merges_knowledge_lifecycle_events_for_same_query() -> None:
    started_at = datetime(2026, 7, 15, 14, 33, 9)
    query = "Can I include client meals in a travel expense claim?"
    messages = [
        Message(
            id="msg_user",
            tenant_id="tenant_demo",
            session_id="session_test",
            role="user",
            content=query,
            created_at=started_at,
        )
    ]
    common_payload = {"query": {"query": query}, "turn_id": "msg_user"}
    events = [
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="user_message_received",
            payload_json={"message_id": "msg_user", "message": query},
            created_at=started_at,
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="knowledge_query_started",
            payload_json=common_payload,
            created_at=started_at + timedelta(seconds=1),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="knowledge_query_finished",
            payload_json={**common_payload, "selected_concepts": [{"id": "concept_1"}]},
            created_at=started_at + timedelta(seconds=2),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="knowledge_result",
            payload_json={**common_payload, "selected_concepts": [{"id": "concept_1"}]},
            created_at=started_at + timedelta(seconds=3),
        ),
    ]

    traces = _build_turn_traces(messages, events, {})

    knowledge_lines = [line for line in traces[0]["lines"] if line["kind"] == "knowledge"]
    assert knowledge_lines == [
        {
            "id": f"knowledge_lookup_{query}",
            "kind": "knowledge",
            "phase": "result",
            "text": "Knowledge search complete",
            "detail": "Wiki matches: 1",
            "state": "completed",
            "icon": "advance",
        }
    ]


def test_turn_trace_merges_created_and_relayed_reflection_decisions() -> None:
    started_at = datetime(2026, 7, 15, 14, 37, 5)
    messages = [
        Message(
            id="msg_user",
            tenant_id="tenant_demo",
            session_id="session_test",
            role="user",
            content="Keep going",
            created_at=started_at,
        )
    ]
    events = [
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="user_message_received",
            payload_json={"message_id": "msg_user", "message": "Keep going"},
            created_at=started_at,
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="reflection_decision_created",
            payload_json={"needs_retry": False, "turn_id": "msg_user"},
            created_at=started_at + timedelta(seconds=1),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="reflection_decision",
            payload_json={"needs_retry": False, "turn_id": "msg_user"},
            created_at=started_at + timedelta(seconds=2),
        ),
    ]

    traces = _build_turn_traces(messages, events, {})

    reflection_lines = [line for line in traces[0]["lines"] if line["id"] == "reflection"]
    assert len(reflection_lines) == 1
    assert reflection_lines[0]["text"] == "Review Passed"


def test_turn_trace_ignores_noop_skill_step_change() -> None:
    started_at = datetime(2026, 7, 15, 12, 40, 14)
    messages = [
        Message(
            id="msg_user",
            tenant_id="tenant_demo",
            session_id="session_test",
            role="user",
            content="My number is 2472063",
            created_at=started_at,
        )
    ]
    events = [
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="user_message_received",
            payload_json={"message_id": "msg_user", "message": "My number is 2472063"},
            created_at=started_at,
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_test",
            event_type="skill_step_changed",
            payload_json={
                "decision": "continue_active",
                "from_skill_id": "expense_travel_reimbursement",
                "to_skill_id": "expense_travel_reimbursement",
                "from_step_id": "collect_reimbursement_info",
                "to_step_id": "collect_reimbursement_info",
                "turn_id": "msg_user",
            },
            created_at=started_at + timedelta(seconds=1),
        ),
    ]

    traces = _build_turn_traces(
        messages,
        events,
        {"expense_travel_reimbursement": "Travel Expense Claim"},
    )

    assert not any(line["kind"] == "skill" for line in traces[0]["lines"])


def test_message_read_hydrates_knowledge_citation_content_from_concept() -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    content = "Complete Content Body.\n\nSecond paragraph Continue Reservations."
    with Session(engine) as db:
        db.add(
            KnowledgeConcept(
                tenant_id="tenant_demo",
                knowledge_base_id="kb_demo",
                knowledge_base_version_id="kbv_demo",
                document_id="kdoc_demo",
                concept_id="sources/demo/sections/sec-4",
                concept_type="Source Section",
                title="Paragraph Group 1",
                description="Incomplete summary",
                content_md=f"---\ntitle: Paragraph Group 1\n---\n{content}",
            )
        )
        db.commit()
        row = Message(
            id="msg_assistant",
            tenant_id="tenant_demo",
            session_id="session_test",
            role="assistant",
            content="Answer [1]",
            metadata_json={
                "knowledge_citations": [
                    {
                        "id": "kref_1",
                        "label": "[1]",
                        "kind": "concept",
                        "title": "Paragraph Group 1",
                        "concept_id": "sources/demo/sections/sec-4",
                        "summary": "Incomplete summary",
                        "excerpt": "Incomplete summary",
                    }
                ]
            },
        )

        read = message_read(row, db=db)

    citation = read.metadata["knowledge_citations"][0]
    assert citation["content"] == content
    assert citation["excerpt"] == content
    assert citation["summary"] == "Incomplete summary"


def test_message_read_compacts_historical_knowledge_citation_labels() -> None:
    row = Message(
        id="msg_assistant_historical_citations",
        tenant_id="tenant_demo",
        session_id="session_test",
        role="assistant",
        content="Check the troubleshooting guide. [1] Report regional outages. [4]",
        metadata_json={
            "knowledge_citations": [
                {"id": "kref_1", "label": "[1]", "title": "Troubleshooting guide"},
                {"id": "kref_4", "label": "[4]", "title": "Network Issues"},
            ]
        },
    )

    read = message_read(row)

    assert read.content == "Check the troubleshooting guide. [1] Report regional outages. [2]"
    assert [item["label"] for item in read.metadata["knowledge_citations"]] == ["[1]", "[2]"]


def test_turn_trace_does_not_reconstruct_events_from_message_metadata() -> None:
    started_at = datetime(2026, 6, 20, 10, 0, 0)
    messages = [
        Message(
            id="msg_user",
            tenant_id="tenant_demo",
            session_id="session_citation",
            role="user",
            content="What’s the quote rule?",
            created_at=started_at,
        ),
        Message(
            id="msg_assistant",
            tenant_id="tenant_demo",
            session_id="session_citation",
            role="assistant",
            content="Answers require a knowledge reference. [1]",
            metadata_json={
                "knowledge_citations": [
                    {
                        "title": "Citation guide / Citation rules",
                        "source_title": "citation-demo.md",
                    }
                ]
            },
            created_at=started_at + timedelta(seconds=1),
        ),
    ]

    traces = _build_turn_traces(messages, [], {})

    assert traces == []


def test_turn_trace_keeps_running_routing_status_for_refresh() -> None:
    started_at = datetime(2026, 7, 4, 9, 0, 0)
    messages = [
        Message(
            id="msg_user",
            tenant_id="tenant_demo",
            session_id="session_running",
            role="user",
            content="Hello",
            created_at=started_at,
        )
    ]
    events = [
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_running",
            event_type="user_message_received",
            payload_json={"message_id": "msg_user", "message": "Hello"},
            created_at=started_at,
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_running",
            event_type="stream_status",
            payload_json={"turn_id": "msg_user", "user_message_id": "msg_user", "phase": "routing", "text": "The user’s intent is being judged"},
            created_at=started_at + timedelta(milliseconds=100),
        ),
    ]

    traces = _build_turn_traces(messages, events, {})

    assert traces[0]["completed_at"] is None
    assert any(
        line["id"] == "decision_router"
        and line["text"] == "Determine Intent"
        and line["state"] == "running"
        and line["icon"] == "judge"
        for line in traces[0]["lines"]
    )


def test_turn_trace_marks_model_and_intermediate_errors_failed() -> None:
    started_at = datetime(2026, 7, 9, 12, 0, 0)
    messages = [
        Message(
            id="msg_user",
            tenant_id="tenant_demo",
            session_id="session_error",
            role="user",
            content="Let’s wrap this up",
            created_at=started_at,
        )
    ]
    events = [
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_error",
            event_type="user_message_received",
            payload_json={"message_id": "msg_user", "message": "Let’s wrap this up"},
            created_at=started_at,
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_error",
            event_type="stream_status",
            payload_json={
                "turn_id": "msg_user",
                "user_message_id": "msg_user",
                "phase": "error",
                "code": "LLM_ERROR",
                "message": "upstream timeout",
                "text": "Model Call Failed",
            },
            created_at=started_at + timedelta(milliseconds=100),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_error",
            event_type="general_skill_trace",
            payload_json={
                "turn_id": "msg_user",
                "user_message_id": "msg_user",
                "phase": "plan_failed",
                "message": "The model could not generate a runner.",
                "error": "invalid json",
            },
            created_at=started_at + timedelta(milliseconds=200),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_error",
            event_type="error_occurred",
            payload_json={
                "turn_id": "msg_user",
                "user_message_id": "msg_user",
                "code": "LLM_ERROR",
                "message": "upstream timeout",
            },
            created_at=started_at + timedelta(milliseconds=300),
        ),
    ]

    traces = _build_turn_traces(messages, events, {})
    lines = traces[0]["lines"]

    assert traces[0]["completed_at"] == events[-1].created_at.isoformat()
    assert any(
        line["text"] == "Model Call Failed"
        and line["state"] == "failed"
        and line["icon"] == "loading"
        and "upstream timeout" in line["detail"]
        for line in lines
    )
    assert any(
        line["text"] == "The model could not generate a runner."
        and line["state"] == "failed"
        and line["icon"] == "generated"
        and "invalid json" in line["detail"]
        for line in lines
    )


def test_turn_trace_cancel_event_closes_running_status_for_refresh() -> None:
    started_at = datetime(2026, 7, 4, 9, 5, 0)
    messages = [
        Message(
            id="msg_user",
            tenant_id="tenant_demo",
            session_id="session_cancelled",
            role="user",
            content="Pause Test",
            created_at=started_at,
        )
    ]
    events = [
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_cancelled",
            event_type="user_message_received",
            payload_json={"message_id": "msg_user", "message": "Pause Test"},
            created_at=started_at,
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_cancelled",
            event_type="stream_status",
            payload_json={"turn_id": "msg_user", "user_message_id": "msg_user", "phase": "routing", "text": "The user’s intent is being judged"},
            created_at=started_at + timedelta(milliseconds=100),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_cancelled",
            event_type="stream_cancelled",
            payload_json={"turn_id": "msg_user", "user_message_id": "msg_user"},
            created_at=started_at + timedelta(milliseconds=300),
        ),
    ]

    traces = _build_turn_traces(messages, events, {})

    assert traces[0]["completed_at"] == (started_at + timedelta(milliseconds=300)).isoformat()
    assert all(line["state"] != "running" for line in traces[0]["lines"])
    assert any(
        line["id"] == "generation_stopped"
        and line["text"] == "Stopped by user"
        and line["state"] == "completed"
        for line in traces[0]["lines"]
    )


def test_scheduled_task_draft_trace_restores_config_stages_for_refresh() -> None:
    started_at = datetime(2026, 7, 7, 16, 50, 0)
    draft = {
        "should_create": True,
        "tenant_id": "tenant_demo",
        "agent_id": "agent_demo",
        "title": "Remind me to have coffee",
        "prompt": "Remind me to have coffee",
        "schedule_type": "daily",
        "schedule": {"time": "16:50"},
        "timezone": "Asia/Shanghai",
        "confidence": 0.95,
        "source_session_id": "session_schedule",
    }
    messages = [
        Message(
            id="msg_user",
            tenant_id="tenant_demo",
            session_id="session_schedule",
            role="user",
            content="16:50 Remind me to have coffee",
            created_at=started_at,
        ),
        Message(
            id="msg_assistant",
            tenant_id="tenant_demo",
            session_id="session_schedule",
            role="assistant",
            content="Here’s a draft task based on the schedule you selected.",
            metadata_json={"turn_id": "msg_user", "user_message_id": "msg_user", "scheduled_task_draft": draft},
            created_at=started_at + timedelta(milliseconds=500),
        ),
    ]
    events = [
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_schedule",
            event_type="user_message_received",
            payload_json={"message_id": "msg_user", "message": "16:50 Remind me to have coffee"},
            created_at=started_at,
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_schedule",
            event_type="stream_status",
            payload_json={
                "turn_id": "msg_user",
                "user_message_id": "msg_user",
                "phase": "scheduled_task_intent",
                "text": "Identify scheduling requirements",
            },
            created_at=started_at + timedelta(milliseconds=100),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_schedule",
            event_type="stream_status",
            payload_json={
                "turn_id": "msg_user",
                "user_message_id": "msg_user",
                "phase": "scheduled_task_parse",
                "text": "Parse the schedule",
            },
            created_at=started_at + timedelta(milliseconds=200),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_schedule",
            event_type="scheduled_task_draft_created",
            payload_json={**draft, "turn_id": "msg_user", "user_message_id": "msg_user"},
            created_at=started_at + timedelta(milliseconds=300),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_schedule",
            event_type="assistant_message_created",
            payload_json={"message_id": "msg_assistant", "turn_id": "msg_user", "user_message_id": "msg_user"},
            created_at=started_at + timedelta(milliseconds=500),
        ),
    ]

    traces = _build_turn_traces(messages, events, {})

    assert traces[0]["completed_at"] == (started_at + timedelta(milliseconds=500)).isoformat()
    assert [line["id"] for line in traces[0]["lines"]] == [
        "scheduled_task_intent",
        "scheduled_task_parse",
        "scheduled_task_draft",
    ]
    assert all(line["state"] == "completed" for line in traces[0]["lines"])
    assert traces[0]["lines"][1]["detail"] == "Plan: Daily 16:50"
    assert "Remind me to have coffee" in traces[0]["lines"][2]["detail"]


def test_scheduled_task_schedule_formatter_preserves_fallbacks() -> None:
    assert (
        _format_scheduled_task_schedule("weekly", {"time": "18:30", "weekdays": ["1", "x", 6, 7, -1]})
        == "Weekly Tuesday, Sunday 18:30"
    )
    assert _format_scheduled_task_schedule("monthly", {"day_of_month": 21}) == "Monthly on day 21 at 09:00"
    assert _format_scheduled_task_schedule("unknown", {"time": "08:15"}) == "Daily 08:15"


def test_cancel_endpoint_persists_terminal_trace_for_client_turn_id() -> None:
    db = _test_db()
    started_at = datetime(2026, 7, 4, 9, 5, 0)
    session_row = ChatSession(id="session_cancel_endpoint", tenant_id="tenant_demo", user_id="user_demo")
    db.add(session_row)
    db.add(
        Message(
            id="msg_user",
            tenant_id="tenant_demo",
            session_id=session_row.id,
            role="user",
            content="Pause Test",
            created_at=started_at,
        )
    )
    db.add(
        AgentEvent(
            tenant_id="tenant_demo",
            session_id=session_row.id,
            event_type="user_message_received",
            payload_json={
                "message_id": "msg_user",
                "client_turn_id": "turn_local_1",
                "message": "Pause Test",
            },
            created_at=started_at,
        )
    )
    db.add(
        AgentEvent(
            tenant_id="tenant_demo",
            session_id=session_row.id,
            event_type="stream_status",
            payload_json={
                "turn_id": "msg_user",
                "user_message_id": "msg_user",
                "phase": "routing",
                "text": "The user’s intent is being judged",
            },
            created_at=started_at + timedelta(milliseconds=100),
        )
    )
    db.commit()

    assert _persist_chat_turn_cancelled(db, "tenant_demo", session_row, "turn_local_1", "user_demo")
    db.commit()
    assert not _persist_chat_turn_cancelled(db, "tenant_demo", session_row, "turn_local_1", "user_demo")

    events = db.exec(
        select(AgentEvent)
        .where(AgentEvent.tenant_id == "tenant_demo", AgentEvent.session_id == session_row.id)
        .order_by(AgentEvent.created_at)
    ).all()
    cancel_events = [event for event in events if event.event_type == "stream_cancelled"]
    assert len(cancel_events) == 1
    assert cancel_events[0].payload_json["turn_id"] == "msg_user"
    assert cancel_events[0].payload_json["user_message_id"] == "msg_user"
    assert cancel_events[0].payload_json["client_turn_id"] == "turn_local_1"

    messages = db.exec(
        select(Message)
        .where(Message.tenant_id == "tenant_demo", Message.session_id == session_row.id)
        .order_by(Message.created_at)
    ).all()
    assistant_messages = [message for message in messages if message.role == "assistant"]
    assert len(assistant_messages) == 1
    assert assistant_messages[0].content == "Generation stopped"
    assert assistant_messages[0].metadata_json["turn_id"] == "msg_user"
    assert assistant_messages[0].metadata_json["user_message_id"] == "msg_user"
    assert assistant_messages[0].metadata_json["client_turn_id"] == "turn_local_1"
    traces = _build_turn_traces(messages, events, {})
    assert traces[0]["completed_at"] == cancel_events[0].created_at.isoformat()
    assert all(line["state"] != "running" for line in traces[0]["lines"])
    assert any(
        line["id"] == "generation_stopped"
        and line["text"] == "Stopped by user"
        and line["state"] == "completed"
        for line in traces[0]["lines"]
    )


def test_cancel_endpoint_persists_cancel_even_before_user_event_is_visible() -> None:
    db = _test_db()
    session_row = ChatSession(id="session_cancel_before_event", tenant_id="tenant_demo", user_id="user_demo")
    db.add(session_row)
    db.commit()

    assert _persist_chat_turn_cancelled(db, "tenant_demo", session_row, "turn_local_pending", "user_demo")
    db.commit()
    assert not _persist_chat_turn_cancelled(db, "tenant_demo", session_row, "turn_local_pending", "user_demo")

    events = db.exec(
        select(AgentEvent)
        .where(AgentEvent.tenant_id == "tenant_demo", AgentEvent.session_id == session_row.id)
        .order_by(AgentEvent.created_at)
    ).all()
    cancel_events = [event for event in events if event.event_type == "stream_cancelled"]
    assert len(cancel_events) == 1
    assert cancel_events[0].payload_json["turn_id"] == "turn_local_pending"
    assert cancel_events[0].payload_json["user_message_id"] == "turn_local_pending"
    assert cancel_events[0].payload_json["client_turn_id"] == "turn_local_pending"
    messages = db.exec(
        select(Message)
        .where(Message.tenant_id == "tenant_demo", Message.session_id == session_row.id)
        .order_by(Message.created_at)
    ).all()
    assert [message.role for message in messages] == []
    assert is_chat_turn_cancelled(
        session_row.id,
        "turn_local_pending",
        db=db,
    )


def test_reused_message_id_does_not_cancel_a_new_client_turn() -> None:
    db = _test_db()
    session_row = ChatSession(id="session_reused_id", tenant_id="tenant_demo", user_id="user_demo")
    db.add(session_row)
    now = datetime(2026, 8, 17, 9, 0, 0)
    db.add(
        AgentEvent(
            tenant_id="tenant_demo",
            session_id=session_row.id,
            event_type="stream_cancelled",
            payload_json={
                "turn_id": "message_reused",
                "user_message_id": "message_reused",
                "client_turn_id": "old_client_turn",
            },
            created_at=now,
        )
    )
    db.add(
        HarnessTurnRecord(
            tenant_id="tenant_demo",
            session_id=session_row.id,
            client_turn_id="message_reused",
            request_digest="sha256:new-request",
            status="started",
            lease_owner="worker-new",
            lease_expires_at=now + timedelta(minutes=5),
            user_message_id="new_user_message",
        )
    )
    db.commit()

    assert not is_chat_turn_cancelled(
        session_row.id,
        "message_reused",
        db=db,
        identity_kind="client",
    )
    assert is_chat_turn_cancelled(
        session_row.id,
        "message_reused",
        db=db,
        identity_kind="message",
    )


def test_process_local_cancel_markers_are_bounded(monkeypatch) -> None:
    monkeypatch.setattr(cancellation_module, "_MAX_CANCEL_MARKERS", 2)
    session_id = "session_marker_bound"
    try:
        cancellation_module.cancel_chat_turn(session_id, "turn_1")
        cancellation_module.cancel_chat_turn(session_id, "turn_2")
        cancellation_module.cancel_chat_turn(session_id, "turn_3")

        assert not cancellation_module.is_chat_turn_cancelled(session_id, "turn_1")
        assert cancellation_module.is_chat_turn_cancelled(session_id, "turn_2")
        assert cancellation_module.is_chat_turn_cancelled(session_id, "turn_3")
    finally:
        for turn_id in ("turn_1", "turn_2", "turn_3"):
            cancellation_module.clear_chat_turn_cancelled(session_id, turn_id)


def test_stream_interrupted_persists_terminal_trace_and_message() -> None:
    db = _test_db()
    started_at = datetime(2026, 7, 4, 9, 7, 0)
    session_row = ChatSession(id="session_interrupted", tenant_id="tenant_demo", user_id="user_demo")
    db.add(session_row)
    db.add(
        Message(
            id="msg_user",
            tenant_id="tenant_demo",
            session_id=session_row.id,
            role="user",
            content="Who are you",
            created_at=started_at,
        )
    )
    db.add(
        AgentEvent(
            tenant_id="tenant_demo",
            session_id=session_row.id,
            event_type="user_message_received",
            payload_json={
                "message_id": "msg_user",
                "client_turn_id": "turn_interrupted",
                "message": "Who are you",
            },
            created_at=started_at,
        )
    )
    db.add(
        AgentEvent(
            tenant_id="tenant_demo",
            session_id=session_row.id,
            event_type="stream_status",
            payload_json={
                "turn_id": "msg_user",
                "user_message_id": "msg_user",
                "phase": "responding",
                "text": "Generating reply",
            },
            created_at=started_at + timedelta(milliseconds=100),
        )
    )
    db.commit()

    assert _persist_chat_turn_interrupted(db, "tenant_demo", session_row, "turn_interrupted", "GeneratorExit")
    db.commit()
    assert not _persist_chat_turn_interrupted(db, "tenant_demo", session_row, "turn_interrupted", "GeneratorExit")

    events = db.exec(
        select(AgentEvent)
        .where(AgentEvent.tenant_id == "tenant_demo", AgentEvent.session_id == session_row.id)
        .order_by(AgentEvent.created_at)
    ).all()
    interrupted_events = [event for event in events if event.event_type == "stream_interrupted"]
    assert len(interrupted_events) == 1
    assert interrupted_events[0].payload_json["turn_id"] == "msg_user"
    assert interrupted_events[0].payload_json["client_turn_id"] == "turn_interrupted"

    messages = db.exec(
        select(Message)
        .where(Message.tenant_id == "tenant_demo", Message.session_id == session_row.id)
        .order_by(Message.created_at)
    ).all()
    assistant_messages = [message for message in messages if message.role == "assistant"]
    assert len(assistant_messages) == 1
    assert assistant_messages[0].metadata_json["status"] == "interrupted"

    traces = _build_turn_traces(messages, events, {})
    assert traces[0]["completed_at"] == interrupted_events[0].created_at.isoformat()
    assert all(line["state"] != "running" for line in traces[0]["lines"])
    assert any(
        line["id"] == "generation_interrupted"
        and line["text"] == "Response interrupted"
        and line["state"] == "failed"
        for line in traces[0]["lines"]
    )


def test_relay_event_payload_maps_persisted_router_and_status_events() -> None:
    status_event = AgentEvent(
        id="evt_status",
        tenant_id="tenant_demo",
        session_id="session_relay",
        event_type="stream_status",
        payload_json={"turn_id": "msg_user", "phase": "routing", "text": "The user’s intent is being judged"},
        created_at=datetime(2026, 7, 4, 9, 9, 0),
    )
    router_event = AgentEvent(
        id="evt_router",
        tenant_id="tenant_demo",
        session_id="session_relay",
        event_type="router_decision_created",
        payload_json={"turn_id": "msg_user", "decision": "answer_only"},
        created_at=datetime(2026, 7, 4, 9, 9, 1),
    )

    status_name, status_payload = _relay_event_payload(status_event)
    router_name, router_payload = _relay_event_payload(router_event)

    assert status_name == "status"
    assert status_payload["sessionId"] == "session_relay"
    assert status_payload["phase"] == "routing"
    assert router_name == "router_decision"
    assert router_payload["decision"] == "answer_only"


def test_turn_trace_without_terminal_event_stays_open_for_refresh_recovery() -> None:
    started_at = datetime(2026, 7, 4, 9, 6, 0)
    messages = [
        Message(
            id="msg_user",
            tenant_id="tenant_demo",
            session_id="session_refresh",
            role="user",
            content="Who are you",
            created_at=started_at,
        )
    ]
    events = [
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_refresh",
            event_type="user_message_received",
            payload_json={"message_id": "msg_user", "message": "Who are you"},
            created_at=started_at,
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_refresh",
            event_type="stream_status",
            payload_json={
                "turn_id": "msg_user",
                "user_message_id": "msg_user",
                "phase": "routing",
                "text": "The user’s intent is being judged",
            },
            created_at=started_at + timedelta(milliseconds=100),
        ),
    ]

    traces = _build_turn_traces(messages, events, {})

    assert traces[0]["completed_at"] is None
    assert any(line["id"] == "decision_router" and line["state"] == "running" for line in traces[0]["lines"])
    assert all(line["id"] != "generation_stopped" for line in traces[0]["lines"])


def test_turn_trace_ignores_trace_events_without_turn_id() -> None:
    started_at = datetime(2026, 7, 4, 9, 8, 0)
    messages = [
        Message(
            id="msg_user",
            tenant_id="tenant_demo",
            session_id="session_general_skill",
            role="user",
            content="How’s the weather today in Beijing",
            created_at=started_at,
        ),
        Message(
            id="msg_assistant",
            tenant_id="tenant_demo",
            session_id="session_general_skill",
            role="assistant",
            content="Beijing is clear today.",
            created_at=started_at + timedelta(seconds=50),
        ),
    ]
    events = [
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_general_skill",
            event_type="user_message_received",
            payload_json={"message_id": "msg_user", "message": "How’s the weather today in Beijing"},
            created_at=started_at,
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_general_skill",
            event_type="router_decision_created",
            payload_json={
                "turn_id": "msg_user",
                "user_message_id": "msg_user",
                "decision": "answer_only",
                "user_intent": "Check the weather",
                "reason": "Real-time information query",
            },
            created_at=started_at + timedelta(seconds=2),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_general_skill",
            event_type="general_skill_selected",
            payload_json={
                "skill_slug": "maomao-weather",
                "skill_name": "weather",
                "reason": "Matching weather query capabilities",
            },
            created_at=started_at + timedelta(seconds=3),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_general_skill",
            event_type="tool_result",
            payload_json={
                "toolName": "weather",
                "rawToolName": "maomao-weather",
                "success": True,
                "content": {"tool_name": "maomao-weather", "success": True, "data": {"found": True}},
            },
            created_at=started_at + timedelta(seconds=4),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_general_skill",
            event_type="general_skill_trace",
            payload_json={
                "skill_slug": "maomao-weather",
                "phase": "planning",
                "message": "Generating a runner from SKILL.md",
            },
            created_at=started_at + timedelta(seconds=4),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_general_skill",
            event_type="general_skill_trace",
            payload_json={
                "skill_slug": "maomao-weather",
                "phase": "reflection_reviewed",
                "message": "Finished checking the results",
                "review": {"reason": "Results available"},
            },
            created_at=started_at + timedelta(seconds=5),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_general_skill",
            event_type="general_skill_run_finished",
            payload_json={"skill_slug": "maomao-weather", "success": True},
            created_at=started_at + timedelta(seconds=6),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_general_skill",
            event_type="assistant_message_created",
            payload_json={
                "message_id": "msg_assistant",
                "user_message_id": "msg_user",
                "reply": "Beijing is clear today.",
            },
            created_at=started_at + timedelta(seconds=50),
        ),
    ]

    traces = _build_turn_traces(messages, events, {})

    texts = [line["text"] for line in traces[0]["lines"]]
    assert traces[0]["turn_id"] == "msg_user"
    assert "Select a general skill weather" not in texts
    assert "Call Tool weather" not in texts
    assert "Generating a runner from SKILL.md" not in texts
    assert "Finished checking the results" not in texts
    assert "General skill run completed" not in texts


def test_turn_trace_restores_stream_tool_and_skill_events_with_turn_id() -> None:
    started_at = datetime(2026, 7, 4, 9, 9, 0)
    messages = [
        Message(
            id="msg_user",
            tenant_id="tenant_demo",
            session_id="session_stream_trace",
            role="user",
            content="How’s the weather today in Beijing",
            created_at=started_at,
        ),
        Message(
            id="msg_assistant",
            tenant_id="tenant_demo",
            session_id="session_stream_trace",
            role="assistant",
            content="Beijing is clear today.",
            metadata_json={"turn_id": "msg_user", "user_message_id": "msg_user"},
            created_at=started_at + timedelta(seconds=50),
        ),
    ]
    events = [
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_stream_trace",
            event_type="user_message_received",
            payload_json={"message_id": "msg_user", "message": "How’s the weather today in Beijing"},
            created_at=started_at,
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_stream_trace",
            event_type="general_skill_trace",
            payload_json={
                "turn_id": "msg_user",
                "user_message_id": "msg_user",
                "skill_slug": "maomao-weather",
                "phase": "planning",
                "message": "Generating a runner from SKILL.md",
            },
            created_at=started_at + timedelta(seconds=1),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_stream_trace",
            event_type="tool_result",
            payload_json={
                "turn_id": "msg_user",
                "user_message_id": "msg_user",
                "toolName": "weather",
                "rawToolName": "maomao-weather",
                "success": True,
                "content": {"tool_name": "maomao-weather", "success": True, "data": {"found": True}},
            },
            created_at=started_at + timedelta(seconds=2),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_stream_trace",
            event_type="agent_loop_completed",
            payload_json={
                "turn_id": "msg_user",
                "user_message_id": "msg_user",
                "iteration": 1,
            },
            created_at=started_at + timedelta(seconds=3),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_stream_trace",
            event_type="assistant_message_created",
            payload_json={
                "message_id": "msg_assistant",
                "user_message_id": "msg_user",
                "reply": "Beijing is clear today.",
            },
            created_at=started_at + timedelta(seconds=50),
        ),
    ]

    traces = _build_turn_traces(messages, events, {})

    texts = [line["text"] for line in traces[0]["lines"]]
    assert "Generating a runner from SKILL.md" in texts
    assert "Call Tool weather" in texts
    assert "Review actions" in texts


def test_turn_trace_uses_message_id_for_repeated_user_text() -> None:
    started_at = datetime(2026, 7, 3, 10, 0, 0)
    messages = [
        Message(
            id="msg_user_first",
            tenant_id="tenant_demo",
            session_id="session_repeat",
            role="user",
            content="Hello",
            created_at=started_at,
        ),
        Message(
            id="msg_assistant_first",
            tenant_id="tenant_demo",
            session_id="session_repeat",
            role="assistant",
            content="Hello!",
            created_at=started_at + timedelta(seconds=2),
        ),
        Message(
            id="msg_user_second",
            tenant_id="tenant_demo",
            session_id="session_repeat",
            role="user",
            content="Hello",
            created_at=started_at + timedelta(seconds=10),
        ),
        Message(
            id="msg_assistant_second",
            tenant_id="tenant_demo",
            session_id="session_repeat",
            role="assistant",
            content="May I help you?",
            created_at=started_at + timedelta(seconds=12),
        ),
    ]
    events = [
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_repeat",
            event_type="user_message_received",
            payload_json={"message_id": "msg_user_first", "message": "Hello"},
            created_at=started_at,
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_repeat",
            event_type="assistant_message_created",
            payload_json={"user_message_id": "msg_user_first", "reply": "Hello!"},
            created_at=started_at + timedelta(seconds=2),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_repeat",
            event_type="user_message_received",
            payload_json={"message_id": "msg_user_second", "message": "Hello"},
            created_at=started_at + timedelta(seconds=10),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_repeat",
            event_type="router_decision_created",
            payload_json={
                "user_message_id": "msg_user_second",
                "decision": "answer_only",
                "user_intent": "Greetings",
                "reason": "Second round of greetings",
            },
            created_at=started_at + timedelta(seconds=11),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_repeat",
            event_type="assistant_message_created",
            payload_json={"user_message_id": "msg_user_second", "reply": "May I help you?"},
            created_at=started_at + timedelta(seconds=12),
        ),
    ]

    traces = _build_turn_traces(messages, events, {})

    assert [trace["turn_id"] for trace in traces] == ["msg_user_first", "msg_user_second"]
    assert traces[1]["user_message_id"] == "msg_user_second"
    assert any(line["text"] == "Determine Intent Greetings" and line["detail"] == "Second round of greetings" for line in traces[1]["lines"])


def test_turn_trace_keeps_late_trace_events_after_assistant_event() -> None:
    started_at = datetime(2026, 7, 6, 10, 0, 0)
    messages = [
        Message(
            id="msg_user",
            tenant_id="tenant_demo",
            session_id="session_late_trace",
            role="user",
            content="Hello",
            created_at=started_at,
        ),
        Message(
            id="msg_assistant",
            tenant_id="tenant_demo",
            session_id="session_late_trace",
            role="assistant",
            content="Hello!",
            metadata_json={"turn_id": "msg_user", "user_message_id": "msg_user"},
            created_at=started_at + timedelta(seconds=2),
        ),
    ]
    events = [
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_late_trace",
            event_type="user_message_received",
            payload_json={"message_id": "msg_user", "message": "Hello"},
            created_at=started_at,
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_late_trace",
            event_type="stream_status",
            payload_json={"user_message_id": "msg_user", "turn_id": "msg_user", "phase": "routing", "text": "The user’s intent is being judged"},
            created_at=started_at + timedelta(milliseconds=200),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_late_trace",
            event_type="assistant_message_created",
            payload_json={"message_id": "msg_assistant", "user_message_id": "msg_user", "reply": "Hello!"},
            created_at=started_at + timedelta(seconds=2),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_late_trace",
            event_type="router_decision_created",
            payload_json={
                "user_message_id": "msg_user",
                "turn_id": "msg_user",
                "decision": "answer_only",
                "user_intent": "Greetings",
                "reason": "Keep the details from the late routing decision.",
            },
            created_at=started_at + timedelta(seconds=3),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_late_trace",
            event_type="step_result",
            payload_json={
                "user_message_id": "msg_user",
                "turn_id": "msg_user",
                "reply": "Just answer your regards",
            },
            created_at=started_at + timedelta(seconds=4),
        ),
    ]

    traces = _build_turn_traces(messages, events, {})

    assert len(traces) == 1
    assert traces[0]["completed_at"] == (started_at + timedelta(seconds=2)).isoformat()
    assert any(
        line["text"] == "Determine Intent Greetings" and line["detail"] == "Keep the details from the late routing decision."
        for line in traces[0]["lines"]
    )
    assert any(line["text"] == "Step decision complete" and line["detail"] == "Just answer your regards" for line in traces[0]["lines"])
    assert all(line["state"] != "running" for line in traces[0]["lines"])


def test_turn_trace_does_not_merge_interleaved_repeated_turns() -> None:
    started_at = datetime(2026, 7, 3, 10, 30, 0)
    messages = [
        Message(
            id="msg_user_first",
            tenant_id="tenant_demo",
            session_id="session_interleaved",
            role="user",
            content="Hello",
            created_at=started_at,
        ),
        Message(
            id="msg_assistant_first",
            tenant_id="tenant_demo",
            session_id="session_interleaved",
            role="assistant",
            content="This is the first answer.",
            created_at=started_at + timedelta(seconds=12),
        ),
        Message(
            id="msg_user_second",
            tenant_id="tenant_demo",
            session_id="session_interleaved",
            role="user",
            content="Hello",
            created_at=started_at + timedelta(seconds=2),
        ),
        Message(
            id="msg_assistant_second",
            tenant_id="tenant_demo",
            session_id="session_interleaved",
            role="assistant",
            content="This is the second answer.",
            created_at=started_at + timedelta(seconds=14),
        ),
    ]
    events = [
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_interleaved",
            event_type="user_message_received",
            payload_json={"message_id": "msg_user_first", "message": "Hello"},
            created_at=started_at,
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_interleaved",
            event_type="router_decision_created",
            payload_json={
                "user_message_id": "msg_user_first",
                "decision": "answer_only",
                "user_intent": "Greetings",
                "reason": "First round of greetings",
            },
            created_at=started_at + timedelta(seconds=1),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_interleaved",
            event_type="user_message_received",
            payload_json={"message_id": "msg_user_second", "message": "Hello"},
            created_at=started_at + timedelta(seconds=2),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_interleaved",
            event_type="router_decision_created",
            payload_json={
                "user_message_id": "msg_user_second",
                "decision": "answer_only",
                "user_intent": "Greetings",
                "reason": "Second round of greetings",
            },
            created_at=started_at + timedelta(seconds=3),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_interleaved",
            event_type="assistant_message_created",
            payload_json={
                "message_id": "msg_assistant_first",
                "user_message_id": "msg_user_first",
                "reply": "This is the first answer.",
            },
            created_at=started_at + timedelta(seconds=12),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_interleaved",
            event_type="assistant_message_created",
            payload_json={
                "message_id": "msg_assistant_second",
                "user_message_id": "msg_user_second",
                "reply": "This is the second answer.",
            },
            created_at=started_at + timedelta(seconds=14),
        ),
    ]

    traces = _build_turn_traces(messages, events, {})

    assert [trace["turn_id"] for trace in traces] == ["msg_user_first", "msg_user_second"]
    assert traces[0]["completed_at"] == (started_at + timedelta(seconds=12)).isoformat()
    assert traces[1]["completed_at"] == (started_at + timedelta(seconds=14)).isoformat()
    first_details = [line.get("detail") for line in traces[0]["lines"]]
    second_details = [line.get("detail") for line in traces[1]["lines"]]
    assert "First round of greetings" in first_details
    assert "Second round of greetings" not in first_details
    assert "Second round of greetings" in second_details
    assert "First round of greetings" not in second_details


def test_turn_trace_without_message_id_does_not_bind_user_messages() -> None:
    started_at = datetime(2026, 7, 3, 11, 0, 0)
    messages = [
        Message(
            id="msg_user_first",
            tenant_id="tenant_demo",
            session_id="session_sequence",
            role="user",
            content="First sentence",
            created_at=started_at,
        ),
        Message(
            id="msg_user_second",
            tenant_id="tenant_demo",
            session_id="session_sequence",
            role="user",
            content="Second sentence",
            created_at=started_at + timedelta(seconds=10),
        ),
    ]
    events = [
        AgentEvent(
            id="evt_user_first",
            tenant_id="tenant_demo",
            session_id="session_sequence",
            event_type="user_message_received",
            payload_json={"message": "Second sentence"},
            created_at=started_at,
        ),
        AgentEvent(
            id="evt_assistant_first",
            tenant_id="tenant_demo",
            session_id="session_sequence",
            event_type="assistant_message_created",
            payload_json={"reply": "Copy that"},
            created_at=started_at + timedelta(seconds=1),
        ),
        AgentEvent(
            id="evt_user_second",
            tenant_id="tenant_demo",
            session_id="session_sequence",
            event_type="user_message_received",
            payload_json={"message": "Second sentence"},
            created_at=started_at + timedelta(seconds=10),
        ),
    ]

    traces = _build_turn_traces(messages, events, {})

    assert [trace["turn_id"] for trace in traces] == ["evt_user_first", "evt_user_second"]
    assert [trace["user_message_id"] for trace in traces] == [None, None]


def test_message_turn_ids_from_events_use_ids_not_message_text() -> None:
    started_at = datetime(2026, 7, 3, 12, 0, 0)
    events = [
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_repeat",
            event_type="user_message_received",
            payload_json={"message_id": "msg_user_first", "message": "Hello"},
            created_at=started_at,
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_repeat",
            event_type="assistant_message_created",
            payload_json={
                "message_id": "msg_assistant_first",
                "user_message_id": "msg_user_first",
                "reply": "Hello!",
            },
            created_at=started_at + timedelta(seconds=1),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_repeat",
            event_type="user_message_received",
            payload_json={"message_id": "msg_user_second", "message": "Hello"},
            created_at=started_at + timedelta(seconds=10),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_repeat",
            event_type="assistant_message_created",
            payload_json={
                "message_id": "msg_assistant_second",
                "turn_id": "msg_user_second",
                "reply": "May I help you?",
            },
            created_at=started_at + timedelta(seconds=11),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_repeat",
            event_type="user_message_received",
            payload_json={"message": "Hello"},
            created_at=started_at + timedelta(seconds=20),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_repeat",
            event_type="assistant_message_created",
            payload_json={"message_id": "msg_assistant_without_user_id", "reply": "Old events should not be guessed as belonging"},
            created_at=started_at + timedelta(seconds=21),
        ),
    ]

    assert _message_turn_ids_from_events(events) == {
        "msg_user_first": "msg_user_first",
        "msg_assistant_first": "msg_user_first",
        "msg_user_second": "msg_user_second",
        "msg_assistant_second": "msg_user_second",
    }


def test_message_read_uses_metadata_turn_id_when_event_mapping_is_missing() -> None:
    row = Message(
        id="msg_assistant",
        tenant_id="tenant_demo",
        session_id="session_repeat",
        role="assistant",
        content="Hello",
        metadata_json={"turn_id": "msg_user"},
        created_at=datetime(2026, 7, 4, 12, 0, 0),
    )

    assert message_read(row).turn_id == "msg_user"


def test_turn_trace_restores_harness_task_and_general_skill_execution() -> None:
    started_at = datetime(2026, 8, 1, 9, 0, 0)
    messages = [
        Message(
            id="msg_user",
            tenant_id="tenant_demo",
            session_id="session_harness_trace",
            role="user",
            content="How is the weather in Beijing?",
            created_at=started_at,
        ),
        Message(
            id="msg_assistant",
            tenant_id="tenant_demo",
            session_id="session_harness_trace",
            role="assistant",
            content="Beijing’s cloudy, 29 degrees.",
            created_at=started_at + timedelta(seconds=9),
        ),
    ]
    base_payload = {
        "turn_id": "msg_user",
        "user_message_id": "msg_user",
        "task_frame_id": "task-weather",
        "harness_run_id": "run-weather",
        "execution_engine": "harness_v2",
    }
    events = [
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_harness_trace",
            event_type="user_message_received",
            payload_json={"message_id": "msg_user", "message": "How is the weather in Beijing?"},
            created_at=started_at,
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_harness_trace",
            event_type="task_frame_started",
            payload_json={**base_payload, "kind": "conversation"},
            created_at=started_at + timedelta(seconds=1),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_harness_trace",
            event_type="harness_action_created",
            payload_json={
                **base_payload,
                "iteration": 1,
                "action": "tool",
                "tool_name": "general_skill.weather",
            },
            created_at=started_at + timedelta(seconds=2),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_harness_trace",
            event_type="general_skill_trace",
            payload_json={
                **base_payload,
                "phase": "plan_created",
                "message": "Generated Bash runner",
                "runtime": "bash",
                "code": "python3 scripts/weather.py",
            },
            created_at=started_at + timedelta(seconds=3),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_harness_trace",
            event_type="general_skill_trace",
            payload_json={
                **base_payload,
                "phase": "code_finished",
                "message": "Bash runner Processing complete",
                "runtime": "bash",
                "return_code": 0,
                "structured_result": {"temperature": 29},
            },
            created_at=started_at + timedelta(seconds=4),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_harness_trace",
            event_type="general_skill_run_finished",
            payload_json={
                **base_payload,
                "skill_slug": "weather",
                "operation": "execute",
                "success": True,
            },
            created_at=started_at + timedelta(seconds=5),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_harness_trace",
            event_type="harness_tool_completed",
            payload_json={
                **base_payload,
                "iteration": 1,
                "tool_name": "general_skill.weather",
                "success": True,
                "error": None,
                "result": {
                    "tool_name": "general_skill.weather",
                    "success": True,
                    "data": {"structured_result": {"temperature": 29}},
                },
            },
            created_at=started_at + timedelta(seconds=6),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_harness_trace",
            event_type="harness_action_created",
            payload_json={
                **base_payload,
                "iteration": 2,
                "action": "finish",
            },
            created_at=started_at + timedelta(seconds=7),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_harness_trace",
            event_type="task_frame_finished",
            payload_json={
                **base_payload,
                "status": "completed",
                "action_count": 2,
            },
            created_at=started_at + timedelta(seconds=8),
        ),
        AgentEvent(
            tenant_id="tenant_demo",
            session_id="session_harness_trace",
            event_type="assistant_message_created",
            payload_json={
                "turn_id": "msg_user",
                "user_message_id": "msg_user",
                "message_id": "msg_assistant",
                "reply": "Beijing’s cloudy, 29 degrees.",
            },
            created_at=started_at + timedelta(seconds=9),
        ),
    ]

    traces = _build_turn_traces(messages, events, {})

    assert len(traces) == 1
    lines = traces[0]["lines"]
    assert any(
        line["id"] == "harness_frame_task-weather"
        and line["text"] == "Task completed"
        and line["state"] == "completed"
        for line in lines
    )
    tool_line = next(
        line
        for line in lines
        if line["id"] == "harness_action_task-weather_1"
    )
    assert tool_line["text"] == "Capability call completed general_skill.weather"
    assert '"temperature": 29' in tool_line["output"]
    plan_line = next(line for line in lines if line.get("code"))
    assert plan_line["language"] == "bash"
    assert plan_line["code"] == "python3 scripts/weather.py"
    assert any(line["text"] == "Bash runner Processing complete" for line in lines)
    assert any(line["text"] == "General skill run completed" for line in lines)
    assert any(line["text"] == "Compile task results" for line in lines)


def test_event_trace_lines_humanizes_steps_and_status_for_channel_card() -> None:
    step_names = {
        "skill_refund": {
            "collect_order_info": "Collect order information",
            "reply_final_result": "Final feedback",
        }
    }
    skill_names = {
        "skill_refund": "Refund workflow",
        "skill_exchange": "Product exchanges",
    }

    started = _event_trace_lines(
        _SinkEvent(
            "task_frame_started",
            {"task_frame_id": "f1", "kind": "sop", "step_id": "reply_final_result"},
        ),
        skill_names,
        "skill_refund",
        step_names,
    )
    assert started[0]["detail"] == "Current step: Final feedback"

    finished = _event_trace_lines(
        _SinkEvent(
            "task_frame_finished",
            {"task_frame_id": "f1", "status": "handoff", "action_count": 3},
        ),
        skill_names,
        "skill_refund",
        step_names,
    )
    assert finished[0]["text"] == "Handed off for human review"
    assert finished[0]["detail"] == "Actions executed: 3"
    assert finished[0]["state"] == "completed"

    state = _event_trace_lines(
        _SinkEvent(
            "skill_state",
            {
                "runtimeDecision": "continue_active",
                "currentSkills": [
                    {
                        "skillId": "skill_refund",
                        "name": "Refund workflow",
                        "stepId": "collect_order_info",
                        "state": "active",
                    }
                ],
            },
        ),
        skill_names,
        "skill_refund",
        step_names,
    )
    assert state[0]["text"] == "Advance workflow Refund workflow"
    assert state[0]["detail"] == "Current step: Collect order information"

    result = _event_trace_lines(
        _SinkEvent("step_result", {"next_step_id": "reply_final_result"}),
        skill_names,
        "skill_refund",
        step_names,
    )
    assert result[0]["detail"] == "Next Final feedback"

    skill_started = _event_trace_lines(
        _SinkEvent(
            "skill_started",
            {
                "from_skill_id": "skill_exchange",
                "to_skill_id": "skill_refund",
                "to_step_id": "collect_order_info",
            },
        ),
        skill_names,
        None,
        step_names,
    )
    assert skill_started[0]["text"] == "Starting workflow Refund workflow"
    assert skill_started[0]["detail"] == "Previous workflow: Product exchanges · Current step: Collect order information"

    reflection = _event_trace_lines(
        _SinkEvent(
            "reflection_decision",
            {"needs_retry": False, "target_step_id": "reply_final_result"},
        ),
        skill_names,
        "skill_refund",
        step_names,
    )
    assert reflection[0]["detail"] == "Step Final feedback"

    tool_action = _event_trace_lines(
        _SinkEvent(
            "harness_action_created",
            {"task_frame_id": "f1", "iteration": 1, "action": "tool", "tool_name": "hr.balance_query"},
        ),
        skill_names,
        "skill_refund",
        step_names,
        {"hr.balance_query": "Check Leave and Attendance"},
    )
    assert tool_action[0]["text"] == "Call capability Check Leave and Attendance"

    tool_completed = _event_trace_lines(
        _SinkEvent(
            "harness_tool_completed",
            {"task_frame_id": "f1", "iteration": 1, "tool_name": "hr.balance_query", "success": True},
        ),
        skill_names,
        "skill_refund",
        step_names,
        {"hr.balance_query": "Check Leave and Attendance"},
    )
    assert tool_completed[0]["text"] == "Capability call completed Check Leave and Attendance"

    reserved_tool = _event_trace_lines(
        _SinkEvent(
            "harness_tool_completed",
            {"task_frame_id": "f1", "iteration": 2, "tool_name": "capability_describe", "success": True},
        ),
        skill_names,
        "skill_refund",
        step_names,
        {"hr.balance_query": "Check Leave and Attendance"},
    )
    assert reserved_tool[0]["text"] == "Capability call completed View Capability Details"

    skill_completed = _event_trace_lines(
        _SinkEvent(
            "skill_completed",
            {"skill_id": "skill_refund", "reason": "step_completed"},
        ),
        skill_names,
        "skill_refund",
        step_names,
        {"hr.balance_query": "Check Leave and Attendance"},
    )
    assert skill_completed[0]["text"] == "Completed workflow Refund workflow"
    assert skill_completed[0]["detail"] == "All steps completed"


def test_event_trace_lines_keeps_raw_tool_names_without_tool_names() -> None:
    tool_completed = _event_trace_lines(
        _SinkEvent(
            "harness_tool_completed",
            {"task_frame_id": "f1", "iteration": 1, "tool_name": "hr.balance_query", "success": True},
        ),
        {},
    )
    assert tool_completed[0]["text"] == "Capability call completed hr.balance_query"

    skill_completed = _event_trace_lines(
        _SinkEvent(
            "skill_completed",
            {"skill_id": "skill_refund", "reason": "step_completed"},
        ),
        {},
    )
    assert skill_completed[0]["detail"] == "step_completed"


def test_event_trace_lines_keeps_technical_detail_without_step_names() -> None:
    started = _event_trace_lines(
        _SinkEvent(
            "task_frame_started",
            {"task_frame_id": "f1", "kind": "sop", "step_id": "collect_order_info"},
        ),
        {},
    )
    assert started[0]["detail"] == "SOP TaskFrame · Step collect_order_info"

    finished = _event_trace_lines(
        _SinkEvent("task_frame_finished", {"task_frame_id": "f1", "status": "handoff"}),
        {},
    )
    assert finished[0]["text"] == "Task completed"
    assert finished[0]["detail"] == "Status handoff"


def test_resolve_step_label_uses_names_then_fallbacks() -> None:
    step_names = {
        "skill_refund": {"collect_order_info": "Collect order information"},
        "skill_exchange": {"collect_order_info": "Collection of information on exchange orders"},
    }
    assert _resolve_step_label("collect_order_info", step_names, "skill_refund") == "Collect order information"
    assert _resolve_step_label("collect_order_info", step_names, "skill_exchange") == "Collection of information on exchange orders"
    assert _resolve_step_label("collect_order_info", step_names) == "Collect order information"
    assert _resolve_step_label("collect_order_info", {}) == "Collect required information"
    assert _resolve_step_label("handoff_to_repair_specialist", {}) == "Hand Off to Human"
    assert _resolve_step_label("reply_final_result", {}) == "Final feedback"
    assert _resolve_step_label("end", {}) == "End of process"
    assert _resolve_step_label("some_random_id", {}) == "some_random_id"
    assert _resolve_step_label("collect_order_info", None) == "collect_order_info"


def _test_db() -> Session:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    return Session(engine)
