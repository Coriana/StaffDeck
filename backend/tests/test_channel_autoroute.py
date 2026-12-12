import json
from datetime import timedelta

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import app.channels.service_autoroute as autoroute_module
import staffdeck_harness.runtime.inference as inference_module
import app.channels.service_intake as intake_module
import app.core.agent_loop as agent_loop_module
from app.channels.service_autoroute import (
    AUTO_ROUTE_CONFIDENCE_THRESHOLD,
    RouteDecision,
    classify_intent,
    maybe_auto_route,
)
from app.channels.service_intake import process_inbound
from app.channels.service_routing import resolve_current_agent, set_current_agent
from app.db.models import (
    AgentEvent,
    AgentProfile,
    ChannelBinding,
    ChannelBindingAgent,
    ChannelConvState,
    ChannelDelivery,
    ChannelInboundEvent,
    ChatSession,
    ModelConfig,
    Tenant,
    User,
    utc_now,
)


def _test_engine():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    return engine


class FakeLLMClient:
    calls: list[dict] = []
    script: object = json.dumps({"agent_id": "stay", "confidence": 0.9, "reason": "I don’t know"})
    error: Exception | None = None

    def __init__(self, model_config):
        self.model_config = model_config

    def generate_text(self, system_prompt, user_payload, response_format=None):
        type(self).calls.append(
            {"system": system_prompt, "payload": user_payload, "format": response_format}
        )
        if type(self).error:
            raise type(self).error
        return type(self).script


@pytest.fixture(autouse=True)
def _fake_llm(monkeypatch):
    FakeLLMClient.calls = []
    FakeLLMClient.script = json.dumps({"agent_id": "stay", "confidence": 0.9, "reason": "I don’t know"})
    FakeLLMClient.error = None
    monkeypatch.setattr("app.llm.LLMClient", FakeLLMClient)
    monkeypatch.setattr(
        inference_module,
        "resolve_model",
        lambda db, tenant_id, agent_id: ModelConfig(
            tenant_id=tenant_id, name="fake", api_key_encrypted="x", model="fake-model"
        ),
    )
    yield


CANDIDATES = [
    {"agent_id": "agent_xz", "name": "Administration", "description": "Books meeting rooms, arranges business travel and handles administrative requests"},
    {"agent_id": "agent_cw", "name": "Finance", "description": "Claims, invoices, payments"},
]


# ---------- Employee catalog ----------


def test_classify_hit_switches() -> None:
    engine = _test_engine()
    with Session(engine) as db:
        FakeLLMClient.script = json.dumps(
            {"agent_id": "agent_cw", "confidence": 0.92, "reason": "Reimbursements are financial"}
        )
        decision = classify_intent(db, "tenant_demo", CANDIDATES, "agent_xz", "How do you reimburse travel expenses?")
        assert decision.switched is True
        assert decision.agent_id == "agent_cw"
        assert decision.target_agent_id == "agent_cw"
        assert decision.confidence == 0.92
        # Include the employee description in the routing prompt.
        payload = FakeLLMClient.calls[0]["payload"]
        assert payload["candidates"][0]["description"] == "Books meeting rooms, arranges business travel and handles administrative requests"
        assert FakeLLMClient.calls[0]["format"] == {"type": "json_object"}


def test_classify_stay_variants() -> None:
    engine = _test_engine()
    with Session(engine) as db:
        decision = classify_intent(db, "tenant_demo", CANDIDATES, "agent_xz", "Is there any more room")
        assert decision.switched is False
        assert decision.agent_id == "agent_xz"

        FakeLLMClient.script = json.dumps({"agent_id": "agent_xz", "confidence": 0.99, "reason": "Administrative area"})
        decision = classify_intent(db, "tenant_demo", CANDIDATES, "agent_xz", "Get me a room")
        assert decision.switched is False


def test_classify_low_confidence_falls_back() -> None:
    engine = _test_engine()
    with Session(engine) as db:
        FakeLLMClient.script = json.dumps({"agent_id": "agent_cw", "confidence": 0.5, "reason": "I’m not sure"})
        decision = classify_intent(db, "tenant_demo", CANDIDATES, "agent_xz", "Reimbursement?")
        assert decision.switched is False
        assert decision.agent_id == "agent_xz"
        assert AUTO_ROUTE_CONFIDENCE_THRESHOLD == 0.75


def test_classify_bad_json_and_llm_error_fall_back() -> None:
    engine = _test_engine()
    with Session(engine) as db:
        FakeLLMClient.script = "It’s not JSON"
        assert classify_intent(db, "tenant_demo", CANDIDATES, "agent_xz", "Reimbursement?").switched is False

        FakeLLMClient.script = json.dumps(["not", "a", "dict"])
        assert classify_intent(db, "tenant_demo", CANDIDATES, "agent_xz", "Reimbursement?").switched is False

        FakeLLMClient.script = json.dumps({"agent_id": "agent_nope", "confidence": 0.99, "reason": "I’m hallucinating"})
        assert classify_intent(db, "tenant_demo", CANDIDATES, "agent_xz", "Reimbursement?").switched is False

        FakeLLMClient.error = RuntimeError("LLM Timeout")
        assert classify_intent(db, "tenant_demo", CANDIDATES, "agent_xz", "Reimbursement?").switched is False


@pytest.mark.parametrize("invalid", [
    '{"agent_id": "agent_cw",',
    '[]',
    '{"agent_id":"agent_cw","confidence":NaN}',
    '{"agent_id":"agent_cw","confidence":2}',
    '{"agent_id":"agent_cw","confidence":true}',
    '{"agent_id":"agent_cw","confidence":"0.99"}',
])
def test_classifier_repairs_invalid_output_once(monkeypatch, invalid):
    calls = []
    def generate(self, system, payload, response_format=None):
        calls.append(payload)
        return invalid if len(calls) == 1 else '{"agent_id":"agent_cw","confidence":0.99,"reason":"Finance"}'
    monkeypatch.setattr(FakeLLMClient, "generate_text", generate)
    with Session(_test_engine()) as db:
        result = classify_intent(db, "tenant_demo", CANDIDATES, "agent_xz", "Reimbursement?")
    assert result.switched and result.agent_id == "agent_cw"
    assert len(calls) == 2
    assert "_schema_repair" not in calls[0]
    assert calls[1]["_schema_repair"]["previous_output"] == invalid
    assert calls[0]["candidates"] == calls[1]["candidates"]


def test_classifier_repair_is_bounded_and_transport_is_not_retried():
    with Session(_test_engine()) as db:
        FakeLLMClient.script = "broken"
        result = classify_intent(db, "tenant_demo", CANDIDATES, "agent_xz", "Reimbursement?")
        assert not result.switched and "repair exhausted" in result.error
        assert len(FakeLLMClient.calls) == 2
        FakeLLMClient.calls = []
        FakeLLMClient.error = TimeoutError("upstream timeout")
        classify_intent(db, "tenant_demo", CANDIDATES, "agent_xz", "Reimbursement?")
        assert len(FakeLLMClient.calls) == 1


def test_classifier_valid_stay_is_not_retried():
    with Session(_test_engine()) as db:
        classify_intent(db, "tenant_demo", CANDIDATES, "agent_xz", "Hello")
    assert len(FakeLLMClient.calls) == 1


def test_classify_without_model_config_stays(monkeypatch) -> None:
    engine = _test_engine()
    monkeypatch.setattr(inference_module, "resolve_model", lambda db, tenant_id, agent_id: None)
    with Session(engine) as db:
        FakeLLMClient.script = json.dumps({"agent_id": "agent_cw", "confidence": 0.99, "reason": "x"})
        decision = classify_intent(db, "tenant_demo", CANDIDATES, "agent_xz", "Reimbursement?")
        assert decision.switched is False
        assert FakeLLMClient.calls == []


# ---------- Routing safeguards ----------


def _seed_binding(engine, *, auto_route=None, single_mount=False) -> str:
    with Session(engine) as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        db.add(
            AgentProfile(
                id="agent_xz",
                tenant_id="tenant_demo",
                name="Administration",
                description="Books meeting rooms, arranges business travel and handles administrative requests",
                metadata_json={},
            )
        )
        db.add(
            AgentProfile(
                id="agent_cw",
                tenant_id="tenant_demo",
                name="Finance",
                description="Claims, invoices, payments",
                metadata_json={},
            )
        )
        config = {"ilink_bot_id": "bot_1@im.bot"}
        if auto_route is not None:
            config["auto_route"] = auto_route
        binding = ChannelBinding(
            tenant_id="tenant_demo",
            agent_id="agent_xz",
            channel="wechat",
            status="active",
            config_json=config,
        )
        db.add(binding)
        db.flush()
        db.add(
            ChannelBindingAgent(
                tenant_id="tenant_demo",
                binding_id=binding.id,
                agent_id="agent_xz",
                is_default=True,
                sort_order=0,
            )
        )
        if not single_mount:
            db.add(
                ChannelBindingAgent(
                    tenant_id="tenant_demo",
                    binding_id=binding.id,
                    agent_id="agent_cw",
                    is_default=False,
                    sort_order=1,
                )
            )
        db.commit()
        return binding.id


def _load_binding(engine, binding_id: str) -> ChannelBinding:
    with Session(engine) as db:
        binding = db.get(ChannelBinding, binding_id)
        db.expunge(binding)
        return binding


def test_sticky_rules_skip_classification() -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine)
    with Session(engine) as db:
        db.add(
            ChannelConvState(
                tenant_id="tenant_demo",
                binding_id=binding_id,
                external_conv_id="wechat_p2p_u1",
                current_agent_id="agent_xz",
            )
        )
        db.add(
            ChatSession(
                id="s_sop",
                tenant_id="tenant_demo",
                agent_id="agent_xz",
                channel="wechat",
                external_conv_id="wechat_p2p_u1",
                channel_binding_id=binding_id,
                status="handoff",
            )
        )
        db.commit()
        binding = db.get(ChannelBinding, binding_id)
        # Skip classification during an active handoff.
        assert maybe_auto_route(db, binding, "agent_xz", "wechat_p2p_u1", "Reimbursing") is None

        # Skip classification during the manual selection window.
        session = db.get(ChatSession, "s_sop")
        session.status = "active"
        db.add(session)
        state = db.exec(select(ChannelConvState)).one()
        state.manual_pin_until = utc_now() + timedelta(minutes=5)
        db.add(state)
        db.commit()
        assert maybe_auto_route(db, binding, "agent_xz", "wechat_p2p_u1", "Reimbursing") is None

    assert FakeLLMClient.calls == []


def test_sop_active_uses_higher_threshold() -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine)
    with Session(engine) as db:
        db.add(
            ChannelConvState(
                tenant_id="tenant_demo",
                binding_id=binding_id,
                external_conv_id="wechat_p2p_u1",
                current_agent_id="agent_xz",
            )
        )
        db.add(
            ChatSession(
                id="s_sop",
                tenant_id="tenant_demo",
                agent_id="agent_xz",
                channel="wechat",
                external_conv_id="wechat_p2p_u1",
                channel_binding_id=binding_id,
                active_skill_id="meeting_room_sop",
            )
        )
        db.commit()
        binding = db.get(ChannelBinding, binding_id)

        # An active SOP raises the threshold to 0.90, so 0.85 is insufficient.
        FakeLLMClient.script = json.dumps({"agent_id": "agent_cw", "confidence": 0.85, "reason": "Financial issues"})
        decision = maybe_auto_route(db, binding, "agent_xz", "wechat_p2p_u1", "Reimbursing")
        assert decision is not None and decision.switched is False
        assert decision.threshold == 0.9

        # Switch at 0.92 and retain the original SOP session for later resumption.
        FakeLLMClient.script = json.dumps({"agent_id": "agent_cw", "confidence": 0.92, "reason": "Clarifying financial matters"})
        decision = maybe_auto_route(db, binding, "agent_xz", "wechat_p2p_u1", "Reimbursing")
        assert decision is not None and decision.switched is True
        assert decision.threshold == 0.9
        sop_session = db.get(ChatSession, "s_sop")
        assert sop_session.active_skill_id == "meeting_room_sop"
        assert sop_session.agent_id == "agent_xz"


def test_no_sop_uses_normal_threshold() -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine)
    FakeLLMClient.script = json.dumps({"agent_id": "agent_cw", "confidence": 0.8, "reason": "Financial issues"})
    with Session(engine) as db:
        binding = db.get(ChannelBinding, binding_id)
        # Without an active SOP, 0.80 exceeds the usual threshold of 0.75.
        decision = maybe_auto_route(db, binding, "agent_xz", "wechat_p2p_u1", "Reimbursing")
        assert decision is not None and decision.switched is True
        assert decision.threshold == 0.75


def test_parse_command_current_alias() -> None:
    from app.channels.service_routing import parse_command

    assert parse_command("/current").kind == "current"
    assert parse_command("/current").kind == "current"


def test_auto_route_disabled_and_single_mount_skip() -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine, auto_route=False)
    with Session(engine) as db:
        binding = db.get(ChannelBinding, binding_id)
        assert maybe_auto_route(db, binding, "agent_xz", "wechat_p2p_u1", "Reimbursing") is None

    engine2 = _test_engine()
    binding_id2 = _seed_binding(engine2, single_mount=True)
    with Session(engine2) as db:
        binding = db.get(ChannelBinding, binding_id2)
        assert maybe_auto_route(db, binding, "agent_xz", "wechat_p2p_u1", "Reimbursing") is None

    assert FakeLLMClient.calls == []


def test_auto_route_hit_updates_pointer() -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine)
    FakeLLMClient.script = json.dumps({"agent_id": "agent_cw", "confidence": 0.9, "reason": "Financial issues"})
    with Session(engine) as db:
        binding = db.get(ChannelBinding, binding_id)
        decision = maybe_auto_route(db, binding, "agent_xz", "wechat_p2p_u1", "Where’s the reimbursement")
        assert decision is not None and decision.switched is True
        current, _ = resolve_current_agent(db, binding, "wechat_p2p_u1")
        assert current == "agent_cw"


def test_auto_route_does_not_overwrite_manual_switch_during_classification(monkeypatch) -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine)
    with Session(engine) as db:
        binding = db.get(ChannelBinding, binding_id)
        resolve_current_agent(db, binding, "wechat_p2p_u1")
        db.commit()

        def classify_after_manual_switch(*_args, **_kwargs):
            set_current_agent(
                db,
                binding,
                "wechat_p2p_u1",
                "agent_xz",
                pin_until=utc_now() + timedelta(minutes=5),
            )
            return RouteDecision(
                agent_id="agent_cw",
                switched=True,
                confidence=0.99,
                reason="Financial issues",
                target_agent_id="agent_cw",
            )

        monkeypatch.setattr(autoroute_module, "classify_intent", classify_after_manual_switch)
        decision = maybe_auto_route(db, binding, "agent_xz", "wechat_p2p_u1", "Reimbursing")

        assert decision is not None
        assert decision.switched is False
        assert decision.error == "route_changed_during_classification"
        current, _ = resolve_current_agent(db, binding, "wechat_p2p_u1")
        assert current == "agent_xz"


# ---------- Inbound routing ----------


def _p2p_message(event_id: str, text: str) -> dict:
    return {
        "message_id": event_id,
        "from_user_id": "user_ab12cd34@im.wechat",
        "to_user_id": "bot_1@im.bot",
        "client_id": f"wx-{event_id}",
        "session_id": "user_ab12cd34@im.wechat#bot_1@im.bot",
        "message_type": 1,
        "message_state": 2,
        "context_token": f"ctx_{event_id}",
        "item_list": [{"type": 1, "text_item": {"text": text}}],
    }


@pytest.mark.parametrize('error_code', [None, 'SOP_RESULT_REPAIR_EXHAUSTED'])
def test_channel_card_follows_runtime_outcome(monkeypatch, error_code):
    from types import SimpleNamespace
    import app.channels.feishu_trace as trace_module
    state=[]
    monkeypatch.setattr(trace_module, 'is_feishu_trace_enabled', lambda binding:True)
    monkeypatch.setattr(trace_module, 'FeishuTraceStreamer', lambda *a,**k:SimpleNamespace(
        start=lambda:None, on_event=lambda *a:None, finish=lambda:state.append('completed'),
        abort=lambda reason:state.append(reason)))
    monkeypatch.setattr(RecordingAgentLoop, 'handle_turn', lambda self, req:SimpleNamespace(
        reply='Result format error' if error_code else 'Complete', runtime_error_code=error_code))
    engine=_test_engine()
    binding=_load_binding(engine,_seed_binding(engine))
    assert process_inbound(binding,_p2p_message('trace-outcome','Hello'),db_engine=engine)
    assert state==[error_code or 'completed']


class RecordingAgentLoop:
    calls: list = []

    def __init__(self, db, *, event_sink=None):
        self.db = db

    def handle_turn(self, request):
        type(self).calls.append(request)
        self.db.commit()


@pytest.fixture(autouse=True)
def _fake_agent_loop(monkeypatch):
    RecordingAgentLoop.calls = []
    monkeypatch.setattr(agent_loop_module, "AgentLoop", RecordingAgentLoop)
    monkeypatch.setattr(intake_module, "_send_wechat_typing", lambda *args, **kwargs: None)
    yield


def test_intake_auto_route_switches_with_notice_and_event() -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine)
    binding = _load_binding(engine, binding_id)
    FakeLLMClient.script = json.dumps({"agent_id": "agent_cw", "confidence": 0.9, "reason": "Financial issues"})

    assert process_inbound(binding, _p2p_message("evt_ar1", "Where’s the reimbursement"), db_engine=engine) is True
    assert RecordingAgentLoop.calls[-1].agent_id == "agent_cw"

    with Session(engine) as db:
        notices = db.exec(
            select(ChannelDelivery).where(ChannelDelivery.kind == "notice")
        ).all()
        assert any("Switched to Finance" in n.text for n in notices)
        events = db.exec(
            select(AgentEvent).where(AgentEvent.event_type == "auto_route_decision")
        ).all()
        assert len(events) == 1
        payload = events[0].payload_json
        assert payload["switched"] is True
        assert payload["agent_id"] == "agent_cw"
        assert payload["current_agent_id"] == "agent_xz"
        assert payload["confidence"] == 0.9
        assert payload["threshold"] == 0.75
        # The session belongs to Finance.
        chat_session = db.exec(select(ChatSession)).one()
        assert chat_session.agent_id == "agent_cw"


def test_intake_sop_event_carries_effective_threshold() -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine)
    with Session(engine) as db:
        db.add(
            ChannelConvState(
                tenant_id="tenant_demo",
                binding_id=binding_id,
                external_conv_id="wechat_p2p_user_ab12cd34@im.wechat",
                current_agent_id="agent_xz",
            )
        )
        db.add(
            ChatSession(
                id="s_sop_intake",
                tenant_id="tenant_demo",
                agent_id="agent_xz",
                channel="wechat",
                external_conv_id="wechat_p2p_user_ab12cd34@im.wechat",
                channel_binding_id=binding_id,
                active_skill_id="meeting_room_sop",
            )
        )
        db.commit()
    binding = _load_binding(engine, binding_id)
    FakeLLMClient.script = json.dumps({"agent_id": "agent_cw", "confidence": 0.85, "reason": "Financial orientation"})

    # Record the 0.90 threshold even when the classifier's 0.85 score prevents a switch.
    assert process_inbound(binding, _p2p_message("evt_sop1", "Where’s the reimbursement"), db_engine=engine) is True
    assert RecordingAgentLoop.calls[-1].agent_id == "agent_xz"
    with Session(engine) as db:
        events = db.exec(
            select(AgentEvent).where(AgentEvent.event_type == "auto_route_decision")
        ).all()
        assert len(events) == 1
        payload = events[0].payload_json
        assert payload["switched"] is False
        assert payload["threshold"] == 0.9


def test_intake_auto_route_stay_no_notice() -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine)
    binding = _load_binding(engine, binding_id)

    assert process_inbound(binding, _p2p_message("evt_ar2", "Is there any more room"), db_engine=engine) is True
    assert RecordingAgentLoop.calls[-1].agent_id == "agent_xz"
    with Session(engine) as db:
        notices = db.exec(
            select(ChannelDelivery).where(ChannelDelivery.kind == "notice")
        ).all()
        assert notices == []
        events = db.exec(
            select(AgentEvent).where(AgentEvent.event_type == "auto_route_decision")
        ).all()
        assert len(events) == 1
        assert events[0].payload_json["switched"] is False


def test_intake_new_conversation_initial_dispatch() -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine)
    binding = _load_binding(engine, binding_id)
    FakeLLMClient.script = json.dumps({"agent_id": "agent_cw", "confidence": 0.95, "reason": "First rule is finance"})

    # The first message can route to a non-default employee without a pointer or history.
    assert process_inbound(binding, _p2p_message("evt_ar3", "I’ll pay for it"), db_engine=engine) is True
    assert RecordingAgentLoop.calls[-1].agent_id == "agent_cw"
    payload = FakeLLMClient.calls[0]["payload"]
    assert payload["recent_messages"] == []


def test_manual_switch_writes_pin_window_and_blocks_auto_route() -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine)
    binding = _load_binding(engine, binding_id)
    FakeLLMClient.script = json.dumps({"agent_id": "agent_xz", "confidence": 0.99, "reason": "Administrative issues"})

    # Manually switching to Finance starts a ten-minute protection window.
    assert process_inbound(binding, _p2p_message("evt_ar4", "/switch Finance"), db_engine=engine) is False
    with Session(engine) as db:
        state = db.exec(select(ChannelConvState)).one()
        assert state.current_agent_id == "agent_cw"
        assert state.manual_pin_until is not None
        assert state.manual_pin_until > utc_now() + timedelta(minutes=9)

    # Skip the classifier entirely during the protection window.
    assert process_inbound(binding, _p2p_message("evt_ar5", "Get me a room"), db_engine=engine) is True
    assert FakeLLMClient.calls == []
    assert RecordingAgentLoop.calls[-1].agent_id == "agent_cw"

    # Resume classification on every message once the window expires.
    with Session(engine) as db:
        state = db.exec(select(ChannelConvState)).one()
        state.manual_pin_until = utc_now() - timedelta(minutes=1)
        db.add(state)
        db.commit()
    assert process_inbound(binding, _p2p_message("evt_ar6", "Get me a room"), db_engine=engine) is True
    assert len(FakeLLMClient.calls) == 1
    assert RecordingAgentLoop.calls[-1].agent_id == "agent_xz"


def test_intake_auto_route_disabled_uses_default() -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine, auto_route=False)
    binding = _load_binding(engine, binding_id)
    FakeLLMClient.script = json.dumps({"agent_id": "agent_cw", "confidence": 0.99, "reason": "Finance"})

    assert process_inbound(binding, _p2p_message("evt_ar7", "I’ll pay for it"), db_engine=engine) is True
    assert RecordingAgentLoop.calls[-1].agent_id == "agent_xz"
    assert FakeLLMClient.calls == []
    with Session(engine) as db:
        events = db.exec(
            select(AgentEvent).where(AgentEvent.event_type == "auto_route_decision")
        ).all()
        assert events == []


def test_intake_classification_failure_still_runs_turn() -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine)
    binding = _load_binding(engine, binding_id)
    FakeLLMClient.error = RuntimeError("LLM Timeout")

    # On classifier failure, send the message to the current employee's AgentLoop.
    assert process_inbound(binding, _p2p_message("evt_ar8", "Where’s the reimbursement"), db_engine=engine) is True
    assert RecordingAgentLoop.calls[-1].agent_id == "agent_xz"
    with Session(engine) as db:
        event = db.exec(select(ChannelInboundEvent)).one()
        assert event.status == "done"
        # Include the failure reason in the decision event's error field.
        route_events = db.exec(
            select(AgentEvent).where(AgentEvent.event_type == "auto_route_decision")
        ).all()
        assert len(route_events) == 1
        payload = route_events[0].payload_json
        assert payload["switched"] is False
        assert "LLM Timeout" in payload["error"]


def test_intake_bad_json_error_in_decision_event() -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine)
    binding = _load_binding(engine, binding_id)
    FakeLLMClient.script = "It’s not JSON"

    assert process_inbound(binding, _p2p_message("evt_ar9", "Where’s the reimbursement"), db_engine=engine) is True
    with Session(engine) as db:
        route_events = db.exec(
            select(AgentEvent).where(AgentEvent.event_type == "auto_route_decision")
        ).all()
        assert len(route_events) == 1
        payload = route_events[0].payload_json
        assert payload["switched"] is False
        # The failure summary identifies invalid JSON.
        assert "Expecting value" in payload["error"]


def test_normal_decision_event_error_empty() -> None:
    engine = _test_engine()
    binding_id = _seed_binding(engine)
    binding = _load_binding(engine, binding_id)

    assert process_inbound(binding, _p2p_message("evt_ar10", "Is there any more room"), db_engine=engine) is True
    with Session(engine) as db:
        route_events = db.exec(
            select(AgentEvent).where(AgentEvent.event_type == "auto_route_decision")
        ).all()
        assert len(route_events) == 1
        assert route_events[0].payload_json["error"] == ""


# ---------- Reading and updating auto_route ----------


def _make_api_client(engine):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import app.api.channels as channels_api
    from app.db import get_session

    app = FastAPI()
    app.include_router(channels_api.router)

    def override_get_session():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override_get_session
    return TestClient(app)


def _seed_api_users(engine) -> dict[str, User]:
    with Session(engine) as db:
        db.add(Tenant(id="tenant_demo", name="Demo"))
        owner = User(id="user_owner", tenant_id="tenant_demo", username="owner", password_hash="x")
        db.add(owner)
        db.add(
            AgentProfile(
                id="agent_xz",
                tenant_id="tenant_demo",
                name="Administration",
                metadata_json={"owner_user_id": owner.id},
            )
        )
        db.commit()
        db.refresh(owner)
        db.expunge(owner)
        return {"owner": owner}


def _auth(user: User) -> dict[str, str]:
    from app.security.auth import create_access_token

    return {"Authorization": f"Bearer {create_access_token(user)}"}


def test_put_auto_route_read_write() -> None:
    engine = _test_engine()
    users = _seed_api_users(engine)
    with Session(engine) as db:
        binding = ChannelBinding(
            tenant_id="tenant_demo",
            agent_id="agent_xz",
            channel="wechat",
            status="active",
            created_by_user_id="user_owner",
        )
        db.add(binding)
        db.commit()
        binding_id = binding.id

    client = _make_api_client(engine)
    # Enabled by default.
    listed = client.get(
        "/api/enterprise/channels?tenant_id=tenant_demo&agent_id=agent_xz",
        headers=_auth(users["owner"]),
    )
    assert listed.json()[0]["auto_route"] is True

    # Explicitly disable automatic routing.
    updated = client.put(
        f"/api/enterprise/channels/{binding_id}?tenant_id=tenant_demo",
        json={"agents": [{"agent_id": "agent_xz"}], "auto_route": False},
        headers=_auth(users["owner"]),
    )
    assert updated.status_code == 200
    assert updated.json()["auto_route"] is False
    with Session(engine) as db:
        binding = db.get(ChannelBinding, binding_id)
        assert binding.config_json["auto_route"] is False

    # Omitting auto_route preserves the current value.
    updated = client.put(
        f"/api/enterprise/channels/{binding_id}?tenant_id=tenant_demo",
        json={"agents": [{"agent_id": "agent_xz"}]},
        headers=_auth(users["owner"]),
    )
    assert updated.json()["auto_route"] is False
