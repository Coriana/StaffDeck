from app.core.response_generator import ResponseGenerator
from app.db.models import ChatSession, Skill
from app.llm.client import LLMClient
from app.session.session_schema import RouterDecision, StepAgentResult
from app.tools.tool_schema import ToolError, ToolResult


def test_response_payload_has_single_source_for_each_business_fact() -> None:
    skill = Skill(
        tenant_id="tenant_demo",
        skill_id="medical",
        name="Clinics",
        status="published",
        content_json={
            "response_rules": ["Give clear advice"],
            "nodes": [
                {
                    "node_id": "collect",
                    "type": "collect_info",
                    "name": "Collection of symptoms",
                    "instruction": "Collecting information on symptoms that are still missing.",
                    "expected_user_info": ["symptom", "duration"],
                }
            ],
        },
    )
    decision = RouterDecision(
        decision="continue_active",
        source_message="Diarrhoea for two days",
        slot_hints={"duration": "Two days"},
    )
    payload = ResponseGenerator()._payload(
        "Diarrhoea for two days",
        ChatSession(
            id="session_test",
            tenant_id="tenant_demo",
            active_skill_id="medical",
            active_step_id="collect",
            slots_json={"symptom": "Diarrhoea", "duration": "Two days"},
            awaiting_input_json={"expected_fields": ["age"]},
        ),
        skill,
        decision,
        StepAgentResult(
            reply="Please add a new age",
            slot_updates={"duration": "Two days"},
            is_step_completed=False,
        ),
        None,
    )

    assert payload["current_step"]["instruction"] == "Collecting information on symptoms that are still missing."
    assert payload["slots"] == {"symptom": "Diarrhoea", "duration": "Two days"}
    assert payload["step_summary"] == {
        "reply": "Please add a new age",
        "is_step_completed": False,
        "handoff": False,
    }
    assert payload["response_rules"] == ["Give clear advice"]
    assert "active_skill" not in payload
    assert "router_decision" not in payload
    assert "session" not in payload
    assert "slot_updates" not in str(payload)
    assert "source_message" not in str(payload)
    assert "awaiting_input" not in str(payload)


def test_multi_task_payload_projects_all_results_for_one_final_reply() -> None:
    generator = ResponseGenerator()
    payload = generator._payload(
        "Check my remaining allowance, then submit an expense claim.",
        ChatSession(id="session_test", tenant_id="tenant_demo"),
        None,
        RouterDecision(decision="start_new_task", user_intent="Dealing with two tasks"),
        StepAgentResult(),
        None,
        task_results=[
            {
                "task": "Check allowance",
                "slots": {"employee_id": "E-1"},
                "structured_result": {"remaining_quota": 1000},
                "step_result": {
                    "action": "reply",
                    "reply": "You have CNY 1,000 remaining.",
                    "knowledge_results": [],
                    "is_step_completed": True,
                    "handoff": False,
                },
                "tool_result": {"tool_name": "quota.query", "success": True},
            },
            {
                "task": "Submit expense claim",
                "slots": {"amount": 500},
                "step_result": {
                    "action": "ask_user",
                    "reply": "Please attach the invoice.",
                    "knowledge_results": [],
                    "is_step_completed": False,
                    "handoff": False,
                },
                "tool_result": None,
            },
        ],
    )

    assert set(payload) == {"user_message", "conversation_context", "task_results"}
    assert [item["task"] for item in payload["task_results"]] == ["Check allowance", "Submit expense claim"]
    assert payload["task_results"][0]["step_summary"]["reply"] == "You have CNY 1,000 remaining."
    assert payload["task_results"][0]["structured_result"] == {"remaining_quota": 1000}
    assert payload["task_results"][1]["step_summary"]["reply"] == "Please attach the invoice."


def test_clarify_does_not_leak_internal_router_prompt(monkeypatch):
    internal = "Provide session state, workflow progress and available skills to the Router."

    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_text(self, system_prompt, payload):  # noqa: ANN001
        return internal

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_text", fake_generate_text)
    session = ChatSession(
        id="session_test",
        tenant_id="tenant_demo",
        active_skill_id="repair_ticket",
        active_step_id="collect_repair_info",
    )
    decision = RouterDecision(
        decision="clarify",
        clarification_question=internal,
    )
    step_result = StepAgentResult(reply="Which piece of equipment needs repair?")

    reply = ResponseGenerator().generate(
        message="I’d like to get the equipment fixed",
        session=session,
        skill=None,
        router_decision=decision,
        step_result=step_result,
        tool_result=None,
        model_config=None,  # type: ignore[arg-type]
    )

    assert reply == step_result.reply
    assert "workflow progress" not in reply
    assert "Router" not in reply


def test_tool_result_reply_is_model_driven(monkeypatch):
    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_text(self, system_prompt, payload):  # noqa: ANN001
        assert payload["tool_result"]["tool_name"] == "ticket.create"
        return "Ticket T-100 was created. An engineer will contact you shortly."

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_text", fake_generate_text)

    reply = ResponseGenerator().generate(
        message="The equipment’s broken",
        session=ChatSession(id="session_test", tenant_id="tenant_demo"),
        skill=None,
        router_decision=RouterDecision(decision="continue_active"),
        step_result=StepAgentResult(),
        tool_result=ToolResult(
            tool_name="ticket.create",
            success=True,
            data={"ticket_id": "T-100", "status": "created"},
        ),
        model_config=None,  # type: ignore[arg-type]
    )

    assert reply == "Ticket T-100 was created. An engineer will contact you shortly."


def test_failed_tool_result_returns_explicit_failure_without_model_call(monkeypatch):
    def forbidden_generate_text(self, system_prompt, payload):  # noqa: ANN001
        raise AssertionError("failed tool replies should not rely on model generation")

    monkeypatch.setattr(LLMClient, "generate_text", forbidden_generate_text)

    reply = ResponseGenerator().generate(
        message="Check the orders",
        session=ChatSession(id="session_test", tenant_id="tenant_demo"),
        skill=None,
        router_decision=RouterDecision(decision="continue_active"),
        step_result=StepAgentResult(),
        tool_result=ToolResult(
            tool_name="order.query",
            success=False,
            error=ToolError(code="HTTP_ERROR", message="The service returned HTTP 502"),
        ),
        model_config=None,  # type: ignore[arg-type]
    )

    assert reply == (
        "Tool Call Failed: order.query (HTTP_ERROR): The service returned HTTP 502. "
        "Check the tool configuration, arguments and external service status before retrying."
    )


def test_model_failure_returns_explicit_reason(monkeypatch):
    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_text(self, system_prompt, payload):  # noqa: ANN001
        raise RuntimeError("upstream timeout")

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_text", fake_generate_text)

    reply = ResponseGenerator().generate(
        message="Hello",
        session=ChatSession(id="session_test", tenant_id="tenant_demo"),
        skill=None,
        router_decision=RouterDecision(decision="answer_only"),
        step_result=StepAgentResult(reply="Hello"),
        tool_result=None,
        model_config=None,  # type: ignore[arg-type]
    )

    assert reply == (
        "Model Call Failed (LLM_ERROR): upstream timeout. "
        "Check the model settings, API key, network connection and service status before retrying."
    )


def test_pending_reply_without_tool_result_uses_model_reply(monkeypatch):
    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_text(self, system_prompt, payload):  # noqa: ANN001
        return "I’m creating your order. Please wait..."

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_text", fake_generate_text)

    reply = ResponseGenerator().generate(
        message="One",
        session=ChatSession(
            id="session_test",
            tenant_id="tenant_demo",
            last_agent_question="How many do you want to buy?",
        ),
        skill=None,
        router_decision=RouterDecision(decision="continue_active"),
        step_result=StepAgentResult(reply="Please provide additional information required to complete the current steps."),
        tool_result=None,
        model_config=None,  # type: ignore[arg-type]
    )

    assert reply == "I’m creating your order. Please wait..."


def test_pending_step_reply_without_tool_result_does_not_fall_back_to_last_question(monkeypatch):
    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_text(self, system_prompt, payload):  # noqa: ANN001
        return "I’m working on it. One moment, please."

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_text", fake_generate_text)

    reply = ResponseGenerator().generate(
        message="hm",
        session=ChatSession(
            id="session_test",
            tenant_id="tenant_demo",
            last_agent_question="Please give me your order number.",
        ),
        skill=None,
        router_decision=RouterDecision(decision="continue_active"),
        step_result=StepAgentResult(reply="I’m submitting it for you. Please wait."),
        tool_result=None,
        model_config=None,  # type: ignore[arg-type]
    )

    assert reply == "I’m working on it. One moment, please."
    assert reply != "Please give me your order number."


def test_pending_phrase_in_confirmation_question_is_not_rejected(monkeypatch):
    step_reply = (
        "I’ve noted your request for one A1. The iPhone 15 order is pending. "
        "Should I place the order for one A1 now?"
    )

    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_text(self, system_prompt, payload):  # noqa: ANN001
        return step_reply

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_text", fake_generate_text)

    reply = ResponseGenerator().generate(
        message="I’ll take one A1. Then I’d like to buy an iPhone 15.",
        session=ChatSession(
            id="session_test",
            tenant_id="tenant_demo",
            active_skill_id="skill_purchase_001",
            active_step_id="confirm_purchase",
            slots_json={"user_name": "Ha", "product_id": "A1", "quantity": 1},
            pending_tasks_json=[
                {
                    "decision": "start_new_task",
                    "target_skill_id": "skill_purchase_001",
                    "target_step_id": "collect_user_name",
                    "slot_hints": {"product_id": "iphone15", "quantity": 1},
                }
            ],
        ),
        skill=None,
        router_decision=RouterDecision(decision="continue_active"),
        step_result=StepAgentResult(reply=step_reply, next_step_id="confirm_purchase"),
        tool_result=None,
        model_config=None,  # type: ignore[arg-type]
    )

    assert reply == step_reply
    assert "pending" in reply


def test_response_payload_does_not_include_stale_last_question(monkeypatch):
    stale_price_reply = (
        "Here are the prices for A1 and A3:\n\n"
        "1. **A1 Standard**: Price **129.0 CNY**\n"
        "2. **A3 Premium**: Price **239.0 CNY**\n\n"
        "Would you like to buy A1?"
    )
    refund_reply = "What is the order number for your refund?"

    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_text(self, system_prompt, payload):  # noqa: ANN001
        assert "session" not in payload
        assert payload["step_summary"]["reply"] == refund_reply
        return stale_price_reply

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_text", fake_generate_text)

    reply = ResponseGenerator().generate(
        message="Confirm refunds",
        session=ChatSession(
            id="session_test",
            tenant_id="tenant_demo",
            active_skill_id="after_sales_refund",
            active_step_id="process_refund",
            last_agent_question=stale_price_reply,
        ),
        skill=None,
        router_decision=RouterDecision(decision="continue_active"),
        step_result=StepAgentResult(reply=refund_reply, is_step_completed=True),
        tool_result=None,
        model_config=None,  # type: ignore[arg-type]
    )

    assert reply == stale_price_reply


def test_stream_payload_does_not_include_stale_last_question(monkeypatch):
    stale_price_reply = "A1 costs less than A3. Would you like to buy A1?"
    refund_reply = "What is the order number for your refund?"

    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_text_stream(self, system_prompt, payload):  # noqa: ANN001
        assert "session" not in payload
        yield stale_price_reply[:12]
        yield stale_price_reply[12:]

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_text_stream", fake_generate_text_stream)

    chunks = list(
        ResponseGenerator().generate_stream(
            message="Confirm refunds",
            session=ChatSession(
                id="session_test",
                tenant_id="tenant_demo",
                active_skill_id="after_sales_refund",
                active_step_id="process_refund",
                last_agent_question=stale_price_reply,
            ),
            skill=None,
            router_decision=RouterDecision(decision="continue_active"),
            step_result=StepAgentResult(reply=refund_reply, is_step_completed=True),
            tool_result=None,
            model_config=None,  # type: ignore[arg-type]
        )
    )

    reply = "".join(chunks)
    assert reply == stale_price_reply


def test_stream_reply_with_tool_result_is_model_driven(monkeypatch):
    stale_price_reply = "A1 costs less than A3. Would you like to buy A1?"
    refund_reply = "Your refund request for order MOCKD57272DB0E is being processed."

    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_text_stream(self, system_prompt, payload):  # noqa: ANN001
        assert payload["tool_result"]["tool_name"] == "order.refund"
        yield stale_price_reply[:12]
        yield stale_price_reply[12:]

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_text_stream", fake_generate_text_stream)

    chunks = list(
        ResponseGenerator().generate_stream(
            message="Confirm refunds",
            session=ChatSession(
                id="session_test",
                tenant_id="tenant_demo",
                active_skill_id="after_sales_refund",
                active_step_id="process_refund",
                last_agent_question=stale_price_reply,
            ),
            skill=None,
            router_decision=RouterDecision(decision="continue_active"),
            step_result=StepAgentResult(reply=refund_reply, is_step_completed=True),
            tool_result=ToolResult(
                tool_name="order.refund",
                success=True,
                data={"order_id": "MOCKD57272DB0E", "refund_status": "processing"},
            ),
            model_config=None,  # type: ignore[arg-type]
        )
    )

    reply = "".join(chunks)
    assert reply == stale_price_reply


def test_stream_failed_tool_result_returns_explicit_failure_without_model_call(monkeypatch):
    def forbidden_generate_text_stream(self, system_prompt, payload):  # noqa: ANN001
        raise AssertionError("failed tool replies should not rely on model generation")

    monkeypatch.setattr(LLMClient, "generate_text_stream", forbidden_generate_text_stream)

    chunks = list(
        ResponseGenerator().generate_stream(
            message="Check the orders",
            session=ChatSession(id="session_test", tenant_id="tenant_demo"),
            skill=None,
            router_decision=RouterDecision(decision="continue_active"),
            step_result=StepAgentResult(),
            tool_result=ToolResult(
                tool_name="order.query",
                success=False,
                error=ToolError(code="TIMEOUT", message="The tool call timed out."),
            ),
            model_config=None,  # type: ignore[arg-type]
        )
    )

    assert "".join(chunks) == (
        "Tool Call Failed: order.query (TIMEOUT): The tool call timed out. "
        "Check the tool configuration, arguments and external service status before retrying."
    )


def test_stream_model_failure_returns_explicit_reason(monkeypatch):
    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_text_stream(self, system_prompt, payload):  # noqa: ANN001
        raise RuntimeError("connection refused")
        yield ""  # pragma: no cover

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_text_stream", fake_generate_text_stream)

    chunks = list(
        ResponseGenerator().generate_stream(
            message="Hello",
            session=ChatSession(id="session_test", tenant_id="tenant_demo"),
            skill=None,
            router_decision=RouterDecision(decision="answer_only"),
            step_result=StepAgentResult(reply="Hello"),
            tool_result=None,
            model_config=None,  # type: ignore[arg-type]
        )
    )

    assert "".join(chunks) == (
        "Model Call Failed (LLM_ERROR): connection refused. "
        "Check the model settings, API key, network connection and service status before retrying."
    )


def test_stream_pending_reply_without_tool_result_is_model_driven(monkeypatch):
    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_text_stream(self, system_prompt, payload):  # noqa: ANN001
        yield "I’m creating your order."
        yield " Please wait..."

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_text_stream", fake_generate_text_stream)

    chunks = list(
        ResponseGenerator().generate_stream(
            message="One",
            session=ChatSession(
                id="session_test",
                tenant_id="tenant_demo",
                last_agent_question="How many do you want to buy?",
            ),
            skill=None,
            router_decision=RouterDecision(decision="continue_active"),
            step_result=StepAgentResult(reply="Please provide additional information required to complete the current steps."),
            tool_result=None,
            model_config=None,  # type: ignore[arg-type]
        )
    )

    reply = "".join(chunks)
    assert reply == "I’m creating your order. Please wait..."


def test_stream_reply_yields_provider_chunks_without_collecting_first(monkeypatch):
    emitted: list[str] = []

    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_text_stream(self, system_prompt, payload):  # noqa: ANN001
        emitted.append("provider_started")
        yield "First paragraph"
        emitted.append("after_first_chunk")
        yield "Second paragraph"

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_text_stream", fake_generate_text_stream)

    stream = ResponseGenerator().generate_stream(
        message="Continue",
        session=ChatSession(id="session_test", tenant_id="tenant_demo"),
        skill=None,
        router_decision=RouterDecision(decision="answer_only"),
        step_result=StepAgentResult(),
        tool_result=None,
        model_config=None,  # type: ignore[arg-type]
    )

    assert next(stream) == "First paragraph"
    assert emitted == ["provider_started"]
    assert next(stream) == "Second paragraph"
    assert emitted == ["provider_started", "after_first_chunk"]


def test_completed_step_reply_is_model_driven(monkeypatch):
    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_text(self, system_prompt, payload):  # noqa: ANN001
        assert payload["progress"]["missing_current_step_info"] == []
        assert payload["progress"]["missing_required_info"] == []
        assert payload["progress"]["skill_completion_ready"] is True
        return "Why are you requesting a refund?"

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_text", fake_generate_text)

    reply = ResponseGenerator().generate(
        message="I don’t like it",
        session=ChatSession(
            id="session_test",
            tenant_id="tenant_demo",
            active_skill_id="refund",
            active_step_id="collect_refund_reason",
            slots_json={"order_id": "A12345", "refund_reason": "I don’t like it"},
            last_agent_question="Why are you requesting a refund?",
        ),
        skill=Skill(
            tenant_id="tenant_demo",
            skill_id="refund",
            name="Refund",
            status="published",
            content_json={
                "required_info": ["order_id", "refund_reason"],
                "steps": [
                    {
                        "step_id": "collect_refund_reason",
                        "expected_user_info": ["refund_reason"],
                        "allowed_actions": ["ask_user", "continue_flow"],
                    }
                ],
            },
        ),
        router_decision=RouterDecision(decision="continue_active"),
        step_result=StepAgentResult(
            reply="I’ve recorded the reason and am submitting your return request.",
            is_step_completed=True,
            next_step_id="collect_refund_reason",
        ),
        tool_result=None,
        model_config=None,  # type: ignore[arg-type]
    )

    assert reply == "Why are you requesting a refund?"


def test_knowledge_result_does_not_prefer_generic_step_reply(monkeypatch):
    def fake_init(self, model_config):  # noqa: ANN001
        return None

    def fake_generate_text(self, system_prompt, payload):  # noqa: ANN001
        assert payload["retrieved_knowledge"]
        assert payload["knowledge_citation_hints"]
        assert "knowledge_results" not in payload["step_summary"]
        assert "slot_updates" not in payload["step_summary"]
        assert "active_skill" not in payload
        assert "router_decision" not in payload
        assert "session" not in payload
        assert "content" not in payload["knowledge_citation_hints"][0]
        assert len(
            payload["retrieved_knowledge"][0]["retrieved_knowledge"][0]["content"]
        ) <= 803
        return "The frontend standards cover folder layout, naming and component design. [1]"

    monkeypatch.setattr(LLMClient, "__init__", fake_init)
    monkeypatch.setattr(LLMClient, "generate_text", fake_generate_text)

    reply = ResponseGenerator().generate(
        message="What do the frontend coding standards cover?",
        session=ChatSession(id="session_test", tenant_id="tenant_demo"),
        skill=None,
        router_decision=RouterDecision(decision="answer_only", user_intent="Explain frontend standards"),
        step_result=StepAgentResult(
            reply="Which part would you like to know about?",
            knowledge_results=[
                {
                    "source_message": "What do the frontend coding standards cover?",
                    "evidence_pack": [
                        {
                            "source_path": "vue3-coding-standards.md / Frontend standards / evidence 1",
                            "excerpt": "Frontend standards cover folder layout, naming and component design. " * 200,
                            "reason": "Matches the question about frontend standards.",
                        }
                    ],
                }
            ],
        ),
        tool_result=None,
        model_config=None,  # type: ignore[arg-type]
    )

    assert reply == "The frontend standards cover folder layout, naming and component design. [1]"


def test_response_generator_skips_model_for_simple_step_question(monkeypatch) -> None:
    def fail_generate_text(*_args, **_kwargs):
        raise AssertionError("simple ask_user reply must not call the response model")

    monkeypatch.setattr("app.core.response_generator.LLMClient.generate_text", fail_generate_text)
    reply = ResponseGenerator().generate(
        "I’d like to submit an expense claim.",
        ChatSession(id="session_test", tenant_id="tenant_demo"),
        None,
        RouterDecision(decision="continue_active"),
        StepAgentResult(action="ask_user", reply="How much are you claiming?"),
        None,
        model_config=None,  # type: ignore[arg-type]
    )

    assert reply == "How much are you claiming?"


def test_response_generator_stream_skips_model_for_simple_clarification(monkeypatch) -> None:
    def fail_generate_text_stream(*_args, **_kwargs):
        raise AssertionError("simple clarification must not call the response model")

    monkeypatch.setattr(
        "app.core.response_generator.LLMClient.generate_text_stream",
        fail_generate_text_stream,
    )
    chunks = list(
        ResponseGenerator().generate_stream(
            "I need help with a request.",
            ChatSession(id="session_test", tenant_id="tenant_demo"),
            None,
            RouterDecision(decision="continue_active"),
            StepAgentResult(action="clarify", reply="What kind of request is it?"),
            None,
            model_config=None,  # type: ignore[arg-type]
        )
    )

    assert "".join(chunks) == "What kind of request is it?"


def test_response_prompt_preserves_previous_reply_for_format_followup() -> None:
    prompt = ResponseGenerator()._stage_payload(
        {
            "user_message": "Format that as Markdown.",
            "conversation_context": {
                "messages": [
                    {"role": "user", "content": "Give me an example URL."},
                    {"role": "assistant", "content": "Visit this site: https://example.com"},
                    {"role": "user", "content": "Format that as Markdown."},
                ]
            },
        },
        None,
    )

    instructions = prompt["_agent_stage"]["instructions"]
    assert "transform the latest assistant answer while preserving facts" in instructions
    assert "[label](https://example.com)" in instructions


def test_response_prompt_requires_readable_markdown_without_report_template() -> None:
    prompt = ResponseGenerator()._stage_payload(
        {
            "user_message": "Explain the leave and office supplies policies.",
            "conversation_context": {"messages": []},
        },
        None,
    )

    stage = prompt["_agent_stage"]
    instructions = stage["instructions"]
    assert "For two or more subjects" in instructions
    assert "use ## or ### headings" in instructions
    assert "Give each step, condition, rule or list item its own line" in instructions
    assert "Do not repeat" in instructions and "force a fixed report outline" in instructions
    assert "structured_result overrides incomplete or inconsistent step_summary.reply" in instructions
    assert "Return only user-facing Markdown" in stage["output_contract"]
