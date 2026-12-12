from __future__ import annotations

import json
from datetime import timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.api import teams as teams_api
from app.channels.adapters.feishu import FeishuAdapter
from app.channels.service_outbox import run_delivery_daemon, stage_channel_delivery
from app.core import AgentLoop
from app.db.models import (
    AgentEvent,
    AgentProfile,
    ChannelBinding,
    ChannelDelivery,
    ChannelInboundEvent,
    ChatSession,
    HarnessInvocationRecord,
    Message,
    Team,
    TeamRun,
    TeamTask,
    TeamTaskEvent,
    TeamWakeEvent,
    Tenant,
    User,
    utc_now,
)
from app.session.session_schema import (
    ChatTurnRequest,
    ChatTurnResponse,
    PlannedTaskFrame,
    SessionPublic,
)
from app.teams import wakeup
from app.teams.schema import (
    ReviewOverrideRequest,
    TeamCreateRequest,
    TeamLeaderUpdateRequest,
    TeamMemberAddRequest,
    TeamTaskResumeRequest,
    TeamTLChatRequest,
    TeamUpdateRequest,
)
from app.teams.service import (
    TeamTaskTransitionError,
    add_member,
    apply_task_transition,
    create_team,
    parse_tl_review,
    parse_tl_task_assignments,
    set_leader,
    task_activation_state,
)
from app.teams.wakeup import (
    claim_wake_event,
    dispatch_pending_wake_events,
    enqueue_wake_event,
    execute_wake_event,
    recover_orphaned_wake_events,
)


def _test_session() -> Session:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    return Session(engine)


def _admin_user() -> User:
    return User(
        id="user_admin", tenant_id="tenant_demo", username="ops", role="admin", password_hash="test"
    )


def _member_user() -> User:
    return User(
        id="user_member",
        tenant_id="tenant_demo",
        username="member",
        role="member",
        password_hash="test",
    )


def _seed_agents(db: Session) -> None:
    db.add(Tenant(id="tenant_demo", name="Demo"))
    db.add(Tenant(id="tenant_other", name="Other"))
    db.add(_admin_user())
    db.add(AgentProfile(id="agent_tl", tenant_id="tenant_demo", name="TL"))
    db.add(AgentProfile(id="agent_worker", tenant_id="tenant_demo", name="Worker"))
    db.add(AgentProfile(id="agent_worker2", tenant_id="tenant_demo", name="Worker2"))
    db.add(AgentProfile(id="agent_outside", tenant_id="tenant_other", name="Outsider"))
    db.commit()


def _seed_team(db: Session) -> Team:
    _seed_agents(db)
    team = create_team(
        db,
        tenant_id="tenant_demo",
        name="Growth Team",
        description=None,
        owner_user_id="user_admin",
    )
    add_member(db, team, agent_id="agent_tl", role="leader")
    add_member(db, team, agent_id="agent_worker")
    return team


def _make_task(db: Session, team: Team, *, status: str = "pending") -> TeamTask:
    task = TeamTask(
        team_id=team.id,
        tenant_id=team.tenant_id,
        title="Research competition",
        description="Output research report",
        status=status,
        created_by_user_id="user_admin",
        created_by_tl=True,
        assignee_agent_id="agent_worker",
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return task


def _stub_start_wakeup(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record wake-ups synchronously rather than starting background threads."""
    started: list[str] = []
    def record(wake_id, *, db=None):
        started.append(wake_id)

    monkeypatch.setattr(wakeup, "start_wakeup_async", record)
    monkeypatch.setattr(teams_api, "start_wakeup_async", record)
    return started


# ---------- Teams and members CRUD ----------


def test_team_crud_and_unique_name() -> None:
    with _test_session() as db:
        _seed_agents(db)
        admin = _admin_user()
        team = teams_api.create_team_endpoint(
            TeamCreateRequest(tenant_id="tenant_demo", name="Growth Team"), db, admin
        )
        assert team.owner_user_id == "user_admin"
        assert team.status == "active"

        with pytest.raises(HTTPException) as exc_info:
            teams_api.create_team_endpoint(
                TeamCreateRequest(tenant_id="tenant_demo", name="Growth Team"), db, admin
            )
        assert exc_info.value.status_code == 409

        teams = teams_api.list_teams("tenant_demo", db, admin)
        assert [item.name for item in teams] == ["Growth Team"]

        detail = teams_api.get_team_endpoint(team.id, "tenant_demo", db, admin)
        assert detail.id == team.id

        updated = teams_api.update_team_endpoint(
            team.id,
            TeamUpdateRequest(tenant_id="tenant_demo", description="Responsible for growth"),
            db,
            admin,
        )
        assert updated.description == "Responsible for growth"

        assert teams_api.delete_team_endpoint(team.id, "tenant_demo", db, admin) == {"ok": True}
        assert teams_api.list_teams("tenant_demo", db, admin) == []


def test_delete_team_cascades_members_and_tasks() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team)
        enqueue_wake_event(
            db, team=team, target_agent_id="agent_worker",
            trigger_type="task_assigned", payload={"task_id": task.id},
        )
        db.commit()
        assert teams_api.delete_team_endpoint(team.id, "tenant_demo", db, _admin_user()) == {
            "ok": True
        }
        assert db.get(TeamTask, task.id) is None
        assert db.exec(select(TeamWakeEvent)).all() == []


def test_member_add_remove_and_constraints() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        admin = _admin_user()

        with pytest.raises(HTTPException) as exc_info:
            teams_api.add_member_endpoint(
                team.id,
                TeamMemberAddRequest(tenant_id="tenant_demo", agent_id="agent_worker"),
                db,
                admin,
            )
        assert exc_info.value.status_code == 409

        with pytest.raises(HTTPException) as exc_info:
            teams_api.add_member_endpoint(
                team.id,
                TeamMemberAddRequest(tenant_id="tenant_demo", agent_id="agent_outside"),
                db,
                admin,
            )
        assert exc_info.value.status_code == 404

        member = teams_api.add_member_endpoint(
            team.id,
            TeamMemberAddRequest(tenant_id="tenant_demo", agent_id="agent_worker2"),
            db,
            admin,
        )
        assert member.role == "member"
        assert member.agent_name == "Worker2"

        assert teams_api.remove_member_endpoint(
            team.id, "agent_worker2", "tenant_demo", db, admin
        ) == {"ok": True}


def test_leader_uniqueness_and_reassign() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        add_member(db, team, agent_id="agent_worker2")
        admin = _admin_user()

        leader = teams_api.set_leader_endpoint(
            team.id,
            TeamLeaderUpdateRequest(tenant_id="tenant_demo", agent_id="agent_worker2"),
            db,
            admin,
        )
        assert leader.role == "leader"

        detail = teams_api.get_team_endpoint(team.id, "tenant_demo", db, admin)
        leaders = [item for item in detail.members if item.role == "leader"]
        assert len(leaders) == 1
        assert leaders[0].agent_id == "agent_worker2"
        old_tl = next(item for item in detail.members if item.agent_id == "agent_tl")
        assert old_tl.role == "member"

        # Employees outside this team cannot become its leader.
        with pytest.raises(HTTPException) as exc_info:
            set_leader(db, team, "agent_outside")
        assert exc_info.value.status_code == 404


def test_manage_permission_owner_or_admin() -> None:
    with _test_session() as db:
        _seed_agents(db)
        team = teams_api.create_team_endpoint(
            TeamCreateRequest(tenant_id="tenant_demo", name="Growth Team"), db, _member_user()
        )
        # A member who does not own the team cannot edit it.
        with pytest.raises(HTTPException) as exc_info:
            teams_api.update_team_endpoint(
                team.id,
                TeamUpdateRequest(tenant_id="tenant_demo", description="x"),
                db,
                _admin_user_other(),
            )
        assert exc_info.value.status_code == 403
        # Team owners do not need administrator privileges to edit their own team.
        updated = teams_api.update_team_endpoint(
            team.id,
            TeamUpdateRequest(tenant_id="tenant_demo", description="y"),
            db,
            _member_user(),
        )
        assert updated.description == "y"


def _admin_user_other() -> User:
    return User(
        id="user_other",
        tenant_id="tenant_demo",
        username="other",
        role="member",
        password_hash="test",
    )


# Task state transitions


def test_task_state_machine_transitions() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team)
        kwargs = {"actor_type": "agent", "actor_id": "agent_worker", "event_type": "test"}

        with pytest.raises(TeamTaskTransitionError):
            apply_task_transition(db, task, "done", **kwargs)
        # A pending task can enter the bidding pool.
        apply_task_transition(db, task, "bidding", **kwargs)
        apply_task_transition(db, task, "pending", **kwargs)

        apply_task_transition(db, task, "in_progress", **kwargs)
        apply_task_transition(db, task, "review", **kwargs)
        apply_task_transition(db, task, "rework", **kwargs)
        apply_task_transition(db, task, "in_progress", **kwargs)
        apply_task_transition(db, task, "review", **kwargs)
        apply_task_transition(db, task, "done", **kwargs)
        assert task.version == 8
        with pytest.raises(TeamTaskTransitionError):
            apply_task_transition(db, task, "in_progress", **kwargs)


# Parse structured leader replies


def test_parse_tl_task_assignments_ok() -> None:
    reply = (
        "I will break this into tasks.\n"
        '```json\n{"team_tasks": [{"title": "Research", "description": "Competition analysis", '
        '"assignee_agent_id": "agent_worker"}]}\n```'
    )
    tasks = parse_tl_task_assignments(reply)
    assert tasks == [
        {"title": "Research", "description": "Competition analysis", "assignee_agent_id": "agent_worker"}
    ]


def test_parse_tl_task_assignments_keeps_dependency_graph_fields() -> None:
    reply = (
        '```json\n{"team_tasks": ['
        '{"client_ref": "source", "title": "Data collection", '
        '"assignee_agent_id": "agent_worker"}, '
        '{"client_ref": "summary", "title": "Summary conclusions", '
        '"assignee_agent_id": "agent_worker2", "depends_on": ["source"], '
        '"activation_condition": {"type": "minimum_succeeded", "minimum": 1}}'
        "]}\n```"
    )

    assert parse_tl_task_assignments(reply)[1] == {
        "client_ref": "summary",
        "title": "Summary conclusions",
        "assignee_agent_id": "agent_worker2",
        "depends_on": ["source"],
        "activation_condition": {"type": "minimum_succeeded", "minimum": 1},
    }


def test_parse_tl_task_assignments_no_block_or_bad_json() -> None:
    assert parse_tl_task_assignments("Plain text without a code block") == []
    assert parse_tl_task_assignments('```json\n{"team_tasks": [It’s broken\n```') == []
    # Skip missing titles and leave unassigned tasks available for bidding.
    reply = '```json\n{"team_tasks": [{"title": "", "assignee_agent_id": "a"}, {"title": "x"}]}\n```'
    assert parse_tl_task_assignments(reply) == [{"title": "x"}]


def test_parse_tl_review() -> None:
    reply = 'Review complete\n```json\n{"team_review": {"verdict": "rework", "comment": "Redo"}}\n```'
    assert parse_tl_review(reply) == {"verdict": "rework", "comment": "Redo"}
    assert parse_tl_review("This reply has no review block.") is None
    assert parse_tl_review('```json\n{"team_review": {"verdict": "unknown"}}\n```') is None


# Leader chat


def test_tl_chat_creates_tasks_and_wakes(monkeypatch: pytest.MonkeyPatch) -> None:
    with _test_session() as db:
        team = _seed_team(db)
        started = _stub_start_wakeup(monkeypatch)

        def fake_handle_turn(self, request):
            assert request.interaction_mode == "team_tl"
            assert request.message == "Help me with the competition"
            # Supply the roster through the runtime context, not the visible message.
            assert "agent_worker" in (request.context_injection or "")
            reply = (
                "I will assign the research to Worker.\n"
                '```json\n{"team_tasks": [{"title": "Competition research", '
                '"assignee_agent_id": "agent_worker"}, '
                '{"title": "Outsider assignment", "assignee_agent_id": "agent_outside"}]}\n```'
            )
            return ChatTurnResponse(
                reply=reply,
                session_id=request.session_id,
                session_state=SessionPublic(
                    session_id=request.session_id, tenant_id=request.tenant_id
                ),
            )

        monkeypatch.setattr(AgentLoop, "handle_turn", fake_handle_turn)

        response = teams_api.tl_chat_endpoint(
            team.id,
            TeamTLChatRequest(tenant_id="tenant_demo", message="Help me with the competition"),
            db,
            _admin_user(),
        )
        # Ignore assignments to employees outside the team.
        assert len(response.created_tasks) == 1
        task = response.created_tasks[0]
        assert task.status == "pending"
        assert task.assignee_agent_id == "agent_worker"
        assert task.created_by_tl is True
        assert "```json" not in response.reply

        wakes = db.exec(select(TeamWakeEvent)).all()
        assert len(wakes) == 1
        assert wakes[0].trigger_type == "task_assigned"
        assert wakes[0].status == "pending"
        assert wakes[0].payload_json["task_id"] == task.id
        assert started == [wakes[0].id]

        # Check that the assignment was audited.
        detail = teams_api.get_team_task(team.id, task.id, "tenant_demo", db, _admin_user())
        assert [item.event_type for item in detail.events] == ["task_created"]


def test_tl_chat_does_not_repair_natural_language_into_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A clarification question containing task keywords is not an assignment."""
    with _test_session() as db:
        team = _seed_team(db)
        started = _stub_start_wakeup(monkeypatch)
        requests: list[ChatTurnRequest] = []

        def fake_handle_turn(self, request):
            requests.append(request)
            return ChatTurnResponse(
                reply=(
                    "I will compare prices and arrange the purchase. Administration will handle reimbursement. "
                    "What kind of goods do you want to buy?"
                ),
                session_id=request.session_id,
                session_state=SessionPublic(
                    session_id=request.session_id,
                    tenant_id=request.tenant_id,
                    awaiting_input={"question": "What kind of goods do you want to buy?"},
                ),
            )

        monkeypatch.setattr(AgentLoop, "handle_turn", fake_handle_turn)
        response = teams_api.tl_chat_endpoint(
            team.id,
            TeamTLChatRequest(
                tenant_id="tenant_demo",
                message="I need to buy supplies and get reimbursed by Administration.",
            ),
            db,
            _admin_user(),
        )

        assert len(requests) == 1
        assert response.created_tasks == []
        assert db.exec(select(TeamTask)).all() == []
        assert db.exec(select(TeamWakeEvent)).all() == []
        assert started == []


def test_tl_chat_blocks_dependent_tasks_until_predecessor_completes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _test_session() as db:
        team = _seed_team(db)
        add_member(db, team, agent_id="agent_worker2")
        started = _stub_start_wakeup(monkeypatch)

        def fake_handle_turn(self, request):
            reply = (
                "I have scheduled the report after data collection.\n"
                '```json\n{"team_tasks": ['
                '{"client_ref": "collect", "title": "Data collection", '
                '"assignee_agent_id": "agent_worker"}, '
                '{"client_ref": "publish", "title": "Publication of the report", '
                '"assignee_agent_id": "agent_worker2", "depends_on": ["collect"], '
                '"activation_condition": {"type": "all_succeeded"}}'
                "]}\n```"
            )
            return ChatTurnResponse(
                reply=reply,
                session_id=request.session_id,
                session_state=SessionPublic(
                    session_id=request.session_id, tenant_id=request.tenant_id
                ),
            )

        monkeypatch.setattr(AgentLoop, "handle_turn", fake_handle_turn)
        response = teams_api.tl_chat_endpoint(
            team.id,
            TeamTLChatRequest(tenant_id="tenant_demo", message="Collect the data first, then publish the report."),
            db,
            _admin_user(),
        )
        by_title = {item.title: item for item in response.created_tasks}
        source = db.get(TeamTask, by_title["Data collection"].id)
        dependent = db.get(TeamTask, by_title["Publication of the report"].id)
        assert source is not None and dependent is not None
        assert source.status == "pending"
        assert dependent.status == "blocked"
        assert dependent.depends_on_task_ids_json == [source.id]
        assert len(started) == 1

        for status in ("in_progress", "review", "done"):
            apply_task_transition(
                db,
                source,
                status,
                actor_type="agent",
                actor_id="agent_worker",
                event_type=f"test_{status}",
            )
        db.commit()
        activated = wakeup.activate_ready_tasks(db, team)
        db.refresh(dependent)

        assert [task.id for task in activated] == [dependent.id]
        assert dependent.status == "pending"
        assert len(started) == 2
        wakes = [
            item
            for item in db.exec(select(TeamWakeEvent)).all()
            if item.payload_json.get("task_id") == dependent.id
        ]
        assert len(wakes) == 1


def test_publish_team_planner_frames_persists_parallel_and_serial_dag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _test_session() as db:
        team = _seed_team(db)
        add_member(db, team, agent_id="agent_worker2")
        started = _stub_start_wakeup(monkeypatch)
        session = ChatSession(
            id="session-team-plan",
            tenant_id=team.tenant_id,
            user_id="user_admin",
            agent_id="agent_tl",
            team_id=team.id,
            title=f"Team {team.name} · TL Chat",
            team_conversation_kind="tl_chat",
        )
        db.add(session)
        db.commit()
        frames = [
            PlannedTaskFrame(
                task_id="collect",
                kind="conversation",
                user_intent="Collection of institutional information",
                requirements=["Retrieving and sorting the original system"],
                execution_target="team_member",
                assignee_agent_id="agent_worker",
            ),
            PlannedTaskFrame(
                task_id="analyze",
                kind="conversation",
                user_intent="Analysis of system differences",
                requirements=["Information-based variance analysis"],
                depends_on_task_ids=["collect"],
                execution_target="team_member",
                assignee_agent_id="agent_worker2",
                activation_condition={"type": "all_succeeded"},
            ),
        ]

        result = wakeup.publish_team_planner_frames(
            db,
            team=team,
            session=session,
            source_turn_id="message-source",
            created_by_user_id="user_admin",
            frames=frames,
        )

        assert result is not None
        run = db.get(TeamRun, result.run_id)
        assert run is not None
        assert run.status == "running"
        tasks = list(
            db.exec(
                select(TeamTask)
                .where(TeamTask.team_run_id == run.id)
                .order_by(TeamTask.created_at)
            ).all()
        )
        assert [task.status for task in tasks] == ["pending", "blocked"]
        assert tasks[1].depends_on_task_ids_json == [tasks[0].id]
        assert tasks[1].activation_condition_json == {"type": "all_succeeded"}
        wakes = db.exec(select(TeamWakeEvent)).all()
        assert len(wakes) == 1
        assert wakes[0].payload_json == {
            "task_id": tasks[0].id,
            "team_run_id": run.id,
            "_runtime_context": {"actor_id": "user_admin", "binding": None},
        }
        assert started == [wakes[0].id]

        repeated = wakeup.publish_team_planner_frames(
            db,
            team=team,
            session=session,
            source_turn_id="message-source",
            created_by_user_id="user_admin",
            frames=frames,
        )
        assert repeated == result
        assert len(db.exec(select(TeamTask)).all()) == 2
        assert len(db.exec(select(TeamWakeEvent)).all()) == 1


def test_member_task_message_includes_completed_dependency_outputs() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        source = _make_task(db, team, status="done")
        source.report_json = {
            "full_reply": "I found version three of the procurement policy.",
            "citations": [{"title": "Procurement systems"}],
            "artifacts": [{"path": "results/policy.md"}],
        }
        db.add(source)
        db.commit()
        dependent = TeamTask(
            team_id=team.id,
            tenant_id=team.tenant_id,
            title="System of analysis",
            status="blocked",
            assignee_agent_id="agent_worker",
            depends_on_task_ids_json=[source.id],
        )
        db.add(dependent)
        db.commit()

        message = wakeup.build_member_task_message(db, team, dependent, rework=False)

        assert "Results from prerequisite tasks" in message
        assert "I found version three of the procurement policy" in message
        assert "Procurement systems" in message
        assert "results/policy.md" in message


def test_team_progress_message_updates_after_each_member_result() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        tl_session = ChatSession(
            id="session-progress-tl",
            tenant_id=team.tenant_id,
            user_id="user_admin",
            agent_id="agent_tl",
            team_id=team.id,
            title=f"Team {team.name} · TL Chat",
            team_conversation_kind="tl_chat",
        )
        run = TeamRun(
            id="team-run-progress",
            team_id=team.id,
            tenant_id=team.tenant_id,
            tl_session_id=tl_session.id,
            source_turn_id="source-turn-progress",
            created_by_user_id="user_admin",
            status="running",
        )
        progress_message = Message(
            id="message-progress",
            tenant_id=team.tenant_id,
            session_id=tl_session.id,
            role="assistant",
            content="Team tasks created and dispatched: 2.",
            metadata_json={"team_run_id": run.id},
        )
        tasks = [
            TeamTask(
                team_id=team.id,
                tenant_id=team.tenant_id,
                team_run_id=run.id,
                title="Query leave system",
                status="done",
                assignee_agent_id="agent_worker",
            ),
            TeamTask(
                team_id=team.id,
                tenant_id=team.tenant_id,
                team_run_id=run.id,
                title="Access to office supplies system",
                status="in_progress",
                assignee_agent_id="agent_worker2",
            ),
        ]
        db.add(tl_session)
        db.add(run)
        db.add(progress_message)
        db.add_all(tasks)
        db.commit()

        wakeup._update_team_run_progress_message(db, run, tasks)
        db.commit()

        db.refresh(progress_message)
        assert progress_message.content == "Received 1/2 member replies."
        assert progress_message.metadata_json["team_progress"] == {
            "phase": "collecting",
            "completed_tasks": 1,
            "total_tasks": 2,
            "status_text": "Waiting for other members to complete",
        }


def test_tl_chat_rejects_cyclic_dependency_graph(monkeypatch: pytest.MonkeyPatch) -> None:
    with _test_session() as db:
        team = _seed_team(db)
        started = _stub_start_wakeup(monkeypatch)

        def fake_handle_turn(self, request):
            return ChatTurnResponse(
                reply=(
                    '```json\n{"team_tasks": ['
                    '{"client_ref": "a", "title": "A", "depends_on": ["b"]}, '
                    '{"client_ref": "b", "title": "B", "depends_on": ["a"]}'
                    "]}\n```"
                ),
                session_id=request.session_id,
                session_state=SessionPublic(
                    session_id=request.session_id, tenant_id=request.tenant_id
                ),
            )

        monkeypatch.setattr(AgentLoop, "handle_turn", fake_handle_turn)
        response = teams_api.tl_chat_endpoint(
            team.id,
            TeamTLChatRequest(tenant_id="tenant_demo", message="Create a loop job"),
            db,
            _admin_user(),
        )

        assert response.created_tasks == []
        assert db.exec(select(TeamTask)).all() == []
        assert db.exec(select(TeamWakeEvent)).all() == []
        assert started == []


def test_tl_chat_rejects_duplicate_dependency_references(monkeypatch: pytest.MonkeyPatch) -> None:
    with _test_session() as db:
        team = _seed_team(db)
        started = _stub_start_wakeup(monkeypatch)

        def fake_handle_turn(self, request):
            return ChatTurnResponse(
                reply=(
                    '```json\n{"team_tasks": ['
                    '{"client_ref": "shared", "title": "A"}, '
                    '{"client_ref": "shared", "title": "B"}'
                    "]}\n```"
                ),
                session_id=request.session_id,
                session_state=SessionPublic(
                    session_id=request.session_id, tenant_id=request.tenant_id
                ),
            )

        monkeypatch.setattr(AgentLoop, "handle_turn", fake_handle_turn)
        response = teams_api.tl_chat_endpoint(
            team.id,
            TeamTLChatRequest(tenant_id="tenant_demo", message="Create two jobs"),
            db,
            _admin_user(),
        )

        assert response.created_tasks == []
        assert db.exec(select(TeamTask)).all() == []
        assert db.exec(select(TeamWakeEvent)).all() == []
        assert started == []


@pytest.mark.parametrize(
    ("condition", "source_statuses", "needs_input", "expected"),
    [
        ({"type": "all_succeeded"}, ["done", "done"], [False, False], "ready"),
        ({"type": "any_succeeded"}, ["done", "in_progress"], [False, False], "ready"),
        (
            {"type": "minimum_succeeded", "minimum": 2},
            ["done", "done", "in_progress"],
            [False, False, False],
            "ready",
        ),
        ({"type": "all_terminal"}, ["done", "escalated"], [False, False], "ready"),
        ({"type": "all_succeeded"}, ["done", "escalated"], [False, False], "impossible"),
        ({"type": "all_terminal"}, ["done", "escalated"], [False, True], "blocked"),
    ],
)
def test_task_activation_state_supports_generic_fan_in_conditions(
    condition: dict[str, object],
    source_statuses: list[str],
    needs_input: list[bool],
    expected: str,
) -> None:
    with _test_session() as db:
        team = _seed_team(db)
        sources: list[TeamTask] = []
        for index, (status, waiting) in enumerate(
            zip(source_statuses, needs_input, strict=True),
            1,
        ):
            source = TeamTask(
                team_id=team.id,
                tenant_id=team.tenant_id,
                title=f"Prerequisite {index}",
                status=status,
                created_by_user_id="user_admin",
                created_by_tl=True,
                report_json={"needs_input": True} if waiting else {},
            )
            db.add(source)
            db.flush()
            sources.append(source)
        dependent = TeamTask(
            team_id=team.id,
            tenant_id=team.tenant_id,
            title="Summarize the results",
            status="blocked",
            created_by_user_id="user_admin",
            created_by_tl=True,
            depends_on_task_ids_json=[item.id for item in sources],
            activation_condition_json=condition,
        )
        db.add(dependent)
        db.flush()

        assert task_activation_state(db, dependent) == expected


def test_tl_chat_requires_leader() -> None:
    with _test_session() as db:
        _seed_agents(db)
        team = create_team(
            db, tenant_id="tenant_demo", name="None TL Team",
            description=None, owner_user_id="user_admin",
        )
        with pytest.raises(HTTPException) as exc_info:
            teams_api.tl_chat_endpoint(
                team.id,
                TeamTLChatRequest(tenant_id="tenant_demo", message="hi"),
                db,
                _admin_user(),
            )
        assert exc_info.value.status_code == 400


# Member execution and leader review


def test_member_execution_report_then_tl_wake(monkeypatch: pytest.MonkeyPatch) -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team)
        wake = enqueue_wake_event(
            db, team=team, target_agent_id="agent_worker",
            trigger_type="task_assigned", payload={"task_id": task.id},
        )
        db.commit()
        started = _stub_start_wakeup(monkeypatch)
        monkeypatch.setattr(wakeup, "run_agent_turn", lambda *args, **kwargs: "Completion of report:Delivery")
        monkeypatch.setattr(wakeup, "_team_harness_outcome", lambda *args, **kw: "completed")

        assert claim_wake_event(db, wake.id) is True
        execute_wake_event(db, db.get(TeamWakeEvent, wake.id))

        db.refresh(task)
        assert task.status == "review"
        assert task.report_json["full_reply"] == "Completion of report:Delivery"
        assert task.session_id is not None

        tl_wakes = db.exec(
            select(TeamWakeEvent).where(TeamWakeEvent.trigger_type == "task_report")
        ).all()
        assert len(tl_wakes) == 1
        assert tl_wakes[0].target_agent_id == "agent_tl"
        assert tl_wakes[0].status == "pending"
        assert started == [tl_wakes[0].id]
        assert db.get(TeamWakeEvent, wake.id).status == "done"


def test_planner_member_completion_skips_review_and_enqueues_one_synthesis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _test_session() as db:
        team = _seed_team(db)
        tl_session = ChatSession(
            id="session-planner-tl",
            tenant_id=team.tenant_id,
            user_id="user_admin",
            agent_id="agent_tl",
            team_id=team.id,
            title=f"Team {team.name} · TL Chat",
            team_conversation_kind="tl_chat",
        )
        run = TeamRun(
            id="team-run-member",
            team_id=team.id,
            tenant_id=team.tenant_id,
            tl_session_id=tl_session.id,
            source_turn_id="source-turn-member",
            created_by_user_id="user_admin",
            status="running",
        )
        task = TeamTask(
            team_id=team.id,
            tenant_id=team.tenant_id,
            team_run_id=run.id,
            source_turn_id=run.source_turn_id,
            title="Market analysis completed",
            status="pending",
            created_by_user_id="user_admin",
            created_by_tl=True,
            assignee_agent_id="agent_worker",
        )
        progress_message = Message(
            id="message-team-progress",
            tenant_id=team.tenant_id,
            session_id=tl_session.id,
            role="assistant",
            content="Team tasks created and dispatched: 1.",
            metadata_json={
                "team_run_id": run.id,
                "team_progress": {
                    "phase": "collecting",
                    "completed_tasks": 0,
                    "total_tasks": 1,
                    "status_text": "Pending response from member",
                },
            },
        )
        db.add(tl_session)
        db.add(run)
        db.add(task)
        db.add(progress_message)
        db.flush()
        wake = enqueue_wake_event(
            db,
            team=team,
            target_agent_id="agent_worker",
            trigger_type="task_assigned",
            payload={"task_id": task.id, "team_run_id": run.id},
        )
        db.commit()
        started = _stub_start_wakeup(monkeypatch)
        monkeypatch.setattr(wakeup, "run_agent_turn", lambda *args, **kwargs: "Market analysis completed")
        monkeypatch.setattr(wakeup, "_team_harness_outcome", lambda *args, **kwargs: "completed")

        assert claim_wake_event(db, wake.id) is True
        execute_wake_event(db, db.get(TeamWakeEvent, wake.id))

        db.refresh(task)
        db.refresh(run)
        assert task.status == "done"
        assert task.report_json["full_reply"] == "Market analysis completed"
        assert run.status == "synthesizing"
        db.refresh(progress_message)
        assert progress_message.content == "Received the member's reply."
        assert progress_message.metadata_json["team_progress"] == {
            "phase": "synthesizing",
            "completed_tasks": 1,
            "total_tasks": 1,
            "status_text": "Preparing the answer",
        }
        assert db.exec(
            select(TeamWakeEvent).where(TeamWakeEvent.trigger_type == "task_report")
        ).all() == []
        synthesis_wakes = db.exec(
            select(TeamWakeEvent).where(TeamWakeEvent.trigger_type == "team_synthesis")
        ).all()
        assert len(synthesis_wakes) == 1
        assert synthesis_wakes[0].payload_json == {
            "team_run_id": run.id,
            "_runtime_context": {"actor_id": "user_admin", "binding": None},
        }
        assert started == [synthesis_wakes[0].id]
        assert wakeup.maybe_enqueue_team_synthesis(db, team, run.id) is None
        assert len(
            db.exec(
                select(TeamWakeEvent).where(TeamWakeEvent.trigger_type == "team_synthesis")
            ).all()
        ) == 1


def test_team_synthesis_publishes_final_answer_on_original_tl_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _test_session() as db:
        team = _seed_team(db)
        tl_session = ChatSession(
            id="session-final-tl",
            tenant_id=team.tenant_id,
            user_id="user_admin",
            agent_id="agent_tl",
            team_id=team.id,
            title=f"Team {team.name} · TL Chat",
            team_conversation_kind="tl_chat",
        )
        source = Message(
            id="message-final-source",
            tenant_id=team.tenant_id,
            session_id=tl_session.id,
            role="user",
            content="Compare the two proposals and recommend one.",
        )
        run = TeamRun(
            id="team-run-final",
            team_id=team.id,
            tenant_id=team.tenant_id,
            tl_session_id=tl_session.id,
            source_turn_id=source.id,
            created_by_user_id="user_admin",
            status="synthesizing",
        )
        task = TeamTask(
            team_id=team.id,
            tenant_id=team.tenant_id,
            team_run_id=run.id,
            source_turn_id=source.id,
            title="Compare Options",
            status="done",
            assignee_agent_id="agent_worker",
            report_json={
                "full_reply": "Option A costs less[1].",
                "citations": [
                    {
                        "label": "[1]",
                        "title": "Programme A Cost table",
                        "source_path": "knowledge://plan-a",
                    }
                ],
            },
        )
        second_task = TeamTask(
            team_id=team.id,
            tenant_id=team.tenant_id,
            team_run_id=run.id,
            source_turn_id=source.id,
            title="Check risk",
            status="done",
            assignee_agent_id="agent_worker",
            report_json={
                "full_reply": "Option B carries less risk[1].",
                "citations": [
                    {
                        "label": "[1]",
                        "title": "Programme B Risk table",
                        "source_path": "knowledge://plan-b",
                    }
                ],
            },
        )
        progress_message = Message(
            id="message-final-progress",
            tenant_id=team.tenant_id,
            session_id=tl_session.id,
            role="assistant",
            content="Received all 2 member replies.",
            metadata_json={
                "team_run_id": run.id,
                "team_progress": {
                    "phase": "synthesizing",
                    "completed_tasks": 2,
                    "total_tasks": 2,
                    "status_text": "Preparing the answer",
                },
            },
        )
        db.add(tl_session)
        db.add(source)
        db.add(run)
        db.add(task)
        db.add(second_task)
        db.add(progress_message)
        db.flush()
        wake = enqueue_wake_event(
            db,
            team=team,
            target_agent_id="agent_tl",
            trigger_type="team_synthesis",
            payload={"team_run_id": run.id},
        )
        db.commit()
        synthesis_messages: list[str] = []

        def fake_team_turn(*args: object, **kwargs: object) -> str:
            synthesis_messages.append(str(kwargs["message"]))
            return "Recommendation: Choose option A and mitigate the main risks."

        monkeypatch.setattr(
            wakeup,
            "run_agent_turn",
            fake_team_turn,
        )

        assert claim_wake_event(db, wake.id) is True
        execute_wake_event(db, db.get(TeamWakeEvent, wake.id))

        db.refresh(run)
        assert run.status == "completed"
        assert run.synthesis_session_id
        final = db.get(Message, run.final_message_id)
        assert final is not None
        assert final.session_id == tl_session.id
        assert final.content == "Recommendation: Choose option A and mitigate the main risks."
        assert "Option A costs less[1]" in synthesis_messages[0]
        assert "Option B carries less risk[2]" in synthesis_messages[0]
        assert "Format the final answer in Markdown:" in synthesis_messages[0]
        assert "Give each workstream a separate ## heading" in synthesis_messages[0]
        assert "omit a references section" in synthesis_messages[0]
        assert "Avoid generic report headings" in synthesis_messages[0]
        assert final.metadata_json["team_run_id"] == run.id
        assert final.metadata_json["team_synthesis"] is True
        assert final.metadata_json["user_message_id"] == source.id
        assert [
            citation["title"] for citation in final.metadata_json["knowledge_citations"]
        ] == ["Programme A Cost table", "Programme B Risk table"]
        db.refresh(progress_message)
        assert progress_message.content == "Received all 2 member replies. Summary complete."
        assert progress_message.metadata_json["team_progress"]["phase"] == "completed"


def test_team_synthesis_sends_a_second_reply_to_the_original_feishu_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    posts = []

    def post_reply(self, binding, url, *, params, body):
        posts.append((binding.id, url, body))
        return {"data": {"message_id": f"om_reply_{len(posts)}"}}

    monkeypatch.setattr(FeishuAdapter, "_post", post_reply)
    final_reply = "Consolidated recommendations: Priority programmes A."
    monkeypatch.setattr(wakeup, "run_agent_turn", lambda *args, **kwargs: final_reply)

    with _test_session() as db:
        team = _seed_team(db)
        binding = ChannelBinding(
            tenant_id=team.tenant_id,
            agent_id="agent_tl",
            channel="feishu",
            team_id=team.id,
            status="active",
            external_account_key="feishu:app:team",
        )
        target = {"message_id": "om_original", "reply_in_thread": True}
        inbound = ChannelInboundEvent(
            tenant_id=team.tenant_id,
            binding_id=binding.id,
            channel="feishu",
            event_id=target["message_id"],
            target_json=target,
            status="done",
        )
        tl_session = ChatSession(
            id="session-feishu-team",
            team_conversation_kind="tl_chat",
            tenant_id=team.tenant_id,
            agent_id="agent_tl",
            team_id=team.id,
            channel="feishu",
            channel_binding_id=binding.id,
            channel_account_key=binding.external_account_key,
            channel_target_json=target,
        )
        source = Message(
            tenant_id=team.tenant_id,
            session_id=tl_session.id,
            role="user",
            content="Please have the team compare the proposals.",
            metadata_json={"client_turn_id": inbound.event_id},
        )
        run = TeamRun(
            team_id=team.id,
            tenant_id=team.tenant_id,
            tl_session_id=tl_session.id,
            source_turn_id=source.id,
            status="synthesizing",
        )
        db.add_all([binding, inbound, tl_session, source, run])
        task = _make_task(db, team, status="done")
        task.team_run_id = run.id
        task.report_json = {"full_reply": "Option A costs less."}
        db.add(task)
        dispatch_reply = "Team tasks created and dispatched: 1."
        AgentLoop(db)._finalize_turn(
            tl_session,
            team.tenant_id,
            dispatch_reply,
            user_message_id=source.id,
            assistant_metadata_override={"team_run_id": run.id},
        )
        db.commit()
        run_delivery_daemon(once=True, db_engine=db.get_bind())
        assert len(posts) == 1

        # A subsequent inbound message updates the session target before synthesis ends.
        tl_session.channel_target_json = {"message_id": "om_newer"}
        db.add(tl_session)
        wake = enqueue_wake_event(
            db,
            team=team,
            target_agent_id="agent_tl",
            trigger_type="team_synthesis",
            payload={"team_run_id": run.id},
        )
        db.commit()
        assert claim_wake_event(db, wake.id)
        execute_wake_event(db, db.get(TeamWakeEvent, wake.id))
        assert run.status == "completed"

        run_delivery_daemon(once=True, db_engine=db.get_bind())
        assert [json.loads(body["content"])["text"] for _, _, body in posts] == [
            dispatch_reply,
            final_reply,
        ]
        for binding_id, url, body in posts:
            assert binding_id == binding.id
            assert url.endswith("/im/v1/messages/om_original/reply")
            assert body["reply_in_thread"] is True
        assert posts[0][2]["uuid"] != posts[1][2]["uuid"]
        final_delivery = db.exec(
            select(ChannelDelivery).where(ChannelDelivery.message_id == run.final_message_id)
        ).one()
        assert final_delivery.status == "delivered"
        final_message = db.get(Message, run.final_message_id)
        stage_channel_delivery(db, tl_session, final_message)
        db.commit()
        run_delivery_daemon(once=True, db_engine=db.get_bind())
        assert len(posts) == 2


def test_tl_review_verdicts(monkeypatch: pytest.MonkeyPatch) -> None:
    cases = [
        ("approve", "done", None),
        ("escalate", "escalated", None),
        ("rework", "rework", "task_rework"),
    ]
    for verdict, expected_status, expected_wake in cases:
        with _test_session() as db:
            team = _seed_team(db)
            task = _make_task(db, team, status="review")
            task.report_json = {"summary": "Report", "full_reply": "Full report"}
            wake = enqueue_wake_event(
                db, team=team, target_agent_id="agent_tl",
                trigger_type="task_report", payload={"task_id": task.id},
            )
            db.commit()
            started = _stub_start_wakeup(monkeypatch)
            reply = f'```json\n{{"team_review": {{"verdict": "{verdict}", "comment": "Observations"}}}}\n```'
            monkeypatch.setattr(
                wakeup, "run_agent_turn", lambda *args, _reply=reply, **kw: _reply
            )

            assert claim_wake_event(db, wake.id) is True
            execute_wake_event(db, db.get(TeamWakeEvent, wake.id))

            db.refresh(task)
            assert task.status == expected_status
            assert task.review_json["verdict"] == verdict
            assert task.review_json["comment"] == "Observations"
            if expected_wake:
                rework_wakes = db.exec(
                    select(TeamWakeEvent).where(TeamWakeEvent.trigger_type == expected_wake)
                ).all()
                assert len(rework_wakes) == 1
                assert rework_wakes[0].target_agent_id == "agent_worker"
                assert started == [rework_wakes[0].id]
            else:
                assert started == []


def test_tl_review_without_verdict_keeps_review(monkeypatch: pytest.MonkeyPatch) -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team, status="review")
        wake = enqueue_wake_event(
            db, team=team, target_agent_id="agent_tl",
            trigger_type="task_report", payload={"task_id": task.id},
        )
        db.commit()
        _stub_start_wakeup(monkeypatch)
        monkeypatch.setattr(wakeup, "run_agent_turn", lambda *args, **kw: "I need to think about it")

        assert claim_wake_event(db, wake.id) is True
        execute_wake_event(db, db.get(TeamWakeEvent, wake.id))
        db.refresh(task)
        assert task.status == "review"
        assert db.get(TeamWakeEvent, wake.id).status == "done"


def test_failed_turn_escalates_task(monkeypatch: pytest.MonkeyPatch) -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team)
        wake = enqueue_wake_event(
            db, team=team, target_agent_id="agent_worker",
            trigger_type="task_assigned", payload={"task_id": task.id},
        )
        db.commit()
        _stub_start_wakeup(monkeypatch)

        def boom(*args, **kwargs):
            raise RuntimeError("LLM Unavailable")

        monkeypatch.setattr(wakeup, "run_agent_turn", boom)
        assert claim_wake_event(db, wake.id) is True
        execute_wake_event(db, db.get(TeamWakeEvent, wake.id))

        db.refresh(task)
        assert task.status == "escalated"
        failed = db.get(TeamWakeEvent, wake.id)
        assert failed.status == "failed"
        assert "LLM Unavailable" in (failed.error or "")


# Manual review overrides


def test_override_verdicts(monkeypatch: pytest.MonkeyPatch) -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team, status="review")
        started = _stub_start_wakeup(monkeypatch)
        admin = _admin_user()

        result = teams_api.override_task_review(
            team.id, task.id,
            ReviewOverrideRequest(tenant_id="tenant_demo", verdict="approve", comment="Approve"),
            db, admin,
        )
        assert result.status == "done"
        assert result.review["overridden_by_user_id"] == "user_admin"

        # Completed tasks cannot be changed.
        with pytest.raises(HTTPException) as exc_info:
            teams_api.override_task_review(
                team.id, task.id,
                ReviewOverrideRequest(tenant_id="tenant_demo", verdict="rework"),
                db, admin,
            )
        assert exc_info.value.status_code == 409

        # Pending tasks are not ready for review.
        task2 = _make_task(db, team)
        with pytest.raises(HTTPException) as exc_info:
            teams_api.override_task_review(
                team.id, task2.id,
                ReviewOverrideRequest(tenant_id="tenant_demo", verdict="approve"),
                db, admin,
            )
        assert exc_info.value.status_code == 409

        # Rework returns the task to its assignee.
        task3 = _make_task(db, team, status="review")
        result = teams_api.override_task_review(
            team.id, task3.id,
            ReviewOverrideRequest(tenant_id="tenant_demo", verdict="rework", comment="Redo"),
            db, admin,
        )
        assert result.status == "rework"
        rework_wakes = db.exec(
            select(TeamWakeEvent).where(TeamWakeEvent.trigger_type == "task_rework")
        ).all()
        assert len(rework_wakes) == 1
        assert rework_wakes[0].payload_json["task_id"] == task3.id
        assert started == [rework_wakes[0].id]

        # A human reviewer can mark an escalated task as done.
        task4 = _make_task(db, team, status="escalated")
        result = teams_api.override_task_review(
            team.id, task4.id,
            ReviewOverrideRequest(tenant_id="tenant_demo", verdict="approve"),
            db, admin,
        )
        assert result.status == "done"


def test_override_requires_manager() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team, status="review")
        with pytest.raises(HTTPException) as exc_info:
            teams_api.override_task_review(
                team.id, task.id,
                ReviewOverrideRequest(tenant_id="tenant_demo", verdict="approve"),
                db, _admin_user_other(),
            )
        assert exc_info.value.status_code == 403


def test_resume_needs_input_task_with_user_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team, status="escalated")
        task.report_json = {
            "needs_input": True,
            "full_reply": "Please provide a list of staff numbers and items.",
        }
        db.add(task)
        db.commit()
        started = _stub_start_wakeup(monkeypatch)

        result = teams_api.resume_team_task(
            team.id,
            task.id,
            TeamTaskResumeRequest(
                tenant_id="tenant_demo",
                answer="Employee ID 001, Requires A4 Paper 2 Package.",
            ),
            db,
            _admin_user(),
        )

        assert result.status == "rework"
        assert result.report["needs_input"] is False
        assert result.review["comment"] == "Employee ID 001, Requires A4 Paper 2 Package."
        assert result.events[-1].event_type == "task_input_provided"
        wakes = db.exec(
            select(TeamWakeEvent).where(TeamWakeEvent.trigger_type == "task_rework")
        ).all()
        assert len(wakes) == 1
        assert wakes[0].payload_json["task_id"] == task.id
        assert started == [wakes[0].id]


def test_resume_rejects_task_not_waiting_for_input() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team, status="escalated")

        with pytest.raises(HTTPException) as exc_info:
            teams_api.resume_team_task(
                team.id,
                task.id,
                TeamTaskResumeRequest(tenant_id="tenant_demo", answer="Additional information"),
                db,
                _admin_user(),
            )

        assert exc_info.value.status_code == 409


def test_resume_allows_the_user_who_requested_the_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team, status="escalated")
        task.created_by_user_id = "user_member"
        task.report_json = {"needs_input": True, "full_reply": "Please provide additional information."}
        db.add(task)
        db.commit()
        _stub_start_wakeup(monkeypatch)

        result = teams_api.resume_team_task(
            team.id,
            task.id,
            TeamTaskResumeRequest(tenant_id="tenant_demo", answer="Additional information"),
            db,
            _member_user(),
        )

        assert result.status == "rework"


# Atomic claims for wake events


def test_claim_wake_event_only_once() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team)
        wake = enqueue_wake_event(
            db, team=team, target_agent_id="agent_worker",
            trigger_type="task_assigned", payload={"task_id": task.id},
        )
        db.commit()
        assert claim_wake_event(db, wake.id) is True
        # Only the first claim succeeds, even after a retry.
        assert claim_wake_event(db, wake.id) is False
        assert db.get(TeamWakeEvent, wake.id).status == "claimed"


def test_recover_orphaned_claimed_wake_records_audit_event() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team)
        wake = enqueue_wake_event(
            db,
            team=team,
            target_agent_id="agent_worker",
            trigger_type="task_assigned",
            payload={"task_id": task.id},
        )
        stale_at = utc_now() - timedelta(minutes=10)
        wake.status = "claimed"
        wake.updated_at = stale_at
        db.add(wake)
        db.commit()

        recovered = recover_orphaned_wake_events(
            db,
            now=utc_now(),
            lease_timeout_seconds=60,
        )

        db.expire_all()
        stored = db.get(TeamWakeEvent, wake.id)
        assert recovered == [wake.id]
        assert stored is not None
        assert stored.status == "pending"
        audit_rows = db.exec(
            select(TeamTaskEvent).where(
                TeamTaskEvent.task_id == task.id,
                TeamTaskEvent.event_type == "wake_recovered",
            )
        ).all()
        assert len(audit_rows) == 1
        assert audit_rows[0].payload_json["wake_event_id"] == wake.id
        assert audit_rows[0].payload_json["previous_updated_at"].startswith(
            stale_at.replace(tzinfo=None).isoformat(timespec="seconds")
        )


def test_dispatches_abandoned_pending_wake_once(monkeypatch: pytest.MonkeyPatch) -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team)
        wake = enqueue_wake_event(
            db,
            team=team,
            target_agent_id="agent_worker",
            trigger_type="task_assigned",
            payload={"task_id": task.id},
        )
        wake.updated_at = utc_now() - timedelta(minutes=1)
        db.add(wake)
        db.commit()
        started: list[str] = []
        def start(wake_id, *, db):
            assert db.get(TeamWakeEvent, wake_id) is wake
            started.append(wake_id)
            return True

        monkeypatch.setattr(wakeup, "start_wakeup_async", start)

        dispatched = dispatch_pending_wake_events(db, now=utc_now(), grace_seconds=5)

        assert dispatched == [wake.id]
        assert started == [wake.id]


def test_member_execution_serializes_same_agent_without_blocking_other_agents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A busy member queues further assignments without blocking other members."""
    with _test_session() as db:
        team = _seed_team(db)
        add_member(db, team, agent_id="agent_worker2")
        first = _make_task(db, team, status="in_progress")
        queued = _make_task(db, team)
        queued.title = "Second task for the same member"
        other = TeamTask(
            team_id=team.id,
            tenant_id=team.tenant_id,
            title="Parallel tasks for another member",
            status="pending",
            created_by_user_id="user_admin",
            created_by_tl=True,
            assignee_agent_id="agent_worker2",
        )
        db.add(queued)
        db.add(other)
        db.flush()
        queued_wake = enqueue_wake_event(
            db,
            team=team,
            target_agent_id="agent_worker",
            trigger_type="task_assigned",
            payload={"task_id": queued.id},
        )
        other_wake = enqueue_wake_event(
            db,
            team=team,
            target_agent_id="agent_worker2",
            trigger_type="task_assigned",
            payload={"task_id": other.id},
        )
        queued_wake.status = "claimed"
        other_wake.status = "claimed"
        db.add(queued_wake)
        db.add(other_wake)
        db.commit()

        executed: list[str] = []

        def fake_execute_member_task(db, event, team, agent):
            executed.append(event.id)

        monkeypatch.setattr(wakeup, "_execute_member_task", fake_execute_member_task)
        monkeypatch.setattr(wakeup, "activate_ready_tasks", lambda *args, **kwargs: [])

        execute_wake_event(db, db.get(TeamWakeEvent, queued_wake.id))
        execute_wake_event(db, db.get(TeamWakeEvent, other_wake.id))

        assert db.get(TeamWakeEvent, queued_wake.id).status == "pending"
        assert db.get(TeamWakeEvent, other_wake.id).status == "done"
        assert executed == [other_wake.id]

        # Finishing the first task releases the next assignment for the same member.
        apply_task_transition(
            db,
            first,
            "review",
            actor_type="agent",
            actor_id="agent_worker",
            event_type="test_review",
        )
        db.commit()
        started = _stub_start_wakeup(monkeypatch)
        wakeup._drain_member_queue(db, team, "agent_worker")
        assert started == [queued_wake.id]


def test_export_team_log_contains_raw_model_and_tool_records() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        task = _make_task(db, team, status="done")
        session = ChatSession(
            id="session_team_export",
            tenant_id=team.tenant_id,
            user_id="user_admin",
            agent_id="agent_worker",
            team_id=team.id,
            title="Team task session",
        )
        task.session_id = session.id
        db.add(session)
        db.add(task)
        db.add(
            Message(
                tenant_id=team.tenant_id,
                session_id=session.id,
                role="assistant",
                content="Task completed",
            )
        )
        db.add(
            AgentEvent(
                tenant_id=team.tenant_id,
                session_id=session.id,
                event_type="model_exchange_completed",
                payload_json={
                    "model_input": {"messages": [{"role": "user", "content": "Full Input"}]},
                    "model_output": {"content": "Full Output"},
                    "reasoning_content": "Records of internal reasoning",
                },
            )
        )
        db.add(
            HarnessInvocationRecord(
                tenant_id=team.tenant_id,
                session_id=session.id,
                task_id=task.id,
                run_id="run_export",
                call_id="call_export",
                tool_name="knowledge_search",
                request_digest="digest_export",
                status="completed",
                arguments_json={"query": "Reimbursement policy"},
                result_json={"items": [{"content": "Original System"}]},
                finished_at=utc_now(),
            )
        )
        db.commit()

        response = teams_api.export_team_conversation_log(
            team.id,
            team.tenant_id,
            db,
            _admin_user(),
        )
        payload = json.loads(response.body)

        assert payload["schema_version"] == teams_api.TEAM_LOG_EXPORT_SCHEMA
        assert payload["summary"]["session_count"] == 1
        assert payload["sessions"][0]["events"][0]["payload"]["reasoning_content"] == "Records of internal reasoning"
        invocation = payload["sessions"][0]["tool_invocations"][0]
        assert invocation["arguments"] == {"query": "Reimbursement policy"}
        assert invocation["result"] == {"items": [{"content": "Original System"}]}
        assert response.headers["content-disposition"].startswith(
            'attachment; filename="staffdeck-team-log-'
        )


# ---------- Task List ----------


def test_list_tasks_filter_by_status() -> None:
    with _test_session() as db:
        team = _seed_team(db)
        _make_task(db, team)
        _make_task(db, team, status="review")
        admin = _admin_user()

        all_tasks = teams_api.list_team_tasks(team.id, "tenant_demo", None, db, admin)
        assert len(all_tasks) == 2
        review_tasks = teams_api.list_team_tasks(team.id, "tenant_demo", "review", db, admin)
        assert len(review_tasks) == 1
        assert review_tasks[0].status == "review"

        with pytest.raises(HTTPException) as exc_info:
            teams_api.list_team_tasks(team.id, "tenant_demo", "nonsense", db, admin)
        assert exc_info.value.status_code == 400
