from app.core.skill_runtime import SkillRuntime
from app.db.models import ChatSession
from app.session.session_schema import PendingTask, RouterDecision


def test_start_new_task_replaces_active_context_without_implicit_stack():
    session = ChatSession(
        id="session_test",
        tenant_id="tenant_demo",
        active_skill_id="repair_ticket",
        active_step_id="collect_repair_info",
        slots_json={"asset_id": "EQ-9"},
    )
    runtime = SkillRuntime()

    runtime.apply_decision(
        session,
        RouterDecision(
            decision="start_new_task",
            target_skill_id="visitor_badge",
            target_step_id="collect_visit_info",
        ),
    )

    assert session.active_skill_id == "visitor_badge"
    assert session.active_step_id == "collect_visit_info"
    assert session.slots_json == {}
    assert session.skill_stack_json == []


def test_complete_task_discards_obsolete_suspended_skill_state():
    session = ChatSession(
        id="session_test",
        tenant_id="tenant_demo",
        active_skill_id="repair_ticket",
        active_step_id="collect_repair_info",
        skill_stack_json=[
            {
                "skill_id": "visitor_badge",
                "step_id": "collect_visit_info",
                "slots": {"visitor_name": "hm"},
            }
        ],
    )
    runtime = SkillRuntime()

    runtime.apply_decision(session, RouterDecision(decision="complete_task"))

    assert session.active_skill_id is None
    assert session.active_step_id is None
    assert session.slots_json == {}
    assert session.skill_stack_json == []


def test_start_new_task_discards_obsolete_skill_stack_frames():
    session = ChatSession(
        id="session_test",
        tenant_id="tenant_demo",
        active_skill_id="repair_ticket",
        active_step_id="collect_repair_info",
        skill_stack_json=[
            {
                "skill_id": "visitor_badge",
                "step_id": "collect_visit_info",
                "slots": {"visitor_name": "hm"},
            },
            {
                "skill_id": "repair_ticket",
                "step_id": "collect_repair_info",
                "slots": {"asset_id": "EQ-9"},
            },
        ],
    )
    runtime = SkillRuntime()

    runtime.apply_decision(
        session,
        RouterDecision(
            decision="start_new_task",
            target_skill_id="repair_ticket",
            target_step_id="collect_repair_info",
        ),
    )

    assert session.active_skill_id == "repair_ticket"
    assert session.active_step_id == "collect_repair_info"
    assert session.slots_json == {}
    assert session.skill_stack_json == []


def test_answer_only_preserves_active_task_without_creating_hidden_frames():
    session = ChatSession(
        id="session_test",
        tenant_id="tenant_demo",
        active_skill_id="repair_ticket",
        active_step_id="collect_repair_info",
    )
    runtime = SkillRuntime()

    runtime.apply_decision(
        session,
        RouterDecision(
            decision="answer_only",
        ),
    )
    assert session.active_skill_id == "repair_ticket"
    assert session.active_step_id == "collect_repair_info"
    assert session.resume_after_answer_json is None
    assert session.skill_stack_json == []


def test_answer_only_does_not_switch_to_another_skill():
    session = ChatSession(
        id="session_test",
        tenant_id="tenant_demo",
        active_skill_id="purchase",
        active_step_id="collect_user_name",
        slots_json={"product_id": "A1"},
        summary="Latest reply: Name and number, please",
        last_agent_question="Name and number, please?",
    )
    runtime = SkillRuntime()

    runtime.apply_decision(
        session,
        RouterDecision(
            decision="answer_only",
            target_skill_id="price_compare",
            target_step_id="collect_products",
        ),
    )

    assert session.active_skill_id == "purchase"
    assert session.active_step_id == "collect_user_name"
    assert session.slots_json == {"product_id": "A1"}
    assert session.skill_stack_json == []
    assert session.resume_after_answer_json is None


def test_pending_tasks_are_queued_and_selected_explicitly_without_using_skill_stack():
    session = ChatSession(
        id="session_test",
        tenant_id="tenant_demo",
        active_skill_id="refund",
        active_step_id="confirm_refund_order",
    )
    runtime = SkillRuntime()

    runtime.apply_decision(
        session,
        RouterDecision(
            decision="continue_active",
            target_skill_id="refund",
            target_step_id="confirm_refund_order",
            pending_tasks=[
                {
                    "decision": "start_new_task",
                    "target_skill_id": "purchase",
                    "target_step_id": "collect_user_name",
                    "user_intent": "Purchase upon refund A3",
                    "source_message": "Request leave, then buy one A3.",
                    "slot_hints": {"product_id": "A3"},
                }
            ],
        ),
    )

    assert session.active_skill_id == "refund"
    assert session.skill_stack_json == []
    assert session.pending_tasks_json[0]["target_skill_id"] == "purchase"

    task_id = session.pending_tasks_json[0]["task_id"]
    runtime.apply_decision(
        session,
        RouterDecision(
            decision="switch_to_pending",
            selected_task_id=task_id,
            target_skill_id="purchase",
            target_step_id="collect_user_name",
        ),
    )

    assert session.active_skill_id == "purchase"
    assert session.slots_json == {"product_id": "A3"}
    assert session.pending_tasks_json == []


def test_continue_active_does_not_regress_existing_step_from_router_hint():
    session = ChatSession(
        id="session_test",
        tenant_id="tenant_demo",
        active_skill_id="meeting_room_book",
        active_step_id="confirm_booking",
        slots_json={"date": "2026-07-22", "employee_id": "123456"},
    )
    runtime = SkillRuntime()

    runtime.apply_decision(
        session,
        RouterDecision(
            decision="continue_active",
            target_skill_id="meeting_room_book",
            target_step_id="collect_info",
            user_intent="Confirming room reservations",
        ),
    )

    assert session.active_skill_id == "meeting_room_book"
    assert session.active_step_id == "confirm_booking"
    assert session.slots_json == {"date": "2026-07-22", "employee_id": "123456"}


def test_start_new_task_clears_previous_awaiting_input():
    session = ChatSession(
        id="session_test",
        tenant_id="tenant_demo",
        active_skill_id="meeting_room_book",
        active_step_id="confirm_booking",
        awaiting_input_json={
            "skill_id": "meeting_room_book",
            "step_id": "confirm_booking",
            "expected_fields": ["confirmation"],
            "question_summary": "Please confirm your reservation",
        },
        last_agent_question="Please confirm your reservation",
    )

    SkillRuntime().apply_decision(
        session,
        RouterDecision(
            decision="start_new_task",
            target_skill_id="purchase",
            target_step_id="collect_product",
        ),
    )

    assert session.active_skill_id == "purchase"
    assert session.active_step_id == "collect_product"
    assert session.awaiting_input_json is None
    assert session.last_agent_question is None


def test_runtime_never_persists_router_generated_message_content_slots():
    session = ChatSession(
        id="session_test",
        tenant_id="tenant_demo",
        active_skill_id="refund",
        active_step_id="confirm_refund_order",
        slots_json={"message_content": "Old model rewriting", "order_id": "ORDER-1"},
        pending_tasks_json=[
            {
                "task_id": "task_purchase_a1",
                "decision": "start_new_task",
                "target_skill_id": "purchase",
                "target_step_id": "collect_user_name",
                "slot_hints": {"message_content": "pending Rewrite", "product_id": "A1"},
            }
        ],
        skill_stack_json=[
            {
                "task_id": "task_purchase_a3",
                "skill_id": "purchase",
                "step_id": "collect_user_name",
                "slots": {"message_content": "stack Rewrite", "product_id": "A3"},
            }
        ],
    )
    runtime = SkillRuntime()

    runtime.apply_decision(
        session,
        RouterDecision(
            decision="switch_to_pending",
            selected_task_id="task_purchase_a1",
            target_skill_id="purchase",
            target_step_id="collect_user_name",
            slot_hints={"message_content": "Current Round Rewrite", "quantity": 1},
        ),
    )

    assert session.active_skill_id == "purchase"
    assert session.slots_json == {"product_id": "A1", "quantity": 1}
    assert session.skill_stack_json == []


def test_runtime_ignores_message_content_only_task_update():
    session = ChatSession(
        id="session_test",
        tenant_id="tenant_demo",
        pending_tasks_json=[
            {
                "task_id": "task_purchase_a1",
                "target_skill_id": "purchase",
                "target_step_id": "collect_user_name",
                "slots": {"product_id": "A1"},
            }
        ],
    )
    runtime = SkillRuntime()

    runtime.apply_decision(
        session,
        RouterDecision(
            decision="update_pending",
            task_updates=[
                {
                    "task_id": "task_purchase_a1",
                    "slot_hints": {"message_content": "Do not overwrite an existing task slot"},
                }
            ],
        ),
    )

    assert session.pending_tasks_json[0]["slots"] == {"product_id": "A1"}


def test_pending_task_is_not_claimed_without_selected_task_id():
    session = ChatSession(
        id="session_test",
        tenant_id="tenant_demo",
        active_skill_id="purchase",
        active_step_id="confirm_purchase",
        slots_json={"product_id": "A1", "quantity": 1},
        pending_tasks_json=[
            {
                "decision": "start_new_task",
                "target_skill_id": "purchase",
                "target_step_id": "collect_user_name",
                "user_intent": "Purchase upon refund A1",
                "source_message": "I’ll buy A1 once we finish.",
                "slot_hints": {"user_name": "hm", "product_id": "A1"},
            }
        ],
    )
    runtime = SkillRuntime()

    runtime.apply_decision(
        session,
        RouterDecision(
            decision="continue_active",
            target_skill_id="purchase",
            target_step_id="confirm_purchase",
            slot_hints={"purchase_confirmed": True},
        ),
    )

    assert len(session.pending_tasks_json) == 1
    assert session.slots_json == {
        "product_id": "A1",
        "quantity": 1,
        "purchase_confirmed": True,
    }


def test_semantic_duplicate_pending_task_is_merged_on_append():
    session = ChatSession(
        id="session_test",
        tenant_id="tenant_demo",
        pending_tasks_json=[
            {
                "task_id": "pending_refund_001",
                "status": "pending",
                "target_skill_id": "after_sales_refund",
                "target_step_id": "confirm_refund_order",
                "slot_hints": {"order_id": "ORDER-1", "refund_type": "Refund"},
            }
        ],
    )
    runtime = SkillRuntime()

    runtime.apply_decision(
        session,
        RouterDecision(
            decision="create_pending",
            pending_tasks=[
                PendingTask(
                    task_id="preserved_refund_001",
                    target_skill_id="after_sales_refund",
                    target_step_id="collect_order_info",
                    user_intent="Continue with current refunds",
                    slot_hints={
                        "order_id": "ORDER-1",
                        "refund_type": "Refund",
                        "refund_reason": "I don’t need it",
                    },
                ),
                PendingTask(
                    task_id="purchase_a3_001",
                    target_skill_id="purchase",
                    target_step_id="collect_user_name",
                    user_intent="Purchases after refund A3",
                    slot_hints={"product_id": "A3", "quantity": 1},
                ),
            ],
        ),
    )

    assert [frame["task_id"] for frame in session.pending_tasks_json] == [
        "pending_refund_001",
        "purchase_a3_001",
    ]
    refund_frame = session.pending_tasks_json[0]
    assert refund_frame["target_step_id"] == "collect_order_info"
    assert refund_frame["slot_hints"] == {
        "order_id": "ORDER-1",
        "refund_type": "Refund",
        "refund_reason": "I don’t need it",
    }


def test_complete_current_skill_drops_equivalent_pending_frames():
    session = ChatSession(
        id="session_test",
        tenant_id="tenant_demo",
        active_skill_id="after_sales_refund",
        active_step_id="collect_refund_reason",
        slots_json={
            "order_id": "ORDER-1",
            "refund_type": "Refund",
            "order_confirmed": True,
            "refund_reason": "I don’t need it",
        },
        awaiting_input_json={"task_id": "pending_refund_001"},
        pending_tasks_json=[
            {
                "task_id": "preserved_refund_001",
                "status": "pending",
                "target_skill_id": "after_sales_refund",
                "target_step_id": "collect_order_info",
                "slot_hints": {"order_id": "ORDER-1", "refund_type": "Refund"},
            },
            {
                "task_id": "purchase_a3_001",
                "status": "pending",
                "target_skill_id": "purchase",
                "target_step_id": "collect_user_name",
                "slot_hints": {"product_id": "A3", "quantity": 1},
            },
        ],
    )
    runtime = SkillRuntime()

    runtime.complete_current_skill(session)

    assert session.active_skill_id is None
    assert session.slots_json == {}
    assert [frame["task_id"] for frame in session.pending_tasks_json] == ["purchase_a3_001"]


def test_selected_pending_task_switch_does_not_suspend_completed_current_skill():
    session = ChatSession(
        id="session_test",
        tenant_id="tenant_demo",
        active_skill_id="refund",
        active_step_id="final_reply",
        slots_json={"order_id": "ORDER-1", "refund_reason": "It’s expensive"},
        pending_tasks_json=[
            {
                "task_id": "task_purchase_a1",
                "decision": "start_new_task",
                "target_skill_id": "purchase",
                "target_step_id": "collect_user_name",
                "user_intent": "Purchase upon refund A1",
                "source_message": "I’ll buy A1 once we finish.",
                "slot_hints": {"product_id": "A1"},
            }
        ],
    )
    runtime = SkillRuntime()

    runtime.apply_decision(
        session,
        RouterDecision(
            decision="switch_to_pending",
            selected_task_id="task_purchase_a1",
            target_skill_id="purchase",
            target_step_id="collect_user_name",
            slot_hints={"quantity": 1},
        ),
    )

    assert session.active_skill_id == "purchase"
    assert session.active_step_id == "collect_user_name"
    assert session.slots_json == {"product_id": "A1", "quantity": 1}
    assert session.skill_stack_json == []
    assert session.pending_tasks_json == []


def test_ambiguous_same_skill_pending_tasks_are_not_claimed_by_target_only():
    session = ChatSession(
        id="session_test",
        tenant_id="tenant_demo",
        active_skill_id="refund",
        active_step_id="final_reply",
        pending_tasks_json=[
            {
                "decision": "start_new_task",
                "target_skill_id": "purchase",
                "target_step_id": "collect_user_name",
                "slot_hints": {"product_id": "A1"},
            },
            {
                "decision": "start_new_task",
                "target_skill_id": "purchase",
                "target_step_id": "collect_user_name",
                "slot_hints": {"product_id": "A3"},
            },
        ],
    )
    runtime = SkillRuntime()

    runtime.apply_decision(
        session,
        RouterDecision(
            decision="start_new_task",
            target_skill_id="purchase",
            target_step_id="collect_user_name",
            slot_hints={"quantity": 1},
        ),
    )

    assert len(session.pending_tasks_json) == 2
    assert session.skill_stack_json == []


def test_continue_active_can_reattach_missing_active_skill():
    session = ChatSession(
        id="session_test",
        tenant_id="tenant_demo",
        active_skill_id=None,
        active_step_id="confirm_purchase",
    )
    runtime = SkillRuntime()

    runtime.apply_decision(
        session,
        RouterDecision(
            decision="continue_active",
            target_skill_id="skill_purchase_001",
            target_step_id="confirm_purchase",
            slot_hints={"product_id": "A3"},
        ),
    )

    assert session.active_skill_id == "skill_purchase_001"
    assert session.active_step_id == "confirm_purchase"
    assert session.slots_json == {"product_id": "A3"}
