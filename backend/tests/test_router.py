import pytest

from app.core.router import Router
from app.db.models import ChatSession, Skill
from app.llm import LLMClient, LLMError


def test_router_payload_only_exposes_skill_routing_summary(monkeypatch):
    captured = {}

    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_json(self, system_prompt, payload):  # noqa: ANN001
        captured["system_prompt"] = system_prompt
        captured["payload"] = payload
        purchase = next(item for item in payload["available_skills"] if item["skill_id"] == "purchase")
        assert purchase == {
            "skill_id": "purchase",
            "name": "Purchase flow",
            "description": "Help customers buy products.",
            "trigger_intents": ["Purchase", "Place an order"],
        }
        assert "execution engine for a digital employee" in system_prompt
        assert "Identify compound requests" in payload["_agent_stage"]["instructions"]
        assert "Do not read the SOP graph" in payload["_agent_stage"]["instructions"]
        return {
            "decision": "answer_only",
            "target_skill_id": "price_compare",
            "target_step_id": "collect_products",
            "confidence": 0.92,
            "user_intent": "Compare prices before buying",
            "reason": "Answer the separate question without switching or resuming the purchase.",
            "clarification_question": "",
        }

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_json", fake_generate_json)

    decision = Router().decide(
        "My name is hm. Before I buy A1, can you compare its price with A3?",
        ChatSession(
            id="session_test",
            tenant_id="tenant_demo",
            active_skill_id="purchase",
            active_step_id="collect_user_name",
            slots_json={},
        ),
        [_purchase_skill(), _price_compare_skill()],
        model_config=None,  # type: ignore[arg-type]
        memory_context=[{"kind": "profile", "content": "hm", "metadata": {"key": "preferred_name"}}],
    )

    assert decision.decision == "answer_only"
    assert decision.target_skill_id == "price_compare"
    assert decision.target_step_id == "collect_products"
    assert captured["payload"]["current_session"]["active_skill_id"] == "purchase"
    assert captured["payload"]["_agent_stage"]["memory"] == "- hm"
    assert "knowledge_context" not in captured["payload"]["current_session"]
    assert "tenant_id" not in captured["payload"]["current_session"]


def test_router_accepts_ordered_current_turn_task_frames(monkeypatch):
    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_json(self, system_prompt, payload):  # noqa: ANN001
        assert "task_frames" in payload["_agent_stage"]["instructions"]
        assert payload["current_session"]["active_skill_id"] == "refund"
        return {
            "decision": "continue_active",
            "target_skill_id": "refund",
            "target_step_id": "confirm_refund_order",
            "confidence": 0.93,
            "user_intent": "Confirm the return, then buy A3",
            "reason": "The user wants to complete the return before the purchase.",
            "clarification_question": "",
            "task_frames": [
                {
                    "decision": "continue_active",
                    "target_skill_id": "refund",
                    "target_step_id": "confirm_refund_order",
                    "user_intent": "Confirm the current return",
                    "slot_hints": {"order_id": "O1", "refund_type": "Refund"},
                },
                {
                    "decision": "start_new_task",
                    "target_skill_id": "purchase",
                    "target_step_id": "",
                    "confidence": 0.9,
                    "user_intent": "Purchase A3",
                    "reason": "The user asked to buy one A3 after the return.",
                    "source_message": "Confirm the return. I’d like to buy one A3 after that.",
                    "slot_hints": {"product_id": "A3", "quantity": 1},
                }
            ],
        }

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_json", fake_generate_json)

    decision = Router().decide(
        "Confirm the return. I’d like to buy one A3 after that.",
        ChatSession(
            id="session_test",
            tenant_id="tenant_demo",
            active_skill_id="refund",
            active_step_id="confirm_refund_order",
            slots_json={"order_id": "O1", "refund_type": "Refund"},
        ),
        [_refund_skill(), _purchase_skill()],
        model_config=None,  # type: ignore[arg-type]
    )

    assert decision.decision == "continue_active"
    assert decision.target_skill_id == "refund"
    assert decision.pending_tasks == []
    assert [task.target_skill_id for task in decision.task_frames] == ["refund", "purchase"]
    assert decision.task_frames[1].target_step_id == "collect_user_name"


def test_router_keeps_general_subtask_with_active_scene(monkeypatch):
    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_json(self, system_prompt, payload):  # noqa: ANN001
        assert "general_intent" in payload["_agent_stage"]["instructions"]
        return {
            "decision": "continue_active",
            "target_skill_id": "purchase",
            "confidence": 0.96,
            "user_intent": "Buy A1 and check the weather in Beijing",
            "general_intent": "Ask for the current weather in Beijing",
            "reason": "Continue the purchase and use a general skill for the weather lookup.",
            "slot_hints": {"product_id": "A1"},
        }

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_json", fake_generate_json)

    decision = Router().decide(
        "I want to buy A1 and check the weather in Beijing.",
        ChatSession(
            id="session_test",
            tenant_id="tenant_demo",
            active_skill_id="purchase",
            active_step_id="collect_user_name",
        ),
        [_purchase_skill()],
        model_config=None,  # type: ignore[arg-type]
    )

    assert decision.decision == "continue_active"
    assert decision.target_skill_id == "purchase"
    assert decision.general_intent == "Ask for the current weather in Beijing"
    assert decision.slot_hints == {"product_id": "A1"}


def test_router_converts_legacy_create_pending_tasks_to_current_turn_frames(monkeypatch):
    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_json(self, system_prompt, payload):  # noqa: ANN001
        assert "No separate scheduler will reorder the list" in payload["_agent_stage"]["instructions"]
        return {
            "decision": "create_pending",
            "confidence": 0.95,
            "user_intent": "Buy A3 first, then A1",
            "pending_tasks": [
                {
                    "task_id": "task_purchase_a3",
                    "target_skill_id": "purchase",
                    "user_intent": "Purchase A3",
                    "slot_hints": {"product_id": "A3"},
                },
                {
                    "task_id": "task_purchase_a1",
                    "target_skill_id": "purchase",
                    "user_intent": "Purchase A1",
                    "slot_hints": {"product_id": "A1"},
                },
            ],
        }

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_json", fake_generate_json)

    decision = Router().decide(
        "Buy A3 first, then A1.",
        ChatSession(id="session_test", tenant_id="tenant_demo"),
        [_purchase_skill()],
        model_config=None,  # type: ignore[arg-type]
    )

    assert decision.decision == "start_new_task"
    assert decision.selected_task_id == "task_purchase_a3"
    assert decision.target_skill_id == "purchase"
    assert decision.slot_hints == {"product_id": "A3"}
    assert decision.pending_tasks == []
    assert [task.task_id for task in decision.task_frames] == [
        "task_purchase_a3",
        "task_purchase_a1",
    ]


def test_router_rejects_noncanonical_answer_alias(monkeypatch):
    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_json(self, system_prompt, payload):  # noqa: ANN001
        return {
            "decision": "answer",
            "confidence": 0.8,
            "user_intent": "Just talking to you",
            "reason": "The user is greeting the assistant.",
        }

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_json", fake_generate_json)

    with pytest.raises(LLMError, match="invalid JSON schema"):
        Router().decide(
            "Hello",
            ChatSession(id="session_test", tenant_id="tenant_demo"),
            [_purchase_skill()],
            model_config=None,  # type: ignore[arg-type]
        )


def test_router_rejects_unknown_decision_instead_of_guessing_intent(monkeypatch):
    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_json(self, system_prompt, payload):  # noqa: ANN001
        return {
            "decision": "respond_to_user",
            "confidence": 0.2,
            "user_intent": "Unknown",
        }

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_json", fake_generate_json)

    with pytest.raises(LLMError, match="invalid JSON schema"):
        Router().decide(
            "Hello",
            ChatSession(id="session_test", tenant_id="tenant_demo"),
            [_purchase_skill()],
            model_config=None,  # type: ignore[arg-type]
        )


def test_router_removes_hallucinated_target_skill_from_non_matching_flow(monkeypatch):
    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_json(self, system_prompt, payload):  # noqa: ANN001
        assert "Never invent a workflow" in payload["_agent_stage"]["instructions"]
        return {
            "decision": "clarify",
            "target_skill_id": "skill_weather_query",
            "target_step_id": "step_query_weather",
            "confidence": 0.85,
            "user_intent": "Check the weather in North Park",
            "reason": "The model wrongly assumes that there is a weather flow.",
        }

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_json", fake_generate_json)

    decision = Router().decide(
        "What’s the weather like in North Park?",
        ChatSession(id="session_test", tenant_id="tenant_demo"),
        [_purchase_skill()],
        model_config=None,  # type: ignore[arg-type]
    )

    assert decision.decision == "clarify"
    assert decision.target_skill_id is None
    assert decision.target_step_id is None


def test_router_strips_generated_message_content_slots(monkeypatch):
    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_json(self, system_prompt, payload):  # noqa: ANN001
        assert "Never include message_content" in payload["_agent_stage"]["instructions"]
        return {
            "decision": "continue_active",
            "target_skill_id": "purchase",
            "target_step_id": "collect_user_name",
            "confidence": 0.91,
            "user_intent": "Purchase A1",
            "slot_hints": {"message_content": "The entire input after the model has been modified", "product_id": "A1"},
            "pending_tasks": [
                {
                    "decision": "start_new_task",
                    "target_skill_id": "purchase",
                    "target_step_id": "collect_user_name",
                    "slot_hints": {"message_content": "Follow-up rewrite", "quantity": 1},
                }
            ],
            "created_tasks": [
                {
                    "decision": "start_new_task",
                    "target_skill_id": "purchase",
                    "target_step_id": "collect_user_name",
                    "slot_hints": {"message_content": "Hello", "user_name": "hm"},
                }
            ],
            "task_updates": [
                {
                    "task_id": "task_purchase_a3",
                    "slot_hints": {"message_content": "Update Task Rewrite", "product_id": "A3"},
                }
            ],
        }

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_json", fake_generate_json)

    decision = Router().decide(
        "I’ll buy A1.",
        ChatSession(id="session_test", tenant_id="tenant_demo", active_skill_id="purchase"),
        [_purchase_skill()],
        model_config=None,  # type: ignore[arg-type]
    )

    assert decision.slot_hints == {"product_id": "A1"}
    assert decision.pending_tasks[0].slot_hints == {"quantity": 1}
    assert decision.created_tasks == []
    assert decision.task_frames[0].slot_hints == {"product_id": "A1", "user_name": "hm"}
    assert decision.task_updates[0].slot_hints == {"product_id": "A3"}


def _purchase_skill() -> Skill:
    return Skill(
        tenant_id="tenant_demo",
        skill_id="purchase",
        name="Purchase flow",
        description="Help customers buy products.",
        status="published",
        content_json={
            "business_domain": "commerce",
            "trigger_intents": ["Purchase", "Place an order"],
            "required_info": ["user_name", "product_id", "quantity"],
            "nodes": [
                {
                    "node_id": "collect_user_name",
                    "type": "collect_info",
                    "name": "Collect order details",
                    "instruction": "Ask for the customer’s name, product and quantity.",
                    "expected_user_info": ["user_name", "product_id", "quantity"],
                    "allowed_actions": ["ask_user", "continue_flow"],
                }
            ],
            "edges": [],
            "start_node_id": "collect_user_name",
            "terminal_node_ids": ["collect_user_name"],
        },
    )


def _price_compare_skill() -> Skill:
    return Skill(
        tenant_id="tenant_demo",
        skill_id="price_compare",
        name="Price comparison",
        description="Compare the prices of two products.",
        status="published",
        content_json={
            "business_domain": "commerce",
            "trigger_intents": ["The price", "Price Comparison"],
            "required_info": ["product_name_1", "product_name_2"],
            "nodes": [
                {
                    "node_id": "collect_products",
                    "type": "collect_info",
                    "name": "Collect product names",
                    "instruction": "Collect the names of both products.",
                    "expected_user_info": ["product_name_1", "product_name_2"],
                    "allowed_actions": ["ask_user", "continue_flow"],
                }
            ],
            "edges": [],
            "start_node_id": "collect_products",
            "terminal_node_ids": ["collect_products"],
        },
    )


def _refund_skill() -> Skill:
    return Skill(
        tenant_id="tenant_demo",
        skill_id="refund",
        name="Returns and refunds",
        description="Processing of refunds.",
        status="published",
        content_json={
            "business_domain": "after_sales",
            "trigger_intents": ["Refund", "Refund"],
            "required_info": ["order_id"],
            "nodes": [
                {
                    "node_id": "confirm_refund_order",
                    "type": "collect_info",
                    "name": "Confirm after-sale orders",
                    "instruction": "Continue after confirmation of the order.",
                    "expected_user_info": ["order_confirmed"],
                    "allowed_actions": ["ask_user", "continue_flow"],
                }
            ],
            "edges": [],
            "start_node_id": "confirm_refund_order",
            "terminal_node_ids": ["confirm_refund_order"],
        },
    )
