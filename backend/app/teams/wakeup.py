from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import update
from sqlmodel import Session, select

from app.core import AgentLoop
from app.teams.module_scope import team_module_enabled
from staffdeck_harness.runtime.staff_directory import optional_staff_profile
from staffdeck_harness.contracts.staff import StaffProfile
from app.db.models import (
    ChatSession,
    HarnessTaskFrameRecord,
    HarnessTurnRecord,
    Message,
    Team,
    TeamRun,
    TeamTask,
    TeamTaskBid,
    TeamTaskEvent,
    TeamWakeEvent,
    User,
    new_id,
    utc_now,
)
from app.session.session_schema import (
    ChatTurnRequest,
    ChatTurnResponse,
    PlannedTaskFrame,
    TeamPlannerContext,
    TeamPlannerMember,
)
from app.teams.service import (
    BID_HP_INITIAL,
    BID_SCORE_FALLBACK,
    VERDICT_TARGET_STATUS,
    apply_task_transition,
    bid_rebuttal_rounds,
    blackboard_context_lines,
    candidate_hp,
    get_team_leader,
    list_team_members,
    member_concurrency,
    open_tasks_summary,
    parse_bid,
    parse_bid_award,
    parse_bid_scores,
    parse_blackboard_suggestions,
    parse_tl_review,
    parse_tl_task_assignments,
    record_task_event,
    select_bid_candidates,
    team_roster_lines,
    task_activation_state,
    write_blackboard_entries,
)

logger = logging.getLogger(__name__)

# Reclaim events whose handlers stopped renewing their leases.
WAKE_LEASE_TIMEOUT_SECONDS = 180.0
WAKE_HEARTBEAT_SECONDS = 30.0
PENDING_DISPATCH_GRACE_SECONDS = 5.0

TL_ASSIGNMENT_INSTRUCTION = (
    "TurnPlanner dispatches structured TaskFrames. Do not output a team_tasks JSON block. "
    "For each independent assignment, plan a conversation TaskFrame with "
    "execution_target=team_member and the exact agent_id from the roster. Leave independent "
    "frames free of dependencies for parallel execution. Express real dependencies explicitly. "
    "Each member selects workflows, skills, knowledge and tools in their own Harness. "
    "For discussion or missing information, answer or ask directly. Never claim unsent assignments."
)

TL_REVIEW_INSTRUCTION = (
    "Submit your review in a fenced ```json code block, for example: "
    '{"team_review": {"verdict": "approve", "comment": "Review findings"}}. '
    "Use approve, rework or escalate (human review). Prose alone has no effect."
)

TL_REVIEW_REPAIR_MESSAGE = (
    "The review was not recorded. Return only a valid fenced ```json team_review block."
)

BID_INSTRUCTION = (
    "Submit a bid in a fenced ```json code block. Only structured bids enter the team review: "
    '{"bid": {"plan": "Proposed approach", "estimated_cost": "Cost estimate", '
    '"confidence": "high|medium|low"}}'
)

BID_REBUTTAL_NOTE = (
    "Review the current HP and surviving candidates’ previous bids. In this rebuttal round, "
    "identify risks in other plans or refine your own. Reuse the same bid JSON format."
)

TL_BID_SCORE_INSTRUCTION = (
    "Score every candidate from 0 to 10 for task understanding, feasibility, capability match "
    "and estimated cost. Return a single fenced ```json code block: "
    '{"bid_scores": {"agent_id": {"score": 8.5, "rationale": "Reason for score"}}}. '
    "Scores reduce HP; zero HP eliminates a candidate. Do not select a winner yet."
)

TL_BID_SCORE_REPAIR_MESSAGE = (
    "Scores were not recorded. Return only a valid fenced ```json bid_scores block."
)

TL_BID_JUDGE_INSTRUCTION = (
    "Score every candidate from 0 to 10 for task understanding, feasibility, capability match "
    "and estimated cost. Choose a winner from the surviving candidates in the HP list. "
    "Only a fenced ```json code block records the award: "
    '{"bid_award": {"winner_agent_id": "agent_id", '
    '"scores": {"agent_id": {"score": 8.5, "rationale": "Reason"}}, "comment": "Decision"}}'
)

TL_BID_JUDGE_REPAIR_MESSAGE = (
    "Invalid award or winner_agent_id. Return only a valid fenced ```json bid_award block "
    "with the exact ID of a surviving candidate."
)


def build_team_planner_context(db: Session, team: Team) -> TeamPlannerContext:
    """Project the trusted roster boundary used by the TL TurnPlanner."""

    leader = get_team_leader(db, team.id)
    members: list[TeamPlannerMember] = []
    for membership in list_team_members(db, team.id):
        agent = optional_staff_profile(db, team.tenant_id, membership.agent_id)
        if agent is None or agent.tenant_id != team.tenant_id or agent.status != "active":
            continue
        metadata = agent.metadata_json if isinstance(agent.metadata_json, dict) else {}
        raw_capabilities = (
            metadata.get("capabilities")
            or metadata.get("specialties")
            or metadata.get("skills")
            or metadata.get("expertise_tags")
            or []
        )
        capabilities = (
            [str(item).strip() for item in raw_capabilities if str(item).strip()]
            if isinstance(raw_capabilities, list)
            else []
        )
        if agent.description and agent.description.strip():
            capabilities.insert(0, agent.description.strip())
        members.append(
            TeamPlannerMember(
                agent_id=agent.id,
                name=agent.name,
                role=membership.role,
                capabilities=list(dict.fromkeys(capabilities))[:12],
            )
        )
    return TeamPlannerContext(
        team_id=team.id,
        leader_agent_id=leader.agent_id if leader is not None else "",
        members=members,
    )


def build_tl_chat_context(db: Session, team: Team, user_message: str) -> str:
    """Build server-only TL context without embedding the visible user message."""

    roster = team_roster_lines(db, team)
    open_tasks = open_tasks_summary(db, team)
    lines = [f"You lead the team “{team.name}”. Break down the request and assign work to team members."]
    if team.description:
        lines.append(f"Team profile: {team.description}")
    lines.append("Team roster:")
    lines.extend(roster or ["- (No members yet)"])
    lines.append("Open tasks:")
    lines.extend(open_tasks or ["- (None)"])
    blackboard = blackboard_context_lines(db, team, user_message)
    if blackboard:
        lines.append("Team notes relevant to this request:")
        lines.extend(blackboard)
    lines.append(TL_ASSIGNMENT_INSTRUCTION)
    lines.append("Human needs:")
    return "\n".join(lines)


def build_tl_chat_message(db: Session, team: Team, user_message: str) -> str:
    """Compatibility helper returning the complete model input for a TL turn."""

    return f"{build_tl_chat_context(db, team, user_message)}\n{user_message}"


def build_member_task_message(db: Session, team: Team, task: TeamTask, *, rework: bool) -> str:
    """Build the member's user turn from task context without changing its normal prompt."""
    lines = ["Please complete the following tasks."]
    lines.append(f"Task title: {task.title}")
    if task.description:
        lines.append(f"Task description: {task.description}")
    dependencies = list(task.depends_on_task_ids_json or [])
    if dependencies:
        lines.append("Results from prerequisite tasks:")
        for dependency_id in dependencies:
            dependency = db.get(TeamTask, dependency_id)
            if dependency is None:
                continue
            report = dependency.report_json if isinstance(dependency.report_json, dict) else {}
            summary = str(report.get("full_reply") or report.get("summary") or "").strip()
            lines.append(f"- {dependency.title} ({dependency.id}): {summary or '(No report available)'}")
            citations = report.get("citations")
            if isinstance(citations, list) and citations:
                lines.append(f"  Citations: {citations}")
            artifacts = report.get("artifacts")
            if isinstance(artifacts, list) and artifacts:
                lines.append(f"  Deliverables: {artifacts}")
    if rework:
        review = dict(task.review_json or {})
        comment = str(review.get("comment") or "").strip()
        if review.get("input_provided_at"):
            lines.append(
                "The user has answered your questions. Continue the original task."
                + (f"\nUser response: {comment}" if comment else "")
            )
        else:
            lines.append("The task was returned for revision. " + (f"Reviewer feedback: {comment}" if comment else ""))
    query_text = f"{task.title}\n{task.description or ''}"
    blackboard = blackboard_context_lines(db, team, query_text)
    if blackboard:
        lines.append("Team notes relevant to this request:")
        lines.extend(blackboard)
    return "\n".join(lines)


def build_tl_review_message(db: Session, team: Team, task: TeamTask) -> str:
    """Prepare the task, report and proposed shared notes for the team leader to review."""
    report = task.report_json if isinstance(task.report_json, dict) else {}
    report_text = str(report.get("full_reply") or report.get("summary") or "(No report submitted)")
    lines = [f"You lead the team “{team.name}”. Review the member’s task report."]
    lines.append(f"Task title: {task.title}")
    if task.description:
        lines.append(f"Task description: {task.description}")
    query_text = f"{task.title}\n{task.description or ''}"
    blackboard = blackboard_context_lines(db, team, query_text)
    if blackboard:
        lines.append("Team notes relevant to this request:")
        lines.extend(blackboard)
    lines.append(f"Member report: {report_text}")
    lines.append(TL_REVIEW_INSTRUCTION)
    suggestions = report.get("blackboard_suggestions")
    if isinstance(suggestions, list) and suggestions:
        lines.append("The member proposed the following shared team notes:")
        for index, item in enumerate(suggestions, 1):
            if not isinstance(item, dict):
                continue
            tags = item.get("tags")
            tags_text = ",".join(str(tag) for tag in tags) if isinstance(tags, list) else ""
            line = f"{index}. {item.get('content') or ''}"
            if tags_text:
                line += f"(Label: {tags_text})"
            lines.append(line)
        lines.append(
            "Review each suggestion. Include approved notes, edited if needed, in team_review in the same JSON block. "
            'Use the optional field "blackboard_writes": [{"content": "...", "tags": ["..."]}];'
            " suggestions omitted from blackboard_writes are rejected."
        )
    return "\n".join(lines)


def build_bid_request_message(
    db: Session, team: Team, task: TeamTask, agent: StaffProfile, *, round_: int
) -> str:
    """Include prior bids and remaining HP only for rebuttals."""
    lines = [f"You are on the team “{team.name}”. Submit a bid for the following open task."]
    lines.append(f"Task title: {task.title}")
    if task.description:
        lines.append(f"Task description: {task.description}")
    query_text = f"{task.title}\n{task.description or ''}"
    blackboard = blackboard_context_lines(db, team, query_text)
    if blackboard:
        lines.append("Team notes relevant to this request:")
        lines.extend(blackboard)
    if round_ >= 2:
        bids = list(db.exec(select(TeamTaskBid).where(TeamTaskBid.task_id == task.id)).all())
        hp = candidate_hp(bids)
        candidate_ids = [bid.agent_id for bid in bids if bid.round == 1]
        if candidate_ids:
            lines.append("Candidate HP (starts at 100, eliminated at zero):")
            for candidate_id in dict.fromkeys(candidate_ids):
                other = optional_staff_profile(db, team.tenant_id, candidate_id)
                name = other.name if other else candidate_id
                lines.append(f"- {name} (agent_id={candidate_id}): HP={hp.get(candidate_id, BID_HP_INITIAL)}")
        others = [
            bid
            for bid in bids
            if bid.round == round_ - 1 and bid.agent_id != agent.id
        ]
        if others:
            lines.append(f"Other bids from round {round_ - 1}:")
            for bid in others:
                other = optional_staff_profile(db, team.tenant_id, bid.agent_id)
                name = other.name if other else bid.agent_id
                lines.append(f"- {name}: {bid.content}")
            lines.append(BID_REBUTTAL_NOTE)
    lines.append(BID_INSTRUCTION)
    return "\n".join(lines)


def build_bid_score_message(
    db: Session, team: Team, task: TeamTask, bids: list[TeamTaskBid], *, round_: int
) -> str:
    """Ask the project lead to score this round using each candidate's agent ID."""
    lines = [f"You lead the team “{team.name}”. Score the bids from round {round_}."]
    lines.append(f"Task title: {task.title}")
    if task.description:
        lines.append(f"Task description: {task.description}")
    lines.append(f"Candidates in round {round_}:")
    for bid in bids:
        agent = optional_staff_profile(db, team.tenant_id, bid.agent_id)
        name = agent.name if agent else bid.agent_id
        lines.append(f"- {name} (agent_id={bid.agent_id}): {bid.content}")
    lines.append(TL_BID_SCORE_INSTRUCTION)
    return "\n".join(lines)


def build_bid_judge_message(
    db: Session,
    team: Team,
    task: TeamTask,
    bids: list[TeamTaskBid],
    alive_candidate_ids: list[str],
) -> str:
    """Present the full bid history and remaining candidates for a final decision."""
    lines = [f"You lead the team “{team.name}”. Bidding is complete. Choose the winning bid for this task."]
    lines.append(f"Task title: {task.title}")
    if task.description:
        lines.append(f"Task description: {task.description}")
    hp = candidate_hp(bids)
    if alive_candidate_ids:
        lines.append("Candidate HP (starts at 100, eliminated at zero):")
        for candidate_id in alive_candidate_ids:
            agent = optional_staff_profile(db, team.tenant_id, candidate_id)
            name = agent.name if agent else candidate_id
            lines.append(f"- {name} (agent_id={candidate_id}): HP={hp.get(candidate_id, BID_HP_INITIAL)}")
    lines.append("Bid history:")
    for bid in bids:
        agent = optional_staff_profile(db, team.tenant_id, bid.agent_id)
        name = agent.name if agent else bid.agent_id
        round_text = "Statement" if bid.kind == "statement" else "Rebuttal"
        score_text = f" (round {bid.round}, score {bid.score})" if bid.score is not None else ""
        lines.append(f"- {name} (agent_id={bid.agent_id}) - {round_text}{score_text}: {bid.content}")
    lines.append(TL_BID_JUDGE_INSTRUCTION)
    return "\n".join(lines)


def _team_actor_id(db, team):
    from staffdeck_harness.runtime.actors import capture_actor
    return capture_actor(db, legacy_owner=team.owner_user_id)["actor_id"]


def _wake_runtime_context(db, team, payload):
    from staffdeck_harness.runtime.actors import capture_actor
    task_id = str(payload.get("task_id") or "")
    run_id = str(payload.get("team_run_id") or "")
    task = db.get(TeamTask, task_id) if task_id else None
    if task is not None and task.team_id != team.id:
        raise RuntimeError("Wake task belongs to another team")
    run = db.get(TeamRun, run_id or task.team_run_id) if run_id or task and task.team_run_id else None
    if run is not None and run.team_id != team.id:
        raise RuntimeError("Wake run belongs to another team")
    session_id = run.tl_session_id if run else task.session_id if task else None
    session = db.get(ChatSession, session_id) if session_id else None
    if session is not None:
        if session.tenant_id != team.tenant_id or session.team_id != team.id:
            raise RuntimeError("Wake session belongs to another team")
        state = session.context_state_json or {}
        return {"actor_id": session.user_id, "binding": state.get("runtime_binding"),
                **({"channel_scope": state["channel_execution_scope"]} if state.get("channel_execution_scope") else {})}
    return capture_actor(db, legacy_owner=team.owner_user_id)


def _stamp_team_session(db, session):
    from staffdeck_harness.runtime.session_binding import bind_session
    from dataclasses import replace, asdict
    subject = db.info.get("staffdeck_control_subject")
    scope = subject.channel_scope if subject else None
    if scope is not None:
        from app.db.models import ChannelInboundEvent
        event = db.get(ChannelInboundEvent, scope.inbound_event_id)
        receipt = (event.payload_json or {}).get("_staffdeck_actor") if event else None
        if not receipt or session.user_id != scope.actor_id:
            raise RuntimeError("The team task has no matching channel identity.")
        child_scope = replace(scope, session_id=session.id, agent_id=session.agent_id)
        session.context_state_json = {**(session.context_state_json or {}),
            "channel_origin_session_id": receipt["session_id"], "channel_execution_scope": asdict(child_scope)}
        db.info["staffdeck_control_subject"] = replace(subject, channel_scope=child_scope)
    bind_session(db, session, created=True)


def enqueue_wake_event(
    db: Session,
    *,
    team: Team,
    target_agent_id: str,
    trigger_type: str,
    payload: dict | None = None,
) -> TeamWakeEvent:
    values = dict(payload or {})
    values.pop("_runtime_context", None)
    values["_runtime_context"] = _wake_runtime_context(db, team, values)
    event = TeamWakeEvent(
        team_id=team.id,
        tenant_id=team.tenant_id,
        target_agent_id=target_agent_id,
        trigger_type=trigger_type,
        payload_json=values,
        status="pending",
    )
    db.add(event)
    db.flush()
    return event


def claim_wake_event(db: Session, wake_event_id: str) -> bool:
    """Claim one pending event atomically, even if multiple workers try to handle it."""
    result = db.exec(
        update(TeamWakeEvent)
        .where(TeamWakeEvent.id == wake_event_id, TeamWakeEvent.status == "pending")
        .values(status="claimed", updated_at=utc_now())
    )
    db.commit()
    return result.rowcount == 1


def start_wakeup_async(wake_event_id: str, *, db: Session) -> bool:
    if not team_module_enabled(db):
        return False
    from staffdeck_harness.runtime.services import runtime_services
    from staffdeck_harness.runtime.jobs import enqueue_runtime_job
    services = runtime_services(db)
    try:
        enqueue_runtime_job(f"team-wake-{wake_event_id}", _execute_wakeup_in_background,
            wake_event_id, data_services=services, registry=getattr(services, "registry", None))
    except RuntimeError:
        logger.exception("Team worker thread failed: wake_event_id=%s", wake_event_id)
        return False
    return True


def _wake_task_id(event: TeamWakeEvent) -> str:
    payload = event.payload_json if isinstance(event.payload_json, dict) else {}
    return str(payload.get("task_id") or "")


def _record_wake_lifecycle(
    db: Session,
    event: TeamWakeEvent,
    event_type: str,
    payload: dict | None = None,
) -> None:
    task_id = _wake_task_id(event)
    if not task_id or db.get(TeamTask, task_id) is None:
        return
    record_task_event(
        db,
        team_id=event.team_id,
        task_id=task_id,
        actor_type="system",
        actor_id=None,
        event_type=event_type,
        payload={"wake_event_id": event.id, **dict(payload or {})},
    )


def _wake_heartbeat(wake_event_id: str, stop_event: threading.Event, data_services) -> None:
    while not stop_event.wait(WAKE_HEARTBEAT_SECONDS):
        try:
            with data_services.session(None, purpose="team-heartbeat") as heartbeat_db:
                heartbeat_db.exec(
                    update(TeamWakeEvent)
                    .where(
                        TeamWakeEvent.id == wake_event_id,
                        TeamWakeEvent.status == "claimed",
                    )
                    .values(updated_at=utc_now())
                )
                heartbeat_db.commit()
        except Exception:
            logger.exception("Could not renew the team worker lease: wake_event_id=%s", wake_event_id)


def _execute_wakeup_in_background(wake_event_id: str, *, data_services) -> None:
    with data_services.session(None, purpose="team-wake") as db:
        if not team_module_enabled(db):
            return
        if not claim_wake_event(db, wake_event_id):
            return
        event = db.get(TeamWakeEvent, wake_event_id)
        if event is None:
            return
        from staffdeck_harness.runtime.actors import restore_actor
        try:
            restore_actor(db, event.tenant_id, (event.payload_json or {}).get("_runtime_context"))
        except Exception as exc:
            event.status, event.error = "failed", str(exc)[:500]
            db.add(event)
            db.commit()
            return
        _record_wake_lifecycle(
            db,
            event,
            "wake_claimed",
            {"trigger_type": event.trigger_type, "agent_id": event.target_agent_id},
        )
        db.commit()
        heartbeat_stop = threading.Event()
        heartbeat = threading.Thread(
            target=_wake_heartbeat,
            args=(wake_event_id, heartbeat_stop, data_services),
            name=f"team-wake-heartbeat-{wake_event_id}",
            daemon=True,
        )
        heartbeat.start()
        try:
            execute_wake_event(db, event)
        finally:
            heartbeat_stop.set()
            heartbeat.join(timeout=1.0)


def recover_orphaned_wake_events(
    db: Session,
    *,
    now: datetime | None = None,
    lease_timeout_seconds: float = WAKE_LEASE_TIMEOUT_SECONDS,
) -> list[str]:
    """Reclaim abandoned events after their leases expire."""
    if not team_module_enabled(db):
        return []
    now = now or utc_now()
    cutoff = now - timedelta(seconds=max(1.0, lease_timeout_seconds))
    rows = db.exec(
        select(TeamWakeEvent).where(
            TeamWakeEvent.status == "claimed",
            TeamWakeEvent.updated_at < cutoff,
        )
    ).all()
    recovered: list[str] = []
    for row in rows:
        previous_updated_at = row.updated_at
        result = db.exec(
            update(TeamWakeEvent)
            .where(
                TeamWakeEvent.id == row.id,
                TeamWakeEvent.status == "claimed",
                TeamWakeEvent.updated_at < cutoff,
            )
            .values(status="pending", error=None, updated_at=now)
        )
        if result.rowcount != 1:
            continue
        _record_wake_lifecycle(
            db,
            row,
            "wake_recovered",
            {"reason": "lease_expired", "previous_updated_at": previous_updated_at.isoformat()},
        )
        recovered.append(row.id)
    db.commit()
    return recovered


def dispatch_pending_wake_events(
    db: Session,
    *,
    now: datetime | None = None,
    grace_seconds: float = PENDING_DISPATCH_GRACE_SECONDS,
    limit: int = 50,
) -> list[str]:
    """Schedule pending events after a restart. The atomic claim prevents duplicate execution."""
    if not team_module_enabled(db):
        return []
    now = now or utc_now()
    cutoff = now - timedelta(seconds=max(0.0, grace_seconds))
    rows = db.exec(
        select(TeamWakeEvent)
        .where(TeamWakeEvent.status == "pending", TeamWakeEvent.updated_at <= cutoff)
        .order_by(TeamWakeEvent.created_at)
        .limit(max(1, limit))
    ).all()
    dispatched: list[str] = []
    for row in rows:
        if start_wakeup_async(row.id, db=db):
            dispatched.append(row.id)
    return dispatched


def _ensure_wake_target_agent(db: Session, event: TeamWakeEvent) -> StaffProfile:
    agent = optional_staff_profile(db, event.tenant_id, event.target_agent_id)
    if agent is None or agent.tenant_id != event.tenant_id or agent.status != "active":
        raise RuntimeError("The assigned employee is no longer available. Check the team configuration.")
    return agent


# Member execution queue

# Only task execution and rework occupy a member slot. Bids and reviews run directly.
EXECUTION_WAKE_TYPES = {"task_assigned", "task_rework"}

# In-process counts cover the window before the database records in_progress.
_member_slot_counts: dict[tuple[str, str], int] = {}
_member_slot_guard = threading.Lock()


def _try_acquire_member_slot(team_id: str, agent_id: str, limit: int) -> bool:
    with _member_slot_guard:
        running = _member_slot_counts.get((team_id, agent_id), 0)
        if running >= limit:
            return False
        _member_slot_counts[(team_id, agent_id)] = running + 1
        return True


def _release_member_slot(team_id: str, agent_id: str) -> None:
    with _member_slot_guard:
        running = _member_slot_counts.get((team_id, agent_id), 0)
        if running <= 1:
            _member_slot_counts.pop((team_id, agent_id), None)
        else:
            _member_slot_counts[(team_id, agent_id)] = running - 1


def _member_in_progress_count(
    db: Session,
    team: Team,
    agent_id: str,
    *,
    exclude_task_id: str | None = None,
) -> int:
    statement = select(TeamTask).where(
        TeamTask.team_id == team.id,
        TeamTask.assignee_agent_id == agent_id,
        TeamTask.status == "in_progress",
    )
    if exclude_task_id:
        statement = statement.where(TeamTask.id != exclude_task_id)
    return len(db.exec(statement).all())


def _record_wake_queued(
    db: Session, event: TeamWakeEvent, team: Team, agent: StaffProfile
) -> None:
    """Record the queue event only if its task still exists."""
    task_id = str(event.payload_json.get("task_id") or "")
    if not task_id or db.get(TeamTask, task_id) is None:
        return
    record_task_event(
        db,
        team_id=team.id,
        task_id=task_id,
        actor_type="system",
        actor_id=None,
        event_type="wake_queued",
        payload={"wake_event_id": event.id, "agent_id": agent.id},
    )


def _drain_member_queue(db: Session, team: Team, agent_id: str) -> None:
    """Dispatch the oldest pending execution event when the member has capacity."""
    if _member_in_progress_count(db, team, agent_id) >= member_concurrency(team):
        return
    wake = db.exec(
        select(TeamWakeEvent)
        .where(
            TeamWakeEvent.team_id == team.id,
            TeamWakeEvent.target_agent_id == agent_id,
            TeamWakeEvent.status == "pending",
            TeamWakeEvent.trigger_type.in_(sorted(EXECUTION_WAKE_TYPES)),
        )
        .order_by(TeamWakeEvent.created_at)
    ).first()
    if wake is not None:
        start_wakeup_async(wake.id, db=db)


def _team_harness_outcome(
    db: Session,
    *,
    tenant_id: str,
    session_id: str,
    client_turn_id: str,
) -> str:
    """Return completed or needs_input from stored task frames. Reject other outcomes."""
    receipt = db.exec(
        select(HarnessTurnRecord).where(
            HarnessTurnRecord.tenant_id == tenant_id,
            HarnessTurnRecord.session_id == session_id,
            HarnessTurnRecord.client_turn_id == client_turn_id,
        )
    ).first()
    if receipt is None or not receipt.user_message_id:
        raise RuntimeError("The team task has no Harness turn. A legacy result cannot establish success.")
    frames = db.exec(
        select(HarnessTaskFrameRecord).where(
            HarnessTaskFrameRecord.tenant_id == tenant_id,
            HarnessTaskFrameRecord.session_id == session_id,
            HarnessTaskFrameRecord.source_turn_id == receipt.user_message_id,
        )
    ).all()
    if not frames:
        raise RuntimeError("The team task cannot be marked successful without a saved task frame.")
    statuses: list[str] = []
    for frame in frames:
        result = frame.result_json if isinstance(frame.result_json, dict) else {}
        statuses.append(str(result.get("status") or "").strip() or frame.status)
    if all(status == "completed" for status in statuses):
        return "completed"
    if any(status in {"awaiting_user", "needs_input"} for status in statuses):
        return "needs_input"
    raise RuntimeError("The team task failed because one or more task frames did not finish.")


def collect_turn_reply_fragments(
    db: Session,
    *,
    tenant_id: str,
    session_id: str,
    client_turn_id: str,
) -> list[str]:
    """Recover structured replies from task frames when the final response omits JSON blocks."""
    receipt = db.exec(
        select(HarnessTurnRecord).where(
            HarnessTurnRecord.tenant_id == tenant_id,
            HarnessTurnRecord.session_id == session_id,
            HarnessTurnRecord.client_turn_id == client_turn_id,
        )
    ).first()
    if receipt is None or not receipt.user_message_id:
        return []
    frames = db.exec(
        select(HarnessTaskFrameRecord).where(
            HarnessTaskFrameRecord.tenant_id == tenant_id,
            HarnessTaskFrameRecord.session_id == session_id,
            HarnessTaskFrameRecord.source_turn_id == receipt.user_message_id,
        )
    ).all()
    fragments: list[str] = []
    for frame in frames:
        result = frame.result_json if isinstance(frame.result_json, dict) else {}
        fragment = str(result.get("reply_fragment") or "").strip()
        if fragment:
            fragments.append(fragment)
    return fragments


@dataclass(frozen=True)
class TeamAgentTurnResult:
    reply: str
    message_id: str | None
    metadata: dict
    citations: list
    artifacts: list


def _coerce_team_turn_result(value: TeamAgentTurnResult | str) -> TeamAgentTurnResult:
    """Keep test/custom executors compatible while the canonical result is structured."""
    if isinstance(value, TeamAgentTurnResult):
        return value
    return TeamAgentTurnResult(
        reply=str(value or ""),
        message_id=None,
        metadata={},
        citations=[],
        artifacts=[],
    )


def run_agent_turn(
    db: Session,
    *,
    team: Team,
    agent: StaffProfile,
    session_id: str,
    wake_event_id: str,
    message: str,
    interaction_mode: Literal["team_task", "team_tl"],
    client_turn_id: str | None = None,
    allow_needs_input: bool = False,
    message_visibility: Literal["visible", "internal"] = "visible",
) -> TeamAgentTurnResult:
    """Run one isolated turn and read its saved reply. The caller handles allowed input pauses."""
    turn_id = client_turn_id or wake_event_id
    request = ChatTurnRequest(
        tenant_id=team.tenant_id,
        session_id=session_id,
        agent_id=agent.id,
        client_turn_id=turn_id,
        user_id=_team_actor_id(db, team),
        message=message,
        channel="team",
        interaction_mode=interaction_mode,
        message_visibility=message_visibility,
    )
    result: ChatTurnResponse | None = None
    for item in AgentLoop(db).handle_turn_stream(request):
        if item.get("event") in {"complete", "done"} and isinstance(item.get("data"), dict):
            result = ChatTurnResponse.model_validate(item["data"])
    if result is None:
        raise RuntimeError("The team worker did not return a complete result.")
    outcome = _team_harness_outcome(
        db,
        tenant_id=team.tenant_id,
        session_id=session_id,
        client_turn_id=turn_id,
    )
    if outcome == "needs_input" and not allow_needs_input:
        raise RuntimeError("The employee needs more information, but this task cannot pause for input.")
    assistant_message = db.exec(
        select(Message)
        .where(Message.session_id == session_id, Message.role == "assistant")
        .order_by(Message.created_at.desc())
    ).first()
    metadata = dict(assistant_message.metadata_json or {}) if assistant_message is not None else {}
    citations = metadata.get("knowledge_citations")
    artifacts = metadata.get("harness_artifacts") or metadata.get("artifacts")
    return TeamAgentTurnResult(
        reply=result.reply,
        message_id=assistant_message.id if assistant_message is not None else None,
        metadata=metadata,
        citations=list(citations) if isinstance(citations, list) else [],
        artifacts=list(artifacts) if isinstance(artifacts, list) else [],
    )


def execute_wake_event(db: Session, event: TeamWakeEvent) -> TeamWakeEvent:
    """Handle one wake event, enforcing member concurrency and escalating task or review failures."""
    if not team_module_enabled(db):
        # Direct/custom executors may already have claimed the event. Return it
        # to the durable queue rather than escalating the business task.
        if event.status == "claimed":
            event.status = "pending"
            event.updated_at = utc_now()
            db.add(event)
            db.commit()
        return event
    team: Team | None = None
    agent: StaffProfile | None = None
    slot_acquired = False
    try:
        team = db.get(Team, event.team_id)
        if team is None:
            raise RuntimeError("The team for this wake event was not found.")
        agent = _ensure_wake_target_agent(db, event)
        if event.trigger_type in EXECUTION_WAKE_TYPES:
            # Combine local reservations with persisted running tasks left by other workers.
            limit = member_concurrency(team)
            slot_acquired = _try_acquire_member_slot(team.id, agent.id, limit)
            if not slot_acquired or _member_in_progress_count(
                db,
                team,
                agent.id,
                exclude_task_id=_wake_task_id(event),
            ) >= limit:
                if slot_acquired:
                    _release_member_slot(team.id, agent.id)
                    slot_acquired = False
                event.status = "pending"
                _record_wake_queued(db, event, team, agent)
                return event
            _execute_member_task(db, event, team, agent)
        elif event.trigger_type == "task_report":
            _execute_tl_review(db, event, team, agent)
        elif event.trigger_type == "bid_request":
            _execute_bid_request(db, event, team, agent)
        elif event.trigger_type == "bid_judge":
            _execute_bid_judge(db, event, team, agent)
        elif event.trigger_type == "team_synthesis":
            _execute_team_synthesis(db, event, team, agent)
        else:
            raise RuntimeError(f"Unknown wake event trigger: {event.trigger_type}")
        event.status = "done"
        _record_wake_lifecycle(
            db,
            event,
            "wake_completed",
            {"trigger_type": event.trigger_type, "agent_id": event.target_agent_id},
        )
    except Exception as exc:
        if event.trigger_type == "bid_request":
            _handle_bid_failure(db, event, exc)
        elif event.trigger_type == "team_synthesis":
            run_id = str(event.payload_json.get("team_run_id") or "")
            run = db.get(TeamRun, run_id) if run_id else None
            if run is not None:
                run.status = "failed"
                run.error = str(exc)
                run.updated_at = utc_now()
                db.add(run)
                tasks = list(
                    db.exec(
                        select(TeamTask)
                        .where(TeamTask.team_run_id == run.id)
                        .order_by(TeamTask.created_at)
                    ).all()
                )
                _update_team_run_progress_message(db, run, tasks, phase="failed")
        else:
            _escalate_task_on_failure(db, event, exc)
        event.status = "failed"
        event.error = str(exc)
        _record_wake_lifecycle(
            db,
            event,
            "wake_failed",
            {
                "trigger_type": event.trigger_type,
                "agent_id": event.target_agent_id,
                "error": str(exc),
            },
        )
    finally:
        event.updated_at = utc_now()
        db.add(event)
        db.commit()
        db.refresh(event)
        if slot_acquired and team is not None and agent is not None:
            _release_member_slot(team.id, agent.id)
            # Release the member slot before dispatching the next queued task.
            _drain_member_queue(db, team, agent.id)
        if team is not None:
            # Recompute dependencies after every outcome, including a new wait for input.
            activate_ready_tasks(db, team)
            run_id = str(event.payload_json.get("team_run_id") or "")
            if not run_id:
                task_id = _wake_task_id(event)
                task = db.get(TeamTask, task_id) if task_id else None
                run_id = str(task.team_run_id or "") if task is not None else ""
            if run_id and event.trigger_type != "team_synthesis":
                maybe_enqueue_team_synthesis(db, team, run_id)
    return event


def _escalate_task_on_failure(db: Session, event: TeamWakeEvent, exc: Exception) -> None:
    task_id = str(event.payload_json.get("task_id") or "")
    if not task_id:
        return
    task = db.get(TeamTask, task_id)
    if task is None or task.status in {"done", "escalated"}:
        return
    try:
        apply_task_transition(
            db,
            task,
            "escalated",
            actor_type="system",
            actor_id=None,
            event_type="task_escalated",
            payload={"reason": str(exc), "wake_event_id": event.id},
        )
        db.commit()
    except Exception:
        db.rollback()


def _execute_member_task(db: Session, event: TeamWakeEvent, team: Team, agent: StaffProfile) -> None:
    task_id = str(event.payload_json.get("task_id") or "")
    task = db.get(TeamTask, task_id)
    if task is None or task.team_id != team.id:
        raise RuntimeError("The task for this wake event was not found.")
    if task.assignee_agent_id and task.assignee_agent_id != agent.id:
        raise RuntimeError("The target employee does not match the task assignee.")
    if task.status in {"review", "done", "escalated"}:
        _record_wake_lifecycle(
            db,
            event,
            "member_execution_skipped",
            {"reason": "task_already_terminal", "task_status": task.status},
        )
        return
    rework = event.trigger_type == "task_rework"
    session = db.get(ChatSession, task.session_id) if task.session_id else None
    if session is None or session.team_id != team.id or session.agent_id != agent.id:
        session = ChatSession(
            id=new_id("session"),
            tenant_id=team.tenant_id,
            user_id=_team_actor_id(db, team),
            agent_id=agent.id,
            title=f"Team task: {task.title}",
            team_conversation_kind="member_task",
            status="active",
            team_id=team.id,
        )
        _stamp_team_session(db, session)
        db.add(session)
        db.flush()
        task.session_id = session.id
    # Reuse the original session and turn ID when recovering an in-progress task.
    if task.status != "in_progress":
        apply_task_transition(
            db,
            task,
            "in_progress",
            actor_type="agent",
            actor_id=agent.id,
            event_type="task_rework_started" if rework else "task_started",
            payload={"wake_event_id": event.id},
        )
    else:
        db.add(task)
        _record_wake_lifecycle(
            db,
            event,
            "member_execution_resumed",
            {"session_id": session.id},
        )
    db.commit()
    message = build_member_task_message(db, team, task, rework=rework)
    turn_result = _coerce_team_turn_result(run_agent_turn(
        db,
        team=team,
        agent=agent,
        session_id=session.id,
        wake_event_id=event.id,
        message=message,
        interaction_mode="team_task",
        allow_needs_input=True,
    ))
    reply = turn_result.reply
    outcome = _team_harness_outcome(
        db,
        tenant_id=team.tenant_id,
        session_id=session.id,
        client_turn_id=event.id,
    )
    task.report_json = {
        "summary": reply[:500],
        "full_reply": reply,
        "message_id": turn_result.message_id,
        "metadata": turn_result.metadata,
        "citations": turn_result.citations,
        "artifacts": turn_result.artifacts,
        "finished_at": utc_now().isoformat(),
    }
    if outcome == "needs_input":
        # Keep the question for a human. A rework event carries the answer back to the member.
        task.report_json["needs_input"] = True
        db.add(task)
        apply_task_transition(
            db,
            task,
            "escalated",
            actor_type="agent",
            actor_id=agent.id,
            event_type="task_needs_input",
            payload={"wake_event_id": event.id, "question": reply[:500]},
        )
        db.commit()
        return
    # Collect suggestions from the reply and raw frames. Only the lead can publish them.
    suggestions = parse_blackboard_suggestions(reply)
    if not suggestions:
        for fragment in collect_turn_reply_fragments(
            db,
            tenant_id=team.tenant_id,
            session_id=session.id,
            client_turn_id=event.id,
        ):
            suggestions = parse_blackboard_suggestions(fragment)
            if suggestions:
                break
    if suggestions:
        task.report_json["blackboard_suggestions"] = suggestions
    if task.team_run_id:
        apply_task_transition(
            db,
            task,
            "done",
            actor_type="agent",
            actor_id=agent.id,
            event_type="task_completed",
            payload={"wake_event_id": event.id, "team_run_id": task.team_run_id},
        )
        db.add(task)
        db.commit()
        return
    apply_task_transition(
        db,
        task,
        "review",
        actor_type="agent",
        actor_id=agent.id,
        event_type="task_reported",
        payload={"wake_event_id": event.id},
    )
    db.add(task)
    leader = get_team_leader(db, team.id)
    if leader is None:
        apply_task_transition(
            db,
            task,
            "escalated",
            actor_type="system",
            actor_id=None,
            event_type="task_escalated",
            payload={"reason": "No project lead is available to review the task."},
        )
        db.commit()
        return
    db.commit()
    wake = enqueue_wake_event(
        db,
        team=team,
        target_agent_id=leader.agent_id,
        trigger_type="task_report",
        payload={"task_id": task.id},
    )
    db.commit()
    start_wakeup_async(wake.id, db=db)


def _team_synthesis_evidence(
    tasks: list[TeamTask],
) -> tuple[list[dict[str, object]], dict[str, str]]:
    """Globalize member citation labels and relabel each report before TL synthesis."""

    citations: list[dict[str, object]] = []
    labels_by_identity: dict[str, str] = {}
    relabeled_results: dict[str, str] = {}
    for task in tasks:
        report = task.report_json if isinstance(task.report_json, dict) else {}
        result = str(report.get("full_reply") or report.get("summary") or "").strip()
        labels_for_task: dict[str, str] = {}
        raw_citations = report.get("citations")
        if isinstance(raw_citations, list):
            for index, raw_citation in enumerate(raw_citations, 1):
                if not isinstance(raw_citation, dict):
                    continue
                citation = dict(raw_citation)
                old_label = str(citation.get("label") or f"[{index}]").strip()
                identity = next(
                    (
                        f"{field}:{value}"
                        for field in ("concept_id", "chunk_id")
                        if (value := str(citation.get(field) or "").strip())
                    ),
                    "",
                )
                if not identity:
                    identity = "|".join(
                        str(citation.get(field) or "").strip()
                        for field in ("source_path", "section_path", "title", "excerpt")
                        if str(citation.get(field) or "").strip()
                    )
                if not identity:
                    continue
                new_label = labels_by_identity.get(identity)
                if new_label is None:
                    new_label = f"[{len(citations) + 1}]"
                    labels_by_identity[identity] = new_label
                    citations.append({**citation, "label": new_label})
                labels_for_task[old_label] = new_label

        if labels_for_task:
            result = re.sub(
                r"\[(\d+)\]",
                lambda match: labels_for_task.get(match.group(0), match.group(0)),
                result,
            )
        relabeled_results[task.id] = result
    return citations, relabeled_results


def _compact_citation_for_synthesis(citation: dict[str, object]) -> dict[str, object]:
    compact = {
        field: citation[field]
        for field in ("label", "title", "source_path", "section_path", "summary")
        if citation.get(field)
    }
    excerpt = str(citation.get("excerpt") or "").strip()
    if excerpt:
        compact["excerpt"] = excerpt[:600]
    return compact


def build_team_synthesis_message(
    db: Session,
    team: Team,
    run: TeamRun,
    tasks: list[TeamTask],
) -> str:
    source = db.get(Message, run.source_turn_id)
    citations, relabeled_results = _team_synthesis_evidence(tasks)
    lines = [
        f"You lead the team “{team.name}”. All runnable tasks are finished. Combine their results into a final answer for the user.",
        f"Original request: {source.content if source is not None else '(Original request unavailable)'}",
        "Team results:",
    ]
    for index, task in enumerate(tasks, 1):
        report = task.report_json if isinstance(task.report_json, dict) else {}
        result = relabeled_results.get(task.id, "")
        lines.append(
            f"{index}. {task.title} | assignee={task.assignee_agent_id or 'Not Assigned'} "
            f"| status={task.status}"
        )
        lines.append(f"   Result: {result or '(No result)'}")
        artifacts = report.get("artifacts")
        if isinstance(artifacts, list) and artifacts:
            lines.append(f"   Deliverables: {artifacts}")
        if task.status == "escalated":
            lines.append(f"   Reason for escalation: {task.review_json or report.get('error') or 'Task escalated'}")
    if citations:
        lines.append("Team citations (use these global numbers in the final answer):")
        lines.extend(
            f"- {citation.get('label')}: {_compact_citation_for_synthesis(citation)}"
            for citation in citations
        )
    lines.append(
        "Answer the original request. Combine findings without repetition and preserve important "
        "evidence and deliverables. Identify missing results or failures honestly. Use the global "
        "citation numbers above; do not restart numbering at [1] for each task."
    )
    lines.extend([
        "Format the final answer in Markdown:",
        "- Open with the answer or recommendation in one or two sentences, without a report title.",
        "- Give each workstream a separate ## heading, preferably its task title. Leave a blank line between sections.",
        "- Lead each section with its conclusion. List conditions, steps and key evidence separately.",
        "- Put [n] immediately after the fact it supports. The interface displays the sources; omit a references section.",
        "- Use a separate > Attention: note only for failures, gaps or risks. Omit assignee, status, tool names, internal execution details and reasoning.",
        "- Avoid generic report headings and fixed conclusion, process and deliverable templates.",
    ])
    return "\n".join(lines)


def _team_progress_message(db: Session, run: TeamRun) -> Message | None:
    messages = list(
        db.exec(
            select(Message)
            .where(
                Message.tenant_id == run.tenant_id,
                Message.session_id == run.tl_session_id,
                Message.role == "assistant",
            )
            .order_by(Message.created_at.desc())
        ).all()
    )
    for message in messages:
        metadata = message.metadata_json if isinstance(message.metadata_json, dict) else {}
        if (
            str(metadata.get("team_run_id") or "") == run.id
            and metadata.get("team_synthesis") is not True
        ):
            return message
    return None


def _update_team_run_progress_message(
    db: Session,
    run: TeamRun,
    tasks: list[TeamTask],
    *,
    phase: Literal["collecting", "synthesizing", "completed", "failed"] | None = None,
) -> Message | None:
    """Rewrite the original TL dispatch reply as the asynchronous team run advances."""

    message = _team_progress_message(db, run)
    if message is None:
        return None
    total = len(tasks)
    completed = sum(task.status in {"done", "escalated"} for task in tasks)
    resolved_phase = phase
    if resolved_phase is None:
        if run.status == "completed":
            resolved_phase = "completed"
        elif run.status == "failed":
            resolved_phase = "failed"
        elif run.status == "synthesizing" or (total > 0 and completed == total):
            resolved_phase = "synthesizing"
        else:
            resolved_phase = "collecting"

    if resolved_phase == "collecting":
        if completed:
            content = f"Received {completed}/{total} member replies."
            status_text = "Waiting for other members to complete"
        else:
            content = f"Team tasks created and dispatched: {total}."
            status_text = "Pending response from member"
    elif resolved_phase == "synthesizing":
        content = "Received the member's reply." if total == 1 else f"Received all {total} member replies."
        status_text = "Preparing the answer"
    elif resolved_phase == "completed":
        content = (
            "Received the member's reply. Summary complete."
            if total == 1 else f"Received all {total} member replies. Summary complete."
        )
        status_text = ""
    else:
        content = "A reply was received but could not be processed."
        status_text = ""

    metadata = dict(message.metadata_json or {})
    current_progress = metadata.get("team_progress")
    current_phase = (
        str(current_progress.get("phase") or "")
        if isinstance(current_progress, dict)
        else ""
    )
    if current_phase == "completed" and resolved_phase != "completed":
        return message
    metadata["team_progress"] = {
        "phase": resolved_phase,
        "completed_tasks": completed,
        "total_tasks": total,
        "status_text": status_text,
    }
    message.content = content
    message.metadata_json = metadata
    db.add(message)
    session = db.get(ChatSession, run.tl_session_id)
    if session is not None:
        session.summary = f"Latest reply: {content[:120]}"
        session.updated_at = utc_now()
        db.add(session)
    return message


def maybe_enqueue_team_synthesis(db: Session, team: Team, run_id: str) -> str | None:
    """Start one final TL synthesis after the complete team DAG reaches a terminal state."""

    run = db.get(TeamRun, run_id)
    if run is None or run.team_id != team.id or run.status in {"synthesizing", "completed", "failed"}:
        return None
    tasks = list(
        db.exec(
            select(TeamTask)
            .where(TeamTask.team_run_id == run.id)
            .order_by(TeamTask.created_at)
        ).all()
    )
    if not tasks:
        return None
    waiting_for_input = any(
        task.status == "escalated"
        and bool((task.report_json or {}).get("needs_input"))
        for task in tasks
    )
    if waiting_for_input:
        run.status = "awaiting_input"
        run.updated_at = utc_now()
        db.add(run)
        _update_team_run_progress_message(db, run, tasks, phase="collecting")
        db.commit()
        return None
    terminal_statuses = {"done", "escalated"}
    if any(task.status not in terminal_statuses for task in tasks):
        if run.status == "awaiting_input":
            run.status = "running"
            run.updated_at = utc_now()
            db.add(run)
        _update_team_run_progress_message(db, run, tasks, phase="collecting")
        db.commit()
        return None
    claim = db.exec(
        update(TeamRun)
        .where(
            TeamRun.id == run.id,
            TeamRun.status.in_(["planning", "running", "awaiting_input"]),
        )
        .values(status="synthesizing", updated_at=utc_now())
    )
    db.commit()
    if claim.rowcount != 1:
        return None
    run = db.get(TeamRun, run.id)
    if run is None:
        return None
    _update_team_run_progress_message(db, run, tasks, phase="synthesizing")
    db.commit()
    leader = get_team_leader(db, team.id)
    if leader is None:
        run.status = "failed"
        run.error = "Assign a project lead to summarize the team results."
        run.updated_at = utc_now()
        db.add(run)
        _update_team_run_progress_message(db, run, tasks, phase="failed")
        db.commit()
        return None
    wake = enqueue_wake_event(
        db,
        team=team,
        target_agent_id=leader.agent_id,
        trigger_type="team_synthesis",
        payload={"team_run_id": run.id},
    )
    db.commit()
    start_wakeup_async(wake.id, db=db)
    return wake.id


def _execute_team_synthesis(
    db: Session,
    event: TeamWakeEvent,
    team: Team,
    agent: StaffProfile,
) -> None:
    run_id = str(event.payload_json.get("team_run_id") or "")
    run = db.get(TeamRun, run_id)
    if run is None or run.team_id != team.id:
        raise RuntimeError("The team run for this summary was not found.")
    if run.status == "completed":
        return
    tasks = list(
        db.exec(
            select(TeamTask)
            .where(TeamTask.team_run_id == run.id)
            .order_by(TeamTask.created_at)
        ).all()
    )
    if not tasks or any(task.status not in {"done", "escalated"} for task in tasks):
        raise RuntimeError("Wait for the team to finish before starting the final summary.")
    _update_team_run_progress_message(db, run, tasks, phase="synthesizing")
    db.commit()
    synthesis_session = (
        db.get(ChatSession, run.synthesis_session_id) if run.synthesis_session_id else None
    )
    if synthesis_session is None:
        synthesis_session = ChatSession(
            id=new_id("session"),
            tenant_id=team.tenant_id,
            user_id=_team_actor_id(db, team),
            agent_id=agent.id,
            title=f"Team summary: {team.name}",
            team_conversation_kind="tl_review",
            status="active",
            team_id=team.id,
        )
        _stamp_team_session(db, synthesis_session)
        db.add(synthesis_session)
        db.flush()
        run.synthesis_session_id = synthesis_session.id
        run.updated_at = utc_now()
        db.add(run)
        db.commit()
    result = _coerce_team_turn_result(
        run_agent_turn(
            db,
            team=team,
            agent=agent,
            session_id=synthesis_session.id,
            wake_event_id=event.id,
            message=build_team_synthesis_message(db, team, run, tasks),
            interaction_mode="team_task",
            message_visibility="internal",
        )
    )
    member_citations, _ = _team_synthesis_evidence(tasks)
    reply = result.reply.rstrip()
    tl_session = db.get(ChatSession, run.tl_session_id)
    if tl_session is None or tl_session.team_id != team.id:
        raise RuntimeError("The original project lead conversation was not found. The summary could not be posted.")
    loop = AgentLoop(db)
    loop._finalize_turn(
        tl_session,
        team.tenant_id,
        reply,
        user_message_id=run.source_turn_id,
        assistant_metadata_override={
            "execution_engine": "harness_v3",
            "team_run_id": run.id,
            "team_synthesis": True,
            "knowledge_citations": member_citations or list(result.citations),
            "harness_artifacts": list(result.artifacts),
        },
    )
    db.commit()
    final_message = db.exec(
        select(Message)
        .where(Message.session_id == tl_session.id, Message.role == "assistant")
        .order_by(Message.created_at.desc())
    ).first()
    run.status = "completed"
    run.final_message_id = final_message.id if final_message is not None else None
    run.completed_at = utc_now()
    run.updated_at = utc_now()
    run.error = None
    db.add(run)
    _update_team_run_progress_message(db, run, tasks, phase="completed")
    db.commit()


def _execute_tl_review(db: Session, event: TeamWakeEvent, team: Team, agent: StaffProfile) -> None:
    task_id = str(event.payload_json.get("task_id") or "")
    task = db.get(TeamTask, task_id)
    if task is None or task.team_id != team.id:
        raise RuntimeError("The task for this wake event was not found.")
    if task.status != "review":
        # Skip late reviews after reassignment or revision.
        record_task_event(
            db,
            team_id=team.id,
            task_id=task.id,
            actor_type="system",
            actor_id=None,
            event_type="tl_review_skipped",
            payload={"wake_event_id": event.id, "task_status": task.status},
        )
        db.commit()
        return
    session = ChatSession(
        id=new_id("session"),
        tenant_id=team.tenant_id,
        user_id=_team_actor_id(db, team),
        agent_id=agent.id,
        title=f"Team task review: {task.title}",
        team_conversation_kind="tl_review",
        status="active",
        team_id=team.id,
    )
    _stamp_team_session(db, session)
    db.add(session)
    db.commit()
    message = build_tl_review_message(db, team, task)
    reply = _coerce_team_turn_result(run_agent_turn(
        db,
        team=team,
        agent=agent,
        session_id=session.id,
        wake_event_id=event.id,
        message=message,
        interaction_mode="team_tl",
    )).reply
    verdict = parse_tl_review(reply)
    if verdict is None:
        # The final response may omit the structured review contained in the task frame.
        for fragment in collect_turn_reply_fragments(
            db,
            tenant_id=team.tenant_id,
            session_id=session.id,
            client_turn_id=event.id,
        ):
            verdict = parse_tl_review(fragment)
            if verdict is not None:
                reply = fragment
                break
    if verdict is None:
        # Request one correction in the same session before escalating an invalid review.
        record_task_event(
            db,
            team_id=team.id,
            task_id=task.id,
            actor_type="agent",
            actor_id=agent.id,
            event_type="tl_review_unparsed",
            payload={"wake_event_id": event.id},
        )
        db.commit()
        repair_reply = _coerce_team_turn_result(run_agent_turn(
            db,
            team=team,
            agent=agent,
            session_id=session.id,
            wake_event_id=event.id,
            client_turn_id=f"{event.id}-repair",
            message=f"{message}\n\n{TL_REVIEW_REPAIR_MESSAGE}",
            interaction_mode="team_tl",
        )).reply
        verdict = parse_tl_review(repair_reply)
        if verdict is None:
            for fragment in collect_turn_reply_fragments(
                db,
                tenant_id=team.tenant_id,
                session_id=session.id,
                client_turn_id=f"{event.id}-repair",
            ):
                verdict = parse_tl_review(fragment)
                if verdict is not None:
                    repair_reply = fragment
                    break
        if verdict is not None:
            reply = repair_reply
    if verdict is None:
        # Leave the task unchanged for a human decision.
        record_task_event(
            db,
            team_id=team.id,
            task_id=task.id,
            actor_type="agent",
            actor_id=agent.id,
            event_type="tl_review_repair_failed",
            payload={"wake_event_id": event.id},
        )
        db.commit()
        return
    target = VERDICT_TARGET_STATUS[verdict["verdict"]]
    task.review_json = {
        "verdict": verdict["verdict"],
        "comment": verdict["comment"],
        "raw_reply": reply,
        "reviewed_at": utc_now().isoformat(),
    }
    apply_task_transition(
        db,
        task,
        target,
        actor_type="agent",
        actor_id=agent.id,
        event_type=f"tl_review_{verdict['verdict']}",
        payload={"comment": verdict["comment"], "wake_event_id": event.id},
    )
    # Persist only the notes approved during this review.
    blackboard_writes = verdict.get("blackboard_writes") or []
    if blackboard_writes:
        written, skipped = write_blackboard_entries(
            db,
            team=team,
            entries=blackboard_writes,
            source_type="member",
            source_agent_id=task.assignee_agent_id,
            source_task_id=task.id,
        )
        record_task_event(
            db,
            team_id=team.id,
            task_id=task.id,
            actor_type="agent",
            actor_id=agent.id,
            event_type="blackboard_written",
            payload={
                "wake_event_id": event.id,
                "written": len(written),
                "entry_ids": [entry.id for entry in written],
                "skipped": skipped,
            },
        )
    db.add(task)
    db.commit()
    if verdict["verdict"] == "rework" and task.assignee_agent_id:
        wake = enqueue_wake_event(
            db,
            team=team,
            target_agent_id=task.assignee_agent_id,
            trigger_type="task_rework",
            payload={"task_id": task.id},
        )
        db.commit()
        start_wakeup_async(wake.id, db=db)


# ---------- Task pool bidding ----------


def start_bidding(db: Session, team: Team, task: TeamTask) -> None:
    """Start a bidding round and send a wake event to each eligible candidate."""
    candidates = select_bid_candidates(db, team, task)
    if not candidates:
        apply_task_transition(
            db,
            task,
            "escalated",
            actor_type="system",
            actor_id=None,
            event_type="task_escalated",
            payload={"reason": "No candidates are available to bid on this task."},
        )
        db.commit()
        return
    apply_task_transition(
        db,
        task,
        "bidding",
        actor_type="system",
        actor_id=None,
        event_type="task_bidding_started",
        payload={"candidate_agent_ids": candidates},
    )
    db.commit()
    wakes = [
        enqueue_wake_event(
            db,
            team=team,
            target_agent_id=agent_id,
            trigger_type="bid_request",
            payload={"task_id": task.id, "round": 1},
        )
        for agent_id in candidates
    ]
    db.commit()
    for wake in wakes:
        start_wakeup_async(wake.id, db=db)


def _bidding_candidates(db: Session, task: TeamTask) -> list[str]:
    """Read the candidate list from the original task_bidding_started audit event."""
    rows = db.exec(
        select(TeamTaskEvent)
        .where(
            TeamTaskEvent.task_id == task.id,
            TeamTaskEvent.event_type == "task_bidding_started",
        )
        .order_by(TeamTaskEvent.created_at)
    ).all()
    if not rows:
        return []
    payload = rows[-1].payload_json if isinstance(rows[-1].payload_json, dict) else {}
    return [str(item) for item in payload.get("candidate_agent_ids") or []]


def _bid_failed_agents(db: Session, task: TeamTask, round_: int) -> set[str]:
    """Return candidates whose bids failed in the specified round."""
    rows = db.exec(
        select(TeamTaskEvent).where(
            TeamTaskEvent.task_id == task.id, TeamTaskEvent.event_type == "bid_failed"
        )
    ).all()
    failed: set[str] = set()
    for row in rows:
        payload = row.payload_json if isinstance(row.payload_json, dict) else {}
        if int(payload.get("round") or 1) == round_ and row.actor_id:
            failed.add(str(row.actor_id))
    return failed


def _wake_pending_for_task(
    db: Session,
    team: Team,
    task_id: str,
    trigger_type: str,
    round_: int | None = None,
    mode: str | None = None,
) -> bool:
    """Check for pending or claimed wake events to avoid duplicate work."""
    rows = db.exec(
        select(TeamWakeEvent).where(
            TeamWakeEvent.team_id == team.id, TeamWakeEvent.trigger_type == trigger_type
        )
    ).all()
    for row in rows:
        payload = row.payload_json if isinstance(row.payload_json, dict) else {}
        if str(payload.get("task_id") or "") != task_id:
            continue
        if round_ is not None and int(payload.get("round") or 1) != round_:
            continue
        if mode is not None and str(payload.get("mode") or "award") != mode:
            continue
        if row.status in {"pending", "claimed"}:
            return True
    return False


def _enqueue_bid_judge(
    db: Session, team: Team, task: TeamTask, *, mode: str, round_: int | None = None
) -> None:
    """Schedule one scoring or final award event for the lead."""
    if _wake_pending_for_task(db, team, task.id, "bid_judge", round_=round_, mode=mode):
        return
    leader = get_team_leader(db, team.id)
    if leader is None:
        apply_task_transition(
            db,
            task,
            "escalated",
            actor_type="system",
            actor_id=None,
            event_type="task_escalated",
            payload={"reason": "Assign a project lead to award the bid."},
        )
        db.commit()
        return
    payload: dict = {"task_id": task.id, "mode": mode}
    if round_ is not None:
        payload["round"] = round_
    wake = enqueue_wake_event(
        db,
        team=team,
        target_agent_id=leader.agent_id,
        trigger_type="bid_judge",
        payload=payload,
    )
    db.commit()
    start_wakeup_async(wake.id, db=db)


def _alive_bid_candidates(candidates: list[str], bids: list[TeamTaskBid]) -> list[str]:
    """Keep first-round respondents whose remaining HP is positive."""
    stated = {bid.agent_id for bid in bids if bid.round == 1}
    hp = candidate_hp(bids)
    return [
        agent_id
        for agent_id in candidates
        if agent_id in stated and hp.get(agent_id, BID_HP_INITIAL) > 0
    ]


def _maybe_advance_bidding(db: Session, team: Team, task: TeamTask) -> None:
    """Advance after all active candidates have responded or failed in the current round."""
    if task.status != "bidding":
        return
    candidates = _bidding_candidates(db, task)
    if not candidates:
        return
    bids = list(db.exec(select(TeamTaskBid).where(TeamTaskBid.task_id == task.id)).all())

    stated = {bid.agent_id for bid in bids if bid.round == 1}
    failed_r1 = _bid_failed_agents(db, task, 1)
    if not all(agent_id in stated or agent_id in failed_r1 for agent_id in candidates):
        return  # Wait for all candidates to respond or fail.
    valid = [agent_id for agent_id in candidates if agent_id in stated]
    if not valid:
        apply_task_transition(
            db,
            task,
            "escalated",
            actor_type="system",
            actor_id=None,
            event_type="task_escalated",
            payload={"reason": "No valid bids were submitted."},
        )
        db.commit()
        return
    total_rounds = bid_rebuttal_rounds(team)
    alive = _alive_bid_candidates(candidates, bids)
    # Skip rebuttals if disabled or fewer than two candidates remain.
    if total_rounds <= 1 or len(valid) < 2:
        _enqueue_bid_judge(db, team, task, mode="award")
        return
    for round_ in range(1, total_rounds + 1):
        if round_ > 1:
            answered = {bid.agent_id for bid in bids if bid.round == round_}
            failed = _bid_failed_agents(db, task, round_)
            if not all(agent_id in answered or agent_id in failed for agent_id in alive):
                # Invite the surviving first-round candidates to submit a rebuttal.
                if not _wake_pending_for_task(db, team, task.id, "bid_request", round_=round_):
                    wakes = [
                        enqueue_wake_event(
                            db,
                            team=team,
                            target_agent_id=agent_id,
                            trigger_type="bid_request",
                            payload={"task_id": task.id, "round": round_},
                        )
                        for agent_id in alive
                        if agent_id not in answered and agent_id not in failed
                    ]
                    db.commit()
                    for wake in wakes:
                        start_wakeup_async(wake.id, db=db)
                return
        if round_ == total_rounds:
            _enqueue_bid_judge(db, team, task, mode="award")
            return
        round_bids = [
            bid for bid in bids if bid.round == round_ and bid.agent_id in set(alive)
        ]
        if round_bids and not all(bid.score is not None for bid in round_bids):
            # Scoring will invoke this check again after the scores are saved.
            _enqueue_bid_judge(db, team, task, mode="score", round_=round_)
            return
        # A single remaining candidate can proceed directly to the award.
        alive = _alive_bid_candidates(candidates, bids)
        if len(alive) <= 1:
            _enqueue_bid_judge(db, team, task, mode="award")
            return


def _handle_bid_failure(db: Session, event: TeamWakeEvent, exc: Exception) -> None:
    """Record a failed bid and try to advance without escalating the entire task."""
    task_id = str(event.payload_json.get("task_id") or "")
    if not task_id:
        return
    task = db.get(TeamTask, task_id)
    team = db.get(Team, event.team_id)
    if task is None or team is None:
        return
    if task.status != "bidding":
        # Audit late failures without changing a reassigned or awarded task.
        record_task_event(
            db,
            team_id=team.id,
            task_id=task.id,
            actor_type="system",
            actor_id=None,
            event_type="bid_skipped",
            payload={"wake_event_id": event.id, "task_status": task.status},
        )
        db.commit()
        return
    try:
        record_task_event(
            db,
            team_id=team.id,
            task_id=task.id,
            actor_type="agent",
            actor_id=event.target_agent_id,
            event_type="bid_failed",
            payload={
                "wake_event_id": event.id,
                "round": int(event.payload_json.get("round") or 1),
                "reason": str(exc),
            },
        )
        db.commit()
        _maybe_advance_bidding(db, team, task)
    except Exception:
        db.rollback()


def _execute_bid_request(
    db: Session, event: TeamWakeEvent, team: Team, agent: StaffProfile
) -> None:
    """Run a candidate turn in isolation, store its bid and check for round completion."""
    task_id = str(event.payload_json.get("task_id") or "")
    round_ = int(event.payload_json.get("round") or 1)
    kind = "statement" if round_ <= 1 else "rebuttal"
    task = db.get(TeamTask, task_id)
    if task is None or task.team_id != team.id:
        raise RuntimeError("The task for this wake event was not found.")
    if task.status != "bidding":
        # Ignore bids after reassignment or award.
        record_task_event(
            db,
            team_id=team.id,
            task_id=task.id,
            actor_type="system",
            actor_id=None,
            event_type="bid_skipped",
            payload={"wake_event_id": event.id, "task_status": task.status, "round": round_},
        )
        db.commit()
        return
    duplicate = db.exec(
        select(TeamTaskBid).where(
            TeamTaskBid.task_id == task.id,
            TeamTaskBid.agent_id == agent.id,
            TeamTaskBid.round == round_,
            TeamTaskBid.kind == kind,
        )
    ).first()
    if duplicate is not None:
        # Skip an already recorded bid for this candidate and round.
        record_task_event(
            db,
            team_id=team.id,
            task_id=task.id,
            actor_type="system",
            actor_id=None,
            event_type="bid_skipped",
            payload={"wake_event_id": event.id, "reason": "duplicate", "round": round_},
        )
        db.commit()
        return
    session = ChatSession(
        id=new_id("session"),
        tenant_id=team.tenant_id,
        user_id=_team_actor_id(db, team),
        agent_id=agent.id,
        title=f"Team bidding: {task.title}",
        team_conversation_kind="member_bid",
        status="active",
        team_id=team.id,
    )
    _stamp_team_session(db, session)
    db.add(session)
    db.commit()
    message = build_bid_request_message(db, team, task, agent, round_=round_)
    reply = _coerce_team_turn_result(run_agent_turn(
        db,
        team=team,
        agent=agent,
        session_id=session.id,
        wake_event_id=event.id,
        message=message,
        interaction_mode="team_task",
    )).reply
    bid = parse_bid(reply)
    if bid is None:
        # The response generator may have omitted the original bid block.
        for fragment in collect_turn_reply_fragments(
            db,
            tenant_id=team.tenant_id,
            session_id=session.id,
            client_turn_id=event.id,
        ):
            bid = parse_bid(fragment)
            if bid is not None:
                break
    content = bid["plan"] if bid else reply.strip()
    if not content:
        raise RuntimeError("The candidate did not submit a bid.")
    db.add(
        TeamTaskBid(
            task_id=task.id,
            team_id=team.id,
            tenant_id=team.tenant_id,
            agent_id=agent.id,
            round=round_,
            kind=kind,
            content=content,
        )
    )
    record_task_event(
        db,
        team_id=team.id,
        task_id=task.id,
        actor_type="agent",
        actor_id=agent.id,
        event_type="bid_submitted",
        payload={"wake_event_id": event.id, "round": round_, "kind": kind},
    )
    db.commit()
    _maybe_advance_bidding(db, team, task)


def _parse_bid_award_with_fragments(
    db: Session,
    *,
    team: Team,
    session_id: str,
    client_turn_id: str,
    reply: str,
    candidate_ids: set[str],
) -> dict | None:
    """Parse the final award, falling back to raw task replies."""
    award = parse_bid_award(reply, candidate_ids)
    if award is not None:
        return award
    for fragment in collect_turn_reply_fragments(
        db,
        tenant_id=team.tenant_id,
        session_id=session_id,
        client_turn_id=client_turn_id,
    ):
        award = parse_bid_award(fragment, candidate_ids)
        if award is not None:
            return award
    return None


def _parse_bid_scores_with_fragments(
    db: Session,
    *,
    team: Team,
    session_id: str,
    client_turn_id: str,
    reply: str,
    candidate_ids: set[str],
) -> dict | None:
    """Parse round scores, falling back to raw task replies."""
    scores = parse_bid_scores(reply, candidate_ids)
    if scores is not None:
        return scores
    for fragment in collect_turn_reply_fragments(
        db,
        tenant_id=team.tenant_id,
        session_id=session_id,
        client_turn_id=client_turn_id,
    ):
        scores = parse_bid_scores(fragment, candidate_ids)
        if scores is not None:
            return scores
    return None


def _execute_bid_judge(
    db: Session, event: TeamWakeEvent, team: Team, agent: StaffProfile
) -> None:
    """Dispatch a project lead event to scoring or final selection."""
    task_id = str(event.payload_json.get("task_id") or "")
    task = db.get(TeamTask, task_id)
    if task is None or task.team_id != team.id:
        raise RuntimeError("The task for this wake event was not found.")
    if task.status != "bidding":
        # Ignore decisions for tasks that have left bidding.
        record_task_event(
            db,
            team_id=team.id,
            task_id=task.id,
            actor_type="system",
            actor_id=None,
            event_type="bid_skipped",
            payload={"wake_event_id": event.id, "task_status": task.status},
        )
        db.commit()
        return
    mode = str(event.payload_json.get("mode") or "award")
    if mode == "score":
        _execute_bid_score(db, event, team, agent, task)
        return
    _execute_bid_award(db, event, team, agent, task)


def _execute_bid_score(
    db: Session, event: TeamWakeEvent, team: Team, agent: StaffProfile, task: TeamTask
) -> None:
    """Save the round scores, audit eliminations and advance the remaining candidates."""
    round_ = int(event.payload_json.get("round") or 1)
    round_bids = list(
        db.exec(
            select(TeamTaskBid)
            .where(TeamTaskBid.task_id == task.id, TeamTaskBid.round == round_)
            .order_by(TeamTaskBid.created_at)
        ).all()
    )
    if not round_bids:
        _maybe_advance_bidding(db, team, task)
        return
    if all(bid.score is not None for bid in round_bids):
        record_task_event(
            db,
            team_id=team.id,
            task_id=task.id,
            actor_type="system",
            actor_id=None,
            event_type="bid_skipped",
            payload={"wake_event_id": event.id, "reason": "duplicate_score", "round": round_},
        )
        db.commit()
        return
    candidate_ids = {bid.agent_id for bid in round_bids}
    session = ChatSession(
        id=new_id("session"),
        tenant_id=team.tenant_id,
        user_id=_team_actor_id(db, team),
        agent_id=agent.id,
        title=f"Team bid scores: {task.title}",
        team_conversation_kind="member_bid",
        status="active",
        team_id=team.id,
    )
    _stamp_team_session(db, session)
    db.add(session)
    db.commit()
    message = build_bid_score_message(db, team, task, round_bids, round_=round_)
    reply = _coerce_team_turn_result(run_agent_turn(
        db,
        team=team,
        agent=agent,
        session_id=session.id,
        wake_event_id=event.id,
        message=message,
        interaction_mode="team_tl",
    )).reply
    scores = _parse_bid_scores_with_fragments(
        db,
        team=team,
        session_id=session.id,
        client_turn_id=event.id,
        reply=reply,
        candidate_ids=candidate_ids,
    )
    if scores is None:
        # Retry once with the full context when the response contains no usable scores.
        record_task_event(
            db,
            team_id=team.id,
            task_id=task.id,
            actor_type="agent",
            actor_id=agent.id,
            event_type="bid_score_unparsed",
            payload={"wake_event_id": event.id, "round": round_},
        )
        db.commit()
        repair_reply = _coerce_team_turn_result(run_agent_turn(
            db,
            team=team,
            agent=agent,
            session_id=session.id,
            wake_event_id=event.id,
            client_turn_id=f"{event.id}-repair",
            message=f"{message}\n\n{TL_BID_SCORE_REPAIR_MESSAGE}",
            interaction_mode="team_tl",
        )).reply
        scores = _parse_bid_scores_with_fragments(
            db,
            team=team,
            session_id=session.id,
            client_turn_id=f"{event.id}-repair",
            reply=repair_reply,
            candidate_ids=candidate_ids,
        )
    if scores is None:
        # Apply the fallback score and record it so invalid output cannot stall the round.
        scores = {}
        record_task_event(
            db,
            team_id=team.id,
            task_id=task.id,
            actor_type="system",
            actor_id=None,
            event_type="bid_score_fallback",
            payload={"wake_event_id": event.id, "round": round_, "score": BID_SCORE_FALLBACK},
        )
    for bid in round_bids:
        scored = scores.get(bid.agent_id) or {"score": BID_SCORE_FALLBACK, "rationale": ""}
        bid.score = scored["score"]
        bid.score_rationale = scored["rationale"] or None
        db.add(bid)
    record_task_event(
        db,
        team_id=team.id,
        task_id=task.id,
        actor_type="agent",
        actor_id=agent.id,
        event_type="bid_scored",
        payload={
            "wake_event_id": event.id,
            "round": round_,
            "scores": {bid.agent_id: bid.score for bid in round_bids},
        },
    )
    # Record at most one elimination per candidate.
    all_bids = list(db.exec(select(TeamTaskBid).where(TeamTaskBid.task_id == task.id)).all())
    hp = candidate_hp(all_bids)
    eliminated_rows = db.exec(
        select(TeamTaskEvent).where(
            TeamTaskEvent.task_id == task.id, TeamTaskEvent.event_type == "bid_eliminated"
        )
    ).all()
    already_eliminated = {str(row.actor_id) for row in eliminated_rows if row.actor_id}
    for agent_id, value in hp.items():
        if value > 0 or agent_id in already_eliminated:
            continue
        record_task_event(
            db,
            team_id=team.id,
            task_id=task.id,
            actor_type="agent",
            actor_id=agent_id,
            event_type="bid_eliminated",
            payload={"round": round_, "hp": value, "wake_event_id": event.id},
        )
    db.commit()
    _maybe_advance_bidding(db, team, task)


def _execute_bid_award(
    db: Session, event: TeamWakeEvent, team: Team, agent: StaffProfile, task: TeamTask
) -> None:
    """Update final scores and assign the task to the selected surviving candidate."""
    candidates = _bidding_candidates(db, task)
    bids = list(
        db.exec(
            select(TeamTaskBid)
            .where(TeamTaskBid.task_id == task.id)
            .order_by(TeamTaskBid.round, TeamTaskBid.created_at)
        ).all()
    )
    alive = _alive_bid_candidates(candidates, bids)
    if not alive:
        # Escalate if no viable candidate remains.
        apply_task_transition(
            db,
            task,
            "escalated",
            actor_type="system",
            actor_id=None,
            event_type="task_escalated",
            payload={"reason": "No eligible candidates remain. The task is unassigned.", "wake_event_id": event.id},
        )
        db.commit()
        return
    session = ChatSession(
        id=new_id("session"),
        tenant_id=team.tenant_id,
        user_id=_team_actor_id(db, team),
        agent_id=agent.id,
        title=f"Team bid award: {task.title}",
        team_conversation_kind="member_bid",
        status="active",
        team_id=team.id,
    )
    _stamp_team_session(db, session)
    db.add(session)
    db.commit()
    message = build_bid_judge_message(db, team, task, bids, alive)
    reply = _coerce_team_turn_result(run_agent_turn(
        db,
        team=team,
        agent=agent,
        session_id=session.id,
        wake_event_id=event.id,
        message=message,
        interaction_mode="team_tl",
    )).reply
    award = _parse_bid_award_with_fragments(
        db,
        team=team,
        session_id=session.id,
        client_turn_id=event.id,
        reply=reply,
        candidate_ids=set(alive),
    )
    if award is None:
        # Ask for one correction if the award is absent or the winner was eliminated.
        record_task_event(
            db,
            team_id=team.id,
            task_id=task.id,
            actor_type="agent",
            actor_id=agent.id,
            event_type="bid_award_unparsed",
            payload={"wake_event_id": event.id},
        )
        db.commit()
        repair_reply = _coerce_team_turn_result(run_agent_turn(
            db,
            team=team,
            agent=agent,
            session_id=session.id,
            wake_event_id=event.id,
            client_turn_id=f"{event.id}-repair",
            message=f"{message}\n\n{TL_BID_JUDGE_REPAIR_MESSAGE}",
            interaction_mode="team_tl",
        )).reply
        award = _parse_bid_award_with_fragments(
            db,
            team=team,
            session_id=session.id,
            client_turn_id=f"{event.id}-repair",
            reply=repair_reply,
            candidate_ids=set(alive),
        )
    if award is None:
        # Escalate for human selection if the correction also fails.
        apply_task_transition(
            db,
            task,
            "escalated",
            actor_type="system",
            actor_id=None,
            event_type="task_escalated",
            payload={"reason": "The project lead could not select a valid winner.", "wake_event_id": event.id},
        )
        db.commit()
        return
    winner = award["winner_agent_id"]
    for bid in bids:
        # Preserve round scores. Fill only the bids that have not yet been scored.
        if bid.score is not None:
            continue
        scored = award["scores"].get(bid.agent_id)
        if scored is None:
            continue
        bid.score = scored["score"]
        bid.score_rationale = scored["rationale"] or None
        db.add(bid)
    task.assignee_agent_id = winner
    apply_task_transition(
        db,
        task,
        "pending",
        actor_type="agent",
        actor_id=agent.id,
        event_type="task_awarded",
        payload={
            "winner_agent_id": winner,
            "comment": award["comment"],
            "wake_event_id": event.id,
        },
    )
    db.add(task)
    db.commit()
    wake = enqueue_wake_event(
        db,
        team=team,
        target_agent_id=winner,
        trigger_type="task_assigned",
        payload={"task_id": task.id},
    )
    db.commit()
    start_wakeup_async(wake.id, db=db)


# Postprocessing shared by team and workspace leader chats


@dataclass(frozen=True)
class TeamPlanPublishResult:
    run_id: str
    task_ids: list[str]


def _normalized_team_activation_condition(frame: PlannedTaskFrame) -> dict:
    if not frame.depends_on_task_ids:
        return {}
    condition = dict(frame.activation_condition or {})
    condition_type = str(condition.get("type") or "all_succeeded")
    if condition_type not in {
        "all_succeeded",
        "any_succeeded",
        "all_terminal",
        "minimum_succeeded",
    }:
        condition_type = "all_succeeded"
    condition["type"] = condition_type
    if condition_type == "minimum_succeeded":
        try:
            condition["minimum"] = max(
                1,
                min(len(frame.depends_on_task_ids), int(condition.get("minimum") or 1)),
            )
        except (TypeError, ValueError):
            condition["minimum"] = 1
    return condition


def publish_team_planner_frames(
    db: Session,
    *,
    team: Team,
    session: ChatSession,
    source_turn_id: str,
    created_by_user_id: str | None,
    frames: list[PlannedTaskFrame],
) -> TeamPlanPublishResult | None:
    """Persist remote planner frames as a durable TeamTask DAG and dispatch ready nodes."""

    remote_frames = [
        frame
        for frame in frames
        if frame.execution_target == "team_member" and frame.assignee_agent_id
    ]
    if not remote_frames:
        return None
    existing_run = db.exec(
        select(TeamRun).where(
            TeamRun.tl_session_id == session.id,
            TeamRun.source_turn_id == source_turn_id,
        )
    ).first()
    if existing_run is not None:
        task_ids = [
            row.id
            for row in db.exec(
                select(TeamTask)
                .where(TeamTask.team_run_id == existing_run.id)
                .order_by(TeamTask.created_at)
            ).all()
        ]
        return TeamPlanPublishResult(run_id=existing_run.id, task_ids=task_ids)

    member_ids = {item.agent_id for item in list_team_members(db, team.id)}
    leader = get_team_leader(db, team.id)
    leader_id = leader.agent_id if leader is not None else ""
    valid_frames = [
        frame
        for frame in remote_frames
        if frame.assignee_agent_id in member_ids and frame.assignee_agent_id != leader_id
    ]
    if not valid_frames:
        return None

    run = TeamRun(
        team_id=team.id,
        tenant_id=team.tenant_id,
        tl_session_id=session.id,
        source_turn_id=source_turn_id,
        created_by_user_id=created_by_user_id,
        status="planning",
    )
    db.add(run)
    db.flush()

    frame_id_map: dict[str, str] = {}
    for frame in valid_frames:
        frame_id = str(frame.task_id or "").strip()
        task_id = frame_id or new_id("team_task")
        if db.get(TeamTask, task_id) is not None:
            task_id = new_id("team_task")
        if frame_id:
            frame_id_map[frame_id] = task_id

    created: list[TeamTask] = []
    wake_ids: list[str] = []
    for frame in valid_frames:
        frame_id = str(frame.task_id or "").strip()
        task_id = frame_id_map.get(frame_id) or new_id("team_task")
        dependencies = [
            frame_id_map[dependency_id]
            for dependency_id in frame.depends_on_task_ids
            if dependency_id in frame_id_map and frame_id_map[dependency_id] != task_id
        ]
        title = str(frame.user_intent or "").strip()
        if not title and frame.requirements:
            title = str(frame.requirements[0]).strip()
        title = title or "Team task"
        description = "\n".join(
            item for item in (str(value).strip() for value in frame.requirements) if item
        )
        task = TeamTask(
            id=task_id,
            team_id=team.id,
            tenant_id=team.tenant_id,
            team_run_id=run.id,
            source_turn_id=source_turn_id,
            title=title[:200],
            description=description or None,
            status="blocked" if dependencies else "pending",
            created_by_user_id=created_by_user_id,
            created_by_tl=True,
            assignee_agent_id=frame.assignee_agent_id,
            depends_on_task_ids_json=dependencies,
            activation_condition_json=_normalized_team_activation_condition(frame),
        )
        db.add(task)
        db.flush()
        record_task_event(
            db,
            team_id=team.id,
            task_id=task.id,
            actor_type="agent",
            actor_id=leader_id or None,
            event_type="task_created",
            payload={
                "source": "turn_planner",
                "team_run_id": run.id,
                "planner_task_frame_id": frame_id or None,
                "assignee_agent_id": frame.assignee_agent_id,
                "depends_on_task_ids": dependencies,
                "activation_condition": dict(task.activation_condition_json or {}),
            },
        )
        if dependencies:
            record_task_event(
                db,
                team_id=team.id,
                task_id=task.id,
                actor_type="system",
                actor_id=None,
                event_type="task_blocked",
                payload={
                    "team_run_id": run.id,
                    "depends_on_task_ids": dependencies,
                    "activation_condition": dict(task.activation_condition_json or {}),
                },
            )
        else:
            wake = enqueue_wake_event(
                db,
                team=team,
                target_agent_id=str(frame.assignee_agent_id),
                trigger_type="task_assigned",
                payload={"task_id": task.id, "team_run_id": run.id},
            )
            wake_ids.append(wake.id)
        created.append(task)

    run.status = "running"
    run.updated_at = utc_now()
    db.add(run)
    db.commit()
    for wake_id in wake_ids:
        start_wakeup_async(wake_id, db=db)
    return TeamPlanPublishResult(run_id=run.id, task_ids=[task.id for task in created])


def process_tl_reply(
    db: Session,
    *,
    team: Team,
    session: ChatSession,
    user: User,
    user_message: str,
    reply: str,
    client_turn_id: str | None,
) -> list[TeamTask]:
    """Create assignments or bids only from explicit task JSON. Ordinary replies create no tasks."""
    leader = get_team_leader(db, team.id)
    if leader is None:
        return []
    tl_agent = optional_staff_profile(db, team.tenant_id, leader.agent_id)
    if tl_agent is None:
        return []
    if client_turn_id:
        receipt = db.exec(
            select(HarnessTurnRecord).where(
                HarnessTurnRecord.tenant_id == team.tenant_id,
                HarnessTurnRecord.session_id == session.id,
                HarnessTurnRecord.client_turn_id == client_turn_id,
            )
        ).first()
        if receipt is not None and receipt.user_message_id:
            run = db.exec(
                select(TeamRun).where(
                    TeamRun.tl_session_id == session.id,
                    TeamRun.source_turn_id == receipt.user_message_id,
                )
            ).first()
            if run is not None:
                return list(
                    db.exec(
                        select(TeamTask)
                        .where(TeamTask.team_run_id == run.id)
                        .order_by(TeamTask.created_at)
                    ).all()
                )
    assignments = parse_tl_task_assignments(reply)
    if not assignments:
        # Check frame replies when the final answer omits the original task block.
        for fragment in collect_turn_reply_fragments(
            db,
            tenant_id=team.tenant_id,
            session_id=session.id,
            client_turn_id=client_turn_id or "",
        ):
            assignments = parse_tl_task_assignments(fragment)
            if assignments:
                break
    member_ids = {item.agent_id for item in list_team_members(db, team.id)}
    prepared: list[tuple[dict, str, str]] = []
    reference_ids: dict[str, str] = {}
    duplicate_reference = False
    for index, item in enumerate(assignments, 1):
        assignee = str(item.get("assignee_agent_id") or "")
        if assignee and assignee not in member_ids:
            continue
        client_ref = str(item.get("client_ref") or f"task_{index}").strip()
        if not client_ref:
            continue
        if client_ref in reference_ids:
            duplicate_reference = True
            break
        task_id = new_id("team_task")
        reference_ids[client_ref] = task_id
        prepared.append((item, client_ref, task_id))

    known_tasks = {
        row.id: row
        for row in db.exec(select(TeamTask).where(TeamTask.team_id == team.id)).all()
    }
    dependency_map: dict[str, list[str]] = {
        task_id: list(row.depends_on_task_ids_json or []) for task_id, row in known_tasks.items()
    }
    normalized: list[tuple[dict, str, str, list[str], dict]] = []
    graph_invalid = duplicate_reference
    for item, client_ref, task_id in prepared:
        dependencies: list[str] = []
        invalid = False
        for reference in item.get("depends_on") or []:
            dependency_id = reference_ids.get(str(reference))
            if not dependency_id:
                invalid = True
                break
            if dependency_id not in dependencies:
                dependencies.append(dependency_id)
        for dependency_id in item.get("depends_on_task_ids") or []:
            dependency = known_tasks.get(str(dependency_id))
            if dependency is None:
                invalid = True
                break
            if dependency.id not in dependencies:
                dependencies.append(dependency.id)
        if invalid or task_id in dependencies:
            graph_invalid = True
            break
        condition = dict(item.get("activation_condition") or {})
        condition_type = str(condition.get("type") or "all_succeeded")
        if condition_type not in {
            "all_succeeded",
            "any_succeeded",
            "all_terminal",
            "minimum_succeeded",
        }:
            condition_type = "all_succeeded"
        condition["type"] = condition_type
        if condition_type == "minimum_succeeded":
            try:
                condition["minimum"] = max(
                    1,
                    min(len(dependencies), int(condition.get("minimum") or 1)),
                )
            except (TypeError, ValueError):
                condition["minimum"] = 1
        dependency_map[task_id] = dependencies
        normalized.append((item, client_ref, task_id, dependencies, condition))

    def has_cycle() -> bool:
        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(task_id: str) -> bool:
            if task_id in visiting:
                return True
            if task_id in visited:
                return False
            visiting.add(task_id)
            for dependency_id in dependency_map.get(task_id, []):
                if visit(dependency_id):
                    return True
            visiting.remove(task_id)
            visited.add(task_id)
            return False

        return any(visit(task_id) for task_id in dependency_map)

    if graph_invalid or len(normalized) != len(prepared) or has_cycle():
        return []

    created: list[TeamTask] = []
    wake_ids: list[str] = []
    bidding_tasks: list[TeamTask] = []
    for item, client_ref, task_id, dependencies, condition in normalized:
        assignee = item.get("assignee_agent_id") or ""
        task = TeamTask(
            id=task_id,
            team_id=team.id,
            tenant_id=team.tenant_id,
            title=item["title"],
            description=item.get("description"),
            status="blocked" if dependencies else "pending",
            created_by_user_id=user.id,
            created_by_tl=True,
            assignee_agent_id=assignee or None,
            depends_on_task_ids_json=dependencies,
            activation_condition_json=condition if dependencies else {},
        )
        db.add(task)
        db.flush()
        record_task_event(
            db,
            team_id=team.id,
            task_id=task.id,
            actor_type="agent",
            actor_id=tl_agent.id,
            event_type="task_created",
            payload={
                "title": task.title,
                "client_ref": client_ref,
                "assignee_agent_id": assignee or None,
                "depends_on_task_ids": dependencies,
                "activation_condition": condition if dependencies else {},
            },
        )
        if dependencies:
            record_task_event(
                db,
                team_id=team.id,
                task_id=task.id,
                actor_type="system",
                actor_id=None,
                event_type="task_blocked",
                payload={"depends_on_task_ids": dependencies, "activation_condition": condition},
            )
        elif assignee:
            wake = enqueue_wake_event(
                db,
                team=team,
                target_agent_id=assignee,
                trigger_type="task_assigned",
                payload={"task_id": task.id},
            )
            wake_ids.append(wake.id)
        else:
            bidding_tasks.append(task)
        created.append(task)
    db.commit()
    for task in created:
        db.refresh(task)
    # Dependencies may already be satisfied, so activate ready tasks immediately.
    activate_ready_tasks(db, team)
    for wake_id in wake_ids:
        start_wakeup_async(wake_id, db=db)
    for task in bidding_tasks:
        start_bidding(db, team, task)
    return created


def activate_ready_tasks(db: Session, team: Team) -> list[TeamTask]:
    """Propagate readiness and unsatisfied dependencies until the task graph stabilizes."""
    activated: list[TeamTask] = []
    wake_ids: list[str] = []
    bidding_tasks: list[TeamTask] = []
    while True:
        changed = False
        blocked = db.exec(
            select(TeamTask).where(TeamTask.team_id == team.id, TeamTask.status == "blocked")
        ).all()
        for task in blocked:
            state = task_activation_state(db, task)
            if state == "blocked":
                continue
            changed = True
            if state == "impossible":
                apply_task_transition(
                    db,
                    task,
                    "escalated",
                    actor_type="system",
                    actor_id=None,
                    event_type="task_dependency_failed",
                    payload={"depends_on_task_ids": list(task.depends_on_task_ids_json or [])},
                )
                continue
            apply_task_transition(
                db,
                task,
                "pending",
                actor_type="system",
                actor_id=None,
                event_type="task_dependencies_satisfied",
                payload={"depends_on_task_ids": list(task.depends_on_task_ids_json or [])},
            )
            activated.append(task)
            if task.assignee_agent_id:
                wake = enqueue_wake_event(
                    db,
                    team=team,
                    target_agent_id=task.assignee_agent_id,
                    trigger_type="task_assigned",
                    payload={"task_id": task.id},
                )
                wake_ids.append(wake.id)
            else:
                bidding_tasks.append(task)
        if not changed:
            break
        db.flush()
    db.commit()
    for wake_id in wake_ids:
        start_wakeup_async(wake_id, db=db)
    for task in bidding_tasks:
        start_bidding(db, team, task)
    return activated
