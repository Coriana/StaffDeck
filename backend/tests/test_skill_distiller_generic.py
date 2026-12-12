import json

from app.skills.skill_distiller import SkillDistiller
from app.skills.skill_schema import SkillDistillRequest


def _normalize(raw: dict, request: SkillDistillRequest):
    return SkillDistiller()._normalize_response(_graph_raw(raw), request)  # noqa: SLF001


def _graph_raw(raw: dict) -> dict:
    converted = dict(raw)
    draft = converted.get("draft_skill") if isinstance(converted.get("draft_skill"), dict) else None
    if draft is None:
        return converted
    draft = dict(draft)
    legacy_steps = draft.pop("steps", None)
    if isinstance(legacy_steps, list):
        nodes = []
        for index, step in enumerate(legacy_steps):
            if not isinstance(step, dict):
                continue
            node_id = str(step.get("step_id") or step.get("node_id") or f"node_{index + 1}")
            actions = [str(action) for action in step.get("allowed_actions", [])]
            nodes.append(
                {
                    "node_id": node_id,
                    "type": "tool_call" if any(action.startswith("call_tool:") for action in actions) else "collect_info",
                    "name": step.get("name") or node_id,
                    "instruction": step.get("instruction") or "",
                    "expected_user_info": step.get("expected_user_info") or [],
                    "allowed_actions": actions,
                }
            )
        draft["nodes"] = nodes
        draft["edges"] = [
            {
                "source_node_id": nodes[index]["node_id"],
                "next_node_id": nodes[index + 1]["node_id"],
                "priority": index,
                "label": "Continue",
            }
            for index in range(len(nodes) - 1)
        ]
        if nodes:
            draft["start_node_id"] = nodes[0]["node_id"]
            draft["terminal_node_ids"] = [nodes[-1]["node_id"]]
    converted["draft_skill"] = draft
    return converted


def test_fallback_card_is_not_domain_hardcoded_for_commerce_text() -> None:
    request = SkillDistillRequest(
        tenant_id="tenant_demo",
        title="Buy a product",
        raw_content="Collect the user’s name, check product availability, generate an order number, report the result",
        available_tools=[
            {"name": "product.purchase", "input_schema": {"required": ["product_id"]}, "requires_confirmation": True},
            {"name": "order.add", "input_schema": {"required": ["product_id"]}, "requires_confirmation": True},
        ],
    )

    card = SkillDistiller()._fallback_card(request)  # noqa: SLF001

    assert card.skill_id != "purchase_product"
    assert card.required_info == []
    assert all("operation_confirmed" not in node.expected_user_info for node in card.nodes)
    assert all(
        not any(action.startswith("call_tool:") for action in node.allowed_actions)
        for node in card.nodes
    )


def test_model_input_uses_plain_text_and_compacts_available_tools() -> None:
    request = SkillDistillRequest(
        tenant_id="tenant_demo",
        title="New SOP",
        raw_content="Collect the reason and amount for a travel expense claim, then submit it for approval.",
        available_tools=[
            {
                "id": "tool_internal_id",
                "name": "expense.submit",
                "display_name": "Submit a claim",
                "description": "Submit a travel expense claim.",
                "method": "POST",
                "url": "http://localhost:5173/api/mock/expense/submit",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "reason": {"type": "string", "description": "Reason for reimbursement"},
                        "amount": {"type": "number", "description": "Claim amount"},
                    },
                    "required": ["reason", "amount"],
                },
                "output_schema": {
                    "type": "object",
                    "properties": {"request_id": {"type": "string"}},
                },
            }
        ],
    )
    distiller = SkillDistiller()

    payload = distiller._payload(request)  # noqa: SLF001
    model_input = distiller._model_input(request, payload)  # noqa: SLF001

    projected_tool = payload["available_tools"][0]
    assert set(projected_tool) == {
        "id",
        "name",
        "display_name",
        "description",
        "input_schema",
    }
    assert "output_schema" not in json.dumps(payload, ensure_ascii=False)
    assert "ID=tool_internal_id" in model_input
    assert "localhost:5173" not in model_input
    assert model_input.startswith("SOP title: New SOP\nOriginal workflow:")
    assert "expense.submit (Submit a claim)" in model_input
    assert "reason (string, required)" in model_input
    assert not model_input.lstrip().startswith("{")


def test_distill_preserves_and_resolves_capability_references() -> None:
    request = SkillDistillRequest(
        tenant_id="tenant_demo",
        title="Daily science news spreadsheet",
        raw_content="Retrieve the daily science news, summarize it and save it to Excel.",
        available_tools=[
            {
                "id": "tool_news",
                "name": "news.fetch",
                "display_name": "Access to science and technology news",
                "description": "Get the technology news of the day.",
            },
            {
                "id": "tool_excel",
                "name": "excel.write",
                "display_name": "Excel Writing",
                "description": "Write structured data Excel.",
            },
        ],
        available_general_skills=[
            {
                "id": "genskill_news",
                "slug": "news-summary",
                "name": "Science and technology news organization",
                "description": "Sift and organize science news.",
            }
        ],
        available_knowledge_bases=[
            {
                "id": "kb_news_rules",
                "name": "Press screening norms",
                "description": "Criteria for the screening of science and technology news.",
            }
        ],
    )
    raw = {
        "draft_skill": {
            "skill_id": "daily_tech_news_excel",
            "name": "Daily science news spreadsheet",
            "nodes": [
                {
                    "node_id": "collect_news",
                    "type": "tool_call",
                    "name": "Get and sort the news",
                    "instruction": "Access to and regularization of scientific and technological news.",
                    "allowed_actions": ["call_tool:news.fetch"],
                    "capability_refs": {
                        "general_skill_ids": ["general_skill.news-summary"],
                        "required_general_skill_ids": ["genskill_news"],
                        "tool_ids": ["news.fetch"],
                        "required_tool_ids": ["tool_news"],
                        "knowledge_base_ids": ["Press screening norms"],
                    },
                },
                {
                    "node_id": "write_excel",
                    "type": "tool_call",
                    "name": "Writing Excel",
                    "instruction": "Write the results of the cleanup Excel.",
                    "allowed_actions": ["call_tool:excel.write"],
                    "capability_refs": {},
                },
            ],
            "edges": [
                {
                    "source_node_id": "collect_news",
                    "next_node_id": "write_excel",
                    "priority": 0,
                }
            ],
            "start_node_id": "collect_news",
            "terminal_node_ids": ["write_excel"],
        }
    }

    response = SkillDistiller()._normalize_response(raw, request)  # noqa: SLF001

    collect_refs = response.draft_skill.nodes[0].capability_refs
    assert collect_refs.general_skill_ids == ["genskill_news"]
    assert collect_refs.required_general_skill_ids == ["genskill_news"]
    assert collect_refs.tool_ids == ["tool_news"]
    assert collect_refs.required_tool_ids == ["tool_news"]
    assert collect_refs.knowledge_base_ids == ["kb_news_rules"]
    assert response.draft_skill.nodes[1].capability_refs.tool_ids == ["tool_excel"]
    assert not any("capabilities unavailable to this employee" in warning for warning in response.warnings)

    model_input = SkillDistiller()._model_input(request)  # noqa: SLF001
    assert "ID=tool_news" in model_input
    assert "ID=tool_excel" in model_input
    assert "ID=genskill_news" in model_input
    assert "ID=kb_news_rules" in model_input


def test_distill_infers_explicit_catalog_capabilities_when_model_omits_refs() -> None:
    request = SkillDistillRequest(
        tenant_id="tenant_demo",
        title="Request Proof of Employment",
        raw_content=(
            "You must use Generate Employment Letters. First search the Staff certification standard knowledge base. "
            "Then you have to call hr.cert_issue to issue the letter."
        ),
        available_tools=[
            {
                "id": "tool_cert_issue",
                "name": "hr.cert_issue",
                "display_name": "Issue Employment or Income Letter",
            }
        ],
        available_general_skills=[
            {
                "id": "genskill_proof",
                "slug": "document-generation-for-proofs",
                "name": "Generate Employment Letters",
            }
        ],
        available_knowledge_bases=[
            {
                "id": "kb_proof_rules",
                "name": "Staff certification standard knowledge base",
            }
        ],
    )
    raw = {
        "draft_skill": {
            "skill_id": "employee_cert_issue",
            "name": "Request Proof of Employment",
            "nodes": [
                {
                    "node_id": "search_rules",
                    "type": "knowledge_search",
                    "name": "Find letter requirements",
                    "instruction": "Check the rules and gather the required fields.",
                    "allowed_actions": ["continue_flow"],
                },
                {
                    "node_id": "issue_cert",
                    "type": "tool_call",
                    "name": "Issue the letter with hr.cert_issue",
                    "instruction": "Call tool to officially issue a certificate.",
                    "allowed_actions": ["call_tool:hr.cert_issue"],
                },
            ],
            "edges": [
                {
                    "source_node_id": "search_rules",
                    "next_node_id": "issue_cert",
                }
            ],
            "start_node_id": "search_rules",
            "terminal_node_ids": ["issue_cert"],
        }
    }

    response = SkillDistiller()._normalize_response(raw, request)  # noqa: SLF001

    search_refs = response.draft_skill.nodes[0].capability_refs
    issue_refs = response.draft_skill.nodes[1].capability_refs
    assert search_refs.knowledge_base_ids == ["kb_proof_rules"]
    assert issue_refs.general_skill_ids == ["genskill_proof"]
    assert issue_refs.required_general_skill_ids == ["genskill_proof"]
    assert issue_refs.tool_ids == ["tool_cert_issue"]
    assert issue_refs.required_tool_ids == ["tool_cert_issue"]


def test_slot_policy_targets_model_generated_fields() -> None:
    request = SkillDistillRequest(
        tenant_id="tenant_demo",
        title="Equipment for repair",
        raw_content="Collect the equipment ID and issue description, then create a repair ticket.",
    )
    raw = {
        "draft_skill": {
            "skill_id": "repair_ticket",
            "name": "Equipment for repair",
            "required_info": ["asset_id"],
            "steps": [
                {
                    "step_id": "collect_repair_info",
                    "name": "Collecting information for review",
                    "instruction": "Extract the equipment ID and issue description together.",
                    "expected_user_info": ["asset_id", "issue_desc"],
                    "allowed_actions": ["ask_user", "continue_flow"],
                }
            ],
        }
    }

    response = _normalize(raw, request)

    assert response.draft_skill.slot_filling_policy["target_info"] == ["asset_id", "issue_desc"]


def test_normalize_response_does_not_infer_tool_or_confirmation_from_raw_words() -> None:
    request = SkillDistillRequest(
        tenant_id="tenant_demo",
        title="Refund processing",
        raw_content="Get the order number, process the refund and report the result",
        available_tools=[
            {
                "name": "order.query",
                "input_schema": {"required": ["order_id"]},
            }
        ],
    )
    raw = {
        "draft_skill": {
            "skill_id": "refund",
            "name": "Refund processing",
            "required_info": ["order_id"],
            "steps": [
                {
                    "step_id": "collect_order",
                    "name": "Collecting orders",
                    "instruction": "Collect order numbers.",
                    "expected_user_info": ["order_id"],
                    "allowed_actions": ["ask_user", "continue_flow"],
                }
            ],
            "response_rules": [],
        }
    }

    response = _normalize(raw, request)
    nodes = response.draft_skill.nodes

    assert all(
        not any(action.startswith("call_tool:") for action in node.allowed_actions)
        for node in nodes
    )
    assert all("operation_confirmed" not in node.expected_user_info for node in nodes)
    assert "answer_user" in nodes[-1].allowed_actions
    assert any("Never end with" in rule and "Please wait" in rule for rule in response.draft_skill.response_rules)
    assert any("Adapt the workflow" in rule for rule in response.draft_skill.response_rules)
    assert not any("confirm the target, scope and action" in rule for rule in response.draft_skill.response_rules)
    assert all("Treat this step as a goal" in node.instruction for node in nodes)


def test_normalize_response_preserves_model_declared_tool_and_confirmation() -> None:
    request = SkillDistillRequest(
        tenant_id="tenant_demo",
        title="Refund processing",
        raw_content="Get the order number, process the refund and report the result",
        available_tools=[
            {
                "name": "order.query",
                "input_schema": {"required": ["order_id"]},
            }
        ],
    )
    raw = {
        "draft_skill": {
            "skill_id": "refund",
            "name": "Refund processing",
            "required_info": ["order_id"],
            "steps": [
                {
                    "step_id": "collect_order",
                    "name": "Collecting orders",
                    "instruction": "Collect order numbers.",
                    "expected_user_info": ["order_id"],
                    "allowed_actions": ["ask_user", "continue_flow"],
                },
                {
                    "step_id": "confirm_operation",
                    "name": "Confirm Operation",
                    "instruction": "Ask the user to confirm the target, scope and action.",
                    "expected_user_info": ["operation_confirmed"],
                    "allowed_actions": ["ask_user", "continue_flow"],
                },
                {
                    "step_id": "query_order",
                    "name": "Query orders",
                    "instruction": "Call the tool to check the order status.",
                    "expected_user_info": [],
                    "allowed_actions": ["continue_flow", "call_tool:order.query"],
                }
            ],
            "response_rules": [],
        }
    }

    response = _normalize(raw, request)
    nodes = response.draft_skill.nodes

    assert any("call_tool:order.query" in node.allowed_actions for node in nodes)
    confirm_index = next(
        index for index, node in enumerate(nodes) if "operation_confirmed" in node.expected_user_info
    )
    tool_index = next(
        index
        for index, node in enumerate(nodes)
        if any(action.startswith("call_tool:") for action in node.allowed_actions)
    )
    assert confirm_index < tool_index
    assert "operation_confirmed=true" in nodes[tool_index].instruction
    assert "answer_user" in nodes[-1].allowed_actions
    assert any("Never end with" in rule and "Please wait" in rule for rule in response.draft_skill.response_rules)
    assert any("Adapt the workflow" in rule for rule in response.draft_skill.response_rules)
    assert any("confirm the target, scope and action" in rule for rule in response.draft_skill.response_rules)
    assert all("Treat this step as a goal" in node.instruction for node in nodes)


def test_normalize_response_makes_duplicate_step_ids_unique() -> None:
    request = SkillDistillRequest(
        tenant_id="tenant_demo",
        title="Buy a product",
        raw_content="Get the customer name, create an order number, report the result",
    )
    raw = {
        "draft_skill": {
            "skill_id": "purchase",
            "name": "Buy a product",
            "required_info": ["user_name"],
            "steps": [
                {
                    "step_id": "reply_result",
                    "name": "Create an order",
                    "instruction": "Create an order.",
                    "expected_user_info": ["user_name"],
                    "allowed_actions": ["continue_flow"],
                },
                {
                    "step_id": "reply_result",
                    "name": "Order confirmation",
                    "instruction": "Report the order result.",
                    "expected_user_info": [],
                    "allowed_actions": ["answer_user"],
                },
            ],
        }
    }

    response = _normalize(raw, request)
    step_ids = [node.node_id for node in response.draft_skill.nodes]

    assert len(step_ids) == len(set(step_ids))
    assert "reply_result" in step_ids
    assert "reply_result_2" in step_ids
    assert any("node_id" in warning for warning in response.warnings)


def test_normalize_response_turns_steps_into_adaptive_goals() -> None:
    request = SkillDistillRequest(
        tenant_id="tenant_demo",
        title="Information validation",
        raw_content="Collect names and record IDs, check review status, report the result",
    )
    raw = {
        "draft_skill": {
            "skill_id": "document_review",
            "name": "Information validation",
            "required_info": ["user_name", "document_id"],
            "steps": [
                {
                    "step_id": "collect_info",
                    "name": "Collect Information",
                    "instruction": "Ask for the user name and record ID.",
                    "expected_user_info": ["user_name", "document_id"],
                    "allowed_actions": ["ask_user", "continue_flow"],
                },
                {
                    "step_id": "reply_result",
                    "name": "Feedback results",
                    "instruction": "Feedback on audit results.",
                    "expected_user_info": [],
                    "allowed_actions": ["answer_user"],
                },
            ],
            "response_rules": [],
        }
    }

    response = _normalize(raw, request)

    assert response.draft_skill.slot_filling_policy["multi_slot_per_turn"] is True
    assert response.draft_skill.slot_filling_policy["skip_satisfied_steps"] is True
    assert all("Treat this step as a goal" in node.instruction for node in response.draft_skill.nodes)


def test_fallback_card_uses_conservative_adaptive_steps() -> None:
    request = SkillDistillRequest(
        tenant_id="tenant_demo",
        title="Appointments service",
        raw_content="Collect the user name, confirm the party size, book the appointment and report the result",
    )

    card = SkillDistiller()._fallback_card(request)  # noqa: SLF001

    assert card.required_info == []
    assert all(
        not any(action.startswith("call_tool:") for action in node.allowed_actions)
        for node in card.nodes
    )
    assert any("Treat this step as a goal" in node.instruction for node in card.nodes)


def test_normalize_response_removes_unknown_actions_without_default_tool_suggestion() -> None:
    request = SkillDistillRequest(
        tenant_id="tenant_demo",
        title="Commodity prices",
        raw_content="Collect two product names, call product.compare and report the price difference",
        available_tools=[],
    )
    raw = {
        "draft_skill": {
            "skill_id": "compare_products",
            "name": "Commodity prices",
            "required_info": ["product_name_1", "product_name_2"],
            "steps": [
                {
                    "step_id": "compare",
                    "name": "Query value",
                    "instruction": "Call the tool to compare two product prices.",
                    "expected_user_info": ["product_name_1", "product_name_2"],
                    "allowed_actions": ["continue_flow", "call_tool:product.compare"],
                },
                {
                    "step_id": "reply_result",
                    "name": "Feedback results",
                    "instruction": "Report the price comparison.",
                    "expected_user_info": [],
                    "allowed_actions": ["answer_user"],
                },
            ],
            "response_rules": [],
        }
    }

    response = _normalize(raw, request)

    assert all(
        "call_tool:product.compare" not in node.allowed_actions
        for node in response.draft_skill.nodes
    )
    assert response.tool_suggestions == []
    assert any("Removed unconfigured tool product.compare" in warning for warning in response.warnings)


def test_normalize_response_resolves_tool_mentions_as_new_candidates() -> None:
    request = SkillDistillRequest(
        tenant_id="tenant_demo",
        title="Commodity prices",
        raw_content="Ask for two product names. POST /api/mock/product/compare takes two product names and returns pricing.",
        available_tools=[],
    )
    raw = {
        "draft_skill": {
            "skill_id": "compare_products",
            "name": "Commodity prices",
            "required_info": ["product_name_1", "product_name_2"],
            "steps": [
                {
                    "step_id": "compare",
                    "name": "Query value",
                    "instruction": "Call the tool to compare two product prices.",
                    "expected_user_info": ["product_name_1", "product_name_2"],
                    "allowed_actions": ["continue_flow", "call_tool:product.compare"],
                },
                {
                    "step_id": "reply_result",
                    "name": "Feedback results",
                    "instruction": "Report the price comparison.",
                    "expected_user_info": [],
                    "allowed_actions": ["answer_user"],
                },
            ],
            "response_rules": [],
        },
        "tool_mentions": [
            {
                "name": "product.compare",
                "display_name": "Commodity value query",
                "description": "Look up two products by name and return a price comparison.",
                "method": "POST",
                "url": "/api/mock/product/compare",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "product_name_1": {"type": "string"},
                        "product_name_2": {"type": "string"},
                    },
                    "required": ["product_name_1", "product_name_2"],
                },
                "output_schema": {
                    "type": "object",
                    "properties": {"success": {"type": "boolean"}, "data": {"type": "object"}},
                },
                "sample_arguments": {"product_name_1": "A1", "product_name_2": "A3"},
                "source_excerpt": "POST /api/mock/product/compare takes two product names and returns pricing.",
                "reason": "The workflow requires a price lookup, but no matching tool is available.",
            }
        ],
    }

    response = _normalize(raw, request)

    assert "call_tool:product.compare" in response.draft_skill.nodes[0].allowed_actions
    assert [item.name for item in response.tool_suggestions] == ["product.compare"]
    assert response.tool_suggestions[0].resolution_status == "new_candidate"
    assert response.tool_suggestions[0].input_schema["required"] == ["product_name_1", "product_name_2"]
    assert response.tool_suggestions[0].sample_arguments == {"product_name_1": "A1", "product_name_2": "A3"}
    assert response.tool_suggestions[0].source_excerpt == "POST /api/mock/product/compare takes two product names and returns pricing."
    assert not any("Removed unconfigured tool product.compare" in warning and "from allowed_actions" in warning for warning in response.warnings)


def test_normalize_response_resolves_tool_mentions_as_existing_tools() -> None:
    request = SkillDistillRequest(
        tenant_id="tenant_demo",
        title="Commodity prices",
        raw_content="Ask for two product names. POST /api/mock/product/compare takes two product names and returns pricing.",
        available_tools=[
            {
                "id": "tool_1",
                "name": "product.compare",
                "display_name": "Commodity value query",
                "description": "Look up two products by name and return a price comparison.",
                "method": "POST",
                "url": "/api/mock/product/compare",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "product_name_1": {"type": "string"},
                        "product_name_2": {"type": "string"},
                    },
                    "required": ["product_name_1", "product_name_2"],
                },
                "output_schema": {
                    "type": "object",
                    "properties": {"success": {"type": "boolean"}, "data": {"type": "object"}},
                },
            }
        ],
    )
    raw = {
        "draft_skill": {
            "skill_id": "compare_products",
            "name": "Commodity prices",
            "required_info": ["product_name_1", "product_name_2"],
            "steps": [
                {
                    "step_id": "compare",
                    "name": "Query value",
                    "instruction": "Call the tool to compare two product prices.",
                    "expected_user_info": ["product_name_1", "product_name_2"],
                    "allowed_actions": ["continue_flow", "call_tool:product.compare"],
                },
                {
                    "step_id": "reply_result",
                    "name": "Feedback results",
                    "instruction": "Report the price comparison.",
                    "expected_user_info": [],
                    "allowed_actions": ["answer_user"],
                },
            ],
            "response_rules": [],
        },
        "tool_mentions": [
            {
                "name": "product.compare",
                "display_name": "Commodity value query",
                "description": "Look up two products by name and return a price comparison.",
                "method": "POST",
                "url": "/api/mock/product/compare",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "product_name_1": {"type": "string"},
                        "product_name_2": {"type": "string"},
                    },
                    "required": ["product_name_1", "product_name_2"],
                },
                "output_schema": {
                    "type": "object",
                    "properties": {"success": {"type": "boolean"}, "data": {"type": "object"}},
                },
                "sample_arguments": {"product_name_1": "A1", "product_name_2": "A3"},
                "source_excerpt": "POST /api/mock/product/compare takes two product names and returns pricing.",
                "reason": "The original process explicitly refers to the commodity price interface.",
            }
        ],
    }

    response = _normalize(raw, request)

    assert response.tool_suggestions[0].resolution_status == "existing"
    assert response.tool_suggestions[0].matched_tool_name == "product.compare"
    assert response.tool_suggestions[0].matched_tool_id == "tool_1"
    assert response.tool_suggestions[0].url == "/api/mock/product/compare"
    assert "call_tool:product.compare" in response.draft_skill.nodes[0].allowed_actions


def test_normalize_response_drops_tool_suggestion_when_url_not_in_source() -> None:
    request = SkillDistillRequest(
        tenant_id="tenant_demo",
        title="Restore missing membership benefits",
        raw_content="Check for missing membership benefits, restore them and report the outcome, if necessary.",
        available_tools=[],
    )
    raw = {
        "draft_skill": {
            "skill_id": "member_benefit",
            "name": "Restore missing membership benefits",
            "required_info": ["user_id", "order_id"],
            "steps": [
                {
                    "step_id": "issue_benefit",
                    "name": "Compensatory rights",
                    "instruction": "Supplementary membership rights.",
                    "expected_user_info": ["user_id", "order_id"],
                    "allowed_actions": ["call_tool:member.issue_benefit"],
                },
                {
                    "step_id": "reply_result",
                    "name": "Feedback results",
                    "instruction": "Results of feedback processing.",
                    "expected_user_info": [],
                    "allowed_actions": ["answer_user"],
                },
            ],
            "response_rules": [],
        },
        "tool_mentions": [
            {
                "name": "member.issue_benefit",
                "display_name": "Supplementary membership rights",
                "description": "Supplementary membership rights.",
                "method": "POST",
                "url": "/api/member/issue-benefit",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "user_id": {"type": "string"},
                        "order_id": {"type": "string"},
                    },
                    "required": ["user_id", "order_id"],
                },
                "output_schema": {
                    "type": "object",
                    "properties": {"success": {"type": "boolean"}},
                },
                "sample_arguments": {"user_id": "user_demo", "order_id": "A12345"},
                "source_excerpt": "Supplementary membership rights.",
                "reason": "The document describes the right-to-do actions.",
            }
        ],
    }

    response = _normalize(raw, request)

    assert all(
        "call_tool:member.issue_benefit" not in node.allowed_actions
        for node in response.draft_skill.nodes
    )
    assert response.tool_suggestions == []
    assert any("Removed unconfigured tool member.issue_benefit" in warning for warning in response.warnings)
    assert any("Cannot add the suggested tool" in warning for warning in response.warnings)


def test_normalize_response_does_not_suggest_tool_from_raw_text_only() -> None:
    request = SkillDistillRequest(
        tenant_id="tenant_demo",
        title="Commodity prices",
        raw_content="Ask for two product names, use product.compare and report the price difference",
        available_tools=[],
    )
    raw = {
        "draft_skill": {
            "skill_id": "compare_products",
            "name": "Commodity prices",
            "required_info": ["product_name_1", "product_name_2"],
            "steps": [
                {
                    "step_id": "collect",
                    "name": "Collection of commodities",
                    "instruction": "Collection of two trade names.",
                    "expected_user_info": ["product_name_1", "product_name_2"],
                    "allowed_actions": ["ask_user"],
                },
                {
                    "step_id": "reply_result",
                    "name": "Feedback results",
                    "instruction": "Report the price comparison.",
                    "expected_user_info": [],
                    "allowed_actions": ["answer_user"],
                },
            ],
            "response_rules": [],
        }
    }

    response = _normalize(raw, request)

    assert response.tool_suggestions == []


def test_normalize_response_drops_incomplete_model_tool_suggestion() -> None:
    request = SkillDistillRequest(
        tenant_id="tenant_demo",
        title="Commodity prices",
        raw_content="Ask for two product names, call the pricing API and summarize the comparison",
        available_tools=[],
    )
    raw = {
        "draft_skill": {
            "skill_id": "compare_products",
            "name": "Commodity prices",
            "required_info": ["product_name_1", "product_name_2"],
            "steps": [
                {
                    "step_id": "reply_result",
                    "name": "Feedback results",
                    "instruction": "Report the price comparison.",
                    "expected_user_info": [],
                    "allowed_actions": ["answer_user"],
                },
            ],
            "response_rules": [],
        },
        "tool_suggestions": [{"name": "product.compare"}],
    }

    response = _normalize(raw, request)

    assert response.tool_suggestions == []


def test_skill_card_serializes_response_rules_before_nodes() -> None:
    request = SkillDistillRequest(
        tenant_id="tenant_demo",
        title="Information validation",
        raw_content="Collect the record ID, check the review status, report the result",
    )

    card = SkillDistiller()._fallback_card(request)  # noqa: SLF001
    keys = list(card.model_dump().keys())

    assert "steps" not in keys
    assert keys.index("response_rules") < keys.index("nodes")
