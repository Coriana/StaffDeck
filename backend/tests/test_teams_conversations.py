from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlmodel import Session, select
from test_teams_api import (
    _admin_user,
    _make_task,
    _member_user,
    _seed_team,
    _stub_start_wakeup,
    _test_session,
)
from test_teams_bidding import (
    _award_reply,
    _bid_reply,
    _make_pool_task,
    _pending_wakes,
    _run_wake,
    _score_reply,
    _seed_pool_team,
)

from app.api import chat as chat_api
from app.api import teams as teams_api
from app.core import AgentLoop
from app.db.models import AgentEvent, AgentProfile, ChatSession, Message, TeamTask, TeamWakeEvent
from app.session.session_schema import ChatTurnRequest, ChatTurnResponse, SessionPublic
from app.teams import wakeup
from app.teams.schema import TeamTLChatRequest
from app.teams.service import add_member, create_team
from app.teams.wakeup import claim_wake_event, enqueue_wake_event


def _make_session(
    db: Session,
    *,
    session_id: str,
    team_id: str | None,
    agent_id: str,
    title: str,
    created_at: datetime,
    kind: str = "member_task",
) -> ChatSession:
    session = ChatSession(
        id=session_id,
        tenant_id="tenant_demo",
        user_id="user_admin",
        agent_id=agent_id,
        title=title,
        status="active",
        team_id=team_id,
        team_conversation_kind=kind if team_id else None,
        created_at=created_at,
    )
    db.add(session)
    return session


def _make_message(
    db: Session,
    *,
    session_id: str,
    message_id: str,
    role: str,
    content: str,
    created_at: datetime,
    metadata: dict | None = None,
) -> Message:
    row = Message(
        id=message_id,
        tenant_id="tenant_demo",
        session_id=session_id,
        role=role,
        content=content,
        metadata_json=dict(metadata or {}),
        created_at=created_at,
    )
    db.add(row)
    return row


# Team sessions created by background work


def test_member_task_and_tl_review_sessions_carry_team_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """The task and the leader's review belong to the originating team."""
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team)
        _stub_start_wakeup(monkeypatch)

        def fake_turn(*args, **kw):
            if kw["agent"].id == "agent_tl":
                return 'Review Approved\n```json\n{"team_review": {"verdict": "approve", "comment": "Approve"}}\n```'
            return "Execution report: Completed"

        monkeypatch.setattr(wakeup, "run_agent_turn", fake_turn)
        monkeypatch.setattr(wakeup, "_team_harness_outcome", lambda *a, **kw: "completed")
        wake = enqueue_wake_event(
            db, team=team, target_agent_id="agent_worker",
            trigger_type="task_assigned", payload={"task_id": task.id},
        )
        db.commit()
        assert claim_wake_event(db, wake.id) is True
        wakeup.execute_wake_event(db, db.get(TeamWakeEvent, wake.id))

        review_wake = db.exec(
            select(TeamWakeEvent).where(
                TeamWakeEvent.trigger_type == "task_report",
                TeamWakeEvent.status == "pending",
            )
        ).first()
        assert review_wake is not None
        assert claim_wake_event(db, review_wake.id) is True
        wakeup.execute_wake_event(db, db.get(TeamWakeEvent, review_wake.id))

        sessions = db.exec(select(ChatSession).where(ChatSession.team_id == team.id)).all()
        titles = {item.title for item in sessions}
        assert f"Team task: {task.title}" in titles
        assert f"Team task review: {task.title}" in titles
        db.refresh(task)
        assert task.status == "done"


def test_bid_request_and_award_sessions_carry_team_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without rebuttal rounds, submissions go straight to an award in the same team."""
    with _test_session() as db:
        team = _seed_pool_team(db, config={"bid_rebuttal_rounds": 0})
        task = _make_pool_task(db, team, title="Research")
        _stub_start_wakeup(monkeypatch)

        def fake_turn(*args, **kw):
            agent_id = kw["agent"].id
            if agent_id == "agent_tl":
                return _award_reply("agent_a")
            return _bid_reply(f"Proposal from {agent_id}")

        monkeypatch.setattr(wakeup, "run_agent_turn", fake_turn)
        wakeup.start_bidding(db, team, task)
        wakes = _pending_wakes(db, "bid_request")
        assert len(wakes) == 2
        for wake in wakes:
            _run_wake(db, wake.id)
        bid_sessions = db.exec(
            select(ChatSession).where(ChatSession.title.like("Team bidding:%"))
        ).all()
        assert len(bid_sessions) == 2
        assert all(item.team_id == team.id for item in bid_sessions)

        judge = _pending_wakes(db, "bid_judge")
        assert len(judge) == 1
        assert judge[0].payload_json["mode"] == "award"
        _run_wake(db, judge[0].id)
        award_sessions = db.exec(
            select(ChatSession).where(ChatSession.title.like("Team bid award:%"))
        ).all()
        assert len(award_sessions) == 1
        assert award_sessions[0].team_id == team.id
        assert teams_api._conversation_kind(award_sessions[0]) == "member_bid"


def test_bid_score_session_carries_team_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each round of bid scoring belongs to the originating team."""
    with _test_session() as db:
        team = _seed_pool_team(db)
        task = _make_pool_task(db, team, title="Research")
        _stub_start_wakeup(monkeypatch)

        def fake_turn(*args, **kw):
            agent_id = kw["agent"].id
            if agent_id == "agent_tl":
                return _score_reply(("agent_a", 9.0), ("agent_b", 8.0))
            return _bid_reply(f"Proposal from {agent_id}")

        monkeypatch.setattr(wakeup, "run_agent_turn", fake_turn)
        wakeup.start_bidding(db, team, task)
        for wake in _pending_wakes(db, "bid_request"):
            _run_wake(db, wake.id)
        judge = _pending_wakes(db, "bid_judge")
        assert len(judge) == 1
        assert judge[0].payload_json["mode"] == "score"
        _run_wake(db, judge[0].id)
        score_sessions = db.exec(
            select(ChatSession).where(ChatSession.title.like("Team bid scores:%"))
        ).all()
        assert len(score_sessions) == 1
        assert score_sessions[0].team_id == team.id
        assert teams_api._conversation_kind(score_sessions[0]) == "member_bid"


# Conversation list


def test_conversations_endpoint_kinds_preview_order_isolation() -> None:
    """Check conversation kinds, preview length, activity order and team isolation."""
    with _test_session() as db:
        team = _seed_team(db)
        base = datetime(2026, 1, 1, 12, 0, 0)
        s_tl = _make_session(
            db, session_id="sess_tl", team_id=team.id, agent_id="agent_tl",
            title=f"Team {team.name} · TL Chat", kind="tl_chat", created_at=base,
        )
        s_task = _make_session(
            db, session_id="sess_task", team_id=team.id, agent_id="agent_worker",
            title="Team task: Draft a proposal", created_at=base,
        )
        s_review = _make_session(
            db, session_id="sess_review", team_id=team.id, agent_id="agent_tl",
            title="Team task review: Draft a proposal", kind="tl_review", created_at=base + timedelta(minutes=1),
        )
        s_bid = _make_session(
            db, session_id="sess_bid", team_id=team.id, agent_id="agent_worker",
            title="Team bidding: Draft a proposal", kind="member_bid", created_at=base,
        )
        # Associate the task with the member's execution session.
        task = TeamTask(
            team_id=team.id,
            tenant_id="tenant_demo",
            title="Draft a proposal",
            status="in_progress",
            created_by_user_id="user_admin",
            created_by_tl=True,
            assignee_agent_id="agent_worker",
            session_id=s_task.id,
        )
        db.add(task)
        # The other team's more recent conversation must not appear.
        team2 = create_team(
            db, tenant_id="tenant_demo", name="Another team",
            description=None, owner_user_id="user_admin",
        )
        add_member(db, team2, agent_id="agent_worker2", role="leader")
        s_other = _make_session(
            db, session_id="sess_other", team_id=team2.id, agent_id="agent_worker2",
            title="Team task: Other tasks", created_at=base + timedelta(minutes=10),
        )
        _make_message(
            db, session_id=s_other.id, message_id="msg_other",
            role="assistant", content="External team message", created_at=base + timedelta(minutes=10),
        )
        _make_message(
            db, session_id=s_tl.id, message_id="msg_tl", role="user",
            content="Hello TL", created_at=base + timedelta(minutes=4),
        )
        _make_message(
            db, session_id=s_task.id, message_id="msg_task", role="assistant",
            content="A" * 100, created_at=base + timedelta(minutes=2),
        )
        _make_message(
            db, session_id=s_bid.id, message_id="msg_bid", role="assistant",
            content="My bid", created_at=base + timedelta(minutes=3),
        )
        db.commit()

        # Ordinary members of this tenant can read the team's conversations.
        response = teams_api.list_team_conversations(team.id, "tenant_demo", db, _member_user())
        assert response.team_id == team.id
        assert response.team_name == team.name
        assert response.tl is not None
        assert response.tl.agent_id == "agent_tl"
        assert response.tl.agent_name == "TL"
        assert response.tl.session_id == s_tl.id

        by_id = {item.session_id: item for item in response.conversations}
        assert set(by_id) == {s_tl.id, s_task.id, s_review.id, s_bid.id}
        assert by_id[s_tl.id].kind == "tl_chat"
        assert by_id[s_task.id].kind == "member_task"
        assert by_id[s_review.id].kind == "tl_review"
        assert by_id[s_bid.id].kind == "member_bid"
        assert by_id[s_tl.id].agent_name == "TL"
        assert by_id[s_task.id].agent_name == "Worker"
        assert by_id[s_task.id].task_id == task.id
        assert by_id[s_task.id].task_status == "in_progress"
        assert by_id[s_task.id].needs_input is False
        assert by_id[s_task.id].pending_question is None
        assert by_id[s_bid.id].task_id is None
        assert by_id[s_task.id].created_at == base
        # Previews contain at most 80 characters and are empty for a new session.
        assert by_id[s_task.id].preview == "A" * 80
        assert by_id[s_review.id].preview == ""
        # Order by last activity, falling back to the session creation time.
        assert [item.session_id for item in response.conversations] == [
            s_tl.id,
            s_bid.id,
            s_task.id,
            s_review.id,
        ]

        # The other team has a leader but has not opened its leader chat.
        other = teams_api.list_team_conversations(team2.id, "tenant_demo", db, _member_user())
        assert [item.session_id for item in other.conversations] == [s_other.id]
        assert other.tl is not None
        assert other.tl.agent_id == "agent_worker2"
        assert other.tl.session_id is None


def test_conversations_expose_member_question_waiting_for_user_input() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        base = datetime(2026, 1, 1, 12, 0, 0)
        session = _make_session(
            db,
            session_id="sess_needs_input",
            team_id=team.id,
            agent_id="agent_worker",
            title="Team task: Procurement of goods",
            created_at=base,
        )
        task = TeamTask(
            team_id=team.id,
            tenant_id="tenant_demo",
            title="Procurement of goods",
            status="escalated",
            created_by_user_id="user_admin",
            created_by_tl=True,
            assignee_agent_id="agent_worker",
            session_id=session.id,
            report_json={
                "needs_input": True,
                "full_reply": "Please provide a list of staff numbers and items.",
            },
        )
        db.add(task)
        _make_message(
            db,
            session_id=session.id,
            message_id="msg_needs_input_prompt",
            role="user",
            content="Complete the following team task: Procurement of goods.",
            created_at=base + timedelta(seconds=1),
        )
        db.commit()

        response = teams_api.list_team_conversations(
            team.id, "tenant_demo", db, _member_user()
        )
        row = next(item for item in response.conversations if item.session_id == session.id)

        assert row.task_status == "escalated"
        assert row.needs_input is True
        assert row.pending_question == "Please provide a list of staff numbers and items."
        # Omit internal task prompts from the member's reply preview.
        assert row.preview == ""


def test_conversation_stream_returns_incremental_member_reply() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        base = datetime(2026, 1, 1, 12, 0, 0)
        session = _make_session(
            db,
            session_id="sess_streaming_member",
            team_id=team.id,
            agent_id="agent_worker",
            title="Team task: Organize the purchase list",
            created_at=base,
        )
        db.add_all(
            [
                AgentEvent(
                    tenant_id="tenant_demo",
                    session_id=session.id,
                    event_type="user_message_received",
                    payload_json={"message_id": "turn_stream", "turn_id": "turn_stream"},
                    created_at=base + timedelta(seconds=1),
                ),
                AgentEvent(
                    tenant_id="tenant_demo",
                    session_id=session.id,
                    event_type="stream_delta",
                    payload_json={"turn_id": "turn_stream", "content": "Organizing "},
                    created_at=base + timedelta(seconds=2),
                ),
                AgentEvent(
                    tenant_id="tenant_demo",
                    session_id=session.id,
                    event_type="stream_delta",
                    payload_json={"turn_id": "turn_stream", "content": "the purchase list"},
                    created_at=base + timedelta(seconds=3),
                ),
            ]
        )
        db.commit()

        running = teams_api.get_team_conversation_stream(
            team.id, session.id, "tenant_demo", db, _member_user()
        )
        assert running.status == "running"
        assert running.content == "Organizing the purchase list"

        db.add(
            AgentEvent(
                tenant_id="tenant_demo",
                session_id=session.id,
                event_type="stream_end",
                payload_json={"turn_id": "turn_stream"},
                created_at=base + timedelta(seconds=4),
            )
        )
        db.commit()

        completed = teams_api.get_team_conversation_stream(
            team.id, session.id, "tenant_demo", db, _member_user()
        )
        assert completed.status == "completed"
        assert completed.content == "Organizing the purchase list"


# Conversation messages


def test_conversation_messages_endpoint_order_and_isolation() -> None:
    """Sort by creation time and reject unrelated conversations with HTTP 404."""
    with _test_session() as db:
        team = _seed_team(db)
        base = datetime(2026, 1, 1, 12, 0, 0)
        session = _make_session(
            db, session_id="sess_msg", team_id=team.id, agent_id="agent_worker",
            title="Team task: Draft a proposal", created_at=base,
        )
        # Insert out of order to check the endpoint's sorting.
        _make_message(
            db, session_id=session.id, message_id="m2", role="assistant",
            content="Article II", created_at=base + timedelta(minutes=2),
        )
        _make_message(
            db, session_id=session.id, message_id="m1", role="user",
            content="Article I", created_at=base + timedelta(minutes=1),
        )
        team2 = create_team(
            db, tenant_id="tenant_demo", name="Isolation team",
            description=None, owner_user_id="user_admin",
        )
        other = _make_session(
            db, session_id="sess_x", team_id=team2.id, agent_id="agent_worker",
            title="Team task: External", created_at=base,
        )
        plain = _make_session(
            db, session_id="sess_plain", team_id=None, agent_id="agent_worker",
            title="Normal Session", created_at=base,
        )
        db.commit()

        rows = teams_api.list_team_conversation_messages(
            team.id, session.id, "tenant_demo", db, _member_user()
        )
        assert [row.id for row in rows] == ["m1", "m2"]
        assert rows[0].role == "user"
        assert rows[0].content == "Article I"
        assert rows[1].role == "assistant"

        with pytest.raises(HTTPException) as exc_info:
            teams_api.list_team_conversation_messages(
                team.id, other.id, "tenant_demo", db, _admin_user()
            )
        assert exc_info.value.status_code == 404

        with pytest.raises(HTTPException) as exc_info:
            teams_api.list_team_conversation_messages(
                team.id, plain.id, "tenant_demo", db, _admin_user()
            )
        assert exc_info.value.status_code == 404

        with pytest.raises(HTTPException) as exc_info:
            teams_api.list_team_conversation_messages(
                team.id, "sess_missing", "tenant_demo", db, _admin_user()
            )
        assert exc_info.value.status_code == 404


def test_conversation_messages_reuse_chat_metadata_and_hide_only_team_control_json() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        base = datetime(2026, 1, 1, 12, 0, 0)
        session = _make_session(
            db,
            session_id="sess_structured_reply",
            team_id=team.id,
            agent_id="agent_worker",
            title="Team task: Organize policies",
            created_at=base,
        )
        _make_message(
            db,
            session_id=session.id,
            message_id="msg_structured_reply",
            role="assistant",
            content=(
                "## Policy summary\n\nSubmit your receipts within 30 days [1].\n"
                '```json\n{"example": true}\n```\n'
                '```json\n{"team_tasks": [{"title": "Internal control block"}]}\n```'
            ),
            metadata={
                "turn_id": "turn_structured_reply",
                "knowledge_citations": [
                    {"id": "1", "label": "1", "title": "Reimbursement policy", "excerpt": "Policy text"}
                ],
                "harness_artifacts": [
                    {
                        "type": "workspace_file",
                        "task_frame_id": "frame_1",
                        "path": "results/policy.md",
                    }
                ],
            },
            created_at=base + timedelta(seconds=1),
        )
        db.commit()

        [row] = teams_api.list_team_conversation_messages(
            team.id, session.id, "tenant_demo", db, _member_user()
        )

        assert row.turn_id == "turn_structured_reply"
        assert row.metadata["knowledge_citations"][0]["title"] == "Reimbursement policy"
        assert row.metadata["harness_artifacts"][0]["path"] == "results/policy.md"
        assert '"example": true' in row.content
        assert "team_tasks" not in row.content

# Interactive team chat


def test_chat_turn_allows_tenant_member_on_team_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """A member with access to the lead can use the team chat but not another user's private chat."""
    with _test_session() as db:
        team = _seed_team(db)
        leader = db.get(AgentProfile, "agent_tl")
        leader.metadata_json = {"owner_user_id": "user_admin", "published_to_gallery": True}
        db.add(leader)
        session = _make_session(
            db, session_id="sess_shared_tl", team_id=team.id, agent_id="agent_tl",
            title="Operations planning", kind="tl_chat", created_at=datetime(2026, 1, 1),
        )
        member = _member_user()
        db.add(member)
        db.commit()
        _stub_start_wakeup(monkeypatch)
        monkeypatch.setattr(chat_api, "_schedule_session_title_summary", lambda *a, **kw: None)

        def fake_handle_turn(self, request):
            return ChatTurnResponse(
                reply="Understood. Let us discuss the plan first.",
                session_id=request.session_id,
                session_state=SessionPublic(
                    session_id=request.session_id, tenant_id=request.tenant_id
                ),
            )

        monkeypatch.setattr(AgentLoop, "handle_turn", fake_handle_turn)
        # This conversation was created by an administrator in the same tenant.
        response = chat_api.chat_turn(
            ChatTurnRequest(
                tenant_id="tenant_demo",
                session_id=session.id,
                client_turn_id="ct_member_1",
                message="Let’s talk about planning",
            ),
            member,
            db,
        )
        assert response.reply == "Understood. Let us discuss the plan first."

        private = _make_session(
            db, session_id="sess_private", team_id=None, agent_id="agent_tl",
            title="Direct message", created_at=datetime(2026, 1, 1),
        )
        db.commit()
        with pytest.raises(HTTPException) as exc_info:
            chat_api.chat_turn(
                ChatTurnRequest(
                    tenant_id="tenant_demo",
                    session_id=private.id,
                    client_turn_id="ct_member_2",
                    message="Hello",
                ),
                member,
                db,
            )
        assert exc_info.value.status_code == 404


# Write access and isolation for teams with a shared leader


def test_chat_turn_and_stream_reject_non_tl_team_sessions() -> None:
    """Task, bid and review sessions must reject both regular and streamed messages."""
    with _test_session() as db:
        team = _seed_team(db)
        base = datetime(2026, 1, 1, 12, 0, 0)
        sessions = [
            _make_session(
                db, session_id="sess_ro_task", team_id=team.id, agent_id="agent_worker",
                title="Team task: Document TL Chat", created_at=base,
            ),
            _make_session(
                db, session_id="sess_ro_review", team_id=team.id, agent_id="agent_tl",
                title="Team task review: Draft a proposal", kind="tl_review", created_at=base,
            ),
            _make_session(
                db, session_id="sess_ro_bid", team_id=team.id, agent_id="agent_worker",
                title="Team bidding: Draft a proposal", kind="member_bid", created_at=base,
            ),
        ]
        db.commit()

        for session in sessions:
            with pytest.raises(HTTPException) as exc_info:
                chat_api.chat_turn(
                    ChatTurnRequest(
                        tenant_id="tenant_demo",
                        session_id=session.id,
                        client_turn_id=f"ct_ro_{session.id}",
                        message="I would like to add a comment.",
                    ),
                    _member_user(),
                    db,
                )
            assert exc_info.value.status_code == 403
            with pytest.raises(HTTPException) as exc_info:
                chat_api.chat_stream(
                    ChatTurnRequest(
                        tenant_id="tenant_demo",
                        session_id=session.id,
                        client_turn_id=f"cs_ro_{session.id}",
                        message="I would like to add a comment.",
                    ),
                    _member_user(),
                    db,
                )
            assert exc_info.value.status_code == 403


def test_tl_chat_rejects_session_from_other_team_with_shared_tl() -> None:
    """A shared leader does not allow one team to reuse another team's conversation."""
    with _test_session() as db:
        team_a = _seed_team(db)
        team_b = create_team(
            db, tenant_id="tenant_demo", name="Share TL Team B",
            description=None, owner_user_id="user_admin",
        )
        add_member(db, team_b, agent_id="agent_tl", role="leader")
        session_a = _make_session(
            db, session_id="sess_tl_a", team_id=team_a.id, agent_id="agent_tl",
            title=f"Team {team_a.name} · TL Chat", kind="tl_chat", created_at=datetime(2026, 1, 1),
        )
        db.commit()

        with pytest.raises(HTTPException) as exc_info:
            teams_api.tl_chat_endpoint(
                team_b.id,
                TeamTLChatRequest(
                    tenant_id="tenant_demo",
                    message="Assign a task to team B.",
                    session_id=session_a.id,
                ),
                db,
                _admin_user(),
            )
        assert exc_info.value.status_code == 404


def test_team_threads_scope_tl_sessions_by_team_with_shared_tl() -> None:
    """Each leader conversation must appear only once, under its own team."""
    with _test_session() as db:
        team_a = _seed_team(db)
        team_b = create_team(
            db, tenant_id="tenant_demo", name="Share TL Team B",
            description=None, owner_user_id="user_admin",
        )
        add_member(db, team_b, agent_id="agent_tl", role="leader")
        base = datetime(2026, 1, 1, 12, 0, 0)
        session_a = _make_session(
            db, session_id="sess_thread_a", team_id=team_a.id, agent_id="agent_tl",
            title=f"Team {team_a.name} · TL Chat", kind="tl_chat", created_at=base,
        )
        session_b = _make_session(
            db, session_id="sess_thread_b", team_id=team_b.id, agent_id="agent_tl",
            title=f"Team {team_b.name} · TL Chat", kind="tl_chat", created_at=base,
        )
        db.commit()

        threads = teams_api.list_team_threads("tenant_demo", db, _member_user())
        tl_threads = [item for item in threads if item.kind == "tl_chat"]
        by_session = {item.session_id: item.team_id for item in tl_threads}
        assert by_session == {session_a.id: team_a.id, session_b.id: team_b.id}
