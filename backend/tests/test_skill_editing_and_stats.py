import json
from io import BytesIO
from zipfile import ZipFile

import pytest
from fastapi import HTTPException
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.api.chat import _active_skill_context_for_assistant_message, _active_skill_for_assistant_message
from app.api.skills import (
    _extract_uploaded_skill_file,
    _skill_stats,
    _validate_handoff_assignees,
    create_skill,
    draft_skill,
    distill_skill,
    list_skill_versions,
    list_skills,
    publish_skill,
    rollback_skill_version,
    skill_read,
    update_skill,
)
from app.agents.branching import ensure_open_gallery_binding, visible_published_skills
from app.db.models import AgentEvent, AgentProfile, ChannelBinding, ChannelIdentity, Message, Skill, SkillFeedback, SkillVersion, Tenant, Tool, User
from app.db.models import ModelConfig
from app.skills.skill_distiller import SkillDistiller
from app.skills.skill_editor import SkillEditor
from app.skills.nesting import SopNestingError
from app.skills.skill_reflection import PROMPT_PATH as SKILL_REFLECTION_PROMPT_PATH
from app.skills.skill_reflection import RUBRIC_LABELS
from app.skills.skill_schema import (
    SkillCard,
    SkillCreateRequest,
    SkillDistillRequest,
    SkillDistillResponse,
    SkillRewriteRequest,
    SkillUpdateRequest,
    skill_card_from_persisted,
)
from app.security.encryption import encrypt_secret


def _admin_user() -> User:
    return User(id="user_admin", tenant_id="tenant_demo", username="admin", role="admin", password_hash="test")


def _owner_user() -> User:
    return User(id="user_owner", tenant_id="tenant_demo", username="owner", password_hash="test")


def test_skill_editor_only_merges_selected_step() -> None:
    current = _skill_card()
    candidate = _skill_card()
    candidate.name = "Basic information should not be modified"
    candidate.nodes[0].instruction = "New collection instructions"
    candidate.nodes[1].instruction = "Other steps should not be modified"

    response = SkillEditor()._normalize_response(  # noqa: SLF001
        {
            "assistant_message": "Rewrited Steps.",
            "draft_skill": candidate.model_dump(),
            "changed_paths": ["nodes.collect_info"],
        },
        SkillRewriteRequest(
            tenant_id="tenant_demo",
            current_skill=current,
            instruction="Optimizing only the first step",
            target_path="nodes.collect_info",
            target_label="Step 1",
        ),
    )

    assert response.draft_skill.name == current.name
    assert response.draft_skill.nodes[0].instruction == "New collection instructions"
    assert response.draft_skill.nodes[1].instruction == current.nodes[1].instruction


def test_skill_editor_merges_multiple_selected_targets() -> None:
    current = _skill_card()
    candidate = _skill_card()
    candidate.description = "New Description"
    candidate.nodes[0].instruction = "New collection instructions"
    candidate.nodes[1].instruction = "Do not edit step two."

    response = SkillEditor()._normalize_response(  # noqa: SLF001
        {
            "assistant_message": "The changes have been saved.",
            "draft_skill": candidate.model_dump(),
        },
        SkillRewriteRequest(
            tenant_id="tenant_demo",
            current_skill=current,
            instruction="Optimizing basic information and first steps",
            target_path="basic",
            target_paths=["basic", "nodes.collect_info"],
            target_label="Basic information, steps 1",
        ),
    )

    assert response.draft_skill.description == "New Description"
    assert response.draft_skill.nodes[0].instruction == "New collection instructions"
    assert response.draft_skill.nodes[1].instruction == current.nodes[1].instruction


def test_skill_editor_can_target_node_by_index() -> None:
    current = _skill_card()
    candidate = _skill_card()
    candidate.nodes[0].instruction = "The first step should not be modified"
    candidate.nodes[1].instruction = "Modify only the second node"

    response = SkillEditor()._normalize_response(  # noqa: SLF001
        {
            "assistant_message": "Updated only the specified node.",
            "draft_skill": candidate.model_dump(),
        },
        SkillRewriteRequest(
            tenant_id="tenant_demo",
            current_skill=current,
            instruction="Just change the second node",
            target_path="nodes[1]",
            target_paths=["nodes[1]"],
            target_label="Step 2",
        ),
    )

    assert response.draft_skill.nodes[0].instruction == current.nodes[0].instruction
    assert response.draft_skill.nodes[1].instruction == "Modify only the second node"


def test_skill_editor_allows_selected_step_deletion() -> None:
    current = _skill_card()
    candidate_data = current.model_dump(mode="json")
    candidate_data["nodes"] = candidate_data["nodes"][:1]
    candidate_data["edges"] = []
    candidate_data["terminal_node_ids"] = ["collect_info"]
    candidate = SkillCard.model_validate(candidate_data)

    response = SkillEditor()._normalize_response(  # noqa: SLF001
        {
            "assistant_message": "The feedback step was removed.",
            "draft_skill": candidate.model_dump(),
        },
        SkillRewriteRequest(
            tenant_id="tenant_demo",
            current_skill=current,
            instruction="Delete Step two",
            target_path="nodes[1]",
            target_paths=["nodes[1]"],
            target_label="Step 2",
        ),
    )

    assert [step.node_id for step in response.draft_skill.nodes] == ["collect_info"]


def test_skill_editor_allows_selected_step_insertion() -> None:
    current = _skill_card()
    candidate_data = current.model_dump(mode="json")
    candidate_data["nodes"].insert(
        1,
        {
            "node_id": "confirm_purchase",
            "name": "Can not open message",
            "instruction": "Confirm the products and quantities with the user.",
            "expected_user_info": ["purchase_confirmed"],
            "allowed_actions": ["ask_user", "continue_flow"],
        },
    )
    candidate = SkillCard.model_validate(candidate_data)

    response = SkillEditor()._normalize_response(  # noqa: SLF001
        {
            "assistant_message": "Additional confirmation step.",
            "draft_skill": candidate.model_dump(),
        },
        SkillRewriteRequest(
            tenant_id="tenant_demo",
            current_skill=current,
            instruction="Add a confirmation step after step one.",
            target_path="nodes[0]",
            target_paths=["nodes[0]"],
            target_label="Step 1",
        ),
    )

    assert [step.node_id for step in response.draft_skill.nodes] == [
        "collect_info",
        "confirm_purchase",
        "reply_result",
    ]
    assert response.draft_skill.name == current.name


def test_skill_editor_merges_selected_step_id_change() -> None:
    current = _skill_card()
    current.nodes[1].node_id = "create_order"
    current.edges[0].next_node_id = "create_order"
    current.terminal_node_ids = ["create_order"]
    candidate = _skill_card()
    candidate.nodes[1].node_id = "feedback_order_result"
    candidate.edges[0].next_node_id = "feedback_order_result"
    candidate.terminal_node_ids = ["feedback_order_result"]

    response = SkillEditor()._normalize_response(  # noqa: SLF001
        {
            "assistant_message": "Updated the step ID.",
            "draft_skill": candidate.model_dump(),
        },
        SkillRewriteRequest(
            tenant_id="tenant_demo",
            current_skill=current,
            instruction="Change the order confirmation step_id from create_order to feedback_order_result.",
            target_path="nodes[1]",
            target_paths=["nodes[1]"],
            target_label="Step 2: Feedback results",
        ),
    )

    assert response.draft_skill.nodes[0].node_id == current.nodes[0].node_id
    assert response.draft_skill.nodes[1].node_id == "feedback_order_result"


def test_skill_editor_applies_step_id_corrections_to_final_draft() -> None:
    current = _skill_card()
    candidate = _skill_card()
    candidate.nodes[1].node_id = "feedback_order_result"
    candidate.edges[0].next_node_id = "feedback_order_result"
    candidate.terminal_node_ids = ["feedback_order_result"]

    response = SkillEditor()._normalize_response(  # noqa: SLF001
        {
            "assistant_message": "Updated the step ID.",
            "draft_skill": candidate.model_dump(),
        },
        SkillRewriteRequest(
            tenant_id="tenant_demo",
            current_skill=current,
            instruction="Set the second node ID to feedback_order_result.",
            target_path="nodes[1]",
            target_paths=["nodes[1]"],
            target_label="Step 2",
        ),
    )

    assert response.draft_skill.nodes[0].node_id == "collect_info"
    assert response.draft_skill.nodes[1].node_id == "feedback_order_result"
    assert "nodes[1]" in response.changed_paths
    assert not response.warnings


def test_skill_editor_applies_patch_response_without_full_draft() -> None:
    current = _skill_card()
    response = SkillEditor()._normalize_response(  # noqa: SLF001
        {
            "assistant_message": "The response rule has been streamlined.",
            "patches": [
                {
                    "path": "response_rules",
                    "value": ["Ask for missing information. Report verified tool results and never invent facts."],
                }
            ],
            "changed_paths": ["basic"],
        },
        SkillRewriteRequest(
            tenant_id="tenant_demo",
            current_skill=current,
            instruction="Shorten the reply.",
            target_path="basic",
            target_paths=["basic", "nodes[0]", "nodes[1]"],
            target_label="All regions",
        ),
    )

    assert response.draft_skill.response_rules == ["Ask for missing information. Report verified tool results and never invent facts."]
    assert response.draft_skill.nodes[0].instruction == current.nodes[0].instruction


def test_skill_editor_patches_graph_topology_and_capability_refs() -> None:
    current = _skill_card()
    response = SkillEditor()._normalize_response(  # noqa: SLF001
        {
            "patches": [
                {
                    "path": "edges",
                    "value": [
                        {
                            "source_node_id": "collect_info",
                            "next_node_id": "reply_result",
                            "condition": "product_id Filled",
                            "priority": 1,
                            "label": "Complete information",
                        }
                    ],
                },
                {
                    "path": "nodes[0].capability_refs",
                    "value": {
                        "tool_ids": ["product.price_query"],
                        "required_tool_ids": ["product.price_query"],
                    },
                },
            ]
        },
        SkillRewriteRequest(
            tenant_id="tenant_demo",
            current_skill=current,
            instruction="Check the price before continuing once all product details are available.",
            target_paths=["nodes[0]"],
        ),
    )

    assert response.draft_skill.edges[0].condition == "product_id Filled"
    assert response.draft_skill.nodes[0].capability_refs.required_tool_ids == [
        "product.price_query"
    ]
    assert "graph" in response.changed_paths


def test_skill_editor_does_not_apply_unreported_graph_changes() -> None:
    current = _skill_card()
    candidate = current.model_copy(deep=True)
    candidate.nodes[0].instruction = "Modify node description only"
    candidate.edges[0].label = "The model changed the connection"

    response = SkillEditor()._normalize_response(  # noqa: SLF001
        {
            "draft_skill": candidate.model_dump(mode="json"),
            "changed_paths": ["nodes[0]"],
        },
        SkillRewriteRequest(
            tenant_id="tenant_demo",
            current_skill=current,
            instruction="Modify node description only",
            target_paths=["nodes[0]"],
        ),
    )

    assert response.draft_skill.nodes[0].instruction == "Modify node description only"
    assert response.draft_skill.edges[0].label == "Continue"
    assert "graph" not in response.changed_paths


def test_skill_editor_validates_and_normalizes_nested_sop() -> None:
    current = _skill_card()
    candidate = current.model_dump(mode="json")
    candidate["nodes"][0].update(
        {
            "type": "subflow",
            "sub_sop_id": "child_purchase",
            "instruction": "Should not continue at the parent point",
            "allowed_actions": ["ask_user"],
        }
    )
    response = SkillEditor()._normalize_response(  # noqa: SLF001
        {"draft_skill": candidate},
        SkillRewriteRequest(
            tenant_id="tenant_demo",
            current_skill=current,
            instruction="The first step is changed to a call SOP",
            target_paths=["nodes[0]"],
            available_sops=[_available_sop("child_purchase")],
        ),
    )

    node = response.draft_skill.nodes[0]
    assert node.type == "subflow"
    assert node.sub_sop_id == "child_purchase"
    assert node.instruction == ""
    assert node.allowed_actions == []
    assert node.capability_refs.tool_ids == []


def test_skill_editor_rejects_unknown_or_cyclic_nested_sop() -> None:
    current = _skill_card()
    candidate = current.model_dump(mode="json")
    candidate["nodes"][0].update(
        {
            "type": "subflow",
            "sub_sop_id": "child_purchase",
        }
    )
    request = SkillRewriteRequest(
        tenant_id="tenant_demo",
        current_skill=current,
        instruction="The first step is changed to a call SOP",
        target_paths=["nodes[0]"],
    )

    with pytest.raises(SopNestingError, match="missing or unpublished"):
        SkillEditor()._normalize_response({"draft_skill": candidate}, request)  # noqa: SLF001

    cyclic_child = _available_sop("child_purchase", nested_sop_ids=[current.skill_id])
    with pytest.raises(SopNestingError, match="cycle"):
        SkillEditor()._normalize_response(  # noqa: SLF001
            {"draft_skill": candidate},
            request.model_copy(update={"available_sops": [cyclic_child]}),
        )


def test_skill_editor_payload_exposes_compact_sop_catalog() -> None:
    child = _available_sop("child_purchase")
    request = SkillRewriteRequest(
        tenant_id="tenant_demo",
        current_skill=_skill_card(),
        instruction="Call sub SOP",
        available_sops=[child],
    )

    payload = SkillEditor()._payload(request)  # noqa: SLF001

    assert payload["available_sops"] == [
        {
            "skill_id": "child_purchase",
            "name": "child_purchase",
            "capability_scope": "sop_specific",
            "status": "published",
            "nested_sop_ids": [],
            "selectable": True,
        }
    ]
    assert "content" not in payload["available_sops"][0]


def test_skill_editor_stream_repairs_invalid_json_once(monkeypatch) -> None:
    def fake_stream(self, _system_prompt: str, _payload: dict):  # noqa: ANN001
        assert self.max_output_tokens == 8192
        yield '{"assistant_message": "Interrupted Output", "patches": ['

    def fake_text(self, _system_prompt: str, payload: dict):  # noqa: ANN001
        assert self.max_output_tokens == 8192
        if payload.get("reflection_round"):
            return _reflection_passes_json()
        assert "previous_error" in payload
        return json.dumps(
            {
                "assistant_message": "The response rule has been streamlined.",
                "patches": [
                    {
                        "path": "response_rules",
                        "value": ["Ask for missing information. Report verified tool results and never invent facts."],
                    }
                ],
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr("app.skills.skill_editor.LLMClient.generate_text_stream", fake_stream)
    monkeypatch.setattr("app.skills.skill_editor.LLMClient.generate_text", fake_text)

    events = list(
        SkillEditor().stream_text(
            SkillRewriteRequest(
                tenant_id="tenant_demo",
                current_skill=_skill_card(),
                instruction="Shorten the reply.",
                target_path="basic",
                target_paths=["basic", "nodes[0]", "nodes[1]"],
                target_label="All regions",
            ),
            _model_config(),
        )
    )
    status_texts = [event["data"]["text"] for event in events if event["event"] == "status"]
    complete = next(event for event in events if event["event"] == "complete")

    assert "Correcting the model output" in status_texts
    assert "Checking the scope of changes and tool access" in status_texts
    assert any(text.startswith("Reviewing the draft") for text in status_texts)
    assert "Preparing the reviewed draft" in status_texts
    assert complete["data"]["draft_skill"]["response_rules"] == [
        "Ask for missing information. Report verified tool results and never invent facts."
    ]


def test_skill_stats_counts_skill_entry_and_feedback() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        content = _skill_card()
        db.add(
            Skill(
                tenant_id="tenant_demo",
                skill_id="purchase",
                version="1.5.0",
                name="Buy a product",
                content_json=content.model_dump(),
                status="published",
            )
        )
        db.add(
            AgentEvent(
                tenant_id="tenant_demo",
                session_id="session_1",
                event_type="skill_started",
                payload_json={"to_skill_id": "purchase", "to_skill_version": "1.5.0"},
            )
        )
        db.add(
            AgentEvent(
                tenant_id="tenant_demo",
                session_id="session_2",
                event_type="skill_started",
                payload_json={"to_skill_id": "purchase", "to_skill_version": "1.5.0"},
            )
        )
        db.add(
            SkillFeedback(
                tenant_id="tenant_demo",
                skill_id="purchase",
                skill_version="1.5.0",
                session_id="session_1",
                message_id="msg_1",
                user_id="user_1",
                rating="up",
            )
        )
        db.add(
            SkillFeedback(
                tenant_id="tenant_demo",
                skill_id="purchase",
                skill_version="1.5.0",
                session_id="session_2",
                message_id="msg_2",
                user_id="user_2",
                rating="down",
            )
        )
        db.commit()

        stats = _skill_stats(db, "tenant_demo")

    assert stats["purchase"]["call_count"] == 2
    assert stats["purchase"]["positive_feedback_count"] == 1
    assert stats["purchase"]["negative_feedback_count"] == 1
    assert stats["purchase"]["positive_rate"] == 0.5
    assert stats["purchase"]["negative_rate"] == 0.5
    assert stats["purchase@1.5.0"]["call_count"] == 2
    assert stats["purchase@1.5.0"]["positive_feedback_count"] == 1
    assert stats["purchase@1.5.0"]["negative_feedback_count"] == 1


def test_skill_stats_count_one_negative_feedback_per_flow() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        content = _skill_card()
        db.add(
            Skill(
                tenant_id="tenant_demo",
                skill_id="purchase",
                version="1.5.0",
                name="Buy a product",
                content_json=content.model_dump(),
                status="published",
            )
        )
        db.add(
            AgentEvent(
                tenant_id="tenant_demo",
                session_id="session_1",
                event_type="skill_started",
                payload_json={"to_skill_id": "purchase", "to_skill_version": "1.5.0"},
            )
        )
        for message_id in ["msg_1", "msg_2"]:
            db.add(
                SkillFeedback(
                    tenant_id="tenant_demo",
                    skill_id="purchase",
                    skill_version="1.5.0",
                    session_id="session_1",
                    message_id=message_id,
                    user_id="user_1",
                    rating="down",
                )
            )
        db.commit()

        stats = _skill_stats(db, "tenant_demo")

    assert stats["purchase"]["call_count"] == 1
    assert stats["purchase"]["negative_feedback_count"] == 1
    assert stats["purchase"]["negative_rate"] == 1.0
    assert stats["purchase@1.5.0"]["negative_feedback_count"] == 1


def test_skill_versions_are_snapshotted_with_version_stats() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(AgentProfile(id="agent_overall", tenant_id="tenant_demo", name="Marketplace", is_overall=True))
        content = _skill_card()
        row = Skill(
            tenant_id="tenant_demo",
            skill_id=content.skill_id,
            version="1.5.0",
            name=content.name,
            content_json=content.model_dump(),
            status="draft",
        )
        db.add(row)
        db.flush()
        ensure_open_gallery_binding(db, "tenant_demo", "skill", row.id, "active")
        db.add(
            AgentEvent(
                tenant_id="tenant_demo",
                session_id="session_1",
                event_type="skill_started",
                payload_json={"to_skill_id": content.skill_id, "to_skill_version": "1.5.0"},
            )
        )
        db.commit()

        versions = list_skill_versions(content.skill_id, "tenant_demo", db)

    assert versions[0].version == "1.5.0"
    assert versions[0].call_count == 1


def test_skill_id_cannot_be_modified_after_create() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        content = _skill_card()
        db.add(
            Skill(
                tenant_id="tenant_demo",
                skill_id=content.skill_id,
                version=content.version,
                name=content.name,
                content_json=content.model_dump(),
                status="published",
            )
        )
        db.commit()

        edited_content = content.model_copy(deep=True)
        edited_content.skill_id = "purchase_v2"

        with pytest.raises(HTTPException) as exc_info:
            update_skill(
                content.skill_id,
                SkillUpdateRequest(tenant_id="tenant_demo", content=edited_content, status="published"),
                db=db,
            )

        assert exc_info.value.status_code == 400
        assert exc_info.value.detail == "SOP skill_id cannot be modified"


def test_skill_can_return_to_draft_without_leaving_runtime_list() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(AgentProfile(id="agent_overall", tenant_id="tenant_demo", name="Marketplace", is_overall=True))
        content = _skill_card()
        row = Skill(
            tenant_id="tenant_demo",
            skill_id=content.skill_id,
            version=content.version,
            name=content.name,
            content_json=content.model_dump(),
            status="published",
        )
        db.add(row)
        db.commit()
        ensure_open_gallery_binding(db, "tenant_demo", "skill", row.id, "active")
        db.commit()

        drafted = draft_skill(content.skill_id, tenant_id="tenant_demo", db=db, current_user=_admin_user())

        assert drafted.status == "draft"
        assert [item.skill_id for item in list_skills("tenant_demo", db)] == [content.skill_id]
        assert visible_published_skills(db, "tenant_demo") == []

        published = publish_skill(content.skill_id, tenant_id="tenant_demo", db=db, current_user=_admin_user())

        assert published.status == "published"
        assert [item.skill_id for item in visible_published_skills(db, "tenant_demo")] == [content.skill_id]


def test_personal_created_skill_uses_agent_owner_as_creator() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        agent = AgentProfile(
            id="agent_owner",
            tenant_id="tenant_demo",
            name="Personal staff",
            is_overall=False,
            metadata_json={
                "owner_user_id": "user_owner",
                "owner_username": "owner",
                "owner_display_name": "Owner",
                "created_by_user_id": "user_owner",
                "created_by_username": "owner",
            },
        )
        db.add(agent)
        db.commit()

        created = create_skill(
            SkillCreateRequest(tenant_id="tenant_demo", content=_skill_card(), status="published"),
            agent_id=agent.id,
            db=db,
            current_user=_owner_user(),
        )
        listed = list_skills("tenant_demo", db, agent_id=agent.id)

        assert created.metadata["creator_name"] == "owner"
        assert created.metadata["created_by_username"] == "owner"
        assert listed[0].metadata["creator_name"] == "owner"
        assert listed[0].metadata["created_by_username"] == "owner"


def test_personal_created_skill_binds_explicit_tools_to_its_skill_id() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        agent = AgentProfile(
            id="agent_tool_owner",
            tenant_id="tenant_demo",
            name="Personal staff",
            is_overall=False,
            metadata_json={
                "owner_user_id": "user_owner",
                "owner_username": "owner",
            },
        )
        tool = Tool(
            tenant_id="tenant_demo",
            name="product.price_query",
            method="POST",
            url="http://localhost/api/mock/product/price-query",
            allowed_skills_json=["skill_price_compare_001"],
            enabled=True,
        )
        db.add(agent)
        db.add(tool)
        db.commit()

        content = _skill_card().model_copy(deep=True)
        content.skill_id = "price_compare_copy"
        content.nodes[0].allowed_actions = ["call_tool:product.price_query"]
        create_skill(
            SkillCreateRequest(
                tenant_id="tenant_demo",
                content=content,
                status="published",
            ),
            agent_id=agent.id,
            db=db,
            current_user=_owner_user(),
        )

        db.refresh(tool)
        assert tool.allowed_skills_json == [
            "skill_price_compare_001",
            "price_compare_copy",
        ]


def test_personal_created_skill_uses_current_admin_when_owner_missing() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        current_user = User(
            id="user_admin",
            tenant_id="tenant_demo",
            username="admin",
            role="admin",
            display_name="Admin",
            password_hash="test",
        )
        db.add(current_user)
        agent = AgentProfile(
            id="agent_legacy",
            tenant_id="tenant_demo",
            name="Old employees",
            is_overall=False,
            metadata_json={},
        )
        db.add(agent)
        db.commit()

        created = create_skill(
            SkillCreateRequest(tenant_id="tenant_demo", content=_skill_card(), status="published"),
            agent_id=agent.id,
            db=db,
            current_user=current_user,
        )
        listed = list_skills("tenant_demo", db, agent_id=agent.id)

        assert created.metadata["creator_name"] == "admin"
        assert created.metadata["created_by_username"] == "admin"
        assert listed[0].metadata["creator_name"] == "admin"
        assert listed[0].metadata["created_by_username"] == "admin"


def test_unversioned_stats_remain_aggregate_without_guessing_a_version() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(AgentProfile(id="agent_overall", tenant_id="tenant_demo", name="Marketplace", is_overall=True))
        content = _skill_card()
        old_content = content.model_copy(update={"version": "1.0.0"})
        new_content = content.model_copy(update={"version": "1.1.0"})
        row = Skill(
            tenant_id="tenant_demo",
            skill_id=content.skill_id,
            version="1.1.0",
            name=content.name,
            content_json=new_content.model_dump(),
            status="published",
        )
        db.add(row)
        db.flush()
        ensure_open_gallery_binding(db, "tenant_demo", "skill", row.id, "active")
        db.add(
            SkillVersion(
                tenant_id="tenant_demo",
                skill_id=content.skill_id,
                version="1.0.0",
                name=content.name,
                content_json=old_content.model_dump(),
                status="published",
            )
        )
        db.add(
            SkillVersion(
                tenant_id="tenant_demo",
                skill_id=content.skill_id,
                version="1.1.0",
                name=content.name,
                content_json=new_content.model_dump(),
                status="published",
            )
        )
        db.add(
            AgentEvent(
                tenant_id="tenant_demo",
                session_id="session_legacy",
                event_type="skill_started",
                payload_json={"to_skill_id": content.skill_id},
            )
        )
        db.add(
            SkillFeedback(
                tenant_id="tenant_demo",
                skill_id=content.skill_id,
                session_id="session_legacy",
                message_id="msg_legacy",
                user_id="user_legacy",
                rating="down",
            )
        )
        db.commit()

        versions = list_skill_versions(content.skill_id, "tenant_demo", db)
        stats = _skill_stats(db, "tenant_demo")
        versions_by_version = {version.version: version for version in versions}
        current_skill = db.exec(
            select(Skill).where(Skill.tenant_id == "tenant_demo", Skill.skill_id == content.skill_id)
        ).one()
        payload = skill_read(current_skill, stats)

    assert stats[content.skill_id]["call_count"] == 1
    assert stats[content.skill_id]["negative_feedback_count"] == 1
    assert versions_by_version["1.0.0"].call_count == 0
    assert versions_by_version["1.0.0"].negative_feedback_count == 0
    assert versions_by_version["1.0.0"].negative_rate == 0.0
    assert versions_by_version["1.1.0"].call_count == 0
    assert versions_by_version["1.1.0"].negative_feedback_count == 0
    assert versions_by_version["1.1.0"].negative_rate == 0.0
    assert payload.call_count == 0
    assert payload.negative_feedback_count == 0
    assert payload.negative_rate == 0.0


def test_unversioned_stats_do_not_fall_back_to_current_version() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        content = _skill_card()
        db.add(
            Skill(
                tenant_id="tenant_demo",
                skill_id=content.skill_id,
                version="1.0.0",
                name=content.name,
                content_json=content.model_dump(),
                status="published",
            )
        )
        db.add(
            AgentEvent(
                tenant_id="tenant_demo",
                session_id="session_legacy",
                event_type="skill_started",
                payload_json={"to_skill_id": content.skill_id},
            )
        )
        db.add(
            SkillFeedback(
                tenant_id="tenant_demo",
                skill_id=content.skill_id,
                session_id="session_legacy",
                message_id="msg_legacy",
                user_id="user_legacy",
                rating="down",
            )
        )
        db.commit()

        current_skill = db.exec(
            select(Skill).where(Skill.tenant_id == "tenant_demo", Skill.skill_id == content.skill_id)
        ).one()
        stats = _skill_stats(db, "tenant_demo")
        payload = skill_read(current_skill, stats)

    assert stats[content.skill_id]["call_count"] == 1
    assert stats[content.skill_id]["negative_feedback_count"] == 1
    assert payload.call_count == 0
    assert payload.negative_feedback_count == 0
    assert payload.negative_rate == 0.0


def test_rollback_skill_version_restores_content_without_copying_stats() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        old_content = _skill_card()
        old_content.version = "1.0.0"
        old_content.name = "Purchase of old editions"
        new_content = _skill_card()
        new_content.version = "1.1.0"
        new_content.name = "New edition purchase"
        db.add(
            Skill(
                tenant_id="tenant_demo",
                skill_id=old_content.skill_id,
                version="1.1.0",
                name=new_content.name,
                content_json=new_content.model_dump(),
                status="published",
            )
        )
        db.add(
            SkillVersion(
                tenant_id="tenant_demo",
                skill_id=old_content.skill_id,
                version="1.0.0",
                name=old_content.name,
                content_json=old_content.model_dump(),
                status="published",
            )
        )
        db.add(
            SkillVersion(
                tenant_id="tenant_demo",
                skill_id=old_content.skill_id,
                version="1.1.0",
                name=new_content.name,
                content_json=new_content.model_dump(),
                status="published",
            )
        )
        db.commit()

        payload = rollback_skill_version(
            old_content.skill_id,
            "1.0.0",
            "tenant_demo",
            db,
            current_user=_admin_user(),
        )
        row = db.exec(
            select(Skill).where(
                Skill.tenant_id == "tenant_demo",
                Skill.skill_id == old_content.skill_id,
            )
        ).one()

    assert payload.version == "1.0.0"
    assert payload.name == "Purchase of old editions"
    assert payload.status == "published"
    assert row.content_json["version"] == "1.0.0"
    assert row.content_json["name"] == "Purchase of old editions"


def test_skill_read_uses_current_version_stats_for_skill_list() -> None:
    content = _skill_card()
    row = Skill(
        tenant_id="tenant_demo",
        skill_id="purchase",
        version="1.5.0",
        name="Buy a product",
        content_json=content.model_dump(),
        status="published",
    )
    payload = skill_read(
        row,
        {
            "purchase": {
                "call_count": 3,
                "positive_feedback_count": 2,
                "negative_feedback_count": 1,
                "positive_rate": 0.6667,
                "negative_rate": 0.3333,
            },
            "purchase@1.5.0": {
                "call_count": 1,
                "positive_feedback_count": 0,
                "negative_feedback_count": 0,
                "positive_rate": 0.0,
                "negative_rate": 0.0,
            },
        },
    )

    assert payload.call_count == 1
    assert payload.positive_feedback_count == 0
    assert payload.negative_feedback_count == 0


def test_skill_read_includes_total_and_recent_version_ranking_stats() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(AgentProfile(id="agent_overall", tenant_id="tenant_demo", name="Shared resources", is_overall=True))
        content = _skill_card()
        current = content.model_copy(update={"version": "1.3.0"})
        skill = Skill(
            tenant_id="tenant_demo",
            skill_id=content.skill_id,
            version="1.3.0",
            name=content.name,
            content_json=current.model_dump(),
            status="published",
        )
        db.add(skill)
        db.flush()
        ensure_open_gallery_binding(db, "tenant_demo", "skill", skill.id, "active")
        for version in ["1.0.0", "1.1.0", "1.2.0", "1.3.0"]:
            version_content = content.model_copy(update={"version": version})
            db.add(
                SkillVersion(
                    tenant_id="tenant_demo",
                    skill_id=content.skill_id,
                    version=version,
                    name=content.name,
                    content_json=version_content.model_dump(),
                    status="published",
                )
            )
            db.add(
                AgentEvent(
                    tenant_id="tenant_demo",
                    session_id=f"session_{version}",
                    event_type="skill_started",
                    payload_json={"to_skill_id": content.skill_id, "to_skill_version": version},
                )
            )
        db.add(
            SkillFeedback(
                tenant_id="tenant_demo",
                skill_id=content.skill_id,
                skill_version="1.0.0",
                session_id="session_1.0.0",
                message_id="msg_old",
                user_id="user_old",
                rating="down",
            )
        )
        db.add(
            SkillFeedback(
                tenant_id="tenant_demo",
                skill_id=content.skill_id,
                skill_version="1.2.0",
                session_id="session_1.2.0",
                message_id="msg_recent_up",
                user_id="user_recent_up",
                rating="up",
            )
        )
        db.add(
            SkillFeedback(
                tenant_id="tenant_demo",
                skill_id=content.skill_id,
                skill_version="1.3.0",
                session_id="session_1.3.0",
                message_id="msg_recent_down",
                user_id="user_recent_down",
                rating="down",
            )
        )
        db.commit()

        rows = list_skills("tenant_demo", db)

    payload = rows[0]
    assert payload.call_count == 1
    assert payload.total_call_count == 4
    assert payload.total_negative_feedback_count == 2
    assert payload.recent_versions == ["1.3.0", "1.2.0", "1.1.0"]
    assert payload.recent_call_count == 3
    assert payload.recent_positive_feedback_count == 1
    assert payload.recent_negative_feedback_count == 1
    assert payload.recent_positive_rate == 0.3333
    assert payload.recent_negative_rate == 0.3333


def test_message_feedback_attribution_uses_turn_active_skill() -> None:
    with _test_session() as db:
        db.add(Message(id="msg_user", tenant_id="tenant_demo", session_id="session_1", role="user", content="I want a refund"))
        assistant = Message(
            id="msg_assistant",
            tenant_id="tenant_demo",
            session_id="session_1",
            role="assistant",
            content="Please give the order number.",
        )
        db.add(assistant)
        db.add(
            AgentEvent(
                tenant_id="tenant_demo",
                session_id="session_1",
                event_type="user_message_received",
                payload_json={"message_id": "msg_user", "message": "I want a refund"},
            )
        )
        db.add(
            AgentEvent(
                tenant_id="tenant_demo",
                session_id="session_1",
                event_type="skill_started",
                payload_json={"to_skill_id": "refund", "to_step_id": "collect_order"},
            )
        )
        db.add(
            AgentEvent(
                tenant_id="tenant_demo",
                session_id="session_1",
                event_type="assistant_message_created",
                payload_json={"message_id": "msg_assistant", "reply": "Please give the order number."},
            )
        )
        db.commit()

        skill_id = _active_skill_for_assistant_message(db, "tenant_demo", assistant)
        context = _active_skill_context_for_assistant_message(db, "tenant_demo", assistant)

    assert skill_id == "refund"
    assert context == {"skill_id": "refund", "skill_version": None, "node_id": "collect_order"}


def test_message_feedback_attribution_uses_router_skill_hint_for_legacy_step_event() -> None:
    with _test_session() as db:
        db.add(Message(id="msg_user", tenant_id="tenant_demo", session_id="session_1", role="user", content="Keep the order"))
        assistant = Message(
            id="msg_assistant",
            tenant_id="tenant_demo",
            session_id="session_1",
            role="assistant",
            content="Ordered for you.",
        )
        db.add(assistant)
        db.add(
            AgentEvent(
                tenant_id="tenant_demo",
                session_id="session_1",
                event_type="user_message_received",
                payload_json={"message_id": "msg_user", "message": "Keep the order"},
            )
        )
        db.add(
            AgentEvent(
                tenant_id="tenant_demo",
                session_id="session_1",
                event_type="router_decision_created",
                payload_json={
                    "decision": "continue_active",
                    "target_skill_id": "purchase",
                    "target_node_id": "create_order",
                },
            )
        )
        db.add(
            AgentEvent(
                tenant_id="tenant_demo",
                session_id="session_1",
                event_type="skill_step_changed",
                payload_json={"from_step_id": "confirm_purchase", "to_step_id": "create_order"},
            )
        )
        db.add(
            AgentEvent(
                tenant_id="tenant_demo",
                session_id="session_1",
                event_type="assistant_message_created",
                payload_json={"message_id": "msg_assistant", "reply": "Ordered for you."},
            )
        )
        db.commit()

        skill_id = _active_skill_for_assistant_message(db, "tenant_demo", assistant)
        context = _active_skill_context_for_assistant_message(db, "tenant_demo", assistant)

    assert skill_id == "purchase"
    assert context == {"skill_id": "purchase", "skill_version": None, "node_id": "create_order"}


def test_skill_read_preserves_graph_node_ids() -> None:
    content = _skill_card()
    row = Skill(
        tenant_id="tenant_demo",
        skill_id=content.skill_id,
        name=content.name,
        content_json=content.model_dump(),
        status="draft",
    )

    payload = skill_read(row)
    node_ids = [node.node_id for node in payload.content.nodes]

    assert node_ids == ["collect_info", "reply_result"]


def test_persisted_skill_promotes_required_capabilities_without_weakening_schema() -> None:
    content = _skill_card().model_dump(mode="json")
    content["nodes"][0]["capability_refs"] = {
        "required_tool_ids": ["order.query"],
    }

    with pytest.raises(ValueError, match="required_tool_ids must be a subset"):
        SkillCard.model_validate(content)

    restored = skill_card_from_persisted(content)

    assert restored.nodes[0].capability_refs.tool_ids == ["order.query"]
    assert restored.nodes[0].capability_refs.required_tool_ids == ["order.query"]


def test_skill_distiller_stream_uses_generation_status(monkeypatch) -> None:
    def fake_stream(self, _system_prompt: str, _payload: str):  # noqa: ANN001
        assert self.max_output_tokens == 8192
        assert isinstance(_payload, str)
        assert _payload.startswith("SOP title: Commodity prices\nOriginal workflow:")
        assert not _payload.lstrip().startswith("{")
        yield """
        {
          "draft_skill": {
            "skill_id": "skill_compare_price",
            "name": "Commodity prices",
            "version": "1.0.0",
            "business_domain": "ecommerce",
            "description": "Comparison of two commodity prices.",
            "trigger_intents": ["compare_price"],
            "user_utterance_examples": ["Comparison A and B"],
            "goal": ["Collect two product names", "Report the price comparison"],
            "required_info": ["product_name_1", "product_name_2"],
            "slot_filling_policy": {
              "enabled": true,
              "multi_slot_per_turn": true,
              "extract_scope": "all_skill_expected_user_info",
              "skip_satisfied_steps": true,
              "target_info": ["product_name_1", "product_name_2"]
            },
            "nodes": [
              {
                "node_id": "collect_names",
                "name": "Collect product names",
                "instruction": "Collect two product names.",
                "expected_user_info": ["product_name_1", "product_name_2"],
                "allowed_actions": ["ask_user"]
              },
              {
                "node_id": "reply_result",
                "name": "Feedback results",
                "instruction": "Explain the results clearly.",
                "expected_user_info": [],
                "allowed_actions": ["answer_user"]
              }
            ],
            "interruption_policy": {},
            "response_rules": []
          },
            "warnings": []
        }
        """

    def fake_text(self, _system_prompt: str, payload: dict):  # noqa: ANN001
        assert self.max_output_tokens == 8192
        assert payload.get("reflection_round") == 1
        return _reflection_passes_json()

    monkeypatch.setattr("app.skills.skill_distiller.LLMClient.generate_text_stream", fake_stream)
    monkeypatch.setattr("app.skills.skill_distiller.LLMClient.generate_text", fake_text)
    events = list(
        SkillDistiller().stream_text(
            SkillDistillRequest(
                tenant_id="tenant_demo",
                title="Commodity prices",
                raw_content="The user supplies two product names. Compare their prices.",
            ),
            _model_config(),
        )
    )
    status_texts = [event["data"]["text"] for event in events if event["event"] == "status"]

    assert "Rewriting skills" not in status_texts
    assert "The model is planning the skill structure" in status_texts
    assert "Validating model output" in status_texts
    assert "Checking completion paths and tool access" in status_texts
    assert any(text.startswith("Reviewing the draft") for text in status_texts)
    assert "Preparing the validated skill draft" in status_texts
    assert "Skill Card validation complete" in status_texts


def test_skill_distiller_stream_reflects_and_repairs_generated_skill(monkeypatch) -> None:
    def fake_stream(self, _system_prompt: str, _payload: dict):  # noqa: ANN001
        assert self.max_output_tokens == 8192
        yield json.dumps(
            {
                "draft_skill": {
                    "skill_id": "skill_purchase",
                    "name": "Purchase process",
                    "version": "1.0.0",
                    "business_domain": "ecommerce",
                    "description": "Collection of commodities and feedback.",
                    "trigger_intents": ["buy_product"],
                    "user_utterance_examples": ["I want to buy A1."],
                    "goal": ["Collection of commodities", "Create an order"],
                    "required_info": ["product_id"],
                    "slot_filling_policy": {"enabled": True},
                    "response_rules": [],
                    "nodes": [
                        {
                            "node_id": "collect_product",
                            "name": "Collection of commodities",
                            "instruction": "Collection of commodities.",
                            "expected_user_info": ["product_id"],
                            "allowed_actions": ["ask_user"],
                        }
                    ],
                    "interruption_policy": {},
                },
                "warnings": [],
            },
            ensure_ascii=False,
        )

    def fake_text(self, _system_prompt: str, payload: dict):  # noqa: ANN001
        assert self.max_output_tokens == 8192
        if payload.get("reflection_round") == 1:
            revised = dict(payload["candidate_skill"])
            revised["nodes"] = [
                *revised["nodes"],
                {
                    "node_id": "reply_result",
                    "name": "Feedback results",
                    "instruction": "Clear final response for users.",
                    "expected_user_info": [],
                    "allowed_actions": ["answer_user"],
                },
            ]
            return json.dumps(
                {
                    "passed": False,
                    "summary": "Added a final reply to complete the workflow.",
                    "rubric_results": [
                        {
                            "name": "closed_loop",
                            "passed": False,
                            "finding": "No final response step",
                            "origin": "generated_skill",
                        }
                    ],
                    "warnings": [],
                    "source_warnings": [],
                    "draft_skill": revised,
                    "tool_mentions": [],
                },
                ensure_ascii=False,
            )
        if payload.get("reflection_round") == 2:
            return _reflection_passes_json()
        raise AssertionError(f"unexpected payload: {payload}")

    monkeypatch.setattr("app.skills.skill_distiller.LLMClient.generate_text_stream", fake_stream)
    monkeypatch.setattr("app.skills.skill_distiller.LLMClient.generate_text", fake_text)

    events = list(
        SkillDistiller().stream_text(
            SkillDistillRequest(
                tenant_id="tenant_demo",
                title="Purchase process",
                raw_content="Give the user a clear order confirmation",
            ),
            _model_config(),
        )
    )
    status_texts = [event["data"]["text"] for event in events if event["event"] == "status"]
    complete = next(event for event in events if event["event"] == "complete")

    assert any("Review finding: Workflow completion" in text for text in status_texts)
    assert any("Applying corrections from review 1" in text for text in status_texts)
    assert any("Review passed." in text for text in status_texts)
    assert any(event["event"] == "chunk_reset" for event in events)
    assert [step["node_id"] for step in complete["data"]["draft_skill"]["nodes"]][-1] == "reply_result"


def test_skill_distiller_reflection_checks_tool_call_format_without_rule_fallback(monkeypatch) -> None:
    def fake_stream(self, _system_prompt: str, _payload: dict):  # noqa: ANN001
        assert self.max_output_tokens == 8192
        yield json.dumps(
            {
                "draft_skill": {
                    "skill_id": "skill_price_compare",
                    "name": "Commodity prices",
                    "version": "1.0.0",
                    "business_domain": "ecommerce",
                    "description": "Query and compare commodity prices.",
                    "trigger_intents": ["compare_price"],
                    "user_utterance_examples": ["Comparison A1 and A3"],
                    "goal": ["Query price", "Report the price comparison"],
                    "required_info": ["product_name_1", "product_name_2"],
                    "slot_filling_policy": {"enabled": True},
                    "response_rules": [],
                    "nodes": [
                        {
                            "node_id": "query_price",
                            "name": "Query price",
                            "instruction": "Call product.price_query once the product name is known.",
                            "expected_user_info": ["product_name_1", "product_name_2"],
                            "allowed_actions": ["call_tool", "continue_flow"],
                        },
                        {
                            "node_id": "reply_result",
                            "name": "Feedback results",
                            "instruction": "Compare the prices returned by the tool.",
                            "expected_user_info": [],
                            "allowed_actions": ["answer_user"],
                        },
                    ],
                    "interruption_policy": {},
                },
                "warnings": [],
                "tool_mentions": [],
            },
            ensure_ascii=False,
        )

    def fake_text(self, _system_prompt: str, payload: dict):  # noqa: ANN001
        assert self.max_output_tokens == 8192
        if payload.get("reflection_round") == 1:
            rubric_names = {item["name"] for item in payload["rubrics"]}
            assert "tool_call_format" in rubric_names
            assert payload["candidate_skill"]["nodes"][0]["allowed_actions"] == ["call_tool", "continue_flow"]
            revised = dict(payload["candidate_skill"])
            revised["nodes"] = [dict(step) for step in revised["nodes"]]
            revised["nodes"][0]["allowed_actions"] = ["call_tool:product.price_query", "continue_flow"]
            revised["nodes"][0]["instruction"] = (
                "Call product.price_query once the product name is known. "
                "After a successful call, answer using the returned prices."
            )
            return json.dumps(
                {
                    "passed": False,
                    "summary": "Specified the missing tool name in the action.",
                    "rubric_results": [
                        {
                            "name": "tool_call_format",
                            "passed": False,
                            "finding": "Use call_tool:<tool_name> instead of call_tool in allowed_actions.",
                            "origin": "generated_skill",
                        }
                    ],
                    "warnings": [],
                    "source_warnings": [],
                    "draft_skill": revised,
                    "tool_mentions": [],
                },
                ensure_ascii=False,
            )
        if payload.get("reflection_round") == 2:
            return _reflection_passes_json()
        raise AssertionError(f"unexpected payload: {payload}")

    monkeypatch.setattr("app.skills.skill_distiller.LLMClient.generate_text_stream", fake_stream)
    monkeypatch.setattr("app.skills.skill_distiller.LLMClient.generate_text", fake_text)

    events = list(
        SkillDistiller().stream_text(
            SkillDistillRequest(
                tenant_id="tenant_demo",
                title="Commodity prices",
                raw_content="Use product.price_query to look up both prices and report the difference.",
                available_tools=[{"name": "product.price_query", "input_schema": {"required": ["product_name"]}}],
            ),
            _model_config(),
        )
    )
    status_texts = [event["data"]["text"] for event in events if event["event"] == "status"]
    complete = next(event for event in events if event["event"] == "complete")

    assert any("Review finding: Tool call format" in text for text in status_texts)
    assert complete["data"]["draft_skill"]["nodes"][0]["allowed_actions"] == [
        "call_tool:product.price_query",
        "continue_flow",
    ]


def test_skill_reflection_prompt_keeps_new_candidate_tool_actions() -> None:
    prompt = SKILL_REFLECTION_PROMPT_PATH.read_text(encoding="utf-8")

    assert RUBRIC_LABELS["tool_grounding"] == "Tool references"
    assert "resolution_status existing or new_candidate" in prompt
    assert "Preserve suggested tools pending user decisions" in prompt
    assert "Never reject them merely for absence from available_tools" in prompt
    assert "documented tool_suggestions" in prompt
    assert RUBRIC_LABELS["graph_integrity"] == "Graph integrity"
    assert RUBRIC_LABELS["nested_sop_grounding"] == "Nested SOP references"
    assert RUBRIC_LABELS["capability_policy"] == "Visibility and enforcement"
    assert "available_sops with selectable=true" in prompt


def test_skill_distiller_stream_repairs_invalid_json_with_model(monkeypatch) -> None:
    def fake_stream(self, _system_prompt: str, _payload: dict):  # noqa: ANN001
        assert self.max_output_tokens == 8192
        yield '{"draft_skill": {"name": "Cut"'

    def fake_text(self, _system_prompt: str, payload: dict):  # noqa: ANN001
        assert self.max_output_tokens == 8192
        if payload.get("reflection_round"):
            return _reflection_passes_json()
        assert payload["repair_attempt"] == 1
        return json.dumps(
            {
                "draft_skill": {
                    "skill_id": "skill_compare_price",
                    "name": "Commodity prices",
                    "version": "1.0.0",
                    "business_domain": "ecommerce",
                    "description": "Comparison of two commodity prices.",
                    "trigger_intents": ["compare_price"],
                    "user_utterance_examples": ["Comparison A and B"],
                    "goal": ["Collect two product names", "Report the price comparison"],
                    "required_info": ["product_name_1", "product_name_2"],
                    "slot_filling_policy": {
                        "enabled": True,
                        "multi_slot_per_turn": True,
                        "extract_scope": "all_skill_expected_user_info",
                        "skip_satisfied_steps": True,
                        "target_info": ["product_name_1", "product_name_2"],
                    },
                    "response_rules": ["Don’t make up the price."],
                    "nodes": [
                        {
                            "node_id": "collect_names",
                            "name": "Collect product names",
                            "instruction": "Collect two product names.",
                            "expected_user_info": ["product_name_1", "product_name_2"],
                            "allowed_actions": ["ask_user"],
                        },
                        {
                            "node_id": "reply_result",
                            "name": "Feedback results",
                            "instruction": "Explain the results clearly.",
                            "expected_user_info": [],
                            "allowed_actions": ["answer_user"],
                        },
                    ],
                    "interruption_policy": {},
                },
                "warnings": [],
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr("app.skills.skill_distiller.LLMClient.generate_text_stream", fake_stream)
    monkeypatch.setattr("app.skills.skill_distiller.LLMClient.generate_text", fake_text)

    events = list(
        SkillDistiller().stream_text(
            SkillDistillRequest(
                tenant_id="tenant_demo",
                title="Commodity prices",
                raw_content="The user supplies two product names. Compare their prices.",
            ),
            _model_config(),
        )
    )
    status_texts = [event["data"]["text"] for event in events if event["event"] == "status"]
    complete = next(event for event in events if event["event"] == "complete")

    assert "Repairing model output" in status_texts
    assert any(event["event"] == "chunk_reset" for event in events)
    assert complete["data"]["draft_skill"]["name"] == "Commodity prices"


def test_skill_distiller_stream_uses_staged_generation_after_repair_failure(monkeypatch) -> None:
    def fake_stream(self, _system_prompt: str, _payload: dict):  # noqa: ANN001
        assert self.max_output_tokens == 8192
        yield '{"draft_skill": {"name": "Cut"'

    def fake_text(self, _system_prompt: str, payload: dict):  # noqa: ANN001
        assert self.max_output_tokens == 8192
        if payload.get("reflection_round"):
            return _reflection_passes_json()
        if "repair_instruction" in payload:
            return "still invalid"
        mode = payload.get("generation_mode")
        if mode == "outline_only":
            return json.dumps(
                {
                    "draft_skill": {
                        "skill_id": "skill_compare_price",
                        "name": "Commodity prices",
                        "version": "1.0.0",
                        "business_domain": "ecommerce",
                        "description": "Comparison of two commodity prices.",
                        "trigger_intents": ["compare_price"],
                        "user_utterance_examples": ["Comparison A and B"],
                        "goal": ["Collect two product names", "Report the price comparison"],
                        "required_info": ["product_name_1", "product_name_2"],
                        "slot_filling_policy": {
                            "enabled": True,
                            "multi_slot_per_turn": True,
                            "extract_scope": "all_skill_expected_user_info",
                            "skip_satisfied_steps": True,
                            "target_info": ["product_name_1", "product_name_2"],
                        },
                        "response_rules": ["Don’t make up the price."],
                        "nodes": [
                            {
                                "node_id": "collect_names",
                                "name": "Collect product names",
                                "instruction": "Collect two product names.",
                                "expected_user_info": ["product_name_1", "product_name_2"],
                                "allowed_actions": ["ask_user"],
                            },
                            {
                                "node_id": "reply_result",
                                "name": "Feedback results",
                                "instruction": "Feedback results.",
                                "expected_user_info": [],
                                "allowed_actions": ["answer_user"],
                            },
                        ],
                        "interruption_policy": {},
                    },
                    "warnings": [],
                },
                ensure_ascii=False,
            )
        if mode == "expand_node":
            node = dict(payload["target_node"])
            node["instruction"] = f"Expanded step {payload['target_node_index'] + 1}, Support for self-adaptation promotion."
            return json.dumps({"node": node, "warnings": [], "tool_suggestions": []}, ensure_ascii=False)
        if mode == "final_review":
            return json.dumps({"draft_skill": payload["current_draft"], "warnings": []}, ensure_ascii=False)
        raise AssertionError(f"unexpected payload: {payload}")

    monkeypatch.setattr("app.skills.skill_distiller.LLMClient.generate_text_stream", fake_stream)
    monkeypatch.setattr("app.skills.skill_distiller.LLMClient.generate_text", fake_text)

    events = list(
        SkillDistiller().stream_text(
            SkillDistillRequest(
                tenant_id="tenant_demo",
                title="Commodity prices",
                raw_content="The user supplies two product names. Compare their prices.",
            ),
            _model_config(),
        )
    )
    status_texts = [event["data"]["text"] for event in events if event["event"] == "status"]
    complete = next(event for event in events if event["event"] == "complete")
    instructions = [node["instruction"] for node in complete["data"]["draft_skill"]["nodes"]]

    assert "Repair failed. Generating the workflow in stages." in status_texts
    assert any("Expanded step 1" in instruction for instruction in instructions)
    assert any("Expanded step 2" in instruction for instruction in instructions)


def test_distill_skill_uses_selected_model_config(monkeypatch) -> None:
    captured: dict[str, str] = {}

    def fake_distill(self, request, model_config):  # noqa: ANN001
        captured["model_id"] = model_config.id
        return SkillDistillResponse(draft_skill=_skill_card())

    monkeypatch.setattr("app.api.skills.SkillDistiller.distill", fake_distill)

    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(
            ModelConfig(
                id="model_default",
                tenant_id="tenant_demo",
                name="Default Model",
                api_key_encrypted="",
                model="default-model",
                is_default=True,
            )
        )
        db.add(
            ModelConfig(
                id="model_selected",
                tenant_id="tenant_demo",
                name="Select Model",
                api_key_encrypted="",
                model="selected-model",
            )
        )
        db.commit()

        distill_skill(
            SkillDistillRequest(
                tenant_id="tenant_demo",
                title="Test SOP",
                raw_content="Reply to the user’s greeting.",
                model_config_id="model_selected",
            ),
            db=db,
            current_user=_admin_user(),
        )

    assert captured["model_id"] == "model_selected"


def test_extract_uploaded_skill_file_reads_docx_text() -> None:
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr(
            "word/document.xml",
            """
            <w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
              <w:body>
                <w:p><w:r><w:t>Title: Commodity prices</w:t></w:r></w:p>
                <w:p><w:r><w:t>Compare the prices of the two products the user named.</w:t></w:r></w:p>
              </w:body>
            </w:document>
            """,
        )

    text = _extract_uploaded_skill_file("skill.docx", buffer.getvalue())

    assert "Title: Commodity prices" in text
    assert "Compare the prices of the two products the user named." in text


def _skill_card() -> SkillCard:
    return SkillCard(
        skill_id="purchase",
        name="Buy a product",
        version="1.0.0",
        business_domain="commerce",
        description="Purchase process",
        trigger_intents=["Purchase"],
        user_utterance_examples=["I want to buy A1."],
        goal=["Finish the order"],
        required_info=["product_id"],
        nodes=[
            {
                "node_id": "collect_info",
                "name": "Collect Information",
                "instruction": "Collecting information on commodities",
                "expected_user_info": ["product_id"],
                "allowed_actions": ["ask_user", "continue_flow"],
            },
            {
                "node_id": "reply_result",
                "name": "Feedback results",
                "instruction": "Feedback on order results",
                "expected_user_info": [],
                "allowed_actions": ["answer_user"],
            },
        ],
        edges=[
            {
                "source_node_id": "collect_info",
                "next_node_id": "reply_result",
                "priority": 0,
                "label": "Continue",
            }
        ],
        start_node_id="collect_info",
        terminal_node_ids=["reply_result"],
        interruption_policy={},
        response_rules=[],
    )


def _available_sop(
    skill_id: str,
    *,
    nested_sop_ids: list[str] | None = None,
) -> dict[str, object]:
    child_ids = nested_sop_ids or []
    return {
        "skill_id": skill_id,
        "name": skill_id,
        "capability_scope": "sop_specific",
        "status": "published",
        "nested_sop_ids": child_ids,
        "selectable": True,
        "content": {
            "capability_scope": "sop_specific",
            "nodes": [
                {
                    "type": "subflow",
                    "sub_sop_id": child_id,
                }
                for child_id in child_ids
            ],
        },
    }


def _reflection_passes_json() -> str:
    return json.dumps(
        {
            "passed": True,
            "summary": "Approve",
            "rubric_results": [
                {"name": "source_alignment", "passed": True, "finding": "", "origin": "generated_skill"},
                {"name": "closed_loop", "passed": True, "finding": "", "origin": "generated_skill"},
                {"name": "adaptive_progression", "passed": True, "finding": "", "origin": "generated_skill"},
                {"name": "tool_grounding", "passed": True, "finding": "", "origin": "generated_skill"},
                {"name": "side_effect_confirmation", "passed": True, "finding": "", "origin": "generated_skill"},
                {"name": "interruption_and_recovery", "passed": True, "finding": "", "origin": "generated_skill"},
            ],
            "warnings": [],
            "source_warnings": [],
            "tool_mentions": [],
        },
        ensure_ascii=False,
    )


def _model_config() -> ModelConfig:
    return ModelConfig(
        tenant_id="tenant_demo",
        name="mock",
        api_key_encrypted=encrypt_secret("mock"),
        model="mock-model",
    )


def _test_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    return Session(engine)


def _handoff_skill_card(
    assignee_user_id: str | None,
    assignee_notify_channel: str | None = None,
) -> SkillCard:
    card = _skill_card().model_copy(deep=True)
    card.nodes[1].type = "handoff"
    card.nodes[1].assignee_user_id = assignee_user_id
    card.nodes[1].assignee_notify_channel = assignee_notify_channel
    return card


def _scope_binding(
    *,
    binding_id: str = "binding_feishu",
    channel: str = "feishu",
    scope: str = "",
) -> ChannelBinding:
    return ChannelBinding(
        id=binding_id,
        tenant_id="tenant_demo",
        agent_id="agent_1",
        channel=channel,
        status="active",
        identity_scope_key=scope,
    )


def test_validate_handoff_assignees_accepts_internal_and_bound_channel_variants() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(User(id="user_owner", tenant_id="tenant_demo", username="owner", password_hash="x"))
        # Require an active employee binding and a direct identity in the same scope.
        db.add(_scope_binding(scope="app:cli_a:tenant:t_a"))
        db.add(
            ChannelIdentity(
                tenant_id="tenant_demo",
                channel="feishu",
                external_account_scope="app:cli_a:tenant:t_a",
                external_user_id="ou_owner",
                staffdeck_user_id="user_owner",
            )
        )
        db.commit()

        _validate_handoff_assignees(db, _handoff_skill_card("user_owner"), "tenant_demo")
        _validate_handoff_assignees(db, _handoff_skill_card("user_owner", "web"), "tenant_demo")
        _validate_handoff_assignees(db, _handoff_skill_card("user_owner", "feishu"), "tenant_demo")


def test_validate_handoff_assignees_rejects_unbound_channel_variant() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(User(id="user_owner", tenant_id="tenant_demo", username="owner", password_hash="x"))
        db.add(_scope_binding(scope="app:cli_a:tenant:t_a"))
        # A virtual identity alone does not establish an active channel binding.
        db.add(
            ChannelIdentity(
                tenant_id="tenant_demo",
                channel="feishu",
                external_account_scope="app:cli_a:tenant:t_a",
                external_user_id="group:chat_1",
                staffdeck_user_id="user_owner",
            )
        )
        db.commit()

        with pytest.raises(HTTPException) as exc_info:
            _validate_handoff_assignees(
                db, _handoff_skill_card("user_owner", "feishu"), "tenant_demo"
            )
        assert exc_info.value.status_code == 400


def test_validate_handoff_assignees_scope_level_reachability() -> None:
    """An identity from another company cannot receive notices through the current company's
    binding, even if both companies use the same provider.
    """
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(User(id="user_owner", tenant_id="tenant_demo", username="owner", password_hash="x"))
        # The only active Feishu binding in this tenant belongs to company A.
        db.add(_scope_binding(scope="app:cli_a:tenant:t_a"))
        # The user's identity belongs to company B, which has no active binding.
        db.add(
            ChannelIdentity(
                tenant_id="tenant_demo",
                channel="feishu",
                external_account_scope="app:cli_b:tenant:t_b",
                external_user_id="ou_other_org",
                staffdeck_user_id="user_owner",
            )
        )
        db.commit()

        with pytest.raises(HTTPException) as exc_info:
            _validate_handoff_assignees(
                db, _handoff_skill_card("user_owner", "feishu"), "tenant_demo"
            )
        assert exc_info.value.status_code == 400
        assert "No active Feishu account" in exc_info.value.detail

        # Add an active binding for company B to make the assignee reachable.
        db.add(_scope_binding(binding_id="binding_feishu_b", scope="app:cli_b:tenant:t_b"))
        db.commit()
        _validate_handoff_assignees(db, _handoff_skill_card("user_owner", "feishu"), "tenant_demo")


def test_validate_handoff_assignees_ignores_team_and_inactive_bindings() -> None:
    """Exclude team bindings and disabled bindings from reachability checks."""
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(User(id="user_owner", tenant_id="tenant_demo", username="owner", password_hash="x"))
        team_binding = _scope_binding(binding_id="binding_team", scope="app:cli_team:tenant:t")
        team_binding.team_id = "team_1"
        disabled = _scope_binding(binding_id="binding_disabled", scope="app:cli_a:tenant:t_a")
        disabled.status = "disabled"
        db.add(team_binding)
        db.add(disabled)
        db.add(
            ChannelIdentity(
                tenant_id="tenant_demo",
                channel="feishu",
                external_account_scope="app:cli_team:tenant:t",
                external_user_id="ou_team",
                staffdeck_user_id="user_owner",
            )
        )
        db.commit()

        with pytest.raises(HTTPException) as exc_info:
            _validate_handoff_assignees(
                db, _handoff_skill_card("user_owner", "feishu"), "tenant_demo"
            )
        assert exc_info.value.status_code == 400


def test_validate_handoff_assignees_accepts_wecom_scope_reachability() -> None:
    """Apply the same scope rules to WeCom when checking assignee reachability."""
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(User(id="user_owner", tenant_id="tenant_demo", username="owner", password_hash="x"))
        db.add(_scope_binding(binding_id="binding_wecom", channel="wecom", scope="corp_1"))
        db.add(
            ChannelIdentity(
                tenant_id="tenant_demo",
                channel="wecom",
                external_account_scope="corp_1",
                external_user_id="staff_owner",
                staffdeck_user_id="user_owner",
            )
        )
        db.commit()

        _validate_handoff_assignees(db, _handoff_skill_card("user_owner", "wecom"), "tenant_demo")


def test_validate_handoff_assignees_rejects_channel_customer() -> None:
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(
            User(
                id="user_channel",
                tenant_id="tenant_demo",
                username="feishu_customer",
                source="feishu",
                password_hash="x",
            )
        )
        db.commit()

        with pytest.raises(HTTPException) as exc_info:
            _validate_handoff_assignees(db, _handoff_skill_card("user_channel"), "tenant_demo")
        # Channel customers are not listed in the internal member directory.
        assert exc_info.value.status_code == 404
        assert exc_info.value.detail["code"] == "MEMBER_NOT_FOUND"
        assert db.get(User, "user_channel").source == "feishu"


def test_validate_handoff_assignees_rejects_unsupported_private_message_channel() -> None:
    """Linking an identity does not enable private messages on an unsupported channel."""
    with _test_session() as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(User(id="user_owner", tenant_id="tenant_demo", username="owner", password_hash="x"))
        db.add(_scope_binding(binding_id="binding_ding", channel="dingtalk", scope="ding_scope"))
        db.add(
            ChannelIdentity(
                tenant_id="tenant_demo",
                channel="dingtalk",
                external_account_scope="ding_scope",
                external_user_id="staff_owner",
                staffdeck_user_id="user_owner",
            )
        )
        db.commit()

        with pytest.raises(HTTPException) as exc_info:
            _validate_handoff_assignees(
                db, _handoff_skill_card("user_owner", "dingtalk"), "tenant_demo"
            )
        assert exc_info.value.status_code == 400
        assert "Handoff notifications support only Feishu and WeCom" in exc_info.value.detail
        assert "dingtalk" in exc_info.value.detail
