from __future__ import annotations

import pytest
from fastapi import HTTPException
from sqlmodel import select
from test_teams_api import (
    _admin_user,
    _admin_user_other,
    _make_task,
    _seed_team,
    _stub_start_wakeup,
    _test_session,
)

from app.api import teams as teams_api
from app.db.models import TeamBlackboardEntry, TeamTaskEvent, TeamWakeEvent
from app.teams import wakeup
from app.teams.schema import (
    TeamBlackboardEntryArchiveRequest,
    TeamBlackboardEntryCreateRequest,
    TeamBlackboardEntryUpdateRequest,
)
from app.teams.service import (
    blackboard_context_lines,
    parse_blackboard_suggestions,
    parse_tl_review,
    write_blackboard_entries,
)
from app.teams.wakeup import (
    build_member_task_message,
    build_tl_chat_message,
    build_tl_review_message,
)


def _entries(db, team, status="active"):
    return list(
        db.exec(
            select(TeamBlackboardEntry).where(
                TeamBlackboardEntry.team_id == team.id,
                TeamBlackboardEntry.status == status,
            )
        ).all()
    )


# ---------- Writing blackboard entries ----------


def test_pipeline_normalize_and_batch_dedup() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        written, skipped = write_blackboard_entries(
            db,
            team=team,
            entries=[
                {"content": "  Pricing Page Conversion Rate  3.2% ", "tags": [" Pricing ", "PRICING", "Data"]},
                {"content": "Pricing Page Conversion Rate 3.2%"},  # Deduplicate entries that normalize to the same text.
                {"content": "   "},  # Discard empty entries.
                "Non-Dictionary Entry",
            ],
            source_type="human",
        )
        db.commit()
        assert len(written) == 1
        assert written[0].content == "Pricing Page Conversion Rate 3.2%"
        assert written[0].tags_json == ["pricing", "data"]
        assert len(skipped) == 3


def test_pipeline_substring_skip_and_superset_merge() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team)
        write_blackboard_entries(
            db,
            team=team,
            entries=[{"content": "Competitor A charges CNY 99", "tags": ["pricing"]}],
            source_type="human",
        )
        db.commit()

        # Do not add a substring of an existing entry.
        written, skipped = write_blackboard_entries(
            db, team=team, entries=[{"content": "Competitor A charges"}], source_type="human"
        )
        assert written == []
        assert len(skipped) == 1
        assert len(_entries(db, team)) == 1

        # Merge more detailed content into the existing entry.
        written, skipped = write_blackboard_entries(
            db,
            team=team,
            entries=[{"content": "Competitor A charges CNY 99 for 20 seats", "tags": ["Competitors"]}],
            source_type="member",
            source_agent_id="agent_worker",
            source_task_id=task.id,
        )
        db.commit()
        assert skipped == []
        assert len(written) == 1
        rows = _entries(db, team)
        assert len(rows) == 1
        entry = rows[0]
        assert entry.id == written[0].id
        assert entry.content == "Competitor A charges CNY 99 for 20 seats"
        assert entry.tags_json == ["pricing", "competitors"]
        assert entry.source_type == "human"  # Merging must preserve the source.


def test_pipeline_citation_with_task_title() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team)
        written, _ = write_blackboard_entries(
            db,
            team=team,
            entries=[{"content": "Key findings"}],
            source_type="member",
            source_agent_id="agent_worker",
            source_task_id=task.id,
        )
        db.commit()
        assert written[0].citation_json == {"task_id": task.id, "task_title": "Research competition"}
        assert written[0].source_agent_id == "agent_worker"
        assert written[0].source_task_id == task.id

        # Leave the citation empty when no source task exists.
        written2, _ = write_blackboard_entries(
            db, team=team, entries=[{"content": "The other one"}], source_type="human"
        )
        assert written2[0].citation_json == {}


def test_pipeline_invalid_source_type() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        with pytest.raises(ValueError):
            write_blackboard_entries(
                db, team=team, entries=[{"content": "x"}], source_type="robot"
            )


# ---------- Parsing suggestions ----------


def test_parse_blackboard_suggestions() -> None:
    reply = (
        "Text of the report\n```json\n"
        '{"blackboard_suggestions": [{"content": "Conclusion I", "tags": ["A"]}, '
        '{"content": ""}, {"content": "Conclusion II"}]}\n```'
    )
    assert parse_blackboard_suggestions(reply) == [
        {"content": "Conclusion I", "tags": ["A"]},
        {"content": "Conclusion II"},
    ]
    assert parse_blackboard_suggestions("This reply has no review block.") == []


def test_parse_tl_review_with_blackboard_writes() -> None:
    reply = (
        "```json\n{\"team_review\": {\"verdict\": \"approve\", \"comment\": \"OK\", "
        '"blackboard_writes": [{"content": "Conclusions", "tags": ["a"]}]}}\n```'
    )
    result = parse_tl_review(reply)
    assert result is not None
    assert result["verdict"] == "approve"
    assert result["blackboard_writes"] == [{"content": "Conclusions", "tags": ["a"]}]
    # Preserve the original return format when blackboard_writes is absent.
    plain = parse_tl_review('```json\n{"team_review": {"verdict": "rework"}}\n```')
    assert plain == {"verdict": "rework", "comment": ""}


# ---------- Staging member suggestions for the team lead's decision ----------


def test_member_report_stores_suggestions_from_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team)
        wake = wakeup.enqueue_wake_event(
            db, team=team, target_agent_id="agent_worker",
            trigger_type="task_assigned", payload={"task_id": task.id},
        )
        db.commit()
        _stub_start_wakeup(monkeypatch)
        reply = (
            "Report complete: deliverables\n```json\n"
            '{"blackboard_suggestions": [{"content": "Competitor A charges CNY 99", "tags": ["pricing"]}]}\n```'
        )
        monkeypatch.setattr(wakeup, "run_agent_turn", lambda *args, **kw: reply)
        monkeypatch.setattr(wakeup, "_team_harness_outcome", lambda *args, **kw: "completed")

        assert wakeup.claim_wake_event(db, wake.id) is True
        wakeup.execute_wake_event(db, db.get(TeamWakeEvent, wake.id))

        db.refresh(task)
        assert task.status == "review"
        assert task.report_json["blackboard_suggestions"] == [
            {"content": "Competitor A charges CNY 99", "tags": ["pricing"]}
        ]
        # Stage suggestions without writing to the blackboard.
        assert _entries(db, team) == []


def test_member_report_suggestions_from_fragments(monkeypatch: pytest.MonkeyPatch) -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team)
        wake = wakeup.enqueue_wake_event(
            db, team=team, target_agent_id="agent_worker",
            trigger_type="task_assigned", payload={"task_id": task.id},
        )
        db.commit()
        _stub_start_wakeup(monkeypatch)
        # The final reply omits the JSON block that remains in the frame's reply_fragment.
        monkeypatch.setattr(wakeup, "run_agent_turn", lambda *args, **kw: "Revised final report")
        fragment = (
            '```json\n{"blackboard_suggestions": [{"content": "Findings from the task frame"}]}\n```'
        )
        monkeypatch.setattr(
            wakeup, "collect_turn_reply_fragments", lambda *args, **kw: [fragment]
        )
        monkeypatch.setattr(wakeup, "_team_harness_outcome", lambda *args, **kw: "completed")

        assert wakeup.claim_wake_event(db, wake.id) is True
        wakeup.execute_wake_event(db, db.get(TeamWakeEvent, wake.id))

        db.refresh(task)
        assert task.report_json["blackboard_suggestions"] == [
            {"content": "Findings from the task frame"}
        ]


def test_tl_review_adjudicates_blackboard_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team, status="review")
        task.report_json = {
            "full_reply": "Full report",
            "blackboard_suggestions": [
                {"content": "Competitor A charges CNY 99", "tags": ["pricing"]},
                {"content": "Omit this note."},
            ],
        }
        wake = wakeup.enqueue_wake_event(
            db, team=team, target_agent_id="agent_tl",
            trigger_type="task_report", payload={"task_id": task.id},
        )
        db.commit()
        _stub_start_wakeup(monkeypatch)
        # The lead rewrites and accepts the first suggestion. Omission rejects the second.
        reply = (
            "```json\n{\"team_review\": {\"verdict\": \"approve\", \"comment\": \"Approve\", "
            '"blackboard_writes": [{"content": "Competitor A charges CNY 99 per month", "tags": ["pricing"]}]}}\n```'
        )
        monkeypatch.setattr(wakeup, "run_agent_turn", lambda *args, **kw: reply)

        assert wakeup.claim_wake_event(db, wake.id) is True
        wakeup.execute_wake_event(db, db.get(TeamWakeEvent, wake.id))

        db.refresh(task)
        assert task.status == "done"
        rows = _entries(db, team)
        assert len(rows) == 1
        entry = rows[0]
        assert entry.content == "Competitor A charges CNY 99 per month"
        assert entry.tags_json == ["pricing"]
        assert entry.source_type == "member"
        assert entry.source_agent_id == "agent_worker"
        assert entry.source_task_id == task.id
        assert entry.citation_json["task_title"] == "Research competition"

        events = list(
            db.exec(
                select(TeamTaskEvent).where(TeamTaskEvent.event_type == "blackboard_written")
            ).all()
        )
        assert len(events) == 1
        assert events[0].payload_json["written"] == 1
        assert events[0].payload_json["entry_ids"] == [entry.id]


def test_tl_review_without_writes_keeps_blackboard_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team, status="review")
        task.report_json = {
            "full_reply": "Full report",
            "blackboard_suggestions": [{"content": "Member recommendations"}],
        }
        wake = wakeup.enqueue_wake_event(
            db, team=team, target_agent_id="agent_tl",
            trigger_type="task_report", payload={"task_id": task.id},
        )
        db.commit()
        _stub_start_wakeup(monkeypatch)
        reply = '```json\n{"team_review": {"verdict": "approve", "comment": "Approve"}}\n```'
        monkeypatch.setattr(wakeup, "run_agent_turn", lambda *args, **kw: reply)

        assert wakeup.claim_wake_event(db, wake.id) is True
        wakeup.execute_wake_event(db, db.get(TeamWakeEvent, wake.id))

        db.refresh(task)
        assert task.status == "done"
        assert _entries(db, team) == []
        assert (
            db.exec(
                select(TeamTaskEvent).where(TeamTaskEvent.event_type == "blackboard_written")
            ).all()
            == []
        )


# ---------- Injecting the top K entries at startup ----------


def test_blackboard_injection_into_messages() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team)
        write_blackboard_entries(
            db,
            team=team,
            entries=[{"content": "Competitor A charges CNY 99", "tags": ["pricing", "Competitors"]}],
            source_type="human",
        )
        db.commit()

        member_msg = build_member_task_message(db, team, task, rework=False)
        assert "Team notes relevant to this request" in member_msg
        assert "- [pricing,competitors] Competitor A charges CNY 99" in member_msg
        assert member_msg.startswith("Please complete the following tasks.")
        assert "You lead the team" not in member_msg
        assert "blackboard_suggestions" not in member_msg
        assert "Structured completion report" not in member_msg
        assert "Conclusions/Elements of the process/Delivery" not in member_msg

        tl_chat_msg = build_tl_chat_message(db, team, "Check prices for me.")
        assert "Team notes relevant to this request" in tl_chat_msg
        assert "Competitor A charges CNY 99" in tl_chat_msg

        review_msg = build_tl_review_message(db, team, task)
        assert "Team notes relevant to this request" in review_msg
        # Skip the review instructions when the report contains no suggestions.
        assert "blackboard_writes" not in review_msg

        task.report_json = {
            "full_reply": "Report",
            "blackboard_suggestions": [{"content": "proposed the following shared team notes", "tags": ["x"]}],
        }
        review_msg = build_tl_review_message(db, team, task)
        assert "proposed the following shared team notes" in review_msg
        assert "blackboard_writes" in review_msg


def test_blackboard_injection_absent_when_empty() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team)
        assert "Team notes relevant to this request" not in build_member_task_message(
            db, team, task, rework=False
        )
        assert "Team notes relevant to this request" not in build_tl_chat_message(db, team, "Just talk")
        assert "Team notes relevant to this request" not in build_tl_review_message(db, team, task)


def test_member_rework_message_treats_user_input_as_an_answer() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team, status="rework")
        task.review_json = {
            "comment": "Employee 001 needs two packs of A4 paper.",
            "input_provided_at": "2026-08-16T00:00:00Z",
        }

        message = build_member_task_message(db, team, task, rework=True)

        assert "The user has answered your questions" in message
        assert "User response: Employee 001 needs two packs of A4 paper." in message
        assert "Reviewer feedback" not in message


def test_blackboard_topk_pinned_first_and_archived_excluded() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        for index in range(12):
            entry = TeamBlackboardEntry(
                team_id=team.id,
                tenant_id=team.tenant_id,
                content=f"Entry {index}",
                tags_json=[],
                source_type="human",
                pinned=(index == 0),  # Pin the oldest entry.
            )
            db.add(entry)
        archived = TeamBlackboardEntry(
            team_id=team.id,
            tenant_id=team.tenant_id,
            content="Archived entries",
            source_type="human",
            status="archived",
        )
        db.add(archived)
        db.commit()

        lines = blackboard_context_lines(db, team, "Any Task Text")
        assert len(lines) == 10
        # The oldest entry still makes the top K because it is pinned.
        assert any("Entry 0" in line for line in lines)
        assert all("Archived entries" not in line for line in lines)


def test_blackboard_tag_relevance_scoring() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        write_blackboard_entries(
            db,
            team=team,
            entries=[
                {"content": "Not Entries", "tags": ["Other"]},
                {"content": "Pricing-related entries", "tags": ["Pricing"]},
            ],
            source_type="human",
        )
        db.commit()
        lines = blackboard_context_lines(db, team, "Please study the pricing strategy")
        assert lines[0].endswith("Pricing-related entries")


# ---------- API ----------


def test_blackboard_api_crud_flow() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        admin = _admin_user()

        created = teams_api.create_blackboard_entry(
            team.id,
            TeamBlackboardEntryCreateRequest(
                tenant_id="tenant_demo", content="Competitor A charges CNY 99", tags=["Pricing"]
            ),
            db,
            admin,
        )
        assert len(created.entries) == 1
        assert created.skipped == []
        entry = created.entries[0]
        assert entry.source_type == "human"
        assert entry.tags == ["pricing"]
        assert entry.status == "active"
        assert entry.pinned is False

        # Deduplicate repeated direct writes.
        dup = teams_api.create_blackboard_entry(
            team.id,
            TeamBlackboardEntryCreateRequest(tenant_id="tenant_demo", content="Competitor A charges CNY 99"),
            db,
            admin,
        )
        assert dup.entries == []
        assert len(dup.skipped) == 1

        listed = teams_api.list_blackboard_entries(team.id, "tenant_demo", "active", db, admin)
        assert len(listed) == 1

        updated = teams_api.update_blackboard_entry(
            team.id,
            entry.id,
            TeamBlackboardEntryUpdateRequest(
                tenant_id="tenant_demo", content="Competitor A charges CNY 99 per month", pinned=True
            ),
            db,
            admin,
        )
        assert updated.content == "Competitor A charges CNY 99 per month"
        assert updated.pinned is True

        archived = teams_api.archive_blackboard_entry(
            team.id,
            entry.id,
            TeamBlackboardEntryArchiveRequest(tenant_id="tenant_demo"),
            db,
            admin,
        )
        assert archived.status == "archived"
        assert teams_api.list_blackboard_entries(team.id, "tenant_demo", "active", db, admin) == []
        archived_list = teams_api.list_blackboard_entries(
            team.id, "tenant_demo", "archived", db, admin
        )
        assert len(archived_list) == 1

        with pytest.raises(HTTPException) as exc_info:
            teams_api.list_blackboard_entries(team.id, "tenant_demo", "nonsense", db, admin)
        assert exc_info.value.status_code == 400


def test_blackboard_write_requires_manager_read_open_to_tenant() -> None:
    with _test_session() as db:
        team = _seed_team(db)  # The owner is user_admin.
        outsider = _admin_user_other()  # Same tenant, without owner or administrator privileges.

        with pytest.raises(HTTPException) as exc_info:
            teams_api.create_blackboard_entry(
                team.id,
                TeamBlackboardEntryCreateRequest(tenant_id="tenant_demo", content="x"),
                db,
                outsider,
            )
        assert exc_info.value.status_code == 403

        # An ordinary user in this tenant can read the entry.
        assert teams_api.list_blackboard_entries(team.id, "tenant_demo", "active", db, outsider) == []

        # Other tenants cannot read it.
        other_tenant_user = _admin_user()
        other_tenant_user.tenant_id = "tenant_other"
        with pytest.raises(HTTPException) as exc_info:
            teams_api.list_blackboard_entries(
                team.id, "tenant_demo", "active", db, other_tenant_user
            )
        assert exc_info.value.status_code == 403

        # A missing entry returns HTTP 404.
        with pytest.raises(HTTPException) as exc_info:
            teams_api.update_blackboard_entry(
                team.id,
                "bbentry_missing",
                TeamBlackboardEntryUpdateRequest(tenant_id="tenant_demo", pinned=True),
                db,
                _admin_user(),
            )
        assert exc_info.value.status_code == 404


def test_delete_team_cascades_blackboard() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        write_blackboard_entries(
            db, team=team, entries=[{"content": "Entry"}], source_type="human"
        )
        db.commit()
        assert teams_api.delete_team_endpoint(team.id, "tenant_demo", db, _admin_user()) == {
            "ok": True
        }
        assert db.exec(select(TeamBlackboardEntry)).all() == []
