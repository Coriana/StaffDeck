from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.api.memories import clear_my_memories, list_memories
from app.db.models import AgentProfile, ChatSession, MemoryRecord, Message, ModelConfig, Tenant, User
from app.llm.client import LLMClient
from app.memory.jobs import _conversation_messages_for_turn
from app.memory.service import MemoryService, memory_rows_for_read
from app.session.session_schema import ChatTurnRequest, StepAgentResult


def test_memory_capture_uses_model_updates_and_deduplicates_profile_name(monkeypatch) -> None:
    captured_payload = {}

    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_json(self, system_prompt, payload):  # noqa: ANN001
        captured_payload.update(payload)
        return {
            "memories": [
                {
                    "operation": "upsert",
                    "kind": "profile",
                    "key": "preferred_name",
                        "content": "xyq",
                    "importance": 0.95,
                    "reason": "User updated name.",
                }
            ],
            "updated_summary": "The user is xyq and is testing purchase and after-sales workflows.",
        }

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_json", fake_generate_json)

    with _test_session() as db:
        db.add(
            MemoryRecord(
                tenant_id="tenant_demo",
                user_id="user_demo",
                username="user_demo",
                session_id="old_session",
                kind="profile",
                    content="hm",
                    importance=0.95,
                    metadata_json={"source": "profile_extractor", "key": "preferred_name"},
            )
        )
        db.commit()

        saved = MemoryService(db).capture_turn(
            ChatTurnRequest(tenant_id="tenant_demo", user_id="user_demo", message="My name is xyq"),
            ChatSession(id="session_test", tenant_id="tenant_demo", user_id="user_demo"),
            StepAgentResult(),
            None,
            ModelConfig(tenant_id="tenant_demo", name="demo", api_key_encrypted="", model="demo"),
            [
                {"role": "user", "content": "My name is xyq"},
                {"role": "assistant", "content": "All right, remember your name."},
            ],
        )
        db.commit()

        rows = list(db.exec(select(MemoryRecord).where(MemoryRecord.user_id == "user_demo")).all())

    profile_rows = [row for row in rows if row.kind == "profile"]
    summary_rows = [row for row in rows if row.kind == "summary"]
    assert len(profile_rows) == 1
    assert profile_rows[0].content == "xyq"
    assert profile_rows[0].metadata_json["key"] == "preferred_name"
    assert summary_rows == []
    assert saved
    assert captured_payload["existing_memories"] == "- profile/preferred_name: hm"
    assert captured_payload["conversation_context"]["messages"] == [
        {"role": "user", "content": "My name is xyq"},
        {"role": "assistant", "content": "All right, remember your name."},
    ]
    assert "user_message" not in captured_payload
    assert "assistant_reply" not in captured_payload
    assert "recent_messages" not in captured_payload


def test_memory_capture_ignores_summary_updates(monkeypatch) -> None:
    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_json(self, system_prompt, payload):  # noqa: ANN001
        assert "Long-term user summary" in payload["existing_memories"]
        return {
            "memories": [],
            "updated_summary": "The user prefers concise replies and is testing a multi-turn workflow.",
        }

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_json", fake_generate_json)

    with _test_session() as db:
        db.add(
            MemoryRecord(
                tenant_id="tenant_demo",
                user_id="user_demo",
                username="user_demo",
                session_id="old_session",
                kind="summary",
                content="Long-term user summary\n- Current request: Buy a product. Last result: Order number issued.",
                importance=0.8,
                metadata_json={"turn_count": 3},
            )
        )
        db.commit()

        MemoryService(db).capture_turn(
            ChatTurnRequest(tenant_id="tenant_demo", user_id="user_demo", message="One"),
            ChatSession(id="session_test", tenant_id="tenant_demo", user_id="user_demo"),
            StepAgentResult(),
            None,
            ModelConfig(tenant_id="tenant_demo", name="demo", api_key_encrypted="", model="demo"),
            [
                {"role": "user", "content": "One"},
                {"role": "assistant", "content": "Created an order for you."},
            ],
        )
        db.commit()

        rows = list(db.exec(select(MemoryRecord).where(MemoryRecord.kind == "summary")).all())

    assert len(rows) == 1
    assert rows[0].content == "Long-term user summary\n- Current request: Buy a product. Last result: Order number issued."
    assert rows[0].metadata_json["turn_count"] == 3


def test_memory_job_reads_canonical_history_through_its_own_turn() -> None:
    with _test_session() as db:
        db.add_all(
            [
                Message(
                    id="msg_user_1",
                    tenant_id="tenant_demo",
                    session_id="session_test",
                    role="user",
                    content="I am 32 years old",
                ),
                Message(
                    id="msg_assistant_1",
                    tenant_id="tenant_demo",
                    session_id="session_test",
                    role="assistant",
                    content="Recorded",
                    metadata_json={"turn_id": "msg_user_1"},
                ),
                Message(
                    id="msg_user_2",
                    tenant_id="tenant_demo",
                    session_id="session_test",
                    role="user",
                    content="It’s a later round",
                ),
                Message(
                    id="msg_assistant_2",
                    tenant_id="tenant_demo",
                    session_id="session_test",
                    role="assistant",
                    content="A round of responses later",
                    metadata_json={"turn_id": "msg_user_2"},
                ),
            ]
        )
        db.commit()

        messages = _conversation_messages_for_turn(
            db, "tenant_demo", "session_test", "msg_user_1"
        )

    assert messages == [
        {"role": "user", "content": "I am 32 years old"},
        {"role": "assistant", "content": "Recorded"},
    ]


def test_memory_recall_excludes_summary_history() -> None:
    with _test_session() as db:
        db.add(
            MemoryRecord(
                tenant_id="tenant_demo",
                user_id="user_demo",
                username="user_demo",
                session_id="old_session",
                kind="summary",
                content="The user is testing purchase and after-sales workflows.",
                importance=0.9,
            )
        )
        db.add(
            MemoryRecord(
                tenant_id="tenant_demo",
                user_id="user_demo",
                username="user_demo",
                session_id="old_session",
                kind="preference",
                content="User preference for a simple response to customer service.",
                importance=0.85,
                metadata_json={"key": "communication_style"},
            )
        )
        db.commit()

        rows = MemoryService(db).recall("tenant_demo", "user_demo", "Client service response")

    assert [row.kind for row in rows] == ["preference"]
    assert rows[0].content == "User preference for a simple response to customer service."


def test_context_memories_returns_all_supported_memories_without_model_selection() -> None:
    with _test_session() as db:
        for index, kind in enumerate(["profile", "preference", "fact"]):
            db.add(
                MemoryRecord(
                    tenant_id="tenant_demo",
                    user_id="user_demo",
                    username="user_demo",
                    session_id="old_session",
                    kind=kind,
                    content=f"memory-{index}",
                    importance=0.5,
                )
            )
        db.add(
            MemoryRecord(
                tenant_id="tenant_demo",
                user_id="user_demo",
                username="user_demo",
                session_id="old_session",
                kind="summary",
                content="Exclude this memory from routing",
                importance=0.9,
            )
        )
        db.commit()

        rows = MemoryService(db).context_memories("tenant_demo", "user_demo")

    assert {row.content for row in rows} == {"memory-0", "memory-1", "memory-2"}


def test_memory_rows_for_read_deduplicates_by_structured_key_without_text_filtering() -> None:
    rows = [
        MemoryRecord(
            tenant_id="tenant_demo",
            user_id="user_demo",
            kind="profile",
            content="hm",
            metadata_json={"source": "profile_extractor", "key": "preferred_name"},
        ),
        MemoryRecord(
            tenant_id="tenant_demo",
            user_id="user_demo",
            kind="profile",
            content="another value",
            metadata_json={"source": "profile_extractor", "key": "preferred_name"},
        ),
        MemoryRecord(
            tenant_id="tenant_demo",
            user_id="user_demo",
            kind="summary",
            content="Long-term user summary\n- Current request: Buy a product. Last result: Order number issued.",
            metadata_json={"turn_count": 3},
        ),
    ]

    visible = memory_rows_for_read(rows)

    assert [row.content for row in visible] == [
        "hm",
        "Long-term user summary\n- Current request: Buy a product. Last result: Order number issued.",
    ]


def test_clear_my_memories_scopes_to_current_user_and_agent() -> None:
    with _test_session() as db:
        user = User(
            id="user_demo",
            tenant_id="tenant_demo",
            username="user_demo",
            password_hash="hash",
        )
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(user)
        db.add(AgentProfile(
            id="agent_a", tenant_id="tenant_demo", name="Customer support",
            metadata_json={"owner_user_id": user.id},
        ))
        db.add(ChatSession(id="session_agent_a", tenant_id="tenant_demo", user_id="user_demo", agent_id="agent_a"))
        db.add_all(
            [
                MemoryRecord(
                    tenant_id="tenant_demo",
                    user_id="user_demo",
                    username="user_demo",
                    session_id="session_direct",
                    kind="profile",
                    content="A memory explicitly assigned to the employee",
                    metadata_json={"agent_id": "agent_a"},
                ),
                MemoryRecord(
                    tenant_id="tenant_demo",
                    user_id="user_demo",
                    username="user_demo",
                    session_id="session_agent_a",
                    kind="preference",
                    content="A memory linked through the employee’s session",
                ),
                MemoryRecord(
                    tenant_id="tenant_demo",
                    user_id="user_demo",
                    username="user_demo",
                    session_id="session_other_agent",
                    kind="fact",
                    content="Current user’s other employee memory",
                    metadata_json={"agent_id": "agent_b"},
                ),
                MemoryRecord(
                    tenant_id="tenant_demo",
                    user_id="other_user",
                    username="other_user",
                    session_id="session_agent_a",
                    kind="profile",
                    content="Other user and employee memory",
                    metadata_json={"agent_id": "agent_a"},
                ),
                MemoryRecord(
                    tenant_id="tenant_demo",
                    user_id="user_demo",
                    username="user_demo",
                    session_id="session_agent_a",
                    kind="conversation",
                    content="Original conversation record is not cleared",
                    metadata_json={"agent_id": "agent_a"},
                ),
            ]
        )
        db.commit()

        result = clear_my_memories("tenant_demo", "agent_a", user, db)
        remaining = list(db.exec(select(MemoryRecord)).all())

    assert result == {"deleted": 2}
    assert sorted(row.content for row in remaining) == [
        "Current user’s other employee memory",
        "Original conversation record is not cleared",
        "Other user and employee memory",
    ]


def test_list_memories_for_gallery_agent_only_returns_current_user_for_non_creator() -> None:
    with _test_session() as db:
        owner = User(id="owner_user", tenant_id="tenant_demo", username="owner", password_hash="hash")
        viewer = User(id="viewer_user", tenant_id="tenant_demo", username="viewer", password_hash="hash")
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(owner)
        db.add(viewer)
        db.add(
            AgentProfile(
                id="agent_gallery",
                tenant_id="tenant_demo",
                name="Zebra staff",
                status="active",
                metadata_json={
                    "owner_user_id": owner.id,
                    "owner_username": owner.username,
                    "published_to_gallery": True,
                },
            )
        )
        db.add_all(
            [
                MemoryRecord(
                    tenant_id="tenant_demo",
                    user_id=viewer.id,
                    username=viewer.username,
                    kind="profile",
                    content="Current Visitor’s Memory",
                    metadata_json={"agent_id": "agent_gallery"},
                ),
                MemoryRecord(
                    tenant_id="tenant_demo",
                    user_id="other_user",
                    username="other",
                    kind="profile",
                    content="Other user privacy memory",
                    metadata_json={"agent_id": "agent_gallery"},
                ),
            ]
        )
        db.commit()

        result = list_memories(
            tenant_id="tenant_demo",
            agent_id="agent_gallery",
            user_id=None,
            username=None,
            q=None,
            limit=100,
            current_user=viewer,
            db=db,
        )

    assert [row["content"] for row in result] == ["Current Visitor’s Memory"]


def test_list_memories_non_creator_cannot_filter_into_other_user_memories() -> None:
    with _test_session() as db:
        owner = User(id="owner_user", tenant_id="tenant_demo", username="owner", password_hash="hash")
        viewer = User(id="viewer_user", tenant_id="tenant_demo", username="viewer", password_hash="hash")
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(owner)
        db.add(viewer)
        db.add(
            AgentProfile(
                id="agent_gallery",
                tenant_id="tenant_demo",
                name="Zebra staff",
                status="active",
                metadata_json={"owner_user_id": owner.id, "owner_username": owner.username},
            )
        )
        db.add(
            MemoryRecord(
                tenant_id="tenant_demo",
                user_id="other_user",
                username="other",
                kind="profile",
                content="Other user privacy memory",
                metadata_json={"agent_id": "agent_gallery"},
            )
        )
        db.commit()

        result = list_memories(
            tenant_id="tenant_demo",
            agent_id="agent_gallery",
            user_id="other_user",
            username=None,
            q=None,
            limit=100,
            current_user=viewer,
            db=db,
        )

    assert result == []


def test_list_memories_agent_creator_can_view_all_users_for_owned_agent() -> None:
    with _test_session() as db:
        owner = User(id="owner_user", tenant_id="tenant_demo", username="owner", password_hash="hash")
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(owner)
        db.add(
            AgentProfile(
                id="agent_owned",
                tenant_id="tenant_demo",
                name="Employee owned by the creator",
                status="active",
                metadata_json={"owner_user_id": owner.id, "owner_username": owner.username},
            )
        )
        db.add_all(
            [
                MemoryRecord(
                    tenant_id="tenant_demo",
                    user_id=owner.id,
                    username=owner.username,
                    kind="profile",
                    content="The creator’s own memory",
                    metadata_json={"agent_id": "agent_owned"},
                ),
                MemoryRecord(
                    tenant_id="tenant_demo",
                    user_id="other_user",
                    username="other",
                    kind="profile",
                    content="Another user’s memory for this employee",
                    metadata_json={"agent_id": "agent_owned"},
                ),
            ]
        )
        db.commit()

        result = list_memories(
            tenant_id="tenant_demo",
            agent_id="agent_owned",
            user_id=None,
            username=None,
            q=None,
            limit=100,
            current_user=owner,
            db=db,
        )

    assert sorted(row["content"] for row in result) == [
        "Another user’s memory for this employee",
        "The creator’s own memory",
    ]


def _test_session() -> Session:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    return Session(engine)


def test_memory_authorize_passes_request_staff_to_identity_source(monkeypatch) -> None:
    """The identity source requires the tenant, employee and actor. Missing employee context can
    turn a valid request into a permission error.
    """
    from contextlib import nullcontext
    from types import SimpleNamespace

    from staffdeck_harness.contracts.memory import MemoryCall
    from staffdeck_harness.contracts.security import SecurityContext
    from staffdeck_harness.memory import ProviderMemoryFacade

    seen = {}

    class FakeIdentitySource:
        def resolve(self, context, identity_port):  # noqa: ANN001
            seen["context"] = context
            return SecurityContext("user_demo", "tenant_demo", actor_user_id="user_demo")

    monkeypatch.setattr(
        "staffdeck_harness.composition.sources.resolve_source", lambda registry, slot, db: FakeIdentitySource()
    )
    monkeypatch.setattr(
        "staffdeck_harness.security.profile.Guard.require", lambda self, ctx, operation, resource: None
    )
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(User(id="user_demo", tenant_id="tenant_demo", username="demo", password_hash="hash"))
        db.commit()
        facade = ProviderMemoryFacade(db, SimpleNamespace(invoke=lambda ctx, req: []), registry=SimpleNamespace(work_lease=nullcontext))

        facade.call(MemoryCall("list", "tenant_demo", "user_demo", "agent_demo"), actor_id="user_demo", local=lambda: [])

    assert (seen["context"].tenant_id, seen["context"].staff_id, seen["context"].user_id) == (
        "tenant_demo", "agent_demo", "user_demo")
