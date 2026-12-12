from __future__ import annotations

import pytest
from fastapi import HTTPException
from sqlmodel import Session, select
from test_teams_api import (
    _admin_user,
    _admin_user_other,
    _stub_start_wakeup,
    _test_session,
)

from app.api import teams as teams_api
from app.db.models import (
    AgentProfile,
    Team,
    TeamTask,
    TeamTaskBid,
    TeamTaskEvent,
    TeamWakeEvent,
    Tenant,
)
from app.teams import wakeup
from app.teams.schema import AwardOverrideRequest, TeamTaskCreateRequest
from app.teams.service import (
    add_member,
    candidate_hp,
    create_team,
    parse_bid,
    parse_bid_award,
    parse_bid_scores,
    select_bid_candidates,
)


def _seed_pool_team(db: Session, *, config: dict | None = None) -> Team:
    """Seed a lead and four members with different expertise tags for candidate selection and
    bidding.
    """
    db.add(Tenant(id="tenant_demo", name="Demo"))
    db.add(
        AgentProfile(
            id="agent_tl", tenant_id="tenant_demo", name="TL",
            metadata_json={"expertise_tags": ["Research", "Competitor"]},
        )
    )
    db.add(
        AgentProfile(
            id="agent_a", tenant_id="tenant_demo", name="Ace",
            metadata_json={"expertise_tags": ["Research", "Competitor"]},
        )
    )
    db.add(
        AgentProfile(
            id="agent_b", tenant_id="tenant_demo", name="B",
            metadata_json={"expertise_tags": ["Research"]},
        )
    )
    db.add(
        AgentProfile(
            id="agent_c", tenant_id="tenant_demo", name="c",
            metadata_json={"expertise_tags": ["Pricing"]},
        )
    )
    db.add(AgentProfile(id="agent_d", tenant_id="tenant_demo", name="Ding"))
    db.commit()
    team = create_team(
        db,
        tenant_id="tenant_demo",
        name="Competition team",
        description=None,
        owner_user_id="user_admin",
        config=config,
    )
    add_member(db, team, agent_id="agent_tl", role="leader")
    for agent_id in ("agent_a", "agent_b", "agent_c", "agent_d"):
        add_member(db, team, agent_id=agent_id)
    return team


def _make_pool_task(
    db: Session, team: Team, *, title: str = "Research competitor pricing", description: str | None = "Write a research report"
) -> TeamTask:
    task = TeamTask(
        team_id=team.id,
        tenant_id=team.tenant_id,
        title=title,
        description=description,
        status="pending",
        created_by_user_id="user_admin",
        created_by_tl=True,
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return task


def _run_wake(db: Session, wake_id: str) -> TeamWakeEvent:
    assert wakeup.claim_wake_event(db, wake_id) is True
    event = db.get(TeamWakeEvent, wake_id)
    wakeup.execute_wake_event(db, event)
    return db.get(TeamWakeEvent, wake_id)


def _pending_wakes(db: Session, trigger_type: str) -> list[TeamWakeEvent]:
    rows = db.exec(
        select(TeamWakeEvent).where(
            TeamWakeEvent.trigger_type == trigger_type, TeamWakeEvent.status == "pending"
        )
    ).all()
    return sorted(rows, key=lambda row: row.target_agent_id)


def _events(db: Session, task_id: str, event_type: str) -> list[TeamTaskEvent]:
    return list(
        db.exec(
            select(TeamTaskEvent).where(
                TeamTaskEvent.task_id == task_id, TeamTaskEvent.event_type == event_type
            )
        ).all()
    )


def _bids(db: Session, task_id: str) -> list[TeamTaskBid]:
    return list(
        db.exec(select(TeamTaskBid).where(TeamTaskBid.task_id == task_id)).all()
    )


def _bid_reply(plan: str) -> str:
    return f'Tender statements\n```json\n{{"bid": {{"plan": "{plan}", "confidence": "high"}}}}\n```'


def _award_reply(winner: str) -> str:
    return (
        "```json\n"
        f'{{"bid_award": {{"winner_agent_id": "{winner}", '
        '"scores": {"agent_a": {"score": 8.5, "rationale": "Understands the requirements"}, '
        '"agent_b": {"score": 7.0, "rationale": "General"}}, '
        '"comment": "A better match"}}\n```'
    )


def _score_reply(*agent_scores: tuple[str, float]) -> str:
    inner = ", ".join(
        f'"{agent_id}": {{"score": {score}, "rationale": "Reason for this score"}}'
        for agent_id, score in agent_scores
    )
    return f"```json\n{{\"bid_scores\": {{{inner}}}}}\n```"


# ---------- Parsing structured results ----------


def test_parse_bid_block_and_fallback() -> None:
    reply = 'Description\n```json\n{"bid": {"plan": "We will research and write the report.", "estimated_cost": "2h"}}\n```'
    assert parse_bid(reply) == {"plan": "We will research and write the report.", "estimated_cost": "2h"}
    assert parse_bid("No code blocks") is None
    assert parse_bid('```json\n{"bid": {"plan": ""}}\n```') is None


def test_parse_bid_award_requires_candidate_winner() -> None:
    candidates = {"agent_a", "agent_b"}
    reply = _award_reply("agent_a")
    award = parse_bid_award(reply, candidates)
    assert award is not None
    assert award["winner_agent_id"] == "agent_a"
    assert award["scores"]["agent_a"] == {"score": 8.5, "rationale": "Understands the requirements"}
    assert award["comment"] == "A better match"
    # Reject a winner outside the candidate list.
    assert parse_bid_award(_award_reply("agent_outside"), candidates) is None
    assert parse_bid_award("This reply has no review block.", candidates) is None


def test_parse_bid_award_clamps_scores_to_zero_ten() -> None:
    candidates = {"agent_a", "agent_b"}
    reply = (
        "```json\n"
        '{"bid_award": {"winner_agent_id": "agent_a", '
        '"scores": {"agent_a": {"score": 12.0, "rationale": "Excess"}, '
        '"agent_b": {"score": -3.0, "rationale": "Negative"}}, '
        '"comment": "A better match"}}\n```'
    )
    award = parse_bid_award(reply, candidates)
    assert award is not None
    assert award["winner_agent_id"] == "agent_a"
    # Clamp award scores to 0–10, like parse_bid_scores, to protect HP and dashboard totals.
    assert award["scores"]["agent_a"] == {"score": 10.0, "rationale": "Excess"}
    assert award["scores"]["agent_b"] == {"score": 0.0, "rationale": "Negative"}


def test_parse_bid_scores() -> None:
    candidates = {"agent_a", "agent_b"}
    scores = parse_bid_scores(_score_reply(("agent_a", 9.0), ("agent_b", 8.0)), candidates)
    assert scores == {
        "agent_a": {"score": 9.0, "rationale": "Reason for this score"},
        "agent_b": {"score": 8.0, "rationale": "Reason for this score"},
    }
    # Return None for missing or invalid scores so the caller can request a correction.
    assert parse_bid_scores("This reply has no review block.", candidates) is None
    assert parse_bid_scores(_score_reply(("agent_outside", 9.0)), candidates) is None
    # Clamp scores to 0–10.
    clamped = parse_bid_scores(_score_reply(("agent_a", 12.0)), candidates)
    assert clamped is not None
    assert clamped["agent_a"]["score"] == 10.0


# ---------- Calculating remaining points (HP) ----------


def _scored_bid(agent_id: str, round_: int, score: float | None) -> TeamTaskBid:
    return TeamTaskBid(
        task_id="task_1",
        team_id="team_1",
        tenant_id="tenant_demo",
        agent_id=agent_id,
        round=round_,
        kind="statement" if round_ == 1 else "rebuttal",
        content="Programme",
        score=score,
    )


def test_candidate_hp_calculation() -> None:
    bids = [
        _scored_bid("agent_a", 1, 10.0),  # Full score: no deduction.
        _scored_bid("agent_b", 1, 8.0),  # Deduct 6 points.
        _scored_bid("agent_b", 2, 5.0),  # Deduct 15 more, leaving 79.
        _scored_bid("agent_c", 1, 0.0),
        _scored_bid("agent_c", 2, 0.0),
        _scored_bid("agent_c", 3, 0.0),
        _scored_bid("agent_c", 4, 0.0),  # Clamp a 120-point deduction at zero.
        _scored_bid("agent_d", 1, None),  # Ignore unscored bids.
    ]
    hp = candidate_hp(bids)
    assert hp["agent_a"] == 100
    assert hp["agent_b"] == 79
    assert hp["agent_c"] == 0
    assert "agent_d" not in hp


# ---------- Selecting candidates ----------


def test_select_candidates_tag_ranking_excludes_tl_and_caps3() -> None:
    with _test_session() as db:
        team = _seed_pool_team(db)
        task = _make_pool_task(db, team)  # Research competitors' pricing.
        candidates = select_bid_candidates(db, team, task)
        # Rank by matching tags, break ties by agent ID and exclude the lead.
        assert candidates == ["agent_a", "agent_b", "agent_c"]
        assert "agent_tl" not in candidates


def test_select_candidates_zero_match_fallback() -> None:
    with _test_session() as db:
        team = _seed_pool_team(db)
        task = _make_pool_task(db, team, title="An unrelated task", description=None)
        # With no matching tags, consider all members except the lead and cap the list at three.
        assert select_bid_candidates(db, team, task) == ["agent_a", "agent_b", "agent_c"]


def test_start_bidding_without_candidates_escalates() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(AgentProfile(id="agent_tl", tenant_id="tenant_demo", name="TL"))
        db.commit()
        team = create_team(
            db, tenant_id="tenant_demo", name="Lightweights",
            description=None, owner_user_id="user_admin",
        )
        add_member(db, team, agent_id="agent_tl", role="leader")
        task = _make_pool_task(db, team)

        wakeup.start_bidding(db, team, task)

        db.refresh(task)
        assert task.status == "escalated"
        escalated = _events(db, task.id, "task_escalated")
        assert len(escalated) == 1
        assert "No candidate" in escalated[0].payload_json["reason"]
        assert db.exec(select(TeamWakeEvent)).all() == []


def test_start_bidding_enqueues_round1_wakes(monkeypatch: pytest.MonkeyPatch) -> None:
    with _test_session() as db:
        team = _seed_pool_team(db)
        task = _make_pool_task(db, team, title="Research")  # Candidates: agent_a, agent_b
        started = _stub_start_wakeup(monkeypatch)

        wakeup.start_bidding(db, team, task)

        db.refresh(task)
        assert task.status == "bidding"
        started_events = _events(db, task.id, "task_bidding_started")
        assert started_events[0].payload_json["candidate_agent_ids"] == ["agent_a", "agent_b"]
        wakes = _pending_wakes(db, "bid_request")
        assert [wake.target_agent_id for wake in wakes] == ["agent_a", "agent_b"]
        assert all(wake.payload_json["round"] == 1 for wake in wakes)
        assert started == [wake.id for wake in wakes]


# ---------- Initial bids, rebuttals and final award ----------


def _reach_judge(
    db: Session,
    team: Team,
    task: TeamTask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With debate disabled, queue the award immediately after both candidates submit bids."""
    _stub_start_wakeup(monkeypatch)
    replies = {"agent_a": _bid_reply("Plan A"), "agent_b": "Plan B as plain text (no code block)"}
    monkeypatch.setattr(
        wakeup, "run_agent_turn", lambda *args, **kw: replies[kw["agent"].id]
    )
    wakeup.start_bidding(db, team, task)
    for wake in _pending_wakes(db, "bid_request"):
        assert wake.payload_json["round"] == 1
        _run_wake(db, wake.id)


def test_bidding_full_flow_three_rounds_hp(monkeypatch: pytest.MonkeyPatch) -> None:
    """The default three rounds consist of bids, scoring, rebuttals, scoring, final rebuttals and
    the award.
    """
    with _test_session() as db:
        team = _seed_pool_team(db)
        task = _make_pool_task(db, team, title="Research")
        started = _stub_start_wakeup(monkeypatch)
        messages: dict[str, list[str]] = {"agent_a": [], "agent_b": [], "agent_tl": []}
        replies = {"agent_a": _bid_reply("Plan A"), "agent_b": "Plan B as plain text (no code block)"}

        def fake_turn(*args, **kw):
            agent_id = kw["agent"].id
            messages[agent_id].append(kw["message"])
            if agent_id == "agent_tl":
                if "bid_scores" in kw["message"]:
                    return _score_reply(("agent_a", 9.0), ("agent_b", 8.0))
                return _award_reply("agent_a")
            return replies[agent_id]

        monkeypatch.setattr(wakeup, "run_agent_turn", fake_turn)

        wakeup.start_bidding(db, team, task)
        # Wait for both candidates before queueing the first scoring round.
        first, second = _pending_wakes(db, "bid_request")
        _run_wake(db, first.id)
        assert _pending_wakes(db, "bid_judge") == []
        assert len(_pending_wakes(db, "bid_request")) == 1
        _run_wake(db, second.id)

        db.refresh(task)
        assert task.status == "bidding"
        bids = _bids(db, task.id)
        assert {(bid.agent_id, bid.round, bid.kind) for bid in bids} == {
            ("agent_a", 1, "statement"),
            ("agent_b", 1, "statement"),
        }
        contents = {bid.agent_id: bid.content for bid in bids}
        assert contents["agent_a"] == "Plan A"  # Use the plan from the bid block.
        assert contents["agent_b"] == "Plan B as plain text (no code block)"  # Without a bid block, use the full reply.
        assert len(_events(db, task.id, "bid_submitted")) == 2

        # Save each score on the corresponding first-round bid.
        judge = _pending_wakes(db, "bid_judge")
        assert len(judge) == 1
        assert judge[0].target_agent_id == "agent_tl"
        assert judge[0].payload_json["mode"] == "score"
        assert judge[0].payload_json["round"] == 1
        _run_wake(db, judge[0].id)
        scores = {bid.agent_id: bid.score for bid in _bids(db, task.id)}
        assert scores == {"agent_a": 9.0, "agent_b": 8.0}
        scored_events = _events(db, task.id, "bid_scored")
        assert len(scored_events) == 1
        assert scored_events[0].payload_json["round"] == 1

        # Include all HP totals and the other candidates' previous bids with the rebuttal request.
        rebuttal_wakes = _pending_wakes(db, "bid_request")
        assert len(rebuttal_wakes) == 2
        assert all(wake.payload_json["round"] == 2 for wake in rebuttal_wakes)
        for wake in rebuttal_wakes:
            _run_wake(db, wake.id)
        assert any("HP=97" in msg for msg in messages["agent_a"])  # A scores 9 and retains 97 HP.
        assert any("HP=94" in msg for msg in messages["agent_a"])  # B scores 8 and retains 94 HP.
        assert any("Plan B as plain text" in msg for msg in messages["agent_a"])
        assert any("rebuttal round" in msg for msg in messages["agent_a"])
        bids = _bids(db, task.id)
        assert len([bid for bid in bids if bid.round == 2 and bid.kind == "rebuttal"]) == 2

        # Score the second round.
        judge = _pending_wakes(db, "bid_judge")
        assert len(judge) == 1
        assert judge[0].payload_json["mode"] == "score"
        assert judge[0].payload_json["round"] == 2
        _run_wake(db, judge[0].id)

        # Request the third and final round of rebuttals.
        round3_wakes = _pending_wakes(db, "bid_request")
        assert len(round3_wakes) == 2
        assert all(wake.payload_json["round"] == 3 for wake in round3_wakes)
        for wake in round3_wakes:
            _run_wake(db, wake.id)
        bids = _bids(db, task.id)
        assert len([bid for bid in bids if bid.round == 3 and bid.kind == "rebuttal"]) == 2

        # After all final bids arrive, proceed to the award without another scoring round.
        judge = _pending_wakes(db, "bid_judge")
        assert len(judge) == 1
        assert judge[0].payload_json["mode"] == "award"
        _run_wake(db, judge[0].id)

        db.refresh(task)
        assert task.status == "pending"
        assert task.assignee_agent_id == "agent_a"
        awarded = _events(db, task.id, "task_awarded")
        assert awarded[0].payload_json["winner_agent_id"] == "agent_a"
        assert awarded[0].payload_json["comment"] == "A better match"
        # Keep earlier scores and use the award scores for the final bids.
        round_scores = {(bid.agent_id, bid.round): bid.score for bid in _bids(db, task.id)}
        assert round_scores[("agent_a", 1)] == 9.0
        assert round_scores[("agent_a", 2)] == 9.0
        assert round_scores[("agent_a", 3)] == 8.5
        assert round_scores[("agent_b", 3)] == 7.0
        # Include candidate IDs, bids and HP totals in the award request.
        judge_msg = messages["agent_tl"][-1]
        assert "agent_id=agent_a" in judge_msg and "Plan A" in judge_msg
        assert "HP=" in judge_msg
        # Send the winner through the usual task_assigned flow.
        assigned_wakes = _pending_wakes(db, "task_assigned")
        assert len(assigned_wakes) == 1
        assert assigned_wakes[0].target_agent_id == "agent_a"
        assert started[-1] == assigned_wakes[0].id

        # Order the task's bids by round and creation time.
        detail = teams_api.get_team_task(team.id, task.id, "tenant_demo", db, _admin_user())
        assert [(bid.round, bid.kind) for bid in detail.bids] == [
            (1, "statement"),
            (1, "statement"),
            (2, "rebuttal"),
            (2, "rebuttal"),
            (3, "rebuttal"),
            (3, "rebuttal"),
        ]
        names = {bid.agent_id: bid.agent_name for bid in detail.bids}
        assert names["agent_a"] == "Ace"
        assert detail.bids[0].score == 9.0
        assert detail.bids[0].score_rationale == "Reason for this score"


def test_bidding_elimination_skips_to_award(monkeypatch: pytest.MonkeyPatch) -> None:
    """Four zero scores eliminate B before the fifth round. Audit the elimination and proceed to
    the award.
    """
    with _test_session() as db:
        team = _seed_pool_team(db, config={"bid_rebuttal_rounds": 5})
        task = _make_pool_task(db, team, title="Research")
        _stub_start_wakeup(monkeypatch)

        def fake_turn(*args, **kw):
            agent_id = kw["agent"].id
            if agent_id == "agent_tl":
                if "bid_scores" in kw["message"]:
                    return _score_reply(("agent_a", 10.0), ("agent_b", 0.0))
                return _award_reply("agent_a")
            return _bid_reply(f"{agent_id} Programme")

        monkeypatch.setattr(wakeup, "run_agent_turn", fake_turn)

        wakeup.start_bidding(db, team, task)
        for wake in _pending_wakes(db, "bid_request"):
            _run_wake(db, wake.id)
        # B's HP after each of the first four rounds: 70, 40, 10, 0.
        for expected_round in (1, 2, 3, 4):
            judge = _pending_wakes(db, "bid_judge")
            assert len(judge) == 1
            assert judge[0].payload_json["mode"] == "score"
            assert judge[0].payload_json["round"] == expected_round
            _run_wake(db, judge[0].id)
            if expected_round < 4:
                wakes = _pending_wakes(db, "bid_request")
                assert len(wakes) == 2
                assert all(wake.payload_json["round"] == expected_round + 1 for wake in wakes)
                for wake in wakes:
                    _run_wake(db, wake.id)

        # Record bid_eliminated and skip round five.
        eliminated = _events(db, task.id, "bid_eliminated")
        assert [row.actor_id for row in eliminated] == ["agent_b"]
        assert eliminated[0].payload_json["hp"] == 0
        assert _pending_wakes(db, "bid_request") == []
        judge = _pending_wakes(db, "bid_judge")
        assert len(judge) == 1
        assert judge[0].payload_json["mode"] == "award"
        _run_wake(db, judge[0].id)

        db.refresh(task)
        assert task.status == "pending"
        assert task.assignee_agent_id == "agent_a"
        # Keep B's scores so the console can calculate HP from the bids.
        assert candidate_hp(_bids(db, task.id))["agent_b"] == 0


def test_bid_score_fallback_five_points(monkeypatch: pytest.MonkeyPatch) -> None:
    """If a score and its correction both fail to parse, audit the fallback score of 5 and
    continue.
    """
    with _test_session() as db:
        team = _seed_pool_team(db)
        task = _make_pool_task(db, team, title="Research")
        _stub_start_wakeup(monkeypatch)
        monkeypatch.setattr(wakeup, "collect_turn_reply_fragments", lambda *a, **kw: [])

        def fake_turn(*args, **kw):
            if kw["agent"].id == "agent_tl":
                return "I can’t score"  # Both attempts lack a score block.
            return _bid_reply(f"{kw['agent'].id} Programme")

        monkeypatch.setattr(wakeup, "run_agent_turn", fake_turn)

        wakeup.start_bidding(db, team, task)
        for wake in _pending_wakes(db, "bid_request"):
            _run_wake(db, wake.id)
        judge = _pending_wakes(db, "bid_judge")
        assert len(judge) == 1
        _run_wake(db, judge[0].id)

        # Assign 5 to each candidate, log both events and continue to round two.
        scores = {bid.agent_id: bid.score for bid in _bids(db, task.id)}
        assert scores == {"agent_a": 5.0, "agent_b": 5.0}
        assert len(_events(db, task.id, "bid_score_fallback")) == 1
        assert len(_events(db, task.id, "bid_score_unparsed")) == 1
        db.refresh(task)
        assert task.status == "bidding"
        wakes = _pending_wakes(db, "bid_request")
        assert len(wakes) == 2
        assert all(wake.payload_json["round"] == 2 for wake in wakes)


def test_bidding_config_one_statement_then_award(monkeypatch: pytest.MonkeyPatch) -> None:
    """A single round preserves the original behavior: award after bids, without scoring or
    rebuttals.
    """
    with _test_session() as db:
        team = _seed_pool_team(db, config={"bid_rebuttal_rounds": 1})
        task = _make_pool_task(db, team, title="Research")
        _reach_judge(db, team, task, monkeypatch)

        assert all(bid.kind == "statement" for bid in _bids(db, task.id))
        assert _pending_wakes(db, "bid_request") == []
        judge = _pending_wakes(db, "bid_judge")
        assert len(judge) == 1
        assert judge[0].payload_json["mode"] == "award"


def test_bidding_skips_rebuttal_when_config_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    with _test_session() as db:
        team = _seed_pool_team(db, config={"bid_rebuttal_rounds": 0})
        task = _make_pool_task(db, team, title="Research")
        _reach_judge(db, team, task, monkeypatch)

        assert all(bid.kind == "statement" for bid in _bids(db, task.id))
        judge_wakes = _pending_wakes(db, "bid_judge")
        assert len(judge_wakes) == 1


def test_bidding_partial_failure_advances_with_material(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _test_session() as db:
        team = _seed_pool_team(db)
        task = _make_pool_task(db, team, title="Research")
        started = _stub_start_wakeup(monkeypatch)

        def fake_turn(*args, **kw):
            if kw["agent"].id == "agent_a":
                raise RuntimeError("LLM Unavailable")
            return _bid_reply("Option B")

        monkeypatch.setattr(wakeup, "run_agent_turn", fake_turn)

        wakeup.start_bidding(db, team, task)
        wakes = _pending_wakes(db, "bid_request")
        failed_wake = _run_wake(db, wakes[0].id)  # Candidate A fails.
        assert failed_wake.status == "failed"
        db.refresh(task)
        # A failed bid does not escalate the underlying task.
        assert task.status == "bidding"
        failed_events = _events(db, task.id, "bid_failed")
        assert len(failed_events) == 1
        assert failed_events[0].actor_id == "agent_a"
        assert _events(db, task.id, "task_escalated") == []

        _run_wake(db, wakes[1].id)  # B succeeds. With only one valid bid, proceed to the award.
        db.refresh(task)
        assert task.status == "bidding"
        assert _pending_wakes(db, "bid_request") == []
        judge_wakes = _pending_wakes(db, "bid_judge")
        assert len(judge_wakes) == 1
        assert started[-1] == judge_wakes[0].id


def test_bidding_no_valid_statements_escalates(monkeypatch: pytest.MonkeyPatch) -> None:
    with _test_session() as db:
        team = _seed_pool_team(db)
        task = _make_pool_task(db, team, title="Research")
        _stub_start_wakeup(monkeypatch)

        def boom(*args, **kw):
            raise RuntimeError("LLM Unavailable")

        monkeypatch.setattr(wakeup, "run_agent_turn", boom)
        wakeup.start_bidding(db, team, task)
        for wake in _pending_wakes(db, "bid_request"):
            _run_wake(db, wake.id)

        db.refresh(task)
        assert task.status == "escalated"
        escalated = _events(db, task.id, "task_escalated")
        assert "No valid bids were submitted." in escalated[0].payload_json["reason"]
        assert _pending_wakes(db, "bid_judge") == []


# ---------- Parsing the lead's award ----------


def test_bid_judge_parses_award_from_fragment(monkeypatch: pytest.MonkeyPatch) -> None:
    with _test_session() as db:
        team = _seed_pool_team(db, config={"bid_rebuttal_rounds": 0})
        task = _make_pool_task(db, team, title="Research")
        _reach_judge(db, team, task, monkeypatch)
        # The final rewrite omitted details available only in the award frame's reply_fragment.
        monkeypatch.setattr(wakeup, "run_agent_turn", lambda *args, **kw: "I selected the first candidate.")
        monkeypatch.setattr(
            wakeup, "collect_turn_reply_fragments",
            lambda *args, **kw: [_award_reply("agent_a")],
        )

        _run_wake(db, _pending_wakes(db, "bid_judge")[0].id)

        db.refresh(task)
        assert task.status == "pending"
        assert task.assignee_agent_id == "agent_a"


def test_bid_judge_repair_retry_then_success(monkeypatch: pytest.MonkeyPatch) -> None:
    with _test_session() as db:
        team = _seed_pool_team(db, config={"bid_rebuttal_rounds": 0})
        task = _make_pool_task(db, team, title="Research")
        _reach_judge(db, team, task, monkeypatch)
        monkeypatch.setattr(wakeup, "collect_turn_reply_fragments", lambda *a, **kw: [])
        tl_replies = iter(["I have to think about it", _award_reply("agent_b")])
        monkeypatch.setattr(
            wakeup, "run_agent_turn", lambda *args, **kw: next(tl_replies)
        )

        _run_wake(db, _pending_wakes(db, "bid_judge")[0].id)

        db.refresh(task)
        assert task.status == "pending"
        assert task.assignee_agent_id == "agent_b"
        assert len(_events(db, task.id, "bid_award_unparsed")) == 1


def test_bid_judge_invalid_winner_escalates(monkeypatch: pytest.MonkeyPatch) -> None:
    with _test_session() as db:
        team = _seed_pool_team(db, config={"bid_rebuttal_rounds": 0})
        task = _make_pool_task(db, team, title="Research")
        _reach_judge(db, team, task, monkeypatch)
        monkeypatch.setattr(wakeup, "collect_turn_reply_fragments", lambda *a, **kw: [])
        # Both the initial decision and its correction select an ineligible winner.
        monkeypatch.setattr(
            wakeup, "run_agent_turn", lambda *args, **kw: _award_reply("agent_outside")
        )

        _run_wake(db, _pending_wakes(db, "bid_judge")[0].id)

        db.refresh(task)
        assert task.status == "escalated"
        escalated = _events(db, task.id, "task_escalated")
        assert "could not select a valid winner" in escalated[0].payload_json["reason"]
        assert task.assignee_agent_id is None


# ---------- Overriding a decision ----------


def test_award_override_during_bidding_and_late_wakes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _test_session() as db:
        team = _seed_pool_team(db)
        task = _make_pool_task(db, team, title="Research")
        started = _stub_start_wakeup(monkeypatch)
        monkeypatch.setattr(wakeup, "run_agent_turn", lambda *a, **kw: _bid_reply("Programme"))
        wakeup.start_bidding(db, team, task)

        result = teams_api.override_task_award(
            team.id, task.id,
            AwardOverrideRequest(
                tenant_id="tenant_demo", agent_id="agent_c", comment="Assign the task to candidate C"
            ),
            db, _admin_user(),
        )
        assert result.status == "pending"
        assert result.assignee_agent_id == "agent_c"
        overridden = _events(db, task.id, "award_overridden")
        assert overridden[0].actor_type == "user"
        assert overridden[0].payload_json["previous_assignee_agent_id"] is None
        assigned_wakes = _pending_wakes(db, "task_assigned")
        assert [wake.target_agent_id for wake in assigned_wakes] == ["agent_c"]
        assert started[-1] == assigned_wakes[0].id

        # Ignore late wake events after bidding ends without writing a bid.
        late_bid_wake = _pending_wakes(db, "bid_request")[0]
        finished = _run_wake(db, late_bid_wake.id)
        assert finished.status == "done"
        assert _bids(db, task.id) == []
        skipped = _events(db, task.id, "bid_skipped")
        assert skipped[-1].payload_json["task_status"] == "pending"

        # Ignore late award events as well.
        late_judge = wakeup.enqueue_wake_event(
            db, team=team, target_agent_id="agent_tl",
            trigger_type="bid_judge", payload={"task_id": task.id},
        )
        db.commit()
        _run_wake(db, late_judge.id)
        db.refresh(task)
        assert task.status == "pending"
        assert task.assignee_agent_id == "agent_c"
        assert len(_events(db, task.id, "bid_skipped")) == 2


def test_award_override_pending_task_and_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    with _test_session() as db:
        team = _seed_pool_team(db)
        started = _stub_start_wakeup(monkeypatch)
        admin = _admin_user()
        # A directly assigned task may be reassigned while still pending.
        created = teams_api.create_team_task_endpoint(
            team.id,
            TeamTaskCreateRequest(
                tenant_id="tenant_demo", title="Directly Assigned Task", assignee_agent_id="agent_a"
            ),
            db, admin,
        )
        result = teams_api.override_task_award(
            team.id, created.id,
            AwardOverrideRequest(tenant_id="tenant_demo", agent_id="agent_b"),
            db, admin,
        )
        assert result.status == "pending"
        assert result.assignee_agent_id == "agent_b"
        overridden = _events(db, created.id, "award_overridden")
        assert overridden[0].payload_json["previous_assignee_agent_id"] == "agent_a"
        assigned_wakes = _pending_wakes(db, "task_assigned")
        assert [wake.target_agent_id for wake in assigned_wakes] == ["agent_a", "agent_b"]
        assert started[-1] == assigned_wakes[1].id

        # Non-members cannot win the bid
        with pytest.raises(HTTPException) as exc_info:
            teams_api.override_task_award(
                team.id, created.id,
                AwardOverrideRequest(tenant_id="tenant_demo", agent_id="agent_outside"),
                db, admin,
            )
        assert exc_info.value.status_code == 404

        # Only the owner or an administrator can override an award.
        with pytest.raises(HTTPException) as exc_info:
            teams_api.override_task_award(
                team.id, created.id,
                AwardOverrideRequest(tenant_id="tenant_demo", agent_id="agent_a"),
                db, _admin_user_other(),
            )
        assert exc_info.value.status_code == 403

        # Tasks in progress or under review cannot be reassigned.
        running = TeamTask(
            team_id=team.id, tenant_id=team.tenant_id, title="Running",
            status="in_progress", assignee_agent_id="agent_a",
        )
        db.add(running)
        db.commit()
        with pytest.raises(HTTPException) as exc_info:
            teams_api.override_task_award(
                team.id, running.id,
                AwardOverrideRequest(tenant_id="tenant_demo", agent_id="agent_b"),
                db, admin,
            )
        assert exc_info.value.status_code == 409


# ---------- Creating tasks manually ----------


def test_create_task_endpoint_assign_and_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    with _test_session() as db:
        team = _seed_pool_team(db)
        started = _stub_start_wakeup(monkeypatch)
        admin = _admin_user()

        # An explicit assignee uses the same task_assigned flow as a direct assignment.
        direct = teams_api.create_team_task_endpoint(
            team.id,
            TeamTaskCreateRequest(
                tenant_id="tenant_demo", title="Directly Assigned Task",
                description="Direct execution", priority="high", assignee_agent_id="agent_a",
            ),
            db, admin,
        )
        assert direct.status == "pending"
        assert direct.assignee_agent_id == "agent_a"
        assert direct.priority == "high"
        assert direct.created_by_tl is False
        created_events = _events(db, direct.id, "task_created")
        assert created_events[0].actor_type == "user"
        wakes = _pending_wakes(db, "task_assigned")
        assert [wake.target_agent_id for wake in wakes] == ["agent_a"]
        assert started == [wakes[0].id]

        # Omitting the assignee sends the task to the bidding pool.
        pooled = teams_api.create_team_task_endpoint(
            team.id,
            TeamTaskCreateRequest(tenant_id="tenant_demo", title="Research"),
            db, admin,
        )
        assert pooled.status == "bidding"
        assert pooled.assignee_agent_id is None
        bid_wakes = _pending_wakes(db, "bid_request")
        assert [wake.target_agent_id for wake in bid_wakes] == ["agent_a", "agent_b"]

        # Check permissions and reject non-members.
        with pytest.raises(HTTPException) as exc_info:
            teams_api.create_team_task_endpoint(
                team.id,
                TeamTaskCreateRequest(tenant_id="tenant_demo", title="x"),
                db, _admin_user_other(),
            )
        assert exc_info.value.status_code == 403
        with pytest.raises(HTTPException) as exc_info:
            teams_api.create_team_task_endpoint(
                team.id,
                TeamTaskCreateRequest(
                    tenant_id="tenant_demo", title="x", assignee_agent_id="agent_outside"
                ),
                db, admin,
            )
        assert exc_info.value.status_code == 404
        with pytest.raises(HTTPException) as exc_info:
            teams_api.create_team_task_endpoint(
                team.id,
                TeamTaskCreateRequest(tenant_id="tenant_demo", title="  "),
                db, admin,
            )
        assert exc_info.value.status_code == 400


def test_list_tasks_filter_bidding() -> None:
    with _test_session() as db:
        team = _seed_pool_team(db)
        task = _make_pool_task(db, team)
        task.status = "bidding"
        db.add(task)
        db.commit()
        _make_pool_task(db, team, title="Another task")  # pending

        admin = _admin_user()
        bidding = teams_api.list_team_tasks(team.id, "tenant_demo", "bidding", db, admin)
        assert len(bidding) == 1
        assert bidding[0].status == "bidding"
        assert bidding[0].bids == []  # The list view omits the bid history.
