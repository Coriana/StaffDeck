"""Exercise the offline upgrade against real starter tables, using synthetic old copy."""
import json
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path

import pytest
from sqlmodel import SQLModel, Session, create_engine

from app.db import database, team_session_titles
from app.db.models import ChatSession, UIConfig
from scripts import translate_starters as upgrade
from staffdeck_harness.distribution.bootstrap import initialize_defaults
from staffdeck_harness.distribution.manifest import make_manifest
from staffdeck_harness.distribution.schema import PackageRequest
from staffdeck_harness.modules.config import RuntimeOverrides

TENANT = "local"


@pytest.fixture
def installation(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ULTRARAG_DATA_DIR", str(tmp_path))
    path = tmp_path / "local.db"
    manifest = make_manifest(PackageRequest(tenant_id=TENANT, kind="source"), RuntimeOverrides())
    staff = {upgrade.DEFAULT_AGENT_IDS[s["key"]]: s for s in upgrade.default_staff()}
    graph = upgrade.default_resource_graph(staff)
    monkeypatch.setattr(upgrade, "default_resource_graph", lambda _: graph)
    engine = create_engine(f"sqlite:///{path}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        initialize_defaults(session, manifest)
    engine.dispose()

    targets = upgrade.groups(graph["records"])
    assert sorted(targets) == sorted(json.loads(upgrade.FINGERPRINTS.read_text()))
    fingerprints = tmp_path / "legacy.json"
    monkeypatch.setattr(upgrade, "FINGERPRINTS", fingerprints)
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        db.execute("UPDATE agent_profiles SET name = 'Old ' || name")
        db.execute("UPDATE skills SET name = 'Old ' || name")
        db.execute("UPDATE knowledge_bases SET name = 'Old ' || name")
        db.execute("UPDATE tools SET display_name = 'Old label'")
        db.commit()
        fingerprints.write_text(json.dumps({
            key: upgrade.fingerprint(upgrade.read_group(db, TENANT, group))
            for key, group in targets.items()
        }))
    return path


def test_preview_backup_credentials_and_second_run(installation):
    with closing(sqlite3.connect(installation)) as db:
        db.execute("UPDATE tools SET auth_json = ?, url = ?", ('{"key":"keep"}', "local:test"))
        db.execute("UPDATE agent_profiles SET metadata_json = "
                   "json_set(metadata_json, '$.owner_username', 'owner')")
        bindings = db.execute("SELECT * FROM agent_resource_bindings ORDER BY id").fetchall()
        db.commit()
    preview = upgrade.migrate(installation, TENANT)
    assert not preview["applied"] and not preview["skipped"]
    assert not list(installation.parent.glob("*.before-english-*"))
    result = upgrade.migrate(installation, TENANT, apply=True)
    assert result["applied"] and result["eligible"] == preview["eligible"]
    with closing(sqlite3.connect(result["backup"])) as old:
        assert old.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert old.execute("SELECT 1 FROM agent_profiles WHERE name='Old Finance'").fetchone()
    with closing(sqlite3.connect(installation)) as db:
        meta = db.execute("SELECT metadata_json FROM agent_profiles WHERE name='Finance'").fetchone()
        assert json.loads(meta[0])["owner_username"] == "owner"
        for name, auth, url in db.execute("SELECT display_name, auth_json, url FROM tools"):
            assert name != "Old label" and auth == '{"key":"keep"}' and url == "local:test"
        assert db.execute("SELECT * FROM agent_resource_bindings ORDER BY id").fetchall() == bindings
    repeat = upgrade.migrate(installation, TENANT, apply=True)
    assert not repeat["applied"] and "backup" not in repeat
    assert not repeat["eligible"] and not repeat["skipped"]


def test_skips_whole_customized_groups_conflicts_and_missing_rows(installation):
    ids = upgrade.DEFAULT_AGENT_IDS
    with closing(sqlite3.connect(installation)) as db:
        db.execute("UPDATE agent_profiles SET persona_prompt='Custom' WHERE name='Old HR'")
        db.execute("UPDATE agent_profiles SET name='finance' WHERE name='Old IT'")
        db.execute("DELETE FROM agent_profiles WHERE name='Old Legal'")
        db.execute("UPDATE agent_skill_branch_versions SET content_json='{}' "
                   "WHERE skill_id='expense_travel_reimbursement'")
        kb = db.execute("SELECT knowledge_base_id FROM knowledge_chunks LIMIT 1").fetchone()[0]
        db.execute("UPDATE knowledge_chunks SET content='Custom policy' WHERE knowledge_base_id=?",
                   (kb,))
        db.commit()
    result = upgrade.migrate(installation, TENANT, apply=True)
    assert set(result["skipped"]) == {
        ids["hr"], ids["it"], ids["finance"], ids["legal"], kb, "sop:expense_travel_reimbursement"
    }
    with closing(sqlite3.connect(installation)) as db:
        assert {r[0] for r in db.execute("SELECT name FROM agent_profiles")} == {
            "Old HR", "finance", "Old Finance", "Administration"
        }
        assert db.execute("SELECT name FROM knowledge_bases WHERE id=?", (kb,)).fetchone()[0].startswith("Old ")
        assert db.execute("SELECT name FROM skills WHERE skill_id='expense_travel_reimbursement'").fetchone()[0].startswith("Old ")


def test_rejects_unknown_tenant_and_rolls_back_after_write_error(installation):
    with pytest.raises(ValueError, match="initialized"):
        upgrade.migrate(installation, "another-tenant", apply=True)
    with closing(sqlite3.connect(installation)) as db:
        db.execute("CREATE TRIGGER fail_tool BEFORE UPDATE ON tools "
                   "BEGIN SELECT RAISE(ABORT, 'failed update'); END")
    before = upgrade.migrate(installation, TENANT)
    with pytest.raises(sqlite3.IntegrityError, match="failed update"):
        upgrade.migrate(installation, TENANT, apply=True)
    assert upgrade.migrate(installation, TENANT) == before


def test_only_translates_product_labels_on_team_sessions(installation, monkeypatch):
    monkeypatch.setattr(
        team_session_titles, "_LEADER_TEMPLATE", sha256("Group {} · TL Discussion".encode()).hexdigest()
    )
    monkeypatch.setitem(
        team_session_titles._WORKER_TEMPLATES,
        sha256(b"Work:{}").hexdigest(),
        ("member_task", "Team task"),
    )
    engine = create_engine(f"sqlite:///{installation}")
    with Session(engine) as db:
        for identifier, tenant, team, title in (
            ("lead", TENANT, "one", "Group Café: Ops · TL Discussion"),
            ("task", TENANT, "one", "Work:Prepare résumé: draft 2"),
            ("custom", TENANT, "one", "My team discussion"),
            ("private", TENANT, None, "Work:Private notes"),
            ("other", "other", "two", "Work:Unrelated"),
        ):
            db.add(ChatSession(id=identifier, tenant_id=tenant, team_id=team, title=title))
        db.commit()
    engine.dispose()
    assert upgrade.migrate(installation, TENANT)["team_sessions"] == ["lead", "task"]
    result = upgrade.migrate(installation, TENANT, apply=True)
    with closing(sqlite3.connect(result["backup"])) as backup:
        assert backup.execute("SELECT title FROM sessions WHERE id='task'").fetchone()[0] == "Work:Prepare résumé: draft 2"
    with closing(sqlite3.connect(installation)) as db:
        assert dict(db.execute("SELECT id, title FROM sessions")) == {
            "lead": "Team Café: Ops · TL Chat", "task": "Team task: Prepare résumé: draft 2",
            "custom": "My team discussion", "private": "Work:Private notes", "other": "Work:Unrelated",
        }
    assert upgrade.migrate(installation, TENANT)["team_sessions"] == []


def test_preserves_custom_context_prefix_and_other_tenants(installation, monkeypatch):
    upgrade.migrate(installation, TENANT, apply=True)
    field = "context_long_summary_prefix"
    monkeypatch.setitem(
        upgrade.SUMMARY_DEFAULTS, field, (sha256(b"Original").hexdigest(), "Earlier context:")
    )
    engine = create_engine(f"sqlite:///{installation}")
    with Session(engine) as db:
        for tenant in (TENANT, "other"):
            db.add(UIConfig(tenant_id=tenant, context_long_summary_prefix="Original",
                            context_medium_summary_prefix="My custom summary:"))
        db.commit()
    engine.dispose()
    assert upgrade.migrate(installation, TENANT)["summary_prefixes"] == [field]
    result = upgrade.migrate(installation, TENANT, apply=True)
    assert result["applied"] and not result["eligible"]
    with closing(sqlite3.connect(installation)) as db:
        assert db.execute(
            "SELECT context_long_summary_prefix, context_medium_summary_prefix "
            "FROM ui_configs WHERE tenant_id=?", (TENANT,)
        ).fetchone() == ("Earlier context:", "My custom summary:")
        assert db.execute(
            "SELECT context_long_summary_prefix FROM ui_configs WHERE tenant_id='other'"
        ).fetchone() == ("Original",)
    assert not upgrade.migrate(installation, TENANT, apply=True)["applied"]


def test_translates_system_labels_added_on_restart_as_complete_groups(installation, monkeypatch):
    upgrade.migrate(installation, TENANT, apply=True)
    engine = create_engine(f"sqlite:///{installation}")
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "database_url", str(engine.url))
    database.init_db()
    engine.dispose()
    agent_id, kb_id = "agent_local_overall", "kb_local_default"
    label = ("Original title", "Original description")
    digest = sha256(json.dumps(label).encode()).hexdigest()
    for table, (_, name, description) in upgrade.SYSTEM_LABELS.items():
        monkeypatch.setitem(upgrade.SYSTEM_LABELS, table, (digest, name, description))
    with closing(sqlite3.connect(installation)) as db:
        db.execute("UPDATE agent_profiles SET name=?, description=? WHERE id=?", (*label, agent_id))
        db.execute("UPDATE knowledge_bases SET name=?, description=? WHERE id=?", (*label, kb_id))
        db.execute("UPDATE knowledge_base_versions SET name=?, description='Custom' "
                   "WHERE knowledge_base_id=?", (label[0], kb_id))
        db.commit()
    preview = upgrade.migrate(installation, TENANT)
    assert preview["eligible"] == [agent_id] and preview["skipped"] == [kb_id]
    result = upgrade.migrate(installation, TENANT, apply=True)
    assert result["applied"] and result["skipped"] == [kb_id]
    with closing(sqlite3.connect(installation)) as db:
        assert db.execute("SELECT name FROM agent_profiles WHERE is_overall").fetchone() == (
            "Shared resources",
        )
        assert db.execute("SELECT name, description FROM knowledge_bases WHERE id=?",
                          (kb_id,)).fetchone() == label
        db.execute("UPDATE knowledge_base_versions SET description=? WHERE knowledge_base_id=?",
                   (label[1], kb_id))
        db.commit()
    result = upgrade.migrate(installation, TENANT, apply=True)
    assert result["applied"] and result["eligible"] == [kb_id]
    with closing(sqlite3.connect(installation)) as db:
        assert db.execute("SELECT name FROM knowledge_base_versions WHERE knowledge_base_id=?",
                          (kb_id,)).fetchone() == ("Default Knowledge Base",)
    repeat = upgrade.migrate(installation, TENANT, apply=True)
    assert not repeat["applied"] and {agent_id, kb_id} <= set(repeat["current"])
