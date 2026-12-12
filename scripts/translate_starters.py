"""Preview or apply the English starter-data upgrade to a stopped OSS SQLite installation."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import JSON

ROOT = Path(__file__).resolve().parents[1]
FINGERPRINTS = Path(__file__).with_name("starter_fingerprints.json")
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "backend/src")]

from app.config import LONG_SUMMARY_PREFIX, MEDIUM_SUMMARY_PREFIX  # noqa: E402
from app.db.database import (  # noqa: E402
    _default_knowledge_base_id,
    _knowledge_base_version_id,
    _overall_agent_id,
)
from app.db.staffdeck_seed import DEFAULT_AGENT_IDS  # noqa: E402
from app.db.team_session_titles import legacy_team_title  # noqa: E402
from staffdeck_harness.distribution.defaults import default_resource_graph, default_staff  # noqa: E402
from staffdeck_harness.distribution.resources import RESOURCE_MODELS  # noqa: E402

# Translate only product-owned fields. In particular, never copy a tool's connection
# settings or replace metadata containing ownership, visibility or user preferences.
FIELDS = {
    "AgentProfile": "name description metadata_json",
    "Tool": "display_name description input_schema output_schema bucket",
    "GeneralSkill": "name description skill_markdown skill_files_json",
    "Skill": "name description business_domain content_json",
    "SkillVersion": "name description business_domain content_json",
    "AgentSkillBranch": "content_json",
    "AgentSkillBranchVersion": "content_json change_summary",
    "KnowledgeBase": "name description metadata_json",
    "KnowledgeBaseVersion": "name description metadata_json",
    "KnowledgeDocument": "title filename metadata_json",
    "KnowledgeBucket": "title summary token_estimate metadata_json",
    "KnowledgeChunk": "content summary source_ref metadata_json",
    "KnowledgeConcept": (
        "concept_id title description content_md links_json frontmatter_json source_refs_json"
    ),
}
METADATA = {
    "AgentProfile": ("role_name", "system_prompt_summary", "avatar_text"),
    "KnowledgeBase": ("source_filename",),
    "KnowledgeBaseVersion": ("source_filename",),
}
OWNER_FIELDS = {
    "created_by", "created_by_user_id", "created_by_username", "created_by_display_name",
    "creator_name", "creator_user_id", "owner_user_id", "owner_username", "owner_display_name",
    "gallery_published_by",
}
SUMMARY_DEFAULTS = {
    "context_long_summary_prefix": (
        "3a7ae6bac8c95e0847573c6d8b9cc31655d03dd0da3201ea3261f64a8fe86cf0",
        LONG_SUMMARY_PREFIX,
    ),
    "context_medium_summary_prefix": (
        "38f3a108b03cbf82dc0fedcd9004be070c5092a2ba4c9e9050a46d3619129074",
        MEDIUM_SUMMARY_PREFIX,
    ),
}
# A second startup creates these tenant-specific records outside the starter graph.
# Hash the name and description together so a custom label preserves the entire pair.
SYSTEM_LABELS = {
    "agent_profiles": (
        "a379b9a8bac251ec2cadf1e4fbd8507f0751585549c88a9a4f42caa1d0122ce5",
        "Shared resources", "Global pool",
    ),
    "knowledge_bases": (
        "d0985f586993af0deff44f5f1b0eefe1aa8bc0050f65a6931259373d7bb6ac46",
        "Default Knowledge Base", "System Default Knowledge Base",
    ),
}
Row = dict[str, Any]
Group = dict[tuple[str, str], Row]


def groups(records: dict[str, list[Row]]) -> dict[str, Group]:
    """Keep each SOP or knowledge base and all its references in one update unit."""
    result = defaultdict(dict)
    for kind in FIELDS:
        for row in records[kind]:
            if kind.startswith("Knowledge"):
                key = row.get("knowledge_base_id", row["id"])
            elif kind.startswith(("Skill", "AgentSkill")):
                key = "sop:" + row["skill_id"]
            else:
                key = row["id"]
            result[key][kind, row["id"]] = row
    return dict(result)


def project(kind: str, row: Row) -> Row:
    values = {field: row[field] for field in FIELDS[kind].split()}
    if "metadata_json" in values:
        meta = values["metadata_json"]
        keys = METADATA.get(kind, meta.keys() - OWNER_FIELDS)
        values["metadata_json"] = {key: meta.get(key) for key in keys}
    return values


def is_json(kind: str, field: str) -> bool:
    return isinstance(RESOURCE_MODELS[kind].__table__.columns[field].type, JSON)


def fingerprint(group: Group) -> str:
    rows = [(key, project(key[0], row)) for key, row in sorted(group.items())]
    data = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def read_group(db: sqlite3.Connection, tenant: str, target: Group) -> Group | None:
    # A new version, branch or document can reference paths in an older snapshot.
    # Never rename concepts or replace an SOP underneath those custom records.
    counts = Counter(kind for kind, _ in target)
    for kind, count in counts.items():
        if kind.startswith("Knowledge") and kind != "KnowledgeBase":
            parent = "knowledge_base_id"
        elif kind.startswith(("Skill", "AgentSkill")) and kind != "Skill":
            parent = "skill_id"
        else:
            continue
        parent_id = next(row[parent] for (model, _), row in target.items() if model == kind)
        table = RESOURCE_MODELS[kind].__tablename__
        actual = db.execute(
            f'SELECT count(*) FROM "{table}" WHERE tenant_id=? AND "{parent}"=?',
            (tenant, parent_id),
        ).fetchone()[0]
        if actual != count:
            return None
    current = {}
    for (kind, identifier), expected in target.items():
        table = RESOURCE_MODELS[kind].__tablename__
        row = db.execute(
            f'SELECT * FROM "{table}" WHERE tenant_id=? AND id=?', (tenant, identifier)
        ).fetchone()
        if row is None:
            return None
        record = dict(row)
        for field in FIELDS[kind].split():
            if is_json(kind, field):
                record[field] = json.loads(record[field])
        for field in (
            "agent_id", "knowledge_base_id", "knowledge_base_version_id", "document_id",
            "bucket_id", "skill_id", "source_skill_id", "version", "status", "slug",
            "head_version", "base_version", "tool_type", "method",
        ):
            if field in expected and record[field] != expected[field]:
                return None
        if kind == "Tool" and record["name"] != expected["name"]:
            return None
        if kind == "AgentProfile" and (
            record["persona_prompt"] or not record["metadata_json"].get("managed_by_seed")
        ):
            return None
        if kind in {"AgentProfile", "KnowledgeBase", "GeneralSkill", "Skill"}:
            conflict = db.execute(
                f'SELECT 1 FROM "{table}" WHERE tenant_id=? AND id<>? AND name=? COLLATE NOCASE',
                (tenant, identifier, expected["name"]),
            ).fetchone()
            # Several original general skills share a display name. Their slugs identify them.
            if conflict and kind != "GeneralSkill":
                return None
        current[kind, identifier] = record
    return current


def update_group(db: sqlite3.Connection, tenant: str, current: Group, target: Group) -> None:
    for (kind, identifier), row in target.items():
        table = RESOURCE_MODELS[kind].__tablename__
        values = project(kind, row)
        if "metadata_json" in values:
            old = current[kind, identifier]["metadata_json"]
            values["metadata_json"] = {**old, **values["metadata_json"]}
        for field, value in values.items():
            if is_json(kind, field):
                values[field] = json.dumps(value, ensure_ascii=False)
        assignments = ", ".join(f'"{field}"=?' for field in values)
        cursor = db.execute(
            f'UPDATE "{table}" SET {assignments} WHERE tenant_id=? AND id=?',
            (*values.values(), tenant, identifier),
        )
        if cursor.rowcount != 1:
            raise RuntimeError(f"Unexpected row count for {kind} {identifier}")


def system_label_updates(
    db: sqlite3.Connection, tenant: str, report: Row
) -> dict[tuple[str, str], tuple[str, str]]:
    """Check the shared profile and the default knowledge base with its initial version."""
    updates = {}
    for table, identifier in (
        ("agent_profiles", _overall_agent_id(tenant)),
        ("knowledge_bases", _default_knowledge_base_id(tenant)),
    ):
        row = db.execute(
            f"SELECT * FROM {table} WHERE tenant_id=? AND id=?", (tenant, identifier)
        ).fetchone()
        if row is None:
            continue
        original, name, description = SYSTEM_LABELS[table]
        group = {(table, identifier): row}
        if table == "agent_profiles":
            valid = bool(row["is_overall"]) and not row["persona_prompt"]
        else:
            versions = db.execute(
                "SELECT * FROM knowledge_base_versions WHERE tenant_id=? AND knowledge_base_id=?",
                (tenant, identifier),
            ).fetchall()
            version_id = _knowledge_base_version_id(identifier, "1.0.0")
            valid = (
                len(versions) == 1 and versions[0]["id"] == version_id
                and versions[0]["version"] == "1.0.0"
            )
            if valid:
                group["knowledge_base_versions", version_id] = versions[0]
        conflict = db.execute(
            f"SELECT 1 FROM {table} WHERE tenant_id=? AND id<>? AND name=? COLLATE NOCASE",
            (tenant, identifier, name),
        ).fetchone()
        labels = {(r["name"], r["description"]) for r in group.values()}
        if not valid or conflict or len(labels) != 1:
            report["skipped"].append(identifier)
            continue
        label = labels.pop()
        if label == (name, description):
            report["current"].append(identifier)
        elif hashlib.sha256(json.dumps(label, ensure_ascii=False).encode()).hexdigest() == original:
            report["eligible"].append(identifier)
            updates.update(dict.fromkeys(group, (name, description)))
        else:
            report["skipped"].append(identifier)
    return updates


def migrate(database: Path, tenant: str, apply: bool = False) -> dict[str, Any]:
    """Use a single SQLite snapshot for comparison; a failed write rolls back every group."""
    database = database.resolve(strict=True)
    baseline = json.loads(FINGERPRINTS.read_text(encoding="utf-8"))
    staff = {DEFAULT_AGENT_IDS[spec["key"]]: spec for spec in default_staff()}
    targets = groups(default_resource_graph(staff)["records"])
    if targets.keys() != baseline.keys():
        raise ValueError("Starter inventory differs from the supported release")
    report = {"eligible": [], "skipped": [], "current": [], "applied": False}
    uri = database.as_uri()
    db = sqlite3.connect(uri + ("?mode=rw" if apply else "?mode=ro"), uri=True)
    db.row_factory = sqlite3.Row
    try:
        db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        marker = db.execute(
            "SELECT status FROM distribution_install_records WHERE tenant_id=?", (tenant,)
        ).fetchone()
        if not marker or marker["status"] != "initialized":
            raise ValueError("No initialized OSS distribution for this tenant")
        eligible = {}
        for key, target in sorted(targets.items()):
            current = read_group(db, tenant, target)
            digest = fingerprint(current) if current else None
            if digest == fingerprint(target):
                report["current"].append(key)
            elif digest == baseline[key]:
                report["eligible"].append(key)
                eligible[key] = current
            else:
                report["skipped"].append(key)
        system_labels = system_label_updates(db, tenant, report)
        # Only the fixed labels around the original team or task name are product copy.
        titles = {}
        for row in db.execute(
            "SELECT id, title FROM sessions WHERE tenant_id=? AND team_id IS NOT NULL "
            "AND title IS NOT NULL ORDER BY id", (tenant,)
        ):
            label = legacy_team_title(row["title"])
            if label and label[1] != row["title"]:
                titles[row["id"]] = label[1]
        report["team_sessions"] = list(titles)
        # Each summary prefix is independently editable in Runtime settings.
        config = db.execute("SELECT * FROM ui_configs WHERE tenant_id=?", (tenant,)).fetchone()
        prefixes = {
            field: updated
            for field, (original, updated) in SUMMARY_DEFAULTS.items()
            if config and field in config.keys()
            and hashlib.sha256((config[field] or "").encode()).hexdigest() == original
        }
        report["summary_prefixes"] = list(prefixes)
        if (eligible or system_labels or titles or prefixes) and apply:
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
            backup = database.with_name(f"{database.name}.before-english-{stamp}.db")
            backup.touch(mode=0o600, exist_ok=False)
            try:
                with (
                    closing(sqlite3.connect(uri + "?mode=ro", uri=True)) as source,
                    closing(sqlite3.connect(backup)) as destination,
                ):
                    source.backup(destination)
                    if destination.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                        raise RuntimeError("Starter database backup failed verification")
            except Exception:
                backup.unlink(missing_ok=True)
                raise
            report["backup"] = str(backup)
            for key, current in eligible.items():
                update_group(db, tenant, current, targets[key])
            for (table, identifier), label in system_labels.items():
                cursor = db.execute(
                    f"UPDATE {table} SET name=?, description=? WHERE tenant_id=? AND id=?",
                    (*label, tenant, identifier),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError(f"Unexpected row count for {table} {identifier}")
            db.executemany(
                "UPDATE sessions SET title=? WHERE tenant_id=? AND id=? AND team_id IS NOT NULL",
                [(title, tenant, identifier) for identifier, title in titles.items()],
            )
            for field, value in prefixes.items():
                db.execute(f'UPDATE ui_configs SET "{field}"=? WHERE tenant_id=?', (value, tenant))
            db.commit()
            report["applied"] = True
        return report
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, help="Existing StaffDeck SQLite file")
    parser.add_argument("--tenant", default="tenant_demo")
    parser.add_argument("--apply", action="store_true", help="Back up and apply eligible updates")
    args = parser.parse_args()
    print(json.dumps(migrate(args.database, args.tenant, args.apply), indent=2))
