from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy import text
from sqlmodel import Session, select

from app import paths
from app.agents.branching import ensure_open_gallery_binding
from app.config import get_settings
from app.db.models import (
    AgentProfile,
    GeneralSkill,
    MCPServer,
    ModelConfig,
    PersonaConfig,
    Skill,
    Tenant,
    Tool,
    User,
    utc_now,
)
from app.security.encryption import encrypt_secret
from app.security.auth import hash_password
from app.db.staffdeck_seed import SEED_SOURCE, seed_staffdeck_admin_gallery


ADAPTIVE_FLOW_RULE = (
    "Treat steps as goals rather than a fixed script. Reuse information and intent from the opening request, "
    "history and routing context. Ask only for missing details, call tools as needed, then report the result."
)


REFUND_SKILL = {
    "skill_id": "after_sales_refund",
    "name": "Returns and refunds",
    "version": "1.0.0",
    "business_domain": "after_sales",
    "description": "Handle returns, refunds and order cancellations.",
    "trigger_intents": ["Return an item", "Request a refund", "Cancel an order", "I changed my mind"],
    "user_utterance_examples": ["I need to return my order", "Can I get a refund?", "I bought the wrong item. Can I return it?", "Cancel my order"],
    "goal": [
        "Identify what the customer wants",
        "Collect the order number",
        "Confirm the order and request",
        "Query order status",
        "Collect the reason for the refund",
        "Process the refund and report the actual result",
    ],
    "required_info": ["order_id", "refund_reason"],
    "slot_filling_policy": {
        "enabled": True,
        "multi_slot_per_turn": True,
        "extract_scope": "all_skill_expected_user_info",
        "skip_satisfied_steps": True,
        "description": "Extract refund_type, order_id, refund_reason and explicit confirmation from each message. Reuse known values.",
        "target_info": ["refund_type", "order_id", "order_confirmed", "refund_reason"],
    },
    "nodes": [
        {
            "node_id": "identify_refund_intent",
            "name": "Identify the request",
            "instruction": "Determine whether the user wants a return, refund or cancellation. Save it in refund_type and ask only if the request is unclear. Continue to the next missing detail.",
            "expected_user_info": ["refund_type"],
            "allowed_actions": ["ask_clarification", "continue_flow"],
        },
        {
            "node_id": "collect_order_info",
            "name": "Collect order information",
            "instruction": "Save the order number in order_id or ask for it if missing. Confirm it before calling any tool, especially if it comes from recent_messages or a previous order. Do not ask for the request type again.",
            "expected_user_info": ["order_id"],
            "allowed_actions": ["ask_user", "continue_flow"],
        },
        {
            "node_id": "confirm_refund_order",
            "name": "Confirm the order",
            "instruction": "Before lookup or processing, confirm the order number and request type with the user. Set order_confirmed=true only after confirmation. If the user rejects or changes the order, clear or update order_id and ask for confirmation again.",
            "expected_user_info": ["order_confirmed"],
            "allowed_actions": ["ask_user", "continue_flow"],
        },
        {
            "node_id": "check_refund_eligibility",
            "type": "tool_call",
            "name": "Check refund eligibility",
            "instruction": "Call order.query only when order_id is present and order_confirmed=true. Explain eligibility based on the result without promising a refund. Ask for the reason if missing, or explain the next step.",
            "expected_user_info": [],
            "capability_refs": {
                "tool_ids": ["order.query"],
                "required_tool_ids": ["order.query"],
            },
            "allowed_actions": [
                "continue_flow",
                "call_tool:order.query",
                "answer_user",
                "handoff_human",
            ],
        },
        {
            "node_id": "collect_refund_reason",
            "name": "Collect the refund reason",
            "instruction": "Save the stated reason in refund_reason. If none was given, ask for it without repeating questions about the order or request type.",
            "expected_user_info": ["refund_reason"],
            "allowed_actions": ["ask_user", "continue_flow"],
        },
        {
            "node_id": "execute_refund",
            "type": "tool_call",
            "name": "Process the refund",
            "instruction": "Call order.refund only with order_id, order_confirmed=true, refundable=true and refund_reason. Report refunded, refund_id and the order status. Never claim success without a successful tool result or substitute a promise to act later.",
            "expected_user_info": [],
            "capability_refs": {
                "tool_ids": ["order.refund"],
                "required_tool_ids": ["order.refund"],
            },
            "allowed_actions": ["call_tool:order.refund", "answer_user"],
        },
    ],
    "edges": [
        {
            "source_node_id": "identify_refund_intent",
            "next_node_id": "collect_order_info",
        },
        {
            "source_node_id": "collect_order_info",
            "next_node_id": "confirm_refund_order",
        },
        {
            "source_node_id": "confirm_refund_order",
            "next_node_id": "check_refund_eligibility",
        },
        {
            "source_node_id": "check_refund_eligibility",
            "next_node_id": "collect_refund_reason",
        },
        {
            "source_node_id": "collect_refund_reason",
            "next_node_id": "execute_refund",
        },
    ],
    "start_node_id": "identify_refund_intent",
    "terminal_node_ids": ["execute_refund"],
    "interruption_policy": {
        "related_question": "Answer the related question and resume the refund request.",
        "unrelated_business": "Save progress before switching skills.",
        "chitchat": "Briefly respond and return to the refund.",
        "user_wants_human": "Hand off to a person.",
    },
    "response_rules": [
        "Do not guarantee a refund.",
        "Use the order lookup result to determine eligibility.",
        "Confirm the order number and request type before processing a return, refund or cancellation.",
        "Report a refund only if order.refund returns refunded=true.",
        "Hand off to a person on request.",
        ADAPTIVE_FLOW_RULE,
    ],
}

EXCHANGE_SKILL = {
    "skill_id": "after_sales_exchange",
    "name": "Product exchanges",
    "version": "1.0.0",
    "business_domain": "after_sales",
    "description": "Handle exchanges and replacements, including changes of size or color.",
    "trigger_intents": ["Exchange an item", "Replace an item", "Change the size", "Change the color"],
    "user_utterance_examples": ["Can I exchange this?", "Do you have another color?", "I need a different size."],
    "goal": ["Identify the exchange", "Collect the order number", "Confirm the reason", "Explain the next step or hand off"],
    "required_info": ["order_id", "exchange_reason"],
    "slot_filling_policy": {
        "enabled": True,
        "multi_slot_per_turn": True,
        "extract_scope": "all_skill_expected_user_info",
        "skip_satisfied_steps": True,
        "description": "Extract the requested exchange, order number and reason from each message. Reuse details already provided.",
        "target_info": ["exchange_type", "order_id", "exchange_reason"],
    },
    "nodes": [
        {
            "node_id": "identify_exchange_intent",
            "name": "Identify the exchange",
            "instruction": "Record the requested change in exchange_type and proceed. Ask for clarification only if the request is unclear.",
            "expected_user_info": ["exchange_type"],
            "allowed_actions": ["ask_clarification", "continue_flow"],
        },
        {
            "node_id": "collect_exchange_order_info",
            "name": "Collect order information",
            "instruction": "Collect order_id if missing. When available, call order.query and ask only for missing exchange details.",
            "expected_user_info": ["order_id"],
            "allowed_actions": ["ask_user", "call_tool:order.query"],
        },
    ],
    "interruption_policy": {
        "related_question": "Answer briefly and return to the exchange.",
        "unrelated_business": "Save progress before switching skills.",
        "chitchat": "Reply briefly and resume the exchange.",
        "user_wants_human": "Hand off to a person.",
    },
    "response_rules": ["Do not promise an exchange.", "Ask a person to verify unclear policies.", ADAPTIVE_FLOW_RULE],
}

PURCHASE_SKILL = {
    "skill_id": "skill_purchase_001",
    "name": "Place an order",
    "version": "1.0.0",
    "business_domain": "commerce",
    "description": "Identify the customer and product, confirm the purchase, place the order and report the result.",
    "trigger_intents": ["Buy a product", "Place an order", "Order an item", "Purchase", "place_order"],
    "user_utterance_examples": ["I want to buy this", "Place an order for me", "Can I buy A1?", "One A1, please."],
    "goal": [
        "Identify the customer",
        "Identify the product and quantity",
        "Confirm the purchase",
        "Create the order",
        "Report the order number and status",
    ],
    "required_info": ["user_name", "product_id", "quantity"],
    "slot_filling_policy": {
        "enabled": True,
        "multi_slot_per_turn": True,
        "extract_scope": "all_skill_expected_user_info",
        "skip_satisfied_steps": True,
        "description": "Extract the name, product ID, quantity and explicit purchase confirmation. Interpret spoken quantities and reuse known details.",
        "target_info": ["user_name", "product_id", "quantity", "purchase_confirmed"],
    },
    "nodes": [
        {
            "node_id": "collect_user_name",
            "name": "Collect customer and product details",
            "instruction": (
                "Collect the customer name, product ID and quantity. Save every detail provided in slot_updates, "
                "including multiple values in a single message. Convert quantities such as one, two or three items to integers. "
                "Ask only for missing details, then proceed to confirmation. Do not create the order yet."
            ),
            "expected_user_info": ["user_name", "product_id", "quantity"],
            "allowed_actions": ["ask_user", "continue_flow"],
        },
        {
            "node_id": "confirm_purchase",
            "name": "Confirm purchase",
            "instruction": "Confirm the name, product ID and quantity. Set purchase_confirmed=true only after explicit user confirmation. Update any changed values and ask for confirmation again.",
            "expected_user_info": ["purchase_confirmed"],
            "allowed_actions": ["ask_user", "continue_flow"],
        },
        {
            "node_id": "confirm_product",
            "name": "Create the order",
            "instruction": (
                "Only when user_name, product_id and quantity are present and purchase_confirmed=true, "
                "call product.purchase or order.add once to create the order. Do not repeat confirmation. "
                "If a tool requires user_id and only user_name is available, use user_name as user_id."
            ),
            "expected_user_info": ["product_id", "quantity", "purchase_confirmed"],
            "allowed_actions": [
                "continue_flow",
                "call_tool:product.purchase",
                "call_tool:order.add",
            ],
        },
        {
            "node_id": "create_order",
            "name": "Report the result",
            "instruction": "Report the order number, product, quantity, amount and status returned by the tool. Do not respond with a holding message.",
            "expected_user_info": [],
            "allowed_actions": ["answer_user"],
        },
    ],
    "interruption_policy": {
        "related_question": "Answer briefly and return to the purchase.",
        "unrelated_business": "Save progress before switching skills.",
        "chitchat": "Reply briefly and resume the purchase.",
        "user_wants_human": "Hand off to a person.",
    },
    "response_rules": [
        "Be friendly and professional.",
        "Clearly state the order number.",
        "Confirm the name, product ID and quantity before creating the order.",
        "If the product is unavailable or out of stock, explain the issue and suggest alternatives.",
        ADAPTIVE_FLOW_RULE,
    ],
}

PRICE_COMPARE_SKILL = {
    "skill_id": "skill_price_compare_001",
    "name": "Compare product prices",
    "version": "1.0.0",
    "business_domain": "commerce",
    "description": "Look up two products and compare prices, brands and specifications.",
    "trigger_intents": ["Compare products", "Compare prices", "Check the price difference", "Which is cheaper?"],
    "user_utterance_examples": [
        "Compare the prices of A1 and A3.",
        "Which is better value, A1 or iPhone 15?",
        "How much more does A1 cost than A3?",
    ],
    "goal": ["Identify two products", "Look up both prices", "Compare the results"],
    "required_info": ["product_name_1", "product_name_2"],
    "slot_filling_policy": {
        "enabled": True,
        "multi_slot_per_turn": True,
        "extract_scope": "all_skill_expected_user_info",
        "skip_satisfied_steps": True,
        "description": "Extract both names from the conversation. If only one product is known, ask for the other.",
        "target_info": ["product_name_1", "product_name_2"],
    },
    "nodes": [
        {
            "node_id": "collect_products",
            "name": "Identify the products",
            "instruction": (
                "Use the current message, conversation history and slots to identify both products. "
                "If both are given at once, set product_name_1 and product_name_2 together. "
                "Ask for missing names only. Do not repeat confirmation."
            ),
            "expected_user_info": ["product_name_1", "product_name_2"],
            "allowed_actions": ["ask_user", "continue_flow"],
        },
        {
            "node_id": "query_prices",
            "name": "Look up product prices",
            "instruction": (
                "Once product_name_1 and product_name_2 are known, use product.price_query for both. "
                "Never invent prices. If the first lookup finds only one product, look up the other separately. "
                "Use both results in your answer."
            ),
            "expected_user_info": [],
            "allowed_actions": ["call_tool:product.price_query", "continue_flow"],
        },
        {
            "node_id": "reply_compare_result",
            "name": "Compare the results",
            "instruction": (
                "Compare the prices, brands and specifications in the tool results. State which item is cheaper and by how much. "
                "If a product is missing or the lookup fails, explain why you cannot compare prices and suggest the next step."
            ),
            "expected_user_info": [],
            "allowed_actions": ["answer_user"],
        },
    ],
    "interruption_policy": {
        "related_question": "Answer briefly and resume the comparison.",
        "unrelated_business": "Save progress before switching skills.",
        "chitchat": "Reply briefly and resume the comparison.",
        "user_wants_human": "Hand off to a person.",
    },
    "response_rules": [
        "Do not invent prices.",
        "When a product is missing, ask for a different name or offer to transfer to a person.",
        "Base the comparison on returned prices, brands or specifications.",
        ADAPTIVE_FLOW_RULE,
    ],
}

GRAPH_VISUAL_DEMO_SKILL = {
    "skill_id": "skill_graph_visual_demo",
    "name": "Workflow graph demonstration",
    "version": "1.0.0",
    "business_domain": "demo",
    "description": "Test branching, optional steps, tool calls, knowledge retrieval and terminal nodes in a graph-only SOP.",
    "trigger_intents": ["Validate a graph", "Test a flowchart", "Graph demo", "Test a branch"],
    "user_utterance_examples": [
        "Run the graph demo.",
        "I want to verify a process that contains branches and tools",
        "Test a workflow that checks the price before confirmation.",
    ],
    "goal": [
        "Identify the path to test",
        "Select the tool or knowledge branch",
        "Confirm if necessary",
        "Report the result or hand off",
    ],
    "required_info": ["request_type"],
    "slot_filling_policy": {
        "enabled": True,
        "multi_slot_per_turn": True,
        "extract_scope": "all_skill_expected_user_info",
        "skip_satisfied_steps": True,
        "target_info": ["request_type", "product_name", "confirmation"],
    },
    "nodes": [
        {
            "node_id": "intake_request",
            "type": "collect_info",
            "name": "Identify the test request",
            "instruction": "Set request_type to the path the user wants to test: tool, knowledge, direct confirmation or handoff. Clarify an ambiguous request first.",
            "expected_user_info": ["request_type"],
            "allowed_actions": ["ask_user", "continue_flow"],
        },
        {
            "node_id": "classify_path",
            "type": "decision",
            "name": "Select the processing branch",
            "instruction": "Choose the next step from request_type. Use a tool for external data, knowledge retrieval for policy, confirmation when enough information is available, or handoff for a human request or an uncertain decision.",
            "expected_user_info": [],
            "allowed_actions": ["continue_flow", "handoff_human"],
        },
        {
            "node_id": "query_product_price",
            "type": "tool_call",
            "name": "Look up product prices",
            "instruction": "For a product lookup or tool test, call product.price_query. Use the result to decide whether to continue or hand off.",
            "expected_user_info": ["product_name"],
            "allowed_actions": ["ask_user", "call_tool:product.price_query", "continue_flow"],
            "retry_policy": {"max_attempts": 2, "on_failure": "reflect"},
        },
        {
            "node_id": "read_policy_knowledge",
            "type": "knowledge_query",
            "name": "Find policy evidence",
            "instruction": "For policy questions, retrieve relevant buckets and passages from the knowledge base. Answer only from the retrieved evidence.",
            "expected_user_info": [],
            "allowed_actions": ["knowledge_query", "continue_flow"],
            "knowledge_scope": {"bucket_hint": "demo_policy"},
        },
        {
            "node_id": "confirm_action",
            "type": "decision",
            "name": "Optional confirmation",
            "instruction": "Ask the user to confirm before a consequential action. Skip this step only if already confirmed.",
            "optional": True,
            "expected_user_info": ["confirmation"],
            "allowed_actions": ["ask_user", "continue_flow"],
        },
        {
            "node_id": "reply_result",
            "type": "response",
            "name": "Report the test result",
            "instruction": "Summarize the path taken, tool results and supporting evidence in plain English.",
            "expected_user_info": [],
            "allowed_actions": ["answer_user"],
        },
        {
            "node_id": "handoff_manual",
            "type": "handoff",
            "name": "Hand off to a person",
            "instruction": "Hand off if the user requests a person or you cannot reach a reliable decision. Summarize the reason and context.",
            "expected_user_info": [],
            "allowed_actions": ["handoff_human"],
        },
    ],
    "edges": [
        {
            "source_node_id": "intake_request",
            "next_node_id": "classify_path",
            "condition": "request_type Recognized",
            "priority": 0,
            "label": "Select branch",
        },
        {
            "source_node_id": "classify_path",
            "next_node_id": "query_product_price",
            "condition": "External product data required",
            "priority": 0,
            "label": "Tool Path",
        },
        {
            "source_node_id": "classify_path",
            "next_node_id": "read_policy_knowledge",
            "condition": "Policy evidence needed",
            "priority": 1,
            "label": "Knowledge Path",
        },
        {
            "source_node_id": "classify_path",
            "next_node_id": "confirm_action",
            "condition": "Information is sufficient but requires confirmation",
            "priority": 2,
            "label": "Confirmation",
        },
        {
            "source_node_id": "classify_path",
            "next_node_id": "handoff_manual",
            "condition": "Human assistance requested or decision unclear",
            "priority": 3,
            "label": "Handoff",
        },
        {
            "source_node_id": "query_product_price",
            "next_node_id": "confirm_action",
            "condition": "Tool results available",
            "priority": 0,
            "label": "Confirm after lookup",
        },
        {
            "source_node_id": "query_product_price",
            "next_node_id": "handoff_manual",
            "condition": "The tool failed and recovery did not resolve the issue",
            "priority": 1,
            "label": "Tools failed",
        },
        {
            "source_node_id": "read_policy_knowledge",
            "next_node_id": "reply_result",
            "condition": "Sufficient evidence found",
            "priority": 0,
            "label": "Adequate evidence",
        },
        {
            "source_node_id": "confirm_action",
            "next_node_id": "reply_result",
            "condition": "The user confirmed or confirmation is unnecessary",
            "priority": 0,
            "label": "Confirm completion",
        },
        {
            "source_node_id": "confirm_action",
            "next_node_id": "handoff_manual",
            "condition": "The user declined or requested a person",
            "priority": 1,
            "label": "Confirmation declined",
        },
    ],
    "start_node_id": "intake_request",
    "terminal_node_ids": ["reply_result", "handoff_manual"],
    "interruption_policy": {
        "related_question": "Answer and return to the test.",
        "unrelated_business": "Save progress before switching tasks.",
        "chitchat": "After a brief response, continue to guide users to complete validation.",
        "user_wants_human": "Hand off to a person.",
    },
    "response_rules": [
        "Never invent tool results.",
        "Base any policy explanation on retrieved evidence.",
        ADAPTIVE_FLOW_RULE,
    ],
}

ORDER_QUERY_TOOL = {
    "name": "order.query",
    "display_name": "Order Lookup",
    "description": "Look up order status, days since delivery and refund eligibility by order number.",
    "bucket": "Order Tool",
    "method": "POST",
    "url": "/api/mock/order/query",
    "headers_json": {},
    "auth_json": {},
    "input_schema": {
        "type": "object",
        "properties": {"order_id": {"type": "string", "description": "Order number"}},
        "required": ["order_id"],
    },
    "output_schema": {
        "type": "object",
        "properties": {
            "order_id": {"type": "string"},
            "found": {"type": "boolean"},
            "status": {"type": "string"},
            "signed_days": {"type": "integer"},
            "refundable": {"type": "boolean"},
            "miss_reason": {"type": "string"},
        },
    },
    "allowed_skills_json": ["after_sales_refund", "after_sales_exchange"],
    "enabled": True,
}

ORDER_ARCHIVE_QUERY_TOOL = {
    "name": "order.archive_query",
    "display_name": "Archived order lookup",
    "description": "Search archived orders when order.query returns found=false, a miss_reason or an indication that the order is archived.",
    "bucket": "Order Tool",
    "method": "POST",
    "url": "/api/mock/order/archive-query",
    "headers_json": {},
    "auth_json": {},
    "input_schema": {
        "type": "object",
        "properties": {"order_id": {"type": "string", "description": "Order number"}},
        "required": ["order_id"],
    },
    "output_schema": {
        "type": "object",
        "properties": {
            "order_id": {"type": "string"},
            "found": {"type": "boolean"},
            "source": {"type": "string"},
            "status": {"type": "string"},
            "signed_days": {"type": "integer"},
            "refundable": {"type": "boolean"},
            "recommendation": {"type": "string"},
        },
    },
    "allowed_skills_json": ["after_sales_refund", "after_sales_exchange"],
    "enabled": True,
}

ORDER_REFUND_TOOL = {
    "name": "order.refund",
    "display_name": "Refund order",
    "description": "Issue a refund for the confirmed order and reason, then return the updated status.",
    "bucket": "Order Tool",
    "method": "POST",
    "url": "/api/mock/order/refund",
    "headers_json": {},
    "auth_json": {},
    "input_schema": {
        "type": "object",
        "properties": {
            "order_id": {"type": "string", "description": "Order number"},
            "refund_reason": {"type": "string", "description": "Confirmed reason for refund"},
        },
        "required": ["order_id", "refund_reason"],
    },
    "output_schema": {
        "type": "object",
        "properties": {
            "order_id": {"type": "string"},
            "found": {"type": "boolean"},
            "refunded": {"type": "boolean"},
            "refund_id": {"type": "string"},
            "refund_reason": {"type": "string"},
            "status": {"type": "string"},
            "order_status": {"type": "string"},
            "payment_status": {"type": "string"},
            "failure_reason": {"type": "string"},
        },
    },
    "allowed_skills_json": ["after_sales_refund"],
    "enabled": True,
}

PRODUCT_PURCHASE_TOOL = {
    "name": "product.purchase",
    "display_name": "Purchase product",
    "description": "Simulate a purchase and return the paid order and purchase record.",
    "bucket": "Product tools",
    "method": "POST",
    "url": "/api/mock/product/purchase",
    "headers_json": {},
    "auth_json": {},
    "input_schema": {
        "type": "object",
        "properties": {
            "user_id": {"type": "string", "description": "User ID"},
            "product_id": {"type": "string", "description": "Product ID, e.g. SKU-001"},
            "sku_id": {"type": "string", "description": "optional SKU ID"},
            "quantity": {"type": "integer", "minimum": 1, "maximum": 99, "description": "Quantity"},
            "payment_method": {"type": "string", "description": "Method of payment"},
        },
        "required": ["product_id"],
    },
    "output_schema": {
        "type": "object",
        "properties": {
            "found": {"type": "boolean"},
            "order_id": {"type": "string"},
            "purchase_id": {"type": "string"},
            "product_id": {"type": "string"},
            "display_name": {"type": "string"},
            "quantity": {"type": "integer"},
            "unit_price": {"type": "number"},
            "payment_status": {"type": "string"},
            "order_status": {"type": "string"},
            "total_amount": {"type": "number"},
            "currency": {"type": "string"},
        },
    },
    "allowed_skills_json": [],
    "enabled": True,
}

ORDER_ADD_TOOL = {
    "name": "order.add",
    "display_name": "Create order",
    "description": "Create a sample order and return its number, items, amount and status.",
    "bucket": "Order Tool",
    "method": "POST",
    "url": "/api/mock/order/add",
    "headers_json": {},
    "auth_json": {},
    "input_schema": {
        "type": "object",
        "properties": {
            "user_id": {"type": "string", "description": "User ID"},
            "order_id": {"type": "string", "description": "Optional Custom Order Number"},
            "product_id": {"type": "string", "description": "Product ID, e.g. SKU-001"},
            "sku_id": {"type": "string", "description": "optional SKU ID"},
            "quantity": {"type": "integer", "minimum": 1, "maximum": 99, "description": "Number of items"},
            "status": {"type": "string", "description": "Initial Status of Orders"},
        },
        "required": ["product_id"],
    },
    "output_schema": {
        "type": "object",
        "properties": {
            "found": {"type": "boolean"},
            "order_id": {"type": "string"},
            "user_id": {"type": "string"},
            "product_id": {"type": "string"},
            "display_name": {"type": "string"},
            "quantity": {"type": "integer"},
            "unit_price": {"type": "number"},
            "status": {"type": "string"},
            "total_amount": {"type": "number"},
            "currency": {"type": "string"},
        },
    },
    "allowed_skills_json": [],
    "enabled": True,
}

PRODUCT_PRICE_QUERY_TOOL = {
    "name": "product.price_query",
    "display_name": "Look up product price",
    "description": "Look up price, brand, specifications and last update by product name.",
    "bucket": "Product tools",
    "method": "POST",
    "url": "/api/mock/product/price-query",
    "headers_json": {},
    "auth_json": {},
    "input_schema": {
        "type": "object",
        "properties": {
            "product_name": {
                "type": "string",
                "description": "Product name or alias, such as A1, A3 or iPhone 15",
            }
        },
        "required": ["product_name"],
    },
    "output_schema": {
        "type": "object",
        "properties": {
            "product_name": {"type": "string"},
            "found": {"type": "boolean"},
            "source": {"type": "string"},
            "product_id": {"type": "string"},
            "display_name": {"type": "string"},
            "brand": {"type": "string"},
            "price": {"type": "number"},
            "currency": {"type": "string"},
            "spec": {"type": "string"},
            "updated_at": {"type": "string"},
        },
    },
    "allowed_skills_json": ["skill_price_compare_001", "skill_graph_visual_demo"],
    "enabled": True,
}

MOCK_MCP_STDIO_SERVER = paths.resource_dir() / "mock_servers" / "mcp_stdio_server.py"


def _stdio_mcp_python() -> str:
    # Use the bundled Python interpreter when sys.executable points to the desktop launcher.
    if paths.is_frozen():
        from app.general_skills.runtime_env import _bundled_python

        bundled = _bundled_python()
        if bundled.exists():
            return str(bundled)
    return sys.executable


# --------------------------------------------------------------------------- #
# MCP servers and their discovered tools
# --------------------------------------------------------------------------- #

MCP_BUILTIN_DEMO_SERVER = {
    "name": "builtin_demo",
    "display_name": "Internal Demo MCP",
    "description": "Test MCP connectivity, tool discovery and invocation with the built-in server.",
    "bucket": "MCP Tool",
    "transport": "builtin",
    "url": None,
    "headers_json": {},
    "command": None,
    "args_json": [],
    "env_json": {},
    "cwd": None,
    "enabled": True,
}

MCP_STDIO_DEMO_SERVER = {
    "name": "stdio_demo",
    "display_name": "Stdio Demo MCP",
    "description": "Test MCP initialization, tools/list and tools/call over stdio.",
    "bucket": "MCP Tool",
    "transport": "stdio",
    "url": None,
    "headers_json": {},
    "command": None,  # _seed_mcp_servers selects the interpreter at runtime.
    "args_json": [str(MOCK_MCP_STDIO_SERVER)],
    "env_json": {},
    "cwd": None,
    "enabled": True,
}

MCP_SERVERS = (
    MCP_BUILTIN_DEMO_SERVER,
    MCP_STDIO_DEMO_SERVER,
)

# Simulate initial discovery. Store only the tool name here and resolve connection details through mcp_server_id.
MCP_SERVER_TOOLS = {
    "builtin_demo": [
        {
            "leaf": "echo",
            "display_name": "MCP Demo Echo",
            "description": "Echo text and return its length.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": "Text to echo",
                        "example": "hello mcp",
                    }
                },
                "required": ["text"],
            },
            "output_schema": {
                "type": "object",
                "properties": {"text": {"type": "string"}, "length": {"type": "integer"}},
            },
            "allowed_skills_json": [],
        },
    ],
    "stdio_demo": [
        {
            "leaf": "product_lookup",
            "display_name": "MCP product lookup",
            "description": "Query a product on the sample stdio MCP server.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "product_id": {"type": "string", "description": "Product ID, e.g. A1 or A3"}
                },
                "required": ["product_id"],
            },
            "output_schema": {
                "type": "object",
                "properties": {
                    "found": {"type": "boolean"},
                    "product_id": {"type": "string"},
                    "display_name": {"type": "string"},
                    "price": {"type": "number"},
                    "currency": {"type": "string"},
                },
            },
            "allowed_skills_json": ["skill_price_compare_001", "skill_graph_visual_demo"],
        },
    ],
}

DEMO_TOOLS = (
    ORDER_QUERY_TOOL,
    ORDER_ARCHIVE_QUERY_TOOL,
    ORDER_REFUND_TOOL,
    PRODUCT_PURCHASE_TOOL,
    ORDER_ADD_TOOL,
    PRODUCT_PRICE_QUERY_TOOL,
)
DEFAULT_PERSONA_PROMPT = (
    "You are a helpful customer service representative. Use clear, friendly English. "
    "Understand the request before using the available skills and tools to help the customer. "
    "Keep routing details, skill IDs, step IDs and internal tool information private."
)


def _seed_mcp_servers(session: Session) -> None:
    """Seed the demonstration MCP servers and their tool definitions."""
    for server_config in MCP_SERVERS:
        server_config = dict(server_config)  # Avoid changes to the module level constant
        if server_config.get("name") == "stdio_demo":
            server_config["command"] = _stdio_mcp_python()
        server = session.exec(
            select(MCPServer).where(
                MCPServer.tenant_id == "tenant_demo", MCPServer.name == server_config["name"]
            )
        ).first()
        if not server:
            server = MCPServer(tenant_id="tenant_demo", **server_config)
            session.add(server)
            session.flush()
        else:
            for key, value in server_config.items():
                setattr(server, key, value)
            server.updated_at = utc_now()
            session.add(server)

        for tool_def in MCP_SERVER_TOOLS.get(server_config["name"], []):
            leaf = tool_def["leaf"]
            scoped_name = f"{server.name}.{leaf}"
            tool = session.exec(
                select(Tool).where(Tool.tenant_id == "tenant_demo", Tool.name == scoped_name)
            ).first()
            payload = {
                "display_name": tool_def.get("display_name") or leaf,
                "description": tool_def.get("description") or "",
                "bucket": server.bucket or "MCP Tool",
                "tool_type": "mcp",
                "method": "POST",
                "url": f"mcp://{server.name}/{leaf}",
                "headers_json": {},
                "auth_json": {},
                "config_json": {"tool": leaf},
                "input_schema": tool_def.get("input_schema") or {},
                "output_schema": tool_def.get("output_schema") or {},
                "allowed_skills_json": tool_def.get("allowed_skills_json") or [],
                "mcp_server_id": server.id,
                "capability_scope": server.capability_scope,
                "capability_scope_inherited": True,
                "enabled": True,
            }
            if not tool:
                session.add(Tool(tenant_id="tenant_demo", name=scoped_name, **payload))
            else:
                for key, value in payload.items():
                    setattr(tool, key, value)
                tool.updated_at = utc_now()
                session.add(tool)
        server.last_synced_at = utc_now()
        session.add(server)


DEMO_CONTENT_SEED_MARKER = "staffdeck_demo_content_seed_v1"
GALLERY_CONTENT_SEED_MARKER = "staffdeck_gallery_content_seed_v1"


def _claim_seed_package(session: Session, marker: str) -> bool:
    session.execute(text(
        "CREATE TABLE IF NOT EXISTS app_data_migrations ("
        "id VARCHAR PRIMARY KEY, applied_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)"
    ))
    result = session.execute(
        text("INSERT INTO app_data_migrations (id) VALUES (:marker) ON CONFLICT (id) DO NOTHING"),
        {"marker": marker},
    )
    return result.rowcount == 1


def _already_seeded_gallery(session: Session, tenant_id: str) -> bool:
    rows = session.exec(
        select(AgentProfile.metadata_json).where(AgentProfile.tenant_id == tenant_id)
    ).all()
    return any(
        isinstance(metadata, dict) and metadata.get("seed_source") == SEED_SOURCE
        for metadata in rows
    )


def seed_demo_data(session: Session) -> None:
    settings = get_settings()
    if not session.get(Tenant, "tenant_demo"):
        session.add(Tenant(id="tenant_demo", name="Demo Enterprise"))

    if not session.get(PersonaConfig, "tenant_demo"):
        session.add(PersonaConfig(tenant_id="tenant_demo", system_prompt=DEFAULT_PERSONA_PROMPT))

    demo_user = session.exec(
        select(User).where(User.tenant_id == "tenant_demo", User.username == "user_demo")
    ).first()
    if not demo_user:
        session.add(
            User(
                id="user_demo",
                tenant_id="tenant_demo",
                username="user_demo",
                display_name="Demo User",
                password_hash=hash_password("demo"),
            )
        )

    # The local administrator's permissions come from the stored role.
    admin_user = session.exec(
        select(User).where(User.tenant_id == "tenant_demo", User.username == "admin")
    ).first()
    if not admin_user:
        session.add(
            User(
                id="admin",
                tenant_id="tenant_demo",
                username="admin",
                display_name="Administrator",
                role="admin",
                password_hash=hash_password("admin"),
            )
        )
    elif admin_user.role != "admin":
        admin_user.role = "admin"
        admin_user.updated_at = utc_now()
        session.add(admin_user)

    _ensure_seed_agents(session)

    if _claim_seed_package(session, DEMO_CONTENT_SEED_MARKER) and not (
        demo_user and demo_user.id == "user_demo"
    ):
        _seed_demo_content(session, settings.normalized_tool_base_url)
    _normalize_seed_system_agents(session)
    if (
        _claim_seed_package(session, GALLERY_CONTENT_SEED_MARKER)
        and not _already_seeded_gallery(session, "tenant_demo")
        and not (demo_user and demo_user.id == "user_demo")
    ):
        seed_staffdeck_admin_gallery(session)

    default_model = session.exec(
        select(ModelConfig).where(
            ModelConfig.tenant_id == "tenant_demo",
            ModelConfig.is_default == True,  # noqa: E712
        )
    ).first()
    if not default_model and settings.demo_model_api_key:
        session.add(
            ModelConfig(
                tenant_id="tenant_demo",
                name="Demo Qwen Compatible",
                provider="openai_compatible",
                api_protocol="openai_chat_completions",
                base_url=settings.demo_model_base_url,
                api_key_encrypted=encrypt_secret(settings.demo_model_api_key),
                model=settings.demo_model_name,
                temperature=0.2,
                max_output_tokens=8192,
                trust_status="legacy_trusted",
                is_default=True,
                enabled=True,
            )
        )

    session.commit()


def _seed_demo_content(session: Session, tool_base_url: str) -> None:
    for raw_content in (
        REFUND_SKILL,
        EXCHANGE_SKILL,
        PURCHASE_SKILL,
        PRICE_COMPARE_SKILL,
        GRAPH_VISUAL_DEMO_SKILL,
    ):
        content = _skill_content_graph(raw_content)
        existing = session.exec(
            select(Skill).where(
                Skill.tenant_id == "tenant_demo", Skill.skill_id == content["skill_id"]
            )
        ).first()
        if not existing:
            session.add(
                Skill(
                    tenant_id="tenant_demo",
                    skill_id=content["skill_id"],
                    version=content["version"],
                    name=content["name"],
                    business_domain=content["business_domain"],
                    description=content["description"],
                    content_json=content,
                    status="published",
                )
            )
        else:
            _sync_demo_skill_if_stale(existing, content)

    for tool_config in DEMO_TOOLS:
        tool_config = _tool_config_with_base_url(tool_config, tool_base_url)
        tool = session.exec(
            select(Tool).where(Tool.tenant_id == "tenant_demo", Tool.name == tool_config["name"])
        ).first()
        if not tool:
            session.add(Tool(tenant_id="tenant_demo", **tool_config))
        else:
            tool.bucket = tool_config.get("bucket") or tool.bucket or "Uncategorized"
            tool.display_name = tool_config.get("display_name") or tool.display_name
            tool.description = tool_config.get("description") or tool.description
            tool.method = tool_config.get("method") or tool.method
            tool.url = tool_config.get("url") or tool.url
            tool.tool_type = (
                tool_config.get("tool_type") or getattr(tool, "tool_type", None) or "http"
            )
            tool.headers_json = tool_config.get("headers_json") or tool.headers_json
            tool.auth_json = tool_config.get("auth_json") or tool.auth_json
            tool.config_json = tool_config.get("config_json") or tool.config_json
            tool.input_schema = tool_config.get("input_schema") or tool.input_schema
            tool.output_schema = tool_config.get("output_schema") or tool.output_schema
            configured_skills = [
                str(skill_id)
                for skill_id in (tool_config.get("allowed_skills_json") or [])
                if str(skill_id).strip()
            ]
            existing_skills = [
                str(skill_id)
                for skill_id in (tool.allowed_skills_json or [])
                if str(skill_id).strip()
            ]
            tool.allowed_skills_json = list(
                dict.fromkeys([*configured_skills, *existing_skills])
            )
            tool.enabled = bool(tool_config.get("enabled", tool.enabled))
            tool.updated_at = utc_now()
            session.add(tool)

    _seed_mcp_servers(session)
    _seed_weather_general_skill(session)
    session.flush()
    _publish_seeded_system_resources(session)


def _normalize_seed_system_agents(session: Session) -> None:
    tenant_id = "tenant_demo"
    overall = session.get(AgentProfile, f"agent_{tenant_id}_overall")
    if overall:
        overall.metadata_json = _system_seed_metadata(overall.metadata_json or {})
        session.add(overall)
    _archive_seed_default_agent(session, tenant_id)


def _publish_seeded_system_resources(session: Session) -> None:
    tenant_id = "tenant_demo"
    creator_metadata = _system_seed_metadata()

    seeded_skill_ids = {
        str(content["skill_id"])
        for content in (
            REFUND_SKILL,
            EXCHANGE_SKILL,
            PURCHASE_SKILL,
            PRICE_COMPARE_SKILL,
            GRAPH_VISUAL_DEMO_SKILL,
        )
    }
    for skill in session.exec(
        select(Skill).where(Skill.tenant_id == tenant_id, Skill.skill_id.in_(seeded_skill_ids))
    ).all():
        ensure_open_gallery_binding(
            session,
            tenant_id,
            "skill",
            skill.id,
            "active" if skill.status == "published" else "inactive",
            metadata_json=creator_metadata,
        )

    seeded_tool_names = {str(config["name"]) for config in DEMO_TOOLS}
    for tool in session.exec(
        select(Tool).where(Tool.tenant_id == tenant_id, Tool.name.in_(seeded_tool_names))
    ).all():
        ensure_open_gallery_binding(
            session,
            tenant_id,
            "tool",
            tool.id,
            "active" if tool.enabled else "inactive",
            metadata_json=creator_metadata,
        )

    weather = session.exec(
        select(GeneralSkill).where(
            GeneralSkill.tenant_id == tenant_id, GeneralSkill.slug == "weather-lookup"
        )
    ).first()
    if weather:
        weather.metadata_json = _system_seed_metadata(weather.metadata_json or {})
        session.add(weather)
        ensure_open_gallery_binding(
            session,
            tenant_id,
            "general_skill",
            weather.id,
            "active" if weather.status == "published" else "inactive",
            metadata_json=creator_metadata,
        )


def _ensure_seed_agents(session: Session) -> None:
    tenant_id = "tenant_demo"
    for agent_id, name, description, is_overall in (
       (f"agent_{tenant_id}_overall", "Shared resources", "Global pool", True),
    ):
        existing = session.get(AgentProfile, agent_id)
        if existing:
            continue
        session.add(
            AgentProfile(
                id=agent_id,
                tenant_id=tenant_id,
                name=name,
                description=description,
                is_overall=is_overall,
                status="active",
            )
        )


def _archive_seed_default_agent(session: Session, tenant_id: str) -> None:
    default_agent = session.get(AgentProfile, f"agent_{tenant_id}_default")
    if not default_agent:
        return
    metadata = dict(default_agent.metadata_json or {})
    if metadata and not (
        metadata.get("is_default_employee") is True
        or metadata.get("created_by") == "admin"
        or metadata.get("owner_user_id") == "admin"
    ):
        return
    metadata.update(
        {
            "is_default_employee": True,
            "hidden_from_staffdeck": True,
            "archived_by_seed": True,
        }
    )
    default_agent.metadata_json = _system_seed_metadata(metadata)
    default_agent.status = "archived"
    default_agent.updated_at = utc_now()
    session.add(default_agent)


def _system_seed_metadata(extra: dict[str, object] | None = None) -> dict[str, object]:
    metadata = dict(extra or {})
    metadata.update(
        {
            "owner_user_id": "admin",
            "owner_username": "admin",
            "owner_display_name": "Administrator",
            "created_by_user_id": "admin",
            "created_by_username": "admin",
            "created_by": "admin",
            "created_by_display_name": "Administrator",
            "creator_name": "admin",
        }
    )
    return metadata


def _tool_config_with_base_url(tool_config: dict, base_url: str) -> dict:
    config = dict(tool_config)
    config["url"] = _tool_url_with_base(config["url"], base_url)
    return config


def _tool_url_with_base(url: str, base_url: str) -> str:
    stripped = url.strip()
    if stripped.startswith("/"):
        return f"{base_url}{stripped}"
    return stripped


def _seed_weather_general_skill(session: Session) -> None:
    folder_source = Path("/Users/hm/Downloads/maomao-weather-1.0.2")
    file_source = Path("/Users/hm/Downloads/SKILL.md")
    package_files = _collect_general_skill_folder(folder_source) if folder_source.exists() else []
    source = folder_source / "SKILL.md" if package_files else file_source
    if not source.exists():
        return
    try:
        markdown = source.read_text(encoding="utf-8").strip()
    except OSError:
        return
    if not markdown:
        return
    slug = "weather-lookup"
    existing = session.exec(
        select(GeneralSkill).where(
            GeneralSkill.tenant_id == "tenant_demo",
            GeneralSkill.slug == slug,
        )
    ).first()
    if existing:
        needs_package_backfill = package_files and not (existing.skill_files_json or [])
        if (
            existing.skill_markdown != markdown
            or existing.status != "published"
            or needs_package_backfill
        ):
            existing.name = existing.name or "City weather"
            existing.description = existing.description or "Look up the weather in a city in China."
            existing.homepage = existing.homepage or "https://www.weather.com.cn/"
            existing.skill_markdown = markdown
            if package_files:
                existing.skill_files_json = package_files
                existing.metadata_json = existing.metadata_json or {
                    "source": "maomao-weather-1.0.2"
                }
            existing.status = "published"
            existing.permissions_json = existing.permissions_json or {
                "network": True,
                "python": True,
            }
            existing.runtime_config_json = existing.runtime_config_json or {
                "runtime": "bash",
                "timeout_seconds": 12,
            }
            existing.updated_at = utc_now()
        return
    session.add(
        GeneralSkill(
            tenant_id="tenant_demo",
            slug=slug,
            name="City weather",
            description="Look up the weather in a city in China.",
            homepage="https://www.weather.com.cn/",
            skill_markdown=markdown,
            skill_files_json=package_files,
            metadata_json={"source": "maomao-weather-1.0.2"} if package_files else {},
            status="published",
            permissions_json={"network": True, "python": True},
            runtime_config_json={
                "runtime": "bash" if package_files else "python",
                "timeout_seconds": 12,
            },
        )
    )


def _collect_general_skill_folder(folder: Path) -> list[dict[str, object]]:
    skill_file = folder / "SKILL.md"
    if not skill_file.exists():
        return []
    files: list[dict[str, object]] = []
    for path in sorted(folder.rglob("*")):
        if not path.is_file() or path.name.startswith("."):
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        except OSError:
            continue
        relative = path.relative_to(folder).as_posix()
        files.append(
            {
                "path": relative,
                "content": content,
                "size": len(content.encode("utf-8")),
                "mime_type": "text/markdown" if relative.lower().endswith(".md") else "text/plain",
            }
        )
    return files


def _sync_demo_skill_if_stale(existing: Skill, desired: dict) -> None:
    content = _skill_content_graph(dict(existing.content_json or {}))
    desired = _skill_content_graph(desired)
    changed = False
    current_nodes = [node for node in content.get("nodes", []) if isinstance(node, dict)]
    desired_nodes = [node for node in desired.get("nodes", []) if isinstance(node, dict)]
    current_nodes_by_id = {str(node.get("node_id") or ""): node for node in current_nodes}
    merged_nodes: list[dict] = []
    used_node_ids: set[str] = set()

    for desired_node in desired_nodes:
        node_id = str(desired_node.get("node_id") or "")
        current_node = current_nodes_by_id.get(node_id)
        if not current_node:
            merged_nodes.append(dict(desired_node))
            used_node_ids.add(node_id)
            changed = True
            continue
        desired_instruction = str(desired_node.get("instruction") or "")
        current_instruction = str(current_node.get("instruction") or "")
        if desired_instruction and not current_instruction:
            current_node["instruction"] = desired_instruction
            changed = True
        for key in (
            "type",
            "name",
            "expected_user_info",
            "allowed_actions",
            "knowledge_scope",
            "retry_policy",
            "optional",
            "condition",
            "metadata",
        ):
            if key in desired_node and current_node.get(key) != desired_node.get(key):
                current_node[key] = desired_node[key]
                changed = True
        merged_nodes.append(current_node)
        used_node_ids.add(node_id)

    for current_node in current_nodes:
        node_id = str(current_node.get("node_id") or "")
        if node_id and node_id not in used_node_ids:
            merged_nodes.append(current_node)
            used_node_ids.add(node_id)

    if desired_nodes and content.get("nodes") != merged_nodes:
        content["nodes"] = merged_nodes
        changed = True

    for graph_key in ("edges", "start_node_id", "terminal_node_ids"):
        if graph_key in desired and content.get(graph_key) != desired.get(graph_key):
            content[graph_key] = desired[graph_key]
            changed = True

    if desired.get("required_info") and content.get("required_info") != desired.get(
        "required_info"
    ):
        content["required_info"] = desired["required_info"]
        changed = True

    if desired.get("interruption_policy") and content.get("interruption_policy") != desired.get(
        "interruption_policy"
    ):
        content["interruption_policy"] = desired["interruption_policy"]
        changed = True
    if desired.get("slot_filling_policy"):
        merged_policy = _merge_slot_filling_policy(
            content.get("slot_filling_policy"), desired["slot_filling_policy"]
        )
        if content.get("slot_filling_policy") != merged_policy:
            content["slot_filling_policy"] = merged_policy
            changed = True
    if desired.get("response_rules"):
        merged_rules = _append_missing_rules(
            content.get("response_rules"), desired["response_rules"]
        )
        if content.get("response_rules") != merged_rules:
            content["response_rules"] = merged_rules
            changed = True

    if changed:
        existing.content_json = content
        existing.updated_at = utc_now()


def _skill_content_graph(content: dict) -> dict:
    next_content = dict(content or {})
    nodes = next_content.get("nodes") if isinstance(next_content.get("nodes"), list) else []
    node_ids = [str(node.get("node_id") or "") for node in nodes if isinstance(node, dict)]
    node_ids = [node_id for node_id in node_ids if node_id]
    if node_ids:
        next_content.setdefault("start_node_id", node_ids[0])
        next_content.setdefault("terminal_node_ids", [node_ids[-1]])
        next_content.setdefault(
            "edges",
            [
                {
                    "source_node_id": source,
                    "next_node_id": target,
                    "condition": "",
                    "priority": index,
                    "label": "",
                }
                for index, (source, target) in enumerate(zip(node_ids, node_ids[1:]))
            ],
        )
    else:
        next_content.setdefault("nodes", [])
        next_content.setdefault("edges", [])
        next_content.setdefault("start_node_id", "")
        next_content.setdefault("terminal_node_ids", [])
    return next_content


def _merge_slot_filling_policy(current: object, desired: dict) -> dict:
    current_policy = dict(current) if isinstance(current, dict) else {}
    merged = {**current_policy, **desired}
    target_info = {str(item) for item in current_policy.get("target_info", []) if str(item).strip()}
    target_info.update(str(item) for item in desired.get("target_info", []) if str(item).strip())
    merged["target_info"] = sorted(target_info)
    return merged


def _append_missing_rules(current: object, desired: list[str]) -> list[str]:
    rules = [str(item) for item in current] if isinstance(current, list) else []
    for rule in desired:
        if rule not in rules:
            rules.append(rule)
    return rules
