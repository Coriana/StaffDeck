from app.core.context_projection import (
    compact_awaiting_input,
    compact_conversation_context,
    compact_knowledge_context,
    compact_memory_context,
    compact_pending_tasks,
    compact_step_result,
    compact_step_skill_context,
)
from app.knowledge.citations import knowledge_citations_from_results


def test_compact_knowledge_context_keeps_evidence_without_duplicate_payloads() -> None:
    result = {
        "query": {"query": "Refund rules"},
        "source_message": "Please check the refund rules",
        "selected_documents": [
            {
                "id": "doc_1",
                "title": "Refund rules",
                "summary": "Document Summary" * 500,
                "outline": ["Should not enter control model input"] * 100,
            }
        ],
        "selected_concepts": [
            {
                "concept_id": "concept_wrong_source",
                "title": "The concept of the path that should not be mixed",
                "content": "Shouldn’t go into the evidence",
            }
        ],
        "okf_citations": [
            {
                "concept_id": "okf_wrong_source",
                "title": "You shouldn’t mix in OKF Citation",
                "label": "Shouldn’t go into the evidence",
            }
        ],
        "chunks": [{"id": "chunk_1", "content": "Repeat Slices" * 2_000}],
        "expanded_sections": [{"content": "Full Directory Tree" * 2_000}],
        "evidence_pack": [
            {
                "chunk_id": "chunk_1",
                "source_path": "Refund rules/Time frame",
                "summary": "You can apply for refund within seven days",
                "content": "Valid evidence" * 2_000,
                "excerpt": "No duplicates should be sent" * 2_000,
            }
        ],
    }

    compacted = compact_knowledge_context([result])

    assert len(compacted) == 1
    assert "chunks" not in compacted[0]
    assert "expanded_sections" not in compacted[0]
    assert "selected_documents" not in compacted[0]
    knowledge = compacted[0]["retrieved_knowledge"]
    assert len(knowledge) == 1
    assert knowledge[0]["label"] == "Retrieved knowledge 1"
    assert "chunk_id" not in knowledge[0]
    assert len(knowledge[0]["content"]) <= 803
    assert "excerpt" not in knowledge[0]
    assert "Shouldn’t go into the evidence" not in str(knowledge)
    assert result["chunks"][0]["content"].startswith("Repeat Slices")


def test_compact_step_result_only_projects_knowledge_results() -> None:
    payload = {
        "reply": "Found Rules",
        "slot_updates": {"order_id": "A001"},
        "knowledge_results": [
            {
                "evidence_pack": [
                    {"chunk_id": "chunk_1", "content": "Evidence" * 2_000}
                ]
            }
        ],
    }

    compacted = compact_step_result(payload)

    assert compacted["reply"] == "Found Rules"
    assert compacted["slot_updates"] == {"order_id": "A001"}
    assert "knowledge_results" not in compacted
    assert len(
        compacted["retrieved_knowledge"][0]["retrieved_knowledge"][0]["content"]
    ) <= 803


def test_compact_knowledge_context_keeps_complete_related_group() -> None:
    evidence = [
        {
            "chunk_id": f"chunk_{index}",
            "related_group_id": "faq_group",
            "section_path": "Example Process / Steps taken",
            "content": f"No {index} Paragraph",
        }
        for index in range(1, 9)
    ]

    compacted = compact_knowledge_context([{"evidence_pack": evidence}])

    knowledge = compacted[0]["retrieved_knowledge"]
    assert len(knowledge) == 1
    assert "No 1 Paragraph" in knowledge[0]["content"]
    assert "No 8 Paragraph" in knowledge[0]["content"]


def test_compact_knowledge_context_does_not_split_email_at_limit() -> None:
    content = f"{'x' * 790} ops@example.test Follow-up note"
    compacted = compact_knowledge_context(
        [{"evidence_pack": [{"content": content, "source_path": "guide.md"}]}]
    )

    projected = compacted[0]["retrieved_knowledge"][0]["content"]
    assert "ops@example.test" in projected
    assert "ops@example..." not in projected


def test_compact_knowledge_context_and_citations_share_normalized_source() -> None:
    result = {
        "selected_concepts": [
            {
                "concept_id": "sources/demo",
                "title": "Harmonization of sources",
                "content": "Knowledge content after harmonization.",
                "source_refs": [{"source_path": "demo.md"}],
            }
        ]
    }

    compacted = compact_knowledge_context([result])
    citations = knowledge_citations_from_results([result])

    assert compacted[0]["retrieved_knowledge"][0]["source"] == "demo.md"
    assert citations[0]["source_path"] == "demo.md"


def test_document_route_metadata_without_evidence_is_not_answer_context() -> None:
    result = {
        "selected_documents": [
            {
                "id": "doc_route_only",
                "filename": "route-only.pdf",
                "summary": "Use this summary for routing only. Do not load the document body.",
            }
        ]
    }

    assert compact_knowledge_context([result]) == []
    assert knowledge_citations_from_results([result]) == []


def test_compact_conversation_context_keeps_recent_history_within_control_budget() -> None:
    context = {
        "messages": [
            {"role": "user" if index % 2 == 0 else "assistant", "content": str(index) * 1_000}
            for index in range(20)
        ]
    }

    compacted = compact_conversation_context(context, token_budget=4_000)

    assert compacted["metadata"]["estimated_tokens"] <= 4_000
    assert compacted["messages"][-1]["content"].startswith("19")
    assert compacted["metadata"]["compacted"] is True


def test_compact_conversation_context_preserves_configured_budget() -> None:
    context = {
        "messages": [{"role": "user", "content": "Keep original context"}],
        "metadata": {
            "token_budget": 64_000,
            "estimated_tokens": 48_000,
        },
    }

    assert compact_conversation_context(context) is context


def test_step_skill_context_keeps_only_local_graph_and_complete_instructions() -> None:
    current_instruction = "Current node business description" * 1_000
    target_instruction = "Statement of operations for the target nodes" * 1_000
    compacted = compact_step_skill_context(
        {
            "skill_id": "refund",
            "required_info": ["order_id"],
            "response_rules": ["Show refund status"],
            "nodes": [
                {
                    "node_id": "collect_order",
                    "type": "collect_info",
                    "instruction": current_instruction,
                    "expected_user_info": ["order_id"],
                    "allowed_actions": ["ask_user"],
                },
                {
                    "node_id": "query_order",
                    "type": "tool",
                    "instruction": target_instruction,
                },
                {"node_id": "unrelated", "instruction": "No projection"},
            ],
            "edges": [
                {"source_node_id": "collect_order", "next_node_id": "query_order"},
                {"source_node_id": "query_order", "next_node_id": "unrelated"},
            ],
        },
        "collect_order",
    )

    assert compacted is not None
    assert "skill_id" not in compacted
    assert "response_rules" not in compacted
    assert "required_info" not in compacted
    assert compacted["current_step"]["instruction"] == current_instruction
    assert compacted["next_steps"] == [
        {
            "node_id": "query_order",
            "type": "tool",
            "instruction": target_instruction,
        }
    ]
    assert "nodes" not in compacted
    assert "edges" not in compacted
    assert "adjacent_edges" not in compacted
    assert "target_steps" not in compacted
    assert "name" not in str(compacted)
    assert "optional" not in str(compacted)
    assert "retry_policy" not in str(compacted)
    assert "unrelated" not in str(compacted)


def test_step_skill_context_embeds_only_direct_transition_metadata() -> None:
    compacted = compact_step_skill_context(
        {
            "nodes": [
                {"node_id": "current", "instruction": "Current"},
                {"node_id": "approved", "instruction": "Approve"},
                {"node_id": "rejected", "instruction": "Reject"},
                {"node_id": "after_approved", "instruction": "No subsequent nodes are allowed in"},
            ],
            "edges": [
                {
                    "source_node_id": "current",
                    "next_node_id": "approved",
                    "condition": "amount <= limit",
                    "label": "Not exceeded",
                    "priority": 1,
                },
                {
                    "source_node_id": "current",
                    "next_node_id": "rejected",
                    "condition": "amount > limit",
                    "label": "Superscript",
                    "priority": 2,
                },
                {
                    "source_node_id": "approved",
                    "next_node_id": "after_approved",
                    "condition": "always",
                },
            ],
        },
        "current",
    )

    assert compacted is not None
    assert [step["node_id"] for step in compacted["next_steps"]] == [
        "approved",
        "rejected",
    ]
    assert compacted["next_steps"][0]["transition"] == {
        "condition": "amount <= limit",
        "label": "Not exceeded",
    }
    assert compacted["next_steps"][1]["transition"] == {
        "condition": "amount > limit",
        "label": "Superscript",
    }
    assert "after_approved" not in str(compacted)


def test_compact_memory_context_only_returns_deduplicated_content_text() -> None:
    memory = compact_memory_context(
        [
            {
                "id": "mem_1",
                "tenant_id": "tenant_demo",
                "kind": "profile",
                "content": "32",
                "importance": 0.9,
                "metadata": {"key": "age", "reason": "Users provide age"},
                "updated_at": "2026-07-13T00:00:00",
            },
            {"id": "mem_2", "kind": "profile", "content": "32"},
            {"id": "mem_3", "kind": "fact", "content": "There’s been some intestinal discomfort"},
        ]
    )

    assert memory == "- 32\n- There’s been some intestinal discomfort"
    assert "mem_" not in memory
    assert "updated_at" not in memory


def test_compact_runtime_state_drops_storage_and_audit_metadata() -> None:
    tasks = compact_pending_tasks(
        [
            {
                "task_id": "task_1",
                "tenant_id": "tenant_demo",
                "agent_id": "agent_1",
                "user_id": "user_1",
                "session_id": "session_1",
                "skill_id": "medical_consultation_v1",
                "step_id": "collect_symptoms",
                "slots": {"duration": "Two days"},
                "created_at": "2026-07-13T00:00:00",
                "updated_at": "2026-07-13T00:01:00",
                "source_turn_id": "turn_1",
            }
        ]
    )
    awaiting = compact_awaiting_input(
        {
            "task_id": "task_1",
            "turn_id": "turn_1",
            "skill_id": "medical_consultation_v1",
            "step_id": "collect_symptoms",
            "expected_fields": ["duration"],
            "created_at": "2026-07-13T00:00:00",
        }
    )

    assert tasks == [
        {
            "task_id": "task_1",
            "skill_id": "medical_consultation_v1",
            "step_id": "collect_symptoms",
            "slots": {"duration": "Two days"},
        }
    ]
    assert awaiting == {
        "skill_id": "medical_consultation_v1",
        "step_id": "collect_symptoms",
        "expected_fields": ["duration"],
    }
    serialized = str((tasks, awaiting))
    for field in (
        "tenant_id",
        "agent_id",
        "user_id",
        "session_id",
        "created_at",
        "updated_at",
        "source_turn_id",
    ):
        assert field not in serialized
