"""SOP errors should guide correction. Infer the status only when it is unambiguous.

In one trace, the model omitted status from submit_step_result and received only a
raw schema error. Three identical retries ended in HARNESS_ACTION_INVALID.
"""
from app.core.task_request_compiler import TaskRequirement
from staffdeck_harness.bridge.control import ExecutionHost
from staffdeck_harness.composition.compiler import CompositionCompiler
from staffdeck_harness.runtime.structured_output import (SubmissionRecovery,
                                          schema_hint, validate_result)
from staffdeck_harness.sop.submission import (STEP_RESULT_SCHEMA, SopResultValidator,
                                      illegal_transition_error, infer_step_status,
                                      transition_detail)
from tests_harness.test_capability_host_hardening import db as db, _host, _staff, _ctx  # noqa: F401


def test_hint_lists_required_fields_enum_and_copyable_example():
    hint = schema_hint(STEP_RESULT_SCHEMA)
    assert "['status', 'reply_fragment']" in hint
    assert "completed" in hint and "awaiting_user" in hint
    assert '"status": "completed"' in hint


def test_missing_status_error_carries_the_hint_not_just_jsonschema_text():
    result = validate_result({"reply_fragment": "Analysis complete"}, STEP_RESULT_SCHEMA)
    assert not result.success
    message = result.error["message"]
    assert "status" in message and "required" in message
    assert 'use the following submission format: {"status": "completed"' in message


def test_infer_status_only_when_next_step_id_is_a_legal_transition():
    args, inferred = infer_step_status(
        {"reply_fragment": "done", "next_step_id": "pheno_check"},
        allowed_next_steps={"pheno_check"})
    assert args["status"] == "completed" and inferred["inferred"] == "completed"


def test_infer_status_refuses_to_guess_when_next_step_absent_or_illegal():
    for payload, allowed in (
       ({"reply_fragment": "done"}, {"pheno_check"}),                       # No next_step_id
       ({"reply_fragment": "done", "next_step_id": "ghost"}, {"pheno_check"}),  # Invalid transition
       ({"reply_fragment": "done", "next_step_id": ""}, {"pheno_check"}),   # Empty string
    ):
        same, inferred = infer_step_status(payload, allowed_next_steps=allowed)
        assert inferred is None and "status" not in same


def test_infer_status_never_overrides_an_explicit_status():
    same, inferred = infer_step_status(
        {"status": "failed", "reply_fragment": "x", "next_step_id": "pheno_check"},
        allowed_next_steps={"pheno_check"})
    assert inferred is None and same["status"] == "failed"


def test_control_accepts_an_omitted_status_when_transition_is_legal(db):
    cap = _host(db, CompositionCompiler(hooks=()).compile(_staff()))
    cap.slot.allowed_next_steps = frozenset({"pheno_check"})
    execution = ExecutionHost(
        cap, TaskRequirement(task_frame_id="tf1", kind="sop", goal="flow"))
    result, _ = execution.invoke_proxy(
        "submit_step_result", {"reply_fragment": "done", "next_step_id": "pheno_check"}, _ctx())
    assert result.success and cap.slot.closed
    assert cap.slot.finish["status"] == "completed"


def test_control_still_rejects_omitted_status_without_a_legal_transition(db):
    cap = _host(db, CompositionCompiler(hooks=()).compile(_staff()))
    cap.slot.allowed_next_steps = frozenset({"pheno_check"})
    execution = ExecutionHost(
        cap, TaskRequirement(task_frame_id="tf1", kind="sop", goal="flow"))
    result, _ = execution.invoke_proxy(
        "submit_step_result", {"reply_fragment": "done"}, _ctx())
    assert not result.success and not cap.slot.closed
    assert result.error["code"] == "INVALID_ARGUMENTS"
    assert "required" in result.error["message"]

def test_invalid_transition_message_lists_the_legal_next_steps(db):
    cap = _host(db, CompositionCompiler(hooks=()).compile(_staff()))
    cap.slot.allowed_next_steps = frozenset({"pheno_check", "genotype_qc", "report"})
    execution = ExecutionHost(cap, TaskRequirement(task_frame_id="tf1", kind="sop", goal="flow"))
    result, _ = execution.invoke_proxy(
        "submit_step_result",
        {"status": "completed", "reply_fragment": "done", "next_step_id": "made_up_node"}, _ctx())
    assert not result.success and result.error["code"] == "INVALID_TRANSITION"
    message = result.error["message"]
    for legal in ("pheno_check", "genotype_qc", "report"):
        assert legal in message
    assert "JSON null" in message
    assert "made_up_node" in message  # Identify the rejected value so the model can correct it.
    assert result.error["details"]["allowed_next_steps"] == ["genotype_qc", "pheno_check", "report"]


def test_invalid_transition_with_no_legal_successor_asks_for_null():
    validator = SopResultValidator(TaskRequirement(task_frame_id="tf1", kind="sop", goal="flow"))
    result = validator.submit({"status": "completed", "reply_fragment": "x",
                              "next_step_id": "ghost"},
                              allowed_next_steps=frozenset(), capability_results=[],
                              citations=[], evidence=[])
    assert not result.success and "next_step_id must be null" in result.error["message"]


def test_recovery_counts_invalid_transition_and_caps_the_blind_retries():
    from staffdeck_harness.contracts.invocation import ModuleResult

    recovery = SubmissionRecovery(max_failures=3)
    fail = ModuleResult.fail("INVALID_TRANSITION", "The next step is not an allowed transition for this SOP. ")
    for _ in range(2):
        assert recovery.observe(fail, schema=STEP_RESULT_SCHEMA,
                                allowed_next_steps={"pheno_check"}) is None
    assert recovery.pending["allowed_next_steps"] == ["pheno_check"]
    assert "allowed_next_steps" in recovery.pending["instruction"]
    blocked = recovery.observe(fail, schema=STEP_RESULT_SCHEMA, allowed_next_steps={"pheno_check"})
    assert blocked["code"] == "SOP_RESULT_REPAIR_EXHAUSTED"
    assert blocked["details"]["cause_code"] == "INVALID_TRANSITION"
    assert blocked["details"]["allowed_next_steps"] == ["pheno_check"]


def test_recovery_still_ignores_business_failures():
    from staffdeck_harness.contracts.invocation import ModuleResult

    recovery = SubmissionRecovery(max_failures=1)
    business = ModuleResult.fail("REQUIRED_CAPABILITY_NOT_INVOKED", "The required tool has not succeeded.")
    assert recovery.observe(business, schema=STEP_RESULT_SCHEMA,
                            allowed_next_steps=set()) is None
    assert recovery.failures == 0 and recovery.pending is None

def test_illegal_next_step_id_is_reported_before_missing_status():
    # Reporting only the missing status would let the model keep resubmitting
    # the invented node ID "qc" instead of the valid "genotype_qc".
    err = illegal_transition_error({"reply_fragment": "x", "next_step_id": "qc"},
                                   {"genotype_qc", "report"})
    assert err is not None and err.error["code"] == "INVALID_TRANSITION"
    assert "genotype_qc" in err.error["message"] and "qc" in repr(
        err.error["details"]["requested_next_step_id"])
    assert illegal_transition_error({"status": "completed", "reply_fragment": "x",
                                     "next_step_id": "genotype_qc"}, {"genotype_qc"}) is None
    assert illegal_transition_error({"status": "completed", "reply_fragment": "x"}, set()) is None


def test_transition_detail_states_null_when_no_successor():
    assert "next_step_id must be null" in transition_detail("ghost", set())


def test_control_reports_illegal_transition_even_when_status_missing(db):
    cap = _host(db, CompositionCompiler(hooks=()).compile(_staff()))
    cap.slot.allowed_next_steps = frozenset({"genotype_qc"})
    execution = ExecutionHost(cap, TaskRequirement(task_frame_id="tf1", kind="sop", goal="flow"))
    result, _ = execution.invoke_proxy(
        "submit_step_result", {"reply_fragment": "done", "next_step_id": "qc"}, _ctx())
    assert not result.success
    assert result.error["code"] == "INVALID_TRANSITION"
    assert "genotype_qc" in result.error["message"]
    assert not cap.slot.closed
