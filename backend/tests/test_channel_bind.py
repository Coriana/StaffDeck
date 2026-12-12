import threading
from datetime import timedelta

import pytest
from sqlalchemy import text as sa_text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import app.channels.service_intake as intake_module
import app.core.agent_loop as agent_loop_module
from app.api.auth import list_users
from app.api.channels import create_bind_code
from app.channels.service_identity import channel_username, resolve_or_provision_user
from app.channels.service_intake import process_inbound
from app.channels.service_routing import parse_command
from app.db.models import (
    ChannelBindCode,
    ChannelBinding,
    ChannelDelivery,
    ChannelIdentity,
    ChatSession,
    MemoryRecord,
    Tenant,
    User,
    utc_now,
)


def _test_engine():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    return engine


def _p2p_message(event_id: str, text: str) -> dict:
    return {
        "message_id": event_id,
        "from_user_id": "user_ab12cd34@im.wechat",
        "to_user_id": "bot_1@im.bot",
        "client_id": f"wx-{event_id}",
        "session_id": "user_ab12cd34@im.wechat#bot_1@im.bot",
        "message_type": 1,
        "message_state": 2,
        "context_token": f"ctx_{event_id}",
        "item_list": [{"type": 1, "text_item": {"text": text}}],
    }


def _group_message(event_id: str, text: str) -> dict:
    msg = _p2p_message(event_id, text)
    msg["group_id"] = "room_123456"
    msg["session_id"] = "room_123456"
    return msg


def _seed_binding(engine) -> str:
    with Session(engine) as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        binding = ChannelBinding(
            tenant_id="tenant_demo",
            agent_id="agent_1",
            channel="wechat",
            status="active",
            config_json={"ilink_bot_id": "bot_1@im.bot"},
        )
        db.add(binding)
        db.commit()
        return binding.id


def _load_binding(engine, binding_id: str) -> ChannelBinding:
    with Session(engine) as db:
        binding = db.get(ChannelBinding, binding_id)
        db.expunge(binding)
        return binding


def _seed_web_user(engine, user_id: str = "user_web", username: str = "zhangsan") -> None:
    with Session(engine) as db:
        db.add(
            User(
                id=user_id,
                tenant_id="tenant_demo",
                username=username,
                display_name="Sam Lee",
                password_hash="x",
            )
        )
        db.commit()


def _seed_lazy_history(engine, lazy: User) -> None:
    """Seed an automatically created account with a chat and memory. Its group chat must stay put.
    """
    with Session(engine) as db:
        db.add(
            ChatSession(
                id="s_p2p",
                tenant_id="tenant_demo",
                user_id=lazy.id,
                agent_id="agent_1",
                channel="wechat",
                external_conv_id="wechat_p2p_user_ab12cd34@im.wechat",
            )
        )
        db.add(
            ChatSession(
                id="s_group",
                tenant_id="tenant_demo",
                user_id="u_group_account",
                agent_id="agent_1",
                channel="wechat",
                external_conv_id="wechat_group_room_1",
            )
        )
        db.add(
            MemoryRecord(
                id="mem_1",
                tenant_id="tenant_demo",
                user_id=lazy.id,
                username=lazy.username,
                session_id="s_p2p",
                content="User preference for window seats",
            )
        )
        db.commit()


def _make_lazy_account(engine) -> User:
    with Session(engine) as db:
        lazy = User(
            id="user_lazy",
            tenant_id="tenant_demo",
            username=channel_username("tenant_demo", "wechat", "user_ab12cd34@im.wechat"),
            display_name="WeChat user ab12cd34",
            role="member",
            source="wechat",
            password_hash="x",
        )
        db.add(lazy)
        db.add(
            ChannelIdentity(
                tenant_id="tenant_demo",
                channel="wechat",
                external_user_id="user_ab12cd34@im.wechat",
                staffdeck_user_id=lazy.id,
                display_name=lazy.display_name,
            )
        )
        db.commit()
        db.refresh(lazy)
        db.expunge(lazy)
        return lazy


class RecordingAgentLoop:
    calls: list = []

    def __init__(self, db, *, event_sink=None):
        self.db = db

    def handle_turn(self, request):
        type(self).calls.append(request)
        self.db.commit()


@pytest.fixture(autouse=True)
def _fake_agent_loop(monkeypatch):
    RecordingAgentLoop.calls = []
    intake_module._bind_failures.clear()
    monkeypatch.setattr(agent_loop_module, "AgentLoop", RecordingAgentLoop)
    monkeypatch.setattr(intake_module, "_send_wechat_typing", lambda *args, **kwargs: None)
    yield
    intake_module._bind_failures.clear()


# ---------- Command parsing ----------


def test_parse_bind_commands() -> None:
    cmd = parse_command("/bind 123456")
    assert cmd.kind == "bind" and cmd.query == "123456"
    alias = parse_command("/BIND 654321")
    assert alias.kind == "bind" and alias.query == "654321"
    assert parse_command("/unbind").kind == "unbind"
    assert parse_command("/unbind").kind == "unbind"
    empty = parse_command("/bind")
    assert empty.kind == "bind" and empty.query == ""


# ---------- Migrating and backfilling the source column ----------


def test_user_source_backfill_marks_wechat_accounts(monkeypatch, tmp_path) -> None:
    from sqlalchemy import text as sa_text

    from app.db import database

    db_path = tmp_path / "source.db"
    engine = create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        conn.execute(
            sa_text(
                """
                CREATE TABLE users (
                    id VARCHAR PRIMARY KEY,
                    tenant_id VARCHAR,
                    username VARCHAR,
                    display_name VARCHAR,
                    role VARCHAR NOT NULL DEFAULT 'member',
                    password_hash VARCHAR NOT NULL,
                    created_at DATETIME,
                    updated_at DATETIME
                )
                """
            )
        )
        conn.execute(
            sa_text(
                "INSERT INTO users (id, tenant_id, username, password_hash) VALUES "
                "('u1', 't', 'admin', 'x'), "
                "('u2', 't', 'wechat_user_ab12cd34@im.wechat', 'x'), "
                "('u3', 't', 'wechat_group_room_1', 'x')"
            )
        )

    monkeypatch.setattr(database, "database_url", f"sqlite:///{db_path}")
    monkeypatch.setattr(database, "engine", engine)

    database._migrate_sqlite_skill_schema()
    with engine.begin() as conn:
        rows = dict(
            conn.execute(sa_text("SELECT id, source FROM users")).all()
        )
        assert rows == {"u1": "web", "u2": "wechat", "u3": "wechat"}

        # Running the migration again must preserve the backfilled value.
        conn.execute(sa_text("UPDATE users SET source = 'web' WHERE id = 'u2'"))
    database._migrate_sqlite_skill_schema()
    with engine.begin() as conn:
        assert conn.execute(sa_text("SELECT source FROM users WHERE id = 'u2'")).scalar_one() == "web"
        applied = conn.execute(
            sa_text("SELECT id FROM app_data_migrations WHERE id = :id"),
            {"id": database._USER_SOURCE_BACKFILL_MIGRATION_ID},
        ).first()
        assert applied is not None


def test_list_users_hides_channel_accounts_by_default() -> None:
    engine = _test_engine()
    with Session(engine) as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        admin = User(
            id="admin_user",
            tenant_id="tenant_demo",
            username="admin",
            role="admin",
            password_hash="x",
        )
        db.add(admin)
        member = User(
            id="u_web",
            tenant_id="tenant_demo",
            username="zhangsan",
            password_hash="x",
        )
        db.add(member)
        db.add(
            User(
                id="u_lazy",
                tenant_id="tenant_demo",
                username=channel_username("tenant_demo", "wechat", "user_ab12cd34@im.wechat"),
                source="wechat",
                password_hash="x",
            )
        )
        db.add(
            ChannelIdentity(
                tenant_id="tenant_demo",
                channel="feishu",
                external_account_scope="app_1",
                external_user_id="ou_member",
                staffdeck_user_id=member.id,
                display_name="Sam Lee",
            )
        )
        db.add(
            ChannelIdentity(
                tenant_id="tenant_demo",
                channel="feishu",
                external_account_scope="app_1",
                external_user_id="group:chat_1",
                staffdeck_user_id=member.id,
                display_name="Test group",
            )
        )
        db.commit()

        default_rows = list_users("tenant_demo", include_channel=False, current_user=admin, db=db)
        assert {row.username for row in default_rows} == {"admin", "zhangsan"}
        assert all(row.source == "web" for row in default_rows)

        all_rows = list_users("tenant_demo", include_channel=True, current_user=admin, db=db)
        assert {row.username for row in all_rows} == {
            "admin",
            "zhangsan",
            channel_username("tenant_demo", "wechat", "user_ab12cd34@im.wechat"),
        }
        lazy_row = next(row for row in all_rows if row.id == "u_lazy")
        assert lazy_row.source == "wechat"

        member_rows = list_users(
            "tenant_demo", include_channel=True, current_user=member, db=db
        )
        assert {row.id for row in member_rows} == {"admin_user", "u_web"}
        member_read = next(row for row in member_rows if row.id == member.id)
        assert [identity.external_user_id for identity in member_read.channel_identities or []] == [
            "ou_member"
        ]


# ---------- Generating link codes ----------


def test_create_bind_code_invalidates_stale_codes() -> None:
    engine = _test_engine()
    with Session(engine) as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        owner = User(id="user_web", tenant_id="tenant_demo", username="zhangsan", display_name="Sam Lee", password_hash="x")
        db.add(owner)
        db.commit()

        first = create_bind_code(tenant_id="tenant_demo", current_user=owner, db=db)
        assert first.code.isdigit() and len(first.code) == 6

        second = create_bind_code(tenant_id="tenant_demo", current_user=owner, db=db)
        assert second.code.isdigit() and len(second.code) == 6

        codes = db.exec(
            select(ChannelBindCode).where(ChannelBindCode.user_id == owner.id)
        ).all()
        assert len(codes) == 1
        assert codes[0].code == second.code
        assert codes[0].code != first.code
        assert codes[0].expires_at > utc_now()


def test_bind_code_generation_retries_tenant_code_collision(monkeypatch) -> None:
    import app.api.channels as channels_api

    engine = _test_engine()
    with Session(engine) as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        first_user = User(
            id="user_first", tenant_id="tenant_demo", username="first", password_hash="x"
        )
        second_user = User(
            id="user_second", tenant_id="tenant_demo", username="second", password_hash="x"
        )
        db.add(first_user)
        db.add(second_user)
        db.commit()
        values = iter([0, 0, 1])
        monkeypatch.setattr(channels_api.secrets, "randbelow", lambda _limit: next(values))

        first = create_bind_code(tenant_id="tenant_demo", current_user=first_user, db=db)
        second = create_bind_code(tenant_id="tenant_demo", current_user=second_user, db=db)

        assert first.code == "100000"
        assert second.code == "100001"
        assert len(db.exec(select(ChannelBindCode)).all()) == 2


def test_bind_code_is_claimed_once_under_concurrency(tmp_path) -> None:
    db_path = tmp_path / "bind-code.db"
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    SQLModel.metadata.create_all(engine)
    binding_id = _seed_binding(engine)
    _seed_web_user(engine)
    with Session(engine) as db:
        db.add(
            ChannelBindCode(
                tenant_id="tenant_demo",
                user_id="user_web",
                code="123456",
                expires_at=utc_now() + timedelta(minutes=10),
            )
        )
        db.commit()
    binding = _load_binding(engine, binding_id)
    gate = threading.Barrier(2)
    errors: list[Exception] = []

    def bind(external_id: str, event_id: str) -> None:
        message = _p2p_message(event_id, "/bind 123456")
        message["from_user_id"] = external_id
        message["session_id"] = f"{external_id}#bot_1@im.bot"
        try:
            gate.wait(timeout=5.0)
            process_inbound(binding, message, db_engine=engine)
        except Exception as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=bind, args=("wx_user_a", "evt_bind_a")),
        threading.Thread(target=bind, args=("wx_user_b", "evt_bind_b")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10.0)

    assert errors == []
    assert all(not thread.is_alive() for thread in threads)
    with Session(engine) as db:
        record = db.exec(select(ChannelBindCode)).one()
        assert record.used_at is not None
        identities = db.exec(
            select(ChannelIdentity).where(ChannelIdentity.staffdeck_user_id == "user_web")
        ).all()
        assert len(identities) == 1
        notices = db.exec(select(ChannelDelivery).where(ChannelDelivery.kind == "notice")).all()
        assert len(notices) == 2
        assert sum("Linked" in row.text for row in notices) == 1
        assert sum("Invalid or expired" in row.text for row in notices) == 1


def test_stale_submitted_code_cannot_claim_rotated_row(tmp_path) -> None:
    from app.channels.service_intake import _claim_bind_code

    db_path = tmp_path / "rotated-code.db"
    engine = create_engine(f"sqlite:///{db_path}")
    SQLModel.metadata.create_all(engine)
    binding_id = _seed_binding(engine)
    with Session(engine) as db:
        record = ChannelBindCode(
            tenant_id="tenant_demo",
            user_id="user_web",
            code="111111",
            expires_at=utc_now() + timedelta(minutes=10),
        )
        db.add(record)
        db.commit()
        record_id = record.id
    stale_record = ChannelBindCode(
        id=record_id,
        tenant_id="tenant_demo",
        user_id="user_web",
        code="111111",
        expires_at=utc_now() + timedelta(minutes=10),
    )
    with Session(engine) as db:
        current = db.get(ChannelBindCode, record_id)
        current.code = "222222"
        db.add(current)
        db.commit()
    with Session(engine) as db:
        binding = db.get(ChannelBinding, binding_id)
        assert _claim_bind_code(db, binding, stale_record, "111111", utc_now()) is False
        db.rollback()
        current = db.get(ChannelBindCode, record_id)
        assert current.code == "222222"
        assert current.used_at is None


def test_bind_code_migration_removes_ambiguous_legacy_rows(monkeypatch, tmp_path) -> None:
    from app.db import database

    db_path = tmp_path / "bind-code-legacy.db"
    engine = create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        conn.execute(
            sa_text(
                """
                CREATE TABLE channel_bind_codes (
                    id VARCHAR PRIMARY KEY,
                    tenant_id VARCHAR,
                    user_id VARCHAR,
                    code VARCHAR,
                    expires_at DATETIME,
                    used_at DATETIME,
                    created_at DATETIME
                )
                """
            )
        )
        conn.execute(
            sa_text(
                "INSERT INTO channel_bind_codes VALUES "
                "('a', 'tenant_demo', 'u1', '111111', datetime('now','+10 minute'), NULL, '2026-01-01'),"
                "('b', 'tenant_demo', 'u2', '111111', datetime('now','+10 minute'), NULL, '2026-01-02'),"
                "('c', 'tenant_demo', 'u3', '222222', datetime('now','+10 minute'), NULL, '2026-01-01'),"
                "('d', 'tenant_demo', 'u3', '333333', datetime('now','+10 minute'), NULL, '2026-01-02'),"
                "('e', 'tenant_demo', 'u4', '444444', datetime('now','-1 minute'), NULL, '2026-01-01')"
            )
        )
    monkeypatch.setattr(database, "database_url", f"sqlite:///{db_path}")
    monkeypatch.setattr(database, "engine", engine)

    database._migrate_sqlite_skill_schema()

    with engine.begin() as conn:
        rows = conn.execute(
            sa_text("SELECT user_id, code FROM channel_bind_codes ORDER BY user_id")
        ).all()
        assert rows == [("u3", "333333")]
        with pytest.raises(IntegrityError):
            conn.execute(
                sa_text(
                    "INSERT INTO channel_bind_codes VALUES "
                    "('f', 'tenant_demo', 'u5', '333333', datetime('now','+10 minute'), NULL, '2026-01-03')"
                )
            )


# ---------- Linking an account with /bind ----------


def _issue_code(engine, user_id: str = "user_web", code: str = "123456", *, expired: bool = False) -> None:
    with Session(engine) as db:
        db.add(
            ChannelBindCode(
                tenant_id="tenant_demo",
                user_id=user_id,
                code=code,
                expires_at=utc_now() + timedelta(minutes=-1 if expired else 10),
            )
        )
        db.commit()


def _notice_texts(engine) -> list[str]:
    with Session(engine) as db:
        rows = db.exec(
            select(ChannelDelivery).where(ChannelDelivery.kind == "notice")
        ).all()
        return [row.text for row in rows]


def test_bind_success_migrates_history_and_marks_code_used() -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine)
    _seed_web_user(engine)
    lazy = _make_lazy_account(engine)
    _seed_lazy_history(engine, lazy)
    _issue_code(engine)
    binding = _load_binding(engine, binding_id)

    assert process_inbound(binding, _p2p_message("evt_b1", "/bind 123456"), db_engine=engine) is False

    notices = _notice_texts(engine)
    assert any(
        "Linked WeChat to “Sam Lee”. Chat history and memory are now shared with StaffDeck." == text
        for text in notices
    )

    with Session(engine) as db:
        identity = db.exec(select(ChannelIdentity)).one()
        assert identity.staffdeck_user_id == "user_web"
        # Replace the temporary display name with the code owner's account name.
        assert identity.display_name == "Sam Lee"
        assert db.get(ChatSession, "s_p2p").user_id == "user_web"
        memory = db.get(MemoryRecord, "mem_1")
        assert memory.user_id == "user_web"
        assert memory.username == "zhangsan"
        # Group conversations remain with the group account.
        assert db.get(ChatSession, "s_group").user_id == "u_group_account"
        record = db.exec(select(ChannelBindCode)).one()
        assert record.used_at is not None

    # After linking, the identity resolves to the code owner's account.
    with Session(engine) as db:
        user = resolve_or_provision_user(db, "tenant_demo", "wechat", "user_ab12cd34@im.wechat", None)
        assert user.id == "user_web"

    # The next message belongs to the linked account.
    binding = _load_binding(engine, binding_id)
    assert process_inbound(binding, _p2p_message("evt_b2", "Hello"), db_engine=engine) is True
    assert RecordingAgentLoop.calls[-1].user_id == "user_web"


def test_bind_with_wrong_or_expired_code() -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine)
    _seed_web_user(engine)
    _issue_code(engine, code="123456", expired=True)
    binding = _load_binding(engine, binding_id)

    assert process_inbound(binding, _p2p_message("evt_b3", "/bind 999999"), db_engine=engine) is False
    assert process_inbound(binding, _p2p_message("evt_b4", "/bind 123456"), db_engine=engine) is False

    notices = _notice_texts(engine)
    assert len(notices) == 2
    assert all("Invalid or expired" in text for text in notices)
    with Session(engine) as db:
        assert db.exec(select(ChannelIdentity)).all() == []


def test_bind_rejected_when_identity_bound_to_other_web_account() -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine)
    _seed_web_user(engine, user_id="user_web", username="zhangsan")
    _seed_web_user(engine, user_id="user_web2", username="lisi")
    # This WeChat identity is already linked to Li Si.
    with Session(engine) as db:
        db.add(
            ChannelIdentity(
                tenant_id="tenant_demo",
                channel="wechat",
                external_user_id="user_ab12cd34@im.wechat",
                staffdeck_user_id="user_web2",
                display_name="Kim Patel",
            )
        )
        db.commit()
    _issue_code(engine, user_id="user_web", code="123456")
    binding = _load_binding(engine, binding_id)

    assert process_inbound(binding, _p2p_message("evt_b5", "/bind 123456"), db_engine=engine) is False

    notices = _notice_texts(engine)
    assert any("Linked" in text and "/unbind" in text for text in notices)
    with Session(engine) as db:
        identity = db.exec(select(ChannelIdentity)).one()
        assert identity.staffdeck_user_id == "user_web2"
        record = db.exec(select(ChannelBindCode)).one()
        assert record.used_at is None


def test_bind_command_not_supported_in_group() -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine)
    binding = _load_binding(engine, binding_id)

    assert process_inbound(binding, _group_message("evt_b6", "/bind 123456"), db_engine=engine) is False
    notices = _notice_texts(engine)
    assert any("Direct message" in text for text in notices)


# ---------- /unbind ----------


def test_unbind_moves_history_back_to_lazy_account() -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine)
    _seed_web_user(engine)
    lazy = _make_lazy_account(engine)
    _seed_lazy_history(engine, lazy)
    _issue_code(engine)
    binding = _load_binding(engine, binding_id)

    assert process_inbound(binding, _p2p_message("evt_u1", "/bind 123456"), db_engine=engine) is False
    assert process_inbound(binding, _p2p_message("evt_u2", "/unbind"), db_engine=engine) is False

    notices = _notice_texts(engine)
    assert any("Unlinked" in text and "“Sam Lee”" in text for text in notices)

    with Session(engine) as db:
        identity = db.exec(select(ChannelIdentity)).one()
        assert identity.staffdeck_user_id == "user_lazy"
        # Restore the automatically created account's display name when unlinking.
        assert identity.display_name == "WeChat user ab12cd34"
        assert db.get(ChatSession, "s_p2p").user_id == "user_lazy"
        memory = db.get(MemoryRecord, "mem_1")
        assert memory.user_id == "user_lazy"
        assert memory.username == channel_username("tenant_demo", "wechat", "user_ab12cd34@im.wechat")

    # The identity now resolves to its original channel account.
    with Session(engine) as db:
        user = resolve_or_provision_user(db, "tenant_demo", "wechat", "user_ab12cd34@im.wechat", None)
        assert user.id == "user_lazy"


def test_unbind_creates_lazy_account_when_missing() -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine)
    _seed_web_user(engine)
    # The identity was linked directly to a web account without an auto-created account.
    with Session(engine) as db:
        db.add(
            ChannelIdentity(
                tenant_id="tenant_demo",
                channel="wechat",
                external_user_id="user_ab12cd34@im.wechat",
                staffdeck_user_id="user_web",
                display_name="Sam Lee",
            )
        )
        db.commit()
    binding = _load_binding(engine, binding_id)

    assert process_inbound(binding, _p2p_message("evt_u3", "/unbind"), db_engine=engine) is False

    with Session(engine) as db:
        lazy = db.exec(
            select(User).where(
                User.username == channel_username("tenant_demo", "wechat", "user_ab12cd34@im.wechat")
            )
        ).one()
        assert lazy.source == "wechat"
        identity = db.exec(select(ChannelIdentity)).one()
        assert identity.staffdeck_user_id == lazy.id


def test_unbind_without_binding_is_noop() -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine)
    lazy = _make_lazy_account(engine)
    _ = lazy
    binding = _load_binding(engine, binding_id)

    assert process_inbound(binding, _p2p_message("evt_u4", "/unbind"), db_engine=engine) is False
    notices = _notice_texts(engine)
    assert any("Not bound" in text for text in notices)


# ---------- Listing and unlinking identities from the web console ----------


def _make_api_client(engine):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import app.api.channels as channels_api
    from app.db import get_session

    app = FastAPI()
    app.include_router(channels_api.router)

    def override_get_session():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override_get_session
    return TestClient(app)


def _auth(user: User) -> dict[str, str]:
    from app.security.auth import create_access_token

    return {"Authorization": f"Bearer {create_access_token(user)}"}


def _seed_web_users(engine) -> dict[str, User]:
    with Session(engine) as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        web = User(id="user_web", tenant_id="tenant_demo", username="zhangsan", display_name="Sam Lee", password_hash="x")
        other = User(id="user_other", tenant_id="tenant_demo", username="lisi", display_name="Kim Patel", password_hash="x")
        db.add(web)
        db.add(other)
        db.commit()
        for user in (web, other):
            db.refresh(user)
            db.expunge(user)
        return {"web": web, "other": other}


def _seed_bound_state(engine) -> None:
    """A linked WeChat identity, its direct chats and its memory belong to the web account."""
    with Session(engine) as db:
        db.add(
            User(
                id="user_lazy",
                tenant_id="tenant_demo",
                username=channel_username("tenant_demo", "wechat", "user_ab12cd34@im.wechat"),
                display_name="WeChat user ab12cd34",
                source="wechat",
                password_hash="x",
            )
        )
        db.add(
            ChannelIdentity(
                tenant_id="tenant_demo",
                channel="wechat",
                external_user_id="user_ab12cd34@im.wechat",
                staffdeck_user_id="user_web",
                display_name="Sam Lee",
            )
        )
        db.add(
            ChatSession(
                id="s_p2p",
                tenant_id="tenant_demo",
                user_id="user_web",
                agent_id="agent_1",
                channel="wechat",
                external_conv_id="wechat_p2p_user_ab12cd34@im.wechat",
            )
        )
        db.add(
            MemoryRecord(
                id="mem_1",
                tenant_id="tenant_demo",
                user_id="user_web",
                username="zhangsan",
                session_id="s_p2p",
                content="User preference for window seats",
            )
        )
        db.commit()


def test_my_identity_bindings_query() -> None:
    engine = _test_engine()
    users = _seed_web_users(engine)
    _seed_bound_state(engine)
    client = _make_api_client(engine)

    bound = client.get(
        "/api/enterprise/channels/my-identity-bindings?tenant_id=tenant_demo",
        headers=_auth(users["web"]),
    )
    assert bound.status_code == 200
    rows = bound.json()
    assert len(rows) == 1
    assert rows[0]["channel"] == "wechat"
    assert rows[0]["external_user_id"] == "user_ab12cd34@im.wechat"
    assert rows[0]["display_name"] == "Sam Lee"
    assert rows[0]["bound_at"]

    # Other users cannot see this identity.
    other = client.get(
        "/api/enterprise/channels/my-identity-bindings?tenant_id=tenant_demo",
        headers=_auth(users["other"]),
    )
    assert other.status_code == 200
    assert other.json() == []


def test_my_identity_bindings_empty_when_unbound() -> None:
    engine = _test_engine()
    users = _seed_web_users(engine)
    client = _make_api_client(engine)

    response = client.get(
        "/api/enterprise/channels/my-identity-bindings?tenant_id=tenant_demo",
        headers=_auth(users["web"]),
    )
    assert response.status_code == 200
    assert response.json() == []


def test_delete_my_identity_binding_unbinds_like_command() -> None:
    engine = _test_engine()
    users = _seed_web_users(engine)
    _seed_bound_state(engine)
    client = _make_api_client(engine)

    deleted = client.delete(
        "/api/enterprise/channels/my-identity-bindings/wechat?tenant_id=tenant_demo",
        headers=_auth(users["web"]),
    )
    assert deleted.status_code == 204

    with Session(engine) as db:
        identity = db.exec(select(ChannelIdentity)).one()
        assert identity.staffdeck_user_id == "user_lazy"
        assert db.get(ChatSession, "s_p2p").user_id == "user_lazy"
        memory = db.get(MemoryRecord, "mem_1")
        assert memory.user_id == "user_lazy"
        assert memory.username == channel_username("tenant_demo", "wechat", "user_ab12cd34@im.wechat")

    # Repeating the deletion returns HTTP 404.
    again = client.delete(
        "/api/enterprise/channels/my-identity-bindings/wechat?tenant_id=tenant_demo",
        headers=_auth(users["web"]),
    )
    assert again.status_code == 404


def test_delete_my_identity_binding_404_and_tenant_mismatch() -> None:
    engine = _test_engine()
    users = _seed_web_users(engine)
    client = _make_api_client(engine)

    missing = client.delete(
        "/api/enterprise/channels/my-identity-bindings/wechat?tenant_id=tenant_demo",
        headers=_auth(users["web"]),
    )
    assert missing.status_code == 404

    _seed_bound_state(engine)
    mismatch = client.delete(
        "/api/enterprise/channels/my-identity-bindings/wechat?tenant_id=tenant_other",
        headers=_auth(users["web"]),
    )
    assert mismatch.status_code == 403


# ---------- Linking and unlinking WeCom accounts ----------


def _wecom_p2p_message(event_id: str, text: str) -> dict:
    return {
        "cmd": "aibot_msg_callback",
        "headers": {"req_id": f"req_{event_id}"},
        "body": {
            "msgid": event_id,
            "aibotid": "aib_bot1",
            "chattype": "single",
            "from": {"userid": "zhangsan"},
            "msgtype": "text",
            "text": {"content": text},
        },
    }


def _wecom_group_message(event_id: str, text: str) -> dict:
    msg = _wecom_p2p_message(event_id, text)
    msg["body"]["chatid"] = "wr_room1"
    msg["body"]["chattype"] = "group"
    return msg


def _wecom_inbound(event_id: str, text: str, *, group: bool = False):
    from app.channels.adapters.wecom import normalize_wecom_frame

    frame = _wecom_group_message(event_id, text) if group else _wecom_p2p_message(event_id, text)
    return normalize_wecom_frame(frame)


def _seed_wecom_binding(engine) -> str:
    with Session(engine) as db:
        if not db.get(Tenant, "tenant_demo"):
            db.add(Tenant(id="tenant_demo", name="Demo"))
        binding = ChannelBinding(
            tenant_id="tenant_demo",
            agent_id="agent_1",
            channel="wecom",
            status="active",
            config_json={"bot_id": "aib_bot1"},
        )
        db.add(binding)
        db.commit()
        return binding.id


def _make_wecom_lazy_account(engine) -> User:
    with Session(engine) as db:
        lazy = User(
            id="user_wecom_lazy",
            tenant_id="tenant_demo",
            username=channel_username("tenant_demo", "wecom", "zhangsan", "aib_bot1"),
            display_name="WeCom user zhangsan",
            role="member",
            source="wecom",
            password_hash="x",
        )
        db.add(lazy)
        db.add(
            ChannelIdentity(
                tenant_id="tenant_demo",
                channel="wecom",
                external_account_scope="aib_bot1",
                external_user_id="zhangsan",
                staffdeck_user_id=lazy.id,
                display_name=lazy.display_name,
            )
        )
        db.commit()
        db.refresh(lazy)
        db.expunge(lazy)
        return lazy


def _seed_wecom_lazy_history(engine, lazy: User) -> None:
    with Session(engine) as db:
        db.add(
            ChatSession(
                id="s_wecom_p2p",
                tenant_id="tenant_demo",
                user_id=lazy.id,
                agent_id="agent_1",
                channel="wecom",
                external_conv_id="wecom_aib_bot1_p2p_zhangsan",
            )
        )
        db.add(
            ChatSession(
                id="s_wecom_group",
                tenant_id="tenant_demo",
                user_id="u_wecom_group_account",
                agent_id="agent_1",
                channel="wecom",
                external_conv_id="wecom_group_wr_room1",
            )
        )
        db.add(
            MemoryRecord(
                id="mem_wecom_1",
                tenant_id="tenant_demo",
                user_id=lazy.id,
                username=lazy.username,
                session_id="s_wecom_p2p",
                content="User preference for window seats",
            )
        )
        db.commit()


def test_wecom_bind_success_full_chain() -> None:
    engine = _test_engine()
    binding_id = _seed_wecom_binding(engine)
    _seed_web_user(engine)
    lazy = _make_wecom_lazy_account(engine)
    _seed_wecom_lazy_history(engine, lazy)
    _issue_code(engine)
    binding = _load_binding(engine, binding_id)

    assert process_inbound(binding, _wecom_inbound("evt_wb1", "/bind 123456"), db_engine=engine) is False

    notices = _notice_texts(engine)
    assert any(
        "Linked WeCom to “Sam Lee”. Chat history and memory are now shared with StaffDeck." == text
        for text in notices
    )

    with Session(engine) as db:
        identity = db.exec(select(ChannelIdentity)).one()
        assert identity.staffdeck_user_id == "user_web"
        assert db.get(ChatSession, "s_wecom_p2p").user_id == "user_web"
        memory = db.get(MemoryRecord, "mem_wecom_1")
        assert memory.user_id == "user_web"
        assert memory.username == "zhangsan"
        # Group conversations remain with the group account.
        assert db.get(ChatSession, "s_wecom_group").user_id == "u_wecom_group_account"
        record = db.exec(select(ChannelBindCode)).one()
        assert record.used_at is not None

    # Resolve the identity and route the next message to the code owner.
    with Session(engine) as db:
        user = resolve_or_provision_user(db, "tenant_demo", "wecom", "zhangsan", None, "aib_bot1")
        assert user.id == "user_web"
    binding = _load_binding(engine, binding_id)
    assert process_inbound(binding, _wecom_inbound("evt_wb2", "Hello"), db_engine=engine) is True
    assert RecordingAgentLoop.calls[-1].user_id == "user_web"


def test_wecom_unbind_moves_history_back() -> None:
    engine = _test_engine()
    binding_id = _seed_wecom_binding(engine)
    _seed_web_user(engine)
    lazy = _make_wecom_lazy_account(engine)
    _seed_wecom_lazy_history(engine, lazy)
    _issue_code(engine)
    binding = _load_binding(engine, binding_id)

    assert process_inbound(binding, _wecom_inbound("evt_wb3", "/bind 123456"), db_engine=engine) is False
    assert process_inbound(binding, _wecom_inbound("evt_wb4", "/unbind"), db_engine=engine) is False

    notices = _notice_texts(engine)
    assert any("Unlinked" in text and "“Sam Lee”" in text for text in notices)

    with Session(engine) as db:
        identity = db.exec(select(ChannelIdentity)).one()
        assert identity.staffdeck_user_id == "user_wecom_lazy"
        assert identity.display_name == "WeCom user zhangsan"
        assert db.get(ChatSession, "s_wecom_p2p").user_id == "user_wecom_lazy"
        memory = db.get(MemoryRecord, "mem_wecom_1")
        assert memory.user_id == "user_wecom_lazy"
        assert memory.username == channel_username("tenant_demo", "wecom", "zhangsan", "aib_bot1")

    with Session(engine) as db:
        user = resolve_or_provision_user(db, "tenant_demo", "wecom", "zhangsan", None, "aib_bot1")
        assert user.id == "user_wecom_lazy"


def test_wecom_bind_command_not_supported_in_group() -> None:
    engine = _test_engine()
    binding_id = _seed_wecom_binding(engine)
    binding = _load_binding(engine, binding_id)

    assert process_inbound(binding, _wecom_inbound("evt_wb5", "/bind 123456", group=True), db_engine=engine) is False
    notices = _notice_texts(engine)
    assert any("Direct message" in text for text in notices)


# ---------- Include the WeCom scope when unlinking to avoid a false HTTP 204 ----------


def test_wecom_delete_my_identity_binding_moves_data_back() -> None:
    engine = _test_engine()
    users = _seed_web_users(engine)
    # The web account owns the corpA WeCom identity, its conversations and its memory.
    with Session(engine) as db:
        lazy = User(
            id="user_wecom_lazy",
            tenant_id="tenant_demo",
            username=channel_username("tenant_demo", "wecom", "zhangsan", "corpA"),
            display_name="WeCom user zhangsan",
            source="wecom",
            password_hash="x",
        )
        db.add(lazy)
        db.add(
            ChannelIdentity(
                tenant_id="tenant_demo",
                channel="wecom",
                external_account_scope="corpA",
                external_user_id="zhangsan",
                staffdeck_user_id=users["web"].id,
                display_name="Sam Lee",
            )
        )
        db.add(
            ChatSession(
                id="s_wecom_bound",
                tenant_id="tenant_demo",
                user_id=users["web"].id,
                agent_id="agent_1",
                channel="wecom",
                external_conv_id="wecom_corpA_p2p_zhangsan",
            )
        )
        db.add(
            MemoryRecord(
                id="mem_wecom_bound",
                tenant_id="tenant_demo",
                user_id=users["web"].id,
                username=users["web"].username,
                session_id="s_wecom_bound",
                content="Preferences",
            )
        )
        db.commit()

    client = _make_api_client(engine)
    deleted = client.delete(
        "/api/enterprise/channels/my-identity-bindings/wecom?tenant_id=tenant_demo",
        headers=_auth(users["web"]),
    )
    assert deleted.status_code == 204

    with Session(engine) as db:
        identity = db.exec(select(ChannelIdentity)).one()
        assert identity.staffdeck_user_id == "user_wecom_lazy"
        assert db.get(ChatSession, "s_wecom_bound").user_id == "user_wecom_lazy"
        memory = db.get(MemoryRecord, "mem_wecom_bound")
        assert memory.user_id == "user_wecom_lazy"
        assert memory.username == channel_username("tenant_demo", "wecom", "zhangsan", "corpA")


# ---------- Rate limits for failed /bind attempts and code generation ----------


def test_bind_failure_throttle_cooldown_and_recovery() -> None:
    import time as time_mod

    engine = _test_engine()
    binding_id = _seed_binding(engine)
    _seed_web_user(engine)
    _issue_code(engine, code="123456")
    binding = _load_binding(engine, binding_id)

    # Count all five incorrect codes and report each as invalid.
    for index in range(5):
        assert (
            process_inbound(binding, _p2p_message(f"evt_th{index}", "/bind 999999"), db_engine=engine)
            is False
        )
    notices = _notice_texts(engine)
    assert notices[-1] == "Invalid or expired code. Generate a new code in the StaffDeck web app."
    assert len(notices) == 5

    # During cooldown, reject the sixth attempt even if the code is correct.
    assert process_inbound(binding, _p2p_message("evt_th5", "/bind 123456"), db_engine=engine) is False
    assert _notice_texts(engine)[-1] == "Too many attempts. Try again in 10 minutes."
    with Session(engine) as db:
        assert db.exec(select(ChannelIdentity)).all() == []

    # Accept a valid code once the cooldown expires.
    key = ("tenant_demo", "wechat", "", "user_ab12cd34@im.wechat")
    with intake_module._bind_failures_lock:
        failures, _since = intake_module._bind_failures[key]
        intake_module._bind_failures[key] = (failures, time_mod.monotonic() - 601)
    assert process_inbound(binding, _p2p_message("evt_th6", "/bind 123456"), db_engine=engine) is False
    assert "Linked" in _notice_texts(engine)[-1]


def test_bind_success_resets_failure_count() -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine)
    _seed_web_user(engine)
    _issue_code(engine, code="123456")
    binding = _load_binding(engine, binding_id)

    for index in range(4):
        process_inbound(binding, _p2p_message(f"evt_rs{index}", "/bind 000000"), db_engine=engine)
    assert process_inbound(binding, _p2p_message("evt_rs4", "/bind 123456"), db_engine=engine) is False
    assert "Linked" in _notice_texts(engine)[-1]

    # Success resets the count. Four more failures do not trigger cooldown.
    for index in range(4):
        process_inbound(binding, _p2p_message(f"evt_rx{index}", "/bind 000000"), db_engine=engine)
    assert _notice_texts(engine)[-1] != "Too many attempts. Try again in 10 minutes."
    # The fifth failure triggers cooldown for the next attempt.
    process_inbound(binding, _p2p_message("evt_rx4", "/bind 000000"), db_engine=engine)
    assert process_inbound(binding, _p2p_message("evt_rx5", "/bind 123456"), db_engine=engine) is False
    assert _notice_texts(engine)[-1] == "Too many attempts. Try again in 10 minutes."


def test_bind_failure_throttle_isolated_by_tenant_and_scope() -> None:
    """Failures in other tenants or scopes do not count toward this account's cooldown."""
    for _ in range(intake_module._BIND_FAILURE_LIMIT):
        intake_module._record_bind_failure("tenant_other", "wecom", "corpX", "zhangsan")
        intake_module._record_bind_failure("tenant_demo", "wecom", "corpB", "zhangsan")
    # The same external_user_id in corpA is unaffected.
    assert (
        intake_module._bind_cooldown_remaining("tenant_demo", "wecom", "corpA", "zhangsan") == 0.0
    )
    # The other two identities enter cooldown independently.
    assert intake_module._bind_cooldown_remaining("tenant_other", "wecom", "corpX", "zhangsan") > 0
    assert intake_module._bind_cooldown_remaining("tenant_demo", "wecom", "corpB", "zhangsan") > 0


def test_bind_failures_ttl_eviction() -> None:
    """On the next failure, discard entries with no failures in the past hour."""
    import time as time_mod

    stale_key = ("tenant_demo", "wecom", "corpA", "stale_user")
    with intake_module._bind_failures_lock:
        intake_module._bind_failures[stale_key] = (
            1,
            time_mod.monotonic() - intake_module._BIND_FAILURE_TTL_SECONDS - 1,
        )
    # Recording a new failure evicts expired entries but retains the new one.
    intake_module._record_bind_failure("tenant_demo", "wecom", "corpA", "fresh_user")
    with intake_module._bind_failures_lock:
        assert stale_key not in intake_module._bind_failures
        assert ("tenant_demo", "wecom", "corpA", "fresh_user") in intake_module._bind_failures


def test_bind_failures_cap_evicts_oldest(monkeypatch) -> None:
    """Above the hard limit, evict the entry with the oldest last failure."""
    import time as time_mod

    monkeypatch.setattr(intake_module, "_BIND_FAILURE_MAX_ENTRIES", 3)
    base = time_mod.monotonic()
    with intake_module._bind_failures_lock:
        for index in range(3):
            intake_module._bind_failures[("tenant_demo", "wecom", "corpA", f"u{index}")] = (
                1,
                base - 100 + index,
            )
    intake_module._record_bind_failure("tenant_demo", "wecom", "corpA", "u_new")
    with intake_module._bind_failures_lock:
        assert len(intake_module._bind_failures) == 3
        # Evict only u0, the oldest entry.
        assert ("tenant_demo", "wecom", "corpA", "u0") not in intake_module._bind_failures
        assert ("tenant_demo", "wecom", "corpA", "u_new") in intake_module._bind_failures


def test_bind_code_generation_rate_limit_and_window_recovery() -> None:
    import app.api.channels as channels_api

    engine = _test_engine()
    users = _seed_web_users(engine)
    client = _make_api_client(engine)
    channels_api._bind_code_requests.clear()

    url = "/api/enterprise/channels/bind-code?tenant_id=tenant_demo"
    for _ in range(5):
        response = client.post(url, headers=_auth(users["web"]))
        assert response.status_code == 200
    # The sixth request exceeds the limit and returns HTTP 429.
    assert client.post(url, headers=_auth(users["web"])).status_code == 429
    # Other users are unaffected.
    assert client.post(url, headers=_auth(users["other"])).status_code == 200

    # A new code can be generated once the first request falls outside the window.
    with channels_api._bind_code_requests_lock:
        channels_api._bind_code_requests[users["web"].id] = [
            at - 61 for at in channels_api._bind_code_requests[users["web"].id]
        ]
    assert client.post(url, headers=_auth(users["web"])).status_code == 200


# ---------- Returning scope and unlinking individual identities ----------


def test_my_identity_bindings_returns_external_account_scope() -> None:
    engine = _test_engine()
    users = _seed_web_users(engine)
    with Session(engine) as db:
        db.add(
            ChannelIdentity(
                tenant_id="tenant_demo",
                channel="wechat",
                external_account_scope="",
                external_user_id="wxid_1",
                staffdeck_user_id=users["web"].id,
                display_name="Sam Lee",
            )
        )
        db.add(
            ChannelIdentity(
                tenant_id="tenant_demo",
                channel="wecom",
                external_account_scope="corpA",
                external_user_id="zhangsan",
                staffdeck_user_id=users["web"].id,
                display_name="Sam Lee",
            )
        )
        db.commit()

    client = _make_api_client(engine)
    response = client.get(
        "/api/enterprise/channels/my-identity-bindings?tenant_id=tenant_demo",
        headers=_auth(users["web"]),
    )
    assert response.status_code == 200
    rows = {row["channel"]: row for row in response.json()}
    assert rows["wechat"]["external_account_scope"] == ""
    assert rows["wecom"]["external_account_scope"] == "corpA"


def test_my_identity_bindings_heals_stale_display_name() -> None:
    """Reading a stale display name returns the current account name and repairs the stored value.
    """
    engine = _test_engine()
    users = _seed_web_users(engine)
    with Session(engine) as db:
        db.add(
            ChannelIdentity(
                tenant_id="tenant_demo",
                channel="feishu",
                external_account_scope="app:20:cli_aaf3d15c5138dbe5:tenant:16:1a0aaaa3801ddcbc",
                external_user_id="ou_admin",
                staffdeck_user_id=users["web"].id,
                display_name="Feishu user 609115",
            )
        )
        db.commit()

    client = _make_api_client(engine)
    response = client.get(
        "/api/enterprise/channels/my-identity-bindings?tenant_id=tenant_demo",
        headers=_auth(users["web"]),
    )
    assert response.status_code == 200
    rows = response.json()
    assert len(rows) == 1
    assert rows[0]["display_name"] == "Sam Lee"

    with Session(engine) as db:
        identity = db.exec(select(ChannelIdentity)).one()
        assert identity.display_name == "Sam Lee"


def _seed_wecom_bound_identity(engine, user, external_id: str, scope: str) -> None:
    with Session(engine) as db:
        db.add(
            ChannelIdentity(
                tenant_id="tenant_demo",
                channel="wecom",
                external_account_scope=scope,
                external_user_id=external_id,
                staffdeck_user_id=user.id,
                display_name=user.display_name,
            )
        )
        db.commit()


def test_delete_my_identity_binding_by_external_user_id() -> None:
    engine = _test_engine()
    users = _seed_web_users(engine)
    web = users["web"]
    _seed_wecom_bound_identity(engine, web, "zhangsan", "corpA")
    _seed_wecom_bound_identity(engine, web, "lisi", "corpA")
    with Session(engine) as db:
        db.add(
            ChatSession(
                id="s_zs",
                tenant_id="tenant_demo",
                user_id=web.id,
                agent_id="agent_1",
                channel="wecom",
                external_conv_id="wecom_corpA_p2p_zhangsan",
            )
        )
        db.add(
            ChatSession(
                id="s_ls",
                tenant_id="tenant_demo",
                user_id=web.id,
                agent_id="agent_1",
                channel="wecom",
                external_conv_id="wecom_corpA_p2p_lisi",
            )
        )
        db.commit()

    client = _make_api_client(engine)
    deleted = client.delete(
        "/api/enterprise/channels/my-identity-bindings/wecom",
        params={"tenant_id": "tenant_demo", "external_user_id": "zhangsan"},
        headers=_auth(web),
    )
    assert deleted.status_code == 204

    with Session(engine) as db:
        identities = {
            row.external_user_id: row.staffdeck_user_id
            for row in db.exec(select(ChannelIdentity)).all()
        }
        # Only zhangsan returns to the channel account. lisi stays linked to the web account.
        assert identities["zhangsan"] != web.id
        assert identities["lisi"] == web.id
        assert db.get(ChatSession, "s_zs").user_id != web.id
        assert db.get(ChatSession, "s_ls").user_id == web.id


def test_delete_my_identity_binding_by_external_user_id_404() -> None:
    engine = _test_engine()
    users = _seed_web_users(engine)
    _seed_wecom_bound_identity(engine, users["web"], "zhangsan", "corpA")

    client = _make_api_client(engine)
    missing = client.delete(
        "/api/enterprise/channels/my-identity-bindings/wecom",
        params={"tenant_id": "tenant_demo", "external_user_id": "nobody"},
        headers=_auth(users["web"]),
    )
    assert missing.status_code == 404
    with Session(engine) as db:
        # A missing identity returns HTTP 404 and leaves existing links intact.
        assert db.exec(select(ChannelIdentity)).one().staffdeck_user_id == users["web"].id


def test_delete_my_identity_binding_ambiguous_scope_requires_explicit_param() -> None:
    """When two companies share an external_user_id, unlinking without a scope must return HTTP
    400.
    """
    engine = _test_engine()
    users = _seed_web_users(engine)
    web = users["web"]
    _seed_wecom_bound_identity(engine, web, "zhangsan", "corpA")
    _seed_wecom_bound_identity(engine, web, "zhangsan", "corpB")

    client = _make_api_client(engine)
    response = client.delete(
        "/api/enterprise/channels/my-identity-bindings/wecom",
        params={"tenant_id": "tenant_demo", "external_user_id": "zhangsan"},
        headers=_auth(web),
    )
    assert response.status_code == 400
    with Session(engine) as db:
        rows = db.exec(select(ChannelIdentity)).all()
        # Keep both accounts linked.
        assert len(rows) == 2
        assert all(row.staffdeck_user_id == web.id for row in rows)


def test_delete_my_identity_binding_by_row_with_scope() -> None:
    """For identical external_user_id values, unlink only the requested scope."""
    engine = _test_engine()
    users = _seed_web_users(engine)
    web = users["web"]
    _seed_wecom_bound_identity(engine, web, "zhangsan", "corpA")
    _seed_wecom_bound_identity(engine, web, "zhangsan", "corpB")

    client = _make_api_client(engine)
    deleted = client.delete(
        "/api/enterprise/channels/my-identity-bindings/wecom",
        params={
            "tenant_id": "tenant_demo",
            "external_user_id": "zhangsan",
            "external_account_scope": "corpA",
        },
        headers=_auth(web),
    )
    assert deleted.status_code == 204
    with Session(engine) as db:
        rows = {
            row.external_account_scope: row.staffdeck_user_id
            for row in db.exec(select(ChannelIdentity)).all()
        }
        # The corpA identity returns to its channel account. The corpB identity remains linked.
        assert rows["corpA"] != web.id
        assert rows["corpB"] == web.id
