from app.core.conversation_projection import ConversationProjection
from app.db.models import ChatSession, Skill
from app.session.session_schema import StepAgentResult


def test_dedupe_citations_preserves_first_four_and_relabels() -> None:
    citations = [
        {"title": " Alpha "},
        {"title": "alpha"},
        {"section_path": "Beta"},
        {"summary": "Gamma"},
        {"excerpt": "Delta"},
        {"title": "Epsilon"},
    ]

    assert ConversationProjection.dedupe_knowledge_citations(citations) == [
        {"title": " Alpha ", "label": "[1]"},
        {"section_path": "Beta", "label": "[2]"},
        {"summary": "Gamma", "label": "[3]"},
        {"excerpt": "Delta", "label": "[4]"},
    ]


def test_skill_state_hides_unavailable_active_and_pending_skills() -> None:
    visible = Skill(
        tenant_id="tenant_test",
        skill_id="visible",
        version="1.0.0",
        name="Visible",
    )
    session = ChatSession(
        id="session_test",
        tenant_id="tenant_test",
        active_skill_id="hidden",
        active_step_id="step_hidden",
        pending_tasks_json=[
            {"target_skill_id": "visible", "target_step_id": "step_visible"},
            {"target_skill_id": "hidden"},
        ],
    )

    assert ConversationProjection.skill_state_payload(session, [visible]) == {
        "activeSkillId": None,
        "activeStepId": None,
        "currentSkills": [
            {
                "skillId": "visible",
                "name": "Visible",
                "stepId": "step_visible",
                "state": "pending",
            }
        ],
    }


def test_reply_citation_and_title_projection_preserves_legacy_rules() -> None:
    title = ConversationProjection.fallback_session_title
    assert title("  Can I return product A? ") == "Can I return product A"
    assert title("Can I claim $38.50 for the airport shuttle?") == "Can I claim $38.50 for the airport shuttle"
    assert title("Review all outstanding travel expense reimbursement requests for December.") == (
        "Review all outstanding travel expense reimbursement requests for"
    )
    assert (
        ConversationProjection.normalize_reply_citation_labels("It works[1] Invalid[9]", [{}, {}])
        == "It works[1] Invalid[2]"
    )
    assert (
        ConversationProjection.strip_trailing_citation_summary("Body\nReference materials: [1] [2]") == "Body"
    )


def test_assistant_metadata_uses_injected_citation_deduper() -> None:
    calls: list[list[dict[str, object]]] = []
    metadata = ConversationProjection.assistant_message_metadata(
        StepAgentResult(
            knowledge_results=[
                {
                    "query": {"query": "Q"},
                    "chunks": [{"title": "T", "content": "C"}],
                }
            ]
        ),
        citation_deduper=lambda citations: (
            calls.append(citations) or [{"title": "injected", "label": "[1]"}]
        ),
    )

    assert calls
    assert metadata["knowledge_citations"] == [{"title": "injected", "label": "[1]"}]


def test_assistant_metadata_uses_latest_knowledge_result_window() -> None:
    metadata = ConversationProjection.assistant_message_metadata(
        StepAgentResult(
            knowledge_results=[
                {
                    "query": {"query": "Old issues"},
                    "chunks": [{"id": "old", "content": "Old answer", "source_ref": "old.md"}],
                },
                {
                    "query": {"query": "Emerging issues"},
                    "chunks": [{"id": "new", "content": "New answer", "source_ref": "new.md"}],
                },
            ]
        )
    )

    assert metadata["knowledge_query"] == {"query": "Emerging issues"}
    assert metadata["knowledge_citations"][0]["source_path"] == "new.md"
