"""Escalate overdue team tasks. The application starts one background worker; tests can call the sweep directly."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta

from sqlmodel import Session, select

from app.db.models import Team, TeamTask, TeamWakeEvent, utc_now
from app.teams.service import apply_task_transition
from app.teams.module_scope import team_module_enabled
from app.teams.wakeup import (
    _drain_member_queue,
    dispatch_pending_wake_events,
    maybe_enqueue_team_synthesis,
    recover_orphaned_wake_events,
    start_wakeup_async,
)

logger = logging.getLogger(__name__)

SWEEP_INTERVAL_SECONDS = 60.0
DEFAULT_TASK_TIMEOUT_MINUTES = 30.0
# Exclude queued tasks, rework and terminal states.
TIMEOUT_SCAN_STATUSES = ("bidding", "in_progress", "review")


def task_timeout_minutes(team: Team) -> float:
    """Use the default timeout when the team setting is absent, invalid or nonpositive."""
    config = team.config_json if isinstance(team.config_json, dict) else {}
    try:
        value = float(config.get("task_timeout_minutes", DEFAULT_TASK_TIMEOUT_MINUTES))
    except (TypeError, ValueError):
        return DEFAULT_TASK_TIMEOUT_MINUTES
    return value if value > 0 else DEFAULT_TASK_TIMEOUT_MINUTES


def sweep_timed_out_tasks(db: Session, *, now: datetime | None = None) -> list[TeamTask]:
    """Escalate overdue tasks, fail pending wake events and free member capacity. Return the tasks escalated by this sweep."""
    if not team_module_enabled(db):
        return []
    now = now or utc_now()
    rows = db.exec(
        select(TeamTask).where(TeamTask.status.in_(list(TIMEOUT_SCAN_STATUSES)))
    ).all()
    escalated: list[TeamTask] = []
    for task in rows:
        team = db.get(Team, task.team_id)
        if team is None:
            continue
        timeout_minutes = task_timeout_minutes(team)
        if now - task.updated_at < timedelta(minutes=timeout_minutes):
            continue
        previous = task.status
        apply_task_transition(
            db,
            task,
            "escalated",
            actor_type="system",
            actor_id=None,
            event_type="task_escalated",
            payload={"reason": "timeout", "timeout_minutes": timeout_minutes},
        )
        for wake in db.exec(
            select(TeamWakeEvent).where(
                TeamWakeEvent.team_id == team.id, TeamWakeEvent.status == "pending"
            )
        ).all():
            payload = wake.payload_json if isinstance(wake.payload_json, dict) else {}
            if str(payload.get("task_id") or "") != task.id:
                continue
            wake.status = "failed"
            wake.error = "timeout"
            wake.updated_at = utc_now()
            db.add(wake)
        db.commit()
        escalated.append(task)
        if task.team_run_id:
            maybe_enqueue_team_synthesis(db, team, task.team_run_id)
        if previous == "in_progress" and task.assignee_agent_id:
            _drain_member_queue(db, team, task.assignee_agent_id)
    return escalated


_stop_event = threading.Event()
_sweeper_thread: threading.Thread | None = None


def _sweep_loop(interval_seconds: float) -> None:
    while not _stop_event.is_set():
        try:
            from staffdeck_harness.runtime.services import maintenance_sessions
            for db in maintenance_sessions():
                if not team_module_enabled(db):
                    continue
                recovered = recover_orphaned_wake_events(db)
                # Retry recovered events immediately. Only one worker can claim a given lease.
                for wake_event_id in recovered:
                    start_wakeup_async(wake_event_id, db=db)
                dispatched = dispatch_pending_wake_events(db)
                timed_out = sweep_timed_out_tasks(db)
                if recovered or dispatched or timed_out:
                    logger.info(
                        "Team task recovery scan complete: recovered=%d dispatched=%d timed_out=%d",
                        len(recovered),
                        len(dispatched),
                        len(timed_out),
                    )
        except Exception:  # Keep the worker alive for the next sweep.
            logger.exception("Team task timeout scan failed")
        if _stop_event.wait(max(1.0, interval_seconds)):
            break


def start_timeout_sweeper(*, interval_seconds: float = SWEEP_INTERVAL_SECONDS) -> None:
    global _sweeper_thread
    if _sweeper_thread and _sweeper_thread.is_alive():
        return
    _stop_event.clear()
    _sweeper_thread = threading.Thread(
        target=_sweep_loop,
        args=(interval_seconds,),
        name="team-task-timeout-sweeper",
        daemon=True,
    )
    _sweeper_thread.start()


def stop_timeout_sweeper() -> None:
    _stop_event.set()
