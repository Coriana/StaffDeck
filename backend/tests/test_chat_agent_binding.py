from __future__ import annotations

import pytest
from fastapi import HTTPException
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.api import chat as chat_api
from app.agents.branching import agent_private_metadata
from app.api.chat import (
    _bind_request_to_session_agent,
    _ensure_chat_agent_available,
    _user_message_metadata,
    create_chat_session,
    list_slash_commands,
    list_chat_sessions,
)
from app.config import get_settings
from app.core.agent_loop import AgentLoop, AgentLoopPreconditionError
from app.db.models import (
    AgentEvent,
    AgentProfile,
    AgentResourceBinding,
    ChatSession,
    ExternalSessionBinding,
    GeneralSkill,
    Message,
    ModelConfig,
    PersonaConfig,
    ScheduledTaskRun,
    Skill,
    Tenant,
    Tool,
    User,
    utc_now,
)
from app.session.session_schema import ChatSessionCreateRequest, ChatTurnRequest


def test_existing_chat_session_cannot_switch_agent() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        current_user = User(
            id="user_demo", tenant_id="tenant_demo", username="demo", password_hash="x"
        )
        db.add(current_user)
        db.add(AgentProfile(id="agent_a", tenant_id="tenant_demo", name="Customer service A", is_overall=False))
        db.add(AgentProfile(id="agent_b", tenant_id="tenant_demo", name="Customer service B", is_overall=False))
        session = ChatSession(
            id="session_bound",
            tenant_id="tenant_demo",
            user_id="user_demo",
            agent_id="agent_a",
        )
        db.add(session)
        db.commit()

        request = ChatTurnRequest(
            tenant_id="tenant_demo",
            session_id=session.id,
            user_id="user_demo",
            agent_id="agent_b",
            message="Hello",
        )

        with pytest.raises(HTTPException) as exc_info:
            _bind_request_to_session_agent(db, request, session, current_user)

        assert exc_info.value.status_code == 409
        assert db.get(ChatSession, session.id).agent_id == "agent_a"


def test_chat_agent_must_be_active_non_overall_agent() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        current_user = User(
            id="user_demo", tenant_id="tenant_demo", username="demo", password_hash="x"
        )
        db.add(current_user)
        db.add(
            AgentProfile(id="agent_overall", tenant_id="tenant_demo", name="Overall", is_overall=True)
        )
        db.add(
            AgentProfile(
                id="agent_archived",
                tenant_id="tenant_demo",
                name="Archived",
                is_overall=False,
                status="archived",
            )
        )
        db.commit()

        with pytest.raises(HTTPException) as missing:
            _ensure_chat_agent_available(db, "tenant_demo", None, current_user)
        with pytest.raises(HTTPException) as overall:
            _ensure_chat_agent_available(db, "tenant_demo", "agent_overall", current_user)
        with pytest.raises(HTTPException) as archived:
            _ensure_chat_agent_available(db, "tenant_demo", "agent_archived", current_user)

        assert missing.value.status_code == 400
        assert overall.value.status_code == 404
        assert archived.value.status_code == 404


@pytest.mark.parametrize("lark_enabled", [False, True])
def test_chat_slash_commands_only_list_executable_resources(monkeypatch, lark_enabled) -> None:
    monkeypatch.setattr(get_settings(), "lark_cli_enabled", lark_enabled)
    with _test_session() as db:
        current_user = User(
            id="user_demo", tenant_id="tenant_demo", username="demo", password_hash="x"
        )
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(current_user)
        db.add(
            AgentProfile(
                id="agent_demo",
                tenant_id="tenant_demo",
                name="Customer service",
                is_overall=False,
                metadata_json={"owner_user_id": current_user.id},
            )
        )
        sop = Skill(
            tenant_id="tenant_demo",
            skill_id="refund_v1",
            name="Refund workflow",
            status="published",
            content_json={"start_node_id": "start", "nodes": [{"node_id": "start"}]},
        )
        general_skill = GeneralSkill(
            tenant_id="tenant_demo",
            slug="weather",
            name="Weather lookup",
            status="published",
            capability_scope="general",
            skill_markdown="# Weather",
        )
        hidden_skill = GeneralSkill(
            tenant_id="tenant_demo",
            slug="sop-only",
            name="SOP-only skill",
            status="published",
            capability_scope="sop_specific",
            skill_markdown="# SOP only",
        )
        tool = Tool(
            tenant_id="tenant_demo",
            name="price_query",
            display_name="Price lookup",
            method="GET",
            url="https://example.test/prices",
            enabled=True,
            capability_scope="general",
        )
        db.add(sop)
        db.add(general_skill)
        db.add(hidden_skill)
        db.add(tool)
        db.flush()
        for resource_type, resource_id in (
            ("skill", sop.id),
            ("general_skill", general_skill.id),
            ("general_skill", hidden_skill.id),
            ("tool", tool.id),
        ):
            db.add(
                AgentResourceBinding(
                    tenant_id="tenant_demo",
                    agent_id="agent_demo",
                    resource_type=resource_type,
                    resource_id=resource_id,
                    status="active",
                    metadata_json=agent_private_metadata("agent_demo"),
                )
            )
        db.commit()

        rows = list_slash_commands(
            tenant_id="tenant_demo",
            agent_id="agent_demo",
            current_user=current_user,
            db=db,
        )

        expected = {
            ("sop", "refund_v1"),
            ("skill", "weather"),
            ("tool", "price_query"),
        }
        if lark_enabled:
            expected.add(("tool", "lark_cli"))
        assert {(row.kind, row.target) for row in rows} == expected


def test_create_chat_session_always_creates_new_agent_session() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        current_user = User(
            id="user_demo", tenant_id="tenant_demo", username="demo", password_hash="x"
        )
        db.add(current_user)
        db.add(
            AgentProfile(
                id="agent_demo",
                tenant_id="tenant_demo",
                name="R&D",
                is_overall=False,
                metadata_json={"owner_user_id": "user_demo"},
            )
        )
        db.add(
            ChatSession(
                id="session_existing",
                tenant_id="tenant_demo",
                user_id="user_demo",
                agent_id="agent_demo",
            )
        )
        db.commit()

        first = create_chat_session(
            ChatSessionCreateRequest(tenant_id="tenant_demo", agent_id="agent_demo"),
            current_user=current_user,
            db=db,
        )
        second = create_chat_session(
            ChatSessionCreateRequest(tenant_id="tenant_demo", agent_id="agent_demo"),
            current_user=current_user,
            db=db,
        )
        session_rows = db.exec(
            select(ChatSession).where(ChatSession.agent_id == "agent_demo")
        ).all()

        assert first.id != "session_existing"
        assert second.id not in {"session_existing", first.id}
        assert len(session_rows) == 3


def test_chat_session_list_exposes_scheduled_origin_without_title_inference() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        current_user = User(
            id="user_demo", tenant_id="tenant_demo", username="demo", password_hash="x"
        )
        db.add(current_user)
        db.add(
            ChatSession(
                id="session_normal",
                tenant_id="tenant_demo",
                user_id="user_demo",
                title="Scheduled task: Manual Naming",
            )
        )
        db.add(
            ChatSession(
                id="session_scheduled",
                tenant_id="tenant_demo",
                user_id="user_demo",
                title="Rename",
            )
        )
        db.add(
            ScheduledTaskRun(
                id="schedrun_demo",
                tenant_id="tenant_demo",
                scheduled_task_id="sched_demo",
                agent_id="agent_demo",
                user_id="user_demo",
                session_id="session_scheduled",
                scheduled_for=utc_now(),
            )
        )
        db.commit()

        rows = list_chat_sessions("tenant_demo", current_user=current_user, db=db)
        by_id = {row.id: row for row in rows}

        assert by_id["session_normal"].is_scheduled is False
        assert by_id["session_scheduled"].is_scheduled is True


def test_chat_session_list_hides_pilotdeck_sessions_from_all_supported_origins() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        current_user = User(
            id="user_demo", tenant_id="tenant_demo", username="demo", password_hash="x"
        )
        db.add(current_user)
        db.add_all(
            [
                ChatSession(
                    id="session_visible",
                    tenant_id="tenant_demo",
                    user_id=current_user.id,
                    title="Ordinary conversation",
                ),
                ChatSession(
                    id="session_pilotdeck_api",
                    tenant_id="tenant_demo",
                    user_id=current_user.id,
                    title="PilotDeck API",
                    channel="public_api",
                ),
                ChatSession(
                    id="session_pilotdeck_legacy",
                    tenant_id="tenant_demo",
                    user_id=current_user.id,
                    title="PilotDeck Legacy",
                    channel="pilotdeck_group_chat",
                ),
                ChatSession(
                    id="session_pilotdeck_event",
                    tenant_id="tenant_demo",
                    user_id=current_user.id,
                    title="PilotDeck Event",
                ),
            ]
        )
        db.add(
            ExternalSessionBinding(
                tenant_id="tenant_demo",
                credential_id="credential_pilotdeck",
                agent_id="agent_demo",
                external_session_id="pilotdeck-room-1",
                session_id="session_pilotdeck_api",
                metadata_json={"channel": "pilotdeck_group_chat"},
            )
        )
        db.add(
            AgentEvent(
                tenant_id="tenant_demo",
                session_id="session_pilotdeck_event",
                event_type="user_message_received",
                payload_json={"channel": "pilotdeck_group_chat"},
            )
        )
        db.commit()

        rows = list_chat_sessions("tenant_demo", current_user=current_user, db=db)

        assert [row.id for row in rows] == ["session_visible"]
        assert db.get(ChatSession, "session_pilotdeck_api") is not None
        assert db.get(ChatSession, "session_pilotdeck_legacy") is not None
        assert db.get(ChatSession, "session_pilotdeck_event") is not None


def test_agent_loop_persists_pilotdeck_origin_on_legacy_session() -> None:
    with _test_session() as db:
        loop = AgentLoop(db)
        session = loop._get_or_create_session(
            ChatTurnRequest(
                tenant_id="tenant_demo",
                user_id="user_demo",
                agent_id="agent_demo",
                message="Please take care of it",
                channel="pilotdeck_group_chat",
            )
        )

        assert session.channel == "pilotdeck_group_chat"


def test_session_title_summary_uses_first_user_message_when_title_empty(monkeypatch) -> None:
    engine = _test_engine()
    monkeypatch.setattr(chat_api, "engine", engine)
    with Session(engine) as db:
        db.add(ChatSession(id="session_title", tenant_id="tenant_demo", user_id="user_demo"))
        db.add(
            Message(
                id="msg_user",
                tenant_id="tenant_demo",
                session_id="session_title",
                role="user",
                content="Please check today’s weather in Beijing.",
            )
        )
        db.commit()

    chat_api._summarize_session_title_once("tenant_demo", "user_demo", "session_title", None)

    with Session(engine) as db:
        row = db.get(ChatSession, "session_title")
        event = db.exec(
            select(AgentEvent).where(
                AgentEvent.session_id == "session_title",
                AgentEvent.event_type == chat_api.SESSION_TITLE_SUMMARY_EVENT,
            )
        ).first()

    assert row is not None
    assert row.title == "Please check today’s weather in Beijing"
    assert event is not None
    assert event.payload_json["title"] == "Please check today’s weather in Beijing"


def test_session_title_summary_does_not_override_existing_title(monkeypatch) -> None:
    engine = _test_engine()
    monkeypatch.setattr(chat_api, "engine", engine)
    with Session(engine) as db:
        db.add(
            ChatSession(
                id="session_manual_title",
                tenant_id="tenant_demo",
                user_id="user_demo",
                title="Manual Title",
            )
        )
        db.add(
            Message(
                id="msg_user_manual",
                tenant_id="tenant_demo",
                session_id="session_manual_title",
                role="user",
                content="Please check today’s weather in Beijing.",
            )
        )
        db.commit()

    chat_api._summarize_session_title_once("tenant_demo", "user_demo", "session_manual_title", None)

    with Session(engine) as db:
        row = db.get(ChatSession, "session_manual_title")
        events = db.exec(
            select(AgentEvent).where(AgentEvent.session_id == "session_manual_title")
        ).all()

    assert row is not None
    assert row.title == "Manual Title"
    assert events == []


def test_scheduled_task_chat_turn_marks_user_message_metadata() -> None:
    request = ChatTurnRequest(
        tenant_id="tenant_demo",
        session_id="session_demo",
        user_id="user_demo",
        agent_id="agent_demo",
        message="Daily 18 A double-check assessment",
        interaction_mode="scheduled_task",
    )

    assert _user_message_metadata(request) == {"interaction_mode": "scheduled_task"}


def test_normal_chat_turn_user_message_metadata_is_empty() -> None:
    request = ChatTurnRequest(
        tenant_id="tenant_demo",
        session_id="session_demo",
        user_id="user_demo",
        agent_id="agent_demo",
        message="Daily 18 A double-check assessment",
    )

    assert _user_message_metadata(request) == {}


def test_chat_turn_can_select_enabled_model_config() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(
            ModelConfig(
                id="model_default",
                tenant_id="tenant_demo",
                name="Default Model",
                api_key_encrypted="",
                model="default-model",
                is_default=True,
            )
        )
        db.add(
            ModelConfig(
                id="model_selected",
                tenant_id="tenant_demo",
                name="Select Model",
                api_key_encrypted="",
                model="selected-model",
            )
        )
        db.commit()
        loop = AgentLoop(db)

        model = loop._get_request_model(
            ChatTurnRequest(
                tenant_id="tenant_demo",
                agent_id="agent_demo",
                model_config_id="model_selected",
                message="Hello",
            )
        )

        assert model is not None
        assert model.id == "model_selected"


def test_chat_turn_rejects_disabled_selected_model_config() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(
            ModelConfig(
                id="model_disabled",
                tenant_id="tenant_demo",
                name="Disable model",
                api_key_encrypted="",
                model="disabled-model",
                enabled=False,
            )
        )
        db.commit()
        loop = AgentLoop(db)

        with pytest.raises(AgentLoopPreconditionError) as exc_info:
            loop._get_request_model(
                ChatTurnRequest(
                    tenant_id="tenant_demo",
                    agent_id="agent_demo",
                    model_config_id="model_disabled",
                    message="Hello",
                )
            )

        assert exc_info.value.code == "disabled_model_config"


def test_agent_persona_prompt_includes_employee_identity_and_metadata() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(
            AgentProfile(
                id="agent_dev",
                tenant_id="tenant_demo",
                name="R&D Employee",
                description="Find technical references, run SOPs and document deliveries.",
                is_overall=False,
                metadata_json={
                    "role_name": "R&D",
                    "work_styles": ["Goal-oriented", "Evidence-based"],
                    "expertise_tags": ["Code search", "SOP execution"],
                    "work_modes": ["Clarify requirements", "Track implementation"],
                    "owner_user_id": "user_demo",
                },
            )
        )
        db.commit()

        prompt = AgentLoop(db)._get_persona_prompt("tenant_demo", "agent_dev")

        assert prompt is not None
        assert "Employee name: R&D Employee" in prompt
        assert "Respond in English" in prompt
        assert "Responsibilities: Find technical references, run SOPs and document deliveries." in prompt
        assert "Role: R&D" in prompt
        assert "Work style: Goal-oriented, Evidence-based" in prompt
        assert "Expertise: Code search, SOP execution" in prompt
        assert "Working methods: Clarify requirements, Track implementation" in prompt
        assert "owner_user_id" not in prompt
        assert "user_demo" not in prompt


def test_agent_persona_prompt_keeps_custom_prompt_with_identity() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(PersonaConfig(tenant_id="tenant_demo", system_prompt="Global employee setup"))
        db.add(
            AgentProfile(
                id="agent_finance",
                tenant_id="tenant_demo",
                name="Finance Employee",
                description="Responsible for claims reconciliation.",
                persona_prompt="We can only conclude when there’s evidence.\nIf necessary, ask for missing documents.",
                is_overall=False,
                metadata_json={"role_name": "Finance"},
            )
        )
        db.commit()

        prompt = AgentLoop(db)._get_persona_prompt("tenant_demo", "agent_finance")

        assert prompt is not None
        assert "Employee name: Finance Employee" in prompt
        assert "Role: Finance" in prompt
        assert "Supplementary employee role requirements:" in prompt
        assert "We can only conclude when there’s evidence.\nIf necessary, ask for missing documents." in prompt
        assert "Global employee setup" not in prompt


def _test_session() -> Session:
    return Session(_test_engine())


def _test_engine():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    return engine


def test_history_sessions_include_employee_names_without_expanding_visibility() -> None:
    with _test_session() as db:
        db.add_all([Tenant(id="tenant_demo", name="Demo"), Tenant(id="tenant_other", name="Other")])
        caller = User(id="user_names", tenant_id="tenant_demo", username="names", password_hash="x")
        db.add(caller)
        db.add_all(
            [
                AgentProfile(id="agent_named", tenant_id="tenant_demo", name="Contract Review Assistant"),
                AgentProfile(
                    id="agent_archived_name",
                    tenant_id="tenant_demo",
                    name="Historic customer service",
                    status="archived",
                ),
                AgentProfile(
                    id="agent_foreign_name", tenant_id="tenant_other", name="Name of employee not to be disclosed"
                ),
            ]
        )
        db.add_all(
            [
                ChatSession(
                    id="session_name",
                    tenant_id="tenant_demo",
                    user_id=caller.id,
                    agent_id="agent_named",
                ),
                ChatSession(
                    id="session_archived_name",
                    tenant_id="tenant_demo",
                    user_id=caller.id,
                    agent_id="agent_archived_name",
                ),
                ChatSession(
                    id="session_foreign_ref",
                    tenant_id="tenant_demo",
                    user_id=caller.id,
                    agent_id="agent_foreign_name",
                ),
                ChatSession(
                    id="session_other_user_name",
                    tenant_id="tenant_demo",
                    user_id="someone_else",
                    agent_id="agent_named",
                ),
            ]
        )
        db.commit()
        rows = {
            row.id: row for row in list_chat_sessions("tenant_demo", current_user=caller, db=db)
        }
        assert rows["session_name"].model_dump()["agent_name"] == "Contract Review Assistant"
        assert rows["session_archived_name"].agent_name == "Historic customer service"
        assert rows["session_foreign_ref"].agent_name is None
        assert "session_other_user_name" not in rows
        detail = chat_api.get_chat_session(
            "session_name", tenant_id="tenant_demo", current_user=caller, db=db
        )
        assert detail.agent_name == "Contract Review Assistant"
