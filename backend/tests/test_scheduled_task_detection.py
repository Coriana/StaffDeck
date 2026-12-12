from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.db.models import AgentProfile, Tenant
from app.scheduled_tasks import service as scheduled_service


def test_model_failure_does_not_create_keyword_based_draft(monkeypatch) -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(AgentProfile(id="agent_demo", tenant_id="tenant_demo", name="Customer service", is_overall=False))
        db.commit()
        monkeypatch.setattr(scheduled_service, "_detect_with_llm", lambda *args, **kwargs: None)

        draft = scheduled_service.detect_scheduled_task_draft(
            db,
            "tenant_demo",
            "agent_demo",
            "user_demo",
            "Review conversations every Friday at 6 PM.",
            "session_demo",
        )

        assert draft is None


def test_llm_draft_is_used_without_confidence_fallback(monkeypatch) -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(AgentProfile(id="agent_demo", tenant_id="tenant_demo", name="Customer service", is_overall=False))
        db.commit()

        monkeypatch.setattr(
            scheduled_service,
            "_detect_with_llm",
            lambda *args, **kwargs: scheduled_service._LLMScheduledTaskDraft(
                should_create=True,
                title="One-time task identified by the model",
                prompt="Check the price of A1 and buy it if it meets the condition.",
                schedule_type="once",
                schedule={"run_at": "2026-06-22T14:10:00+08:00"},
                timezone="Asia/Shanghai",
                confidence=0.1,
                reason="The model has given the complete structure",
            ),
        )
        draft = scheduled_service.detect_scheduled_task_draft(
            db,
            "tenant_demo",
            "agent_demo",
            "user_demo",
            "Check the price of A1 at 2:10 PM.",
            "session_demo",
        )

        assert draft is not None
        assert draft.schedule_type == "once"
        assert draft.schedule["run_at"] == "2026-06-22T14:10:00+08:00"
        assert draft.confidence == 0.1


def test_llm_draft_defaults_to_requested_timezone(monkeypatch) -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(AgentProfile(id="agent_demo", tenant_id="tenant_demo", name="Customer service", is_overall=False))
        db.commit()

        monkeypatch.setattr(
            scheduled_service,
            "_detect_with_llm",
            lambda *args, **kwargs: scheduled_service._LLMScheduledTaskDraft(
                should_create=True,
                title="Recurring task identified by the model",
                prompt="Remind me to drink water every day.",
                schedule_type="daily",
                schedule={"time": "09:00"},
                confidence=0.8,
                reason="The model has given the complete structure",
            ),
        )

        draft = scheduled_service.detect_scheduled_task_draft(
            db,
            "tenant_demo",
            "agent_demo",
            "user_demo",
            "Remind me to drink water every day at 9 AM.",
            "session_demo",
            "America/Los_Angeles",
        )

        assert draft is not None
        assert draft.timezone == "America/Los_Angeles"
        assert draft.schedule == {"time": "09:00"}


def test_llm_negative_result_does_not_fallback(monkeypatch) -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(AgentProfile(id="agent_demo", tenant_id="tenant_demo", name="Customer service", is_overall=False))
        db.commit()

        monkeypatch.setattr(
            scheduled_service,
            "_detect_with_llm",
            lambda *args, **kwargs: scheduled_service._LLMScheduledTaskDraft(
                should_create=False,
                confidence=0.9,
                reason="The user requested a recurring reminder.",
            ),
        )
        draft = scheduled_service.detect_scheduled_task_draft(
            db,
            "tenant_demo",
            "agent_demo",
            "user_demo",
            "It’s just an ordinary question",
            "session_demo",
        )

        assert draft is None


def _test_session() -> Session:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    return Session(engine)
