import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from app.db import database


def _legacy_sessions_ddl(conn) -> None:
    conn.execute(
        text(
            """
            CREATE TABLE sessions (
                id VARCHAR PRIMARY KEY,
                tenant_id VARCHAR,
                user_id VARCHAR,
                agent_id VARCHAR,
                title VARCHAR,
                status VARCHAR
            )
            """
        )
    )


def test_channel_columns_migration_is_idempotent(monkeypatch, tmp_path) -> None:
    db_path = tmp_path / "migrate.db"
    engine = create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        _legacy_sessions_ddl(conn)

    monkeypatch.setattr(database, "database_url", f"sqlite:///{db_path}")
    monkeypatch.setattr(database, "engine", engine)

    database._migrate_sqlite_skill_schema()
    columns = {column["name"] for column in inspect(engine).get_columns("sessions")}
    assert {"channel", "external_conv_id", "channel_target_json"} <= columns

    # Rerunning the migration must tolerate existing columns and indexes.
    database._migrate_sqlite_skill_schema()

    index_names = {index["name"] for index in inspect(engine).get_indexes("sessions")}
    assert "uq_sessions_agent_channel_extconv" in index_names
    index_columns = next(
        index["column_names"]
        for index in inspect(engine).get_indexes("sessions")
        if index["name"] == "uq_sessions_agent_channel_extconv"
    )
    # Include channel_binding_id in the unique index to isolate bindings.
    assert index_columns == ["agent_id", "channel", "channel_binding_id", "external_conv_id"]

    with engine.begin() as conn:
        conn.execute(text("INSERT INTO sessions (id, tenant_id) VALUES ('s1', 't')"))
        conn.execute(text("INSERT INTO sessions (id, tenant_id) VALUES ('s2', 't')"))
    # The index permits multiple web sessions with a NULL channel.
    with engine.begin() as conn:
        count = conn.execute(text("SELECT COUNT(*) FROM sessions")).scalar_one()
        assert count == 2

        # Reject duplicate conversations on one binding but permit them on separate bindings.
        conn.execute(
            text(
                "INSERT INTO sessions (id, tenant_id, agent_id, channel, channel_binding_id, external_conv_id) "
                "VALUES ('c1', 't', 'a', 'wechat', 'chan_1', 'wechat_p2p_x')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO sessions (id, tenant_id, agent_id, channel, channel_binding_id, external_conv_id) "
                "VALUES ('c3', 't', 'a', 'wechat', 'chan_2', 'wechat_p2p_x')"
            )
        )
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO sessions (id, tenant_id, agent_id, channel, channel_binding_id, external_conv_id) "
                    "VALUES ('c2', 't', 'a', 'wechat', 'chan_1', 'wechat_p2p_x')"
                )
            )
