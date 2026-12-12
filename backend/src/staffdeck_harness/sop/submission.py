"""SOP-owned submission contract and semantic checks; no engine or channel dependency."""
from staffdeck_harness.contracts.invocation import ModuleResult

STEP_RESULT_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {
            "type": "string",
            "enum": ["completed", "awaiting_user", "handoff", "failed"],
        },
        "reply_fragment": {
            "type": "string",
            "description": "User-facing reply, optionally with [N] citations",
        },
        "slot_updates": {"type": "object", "description": "Slot values collected in this step"},
        "next_step_id": {
            "type": ["string", "null"],
            "description": "Next SOP node_id (only an allowed transition)",
        },
        "task_summary": {"type": "string", "description": "Summarize this step in one sentence"},
        "structured_result": {"description": "Optional structured result"},
    },
    "required": ["status", "reply_fragment"],
}

def transition_detail(requested: str, legal: list[str]) -> str:
    legal = list(legal or [])
    if legal:
        return (f"The only allowed next steps are: {legal}. "
                f"Your choice {requested!r} is not listed. Choose one of these steps, "
                "or pass JSON null (not the string null) to end the workflow. Never invent node IDs.")
    return "This step has no successors. next_step_id must be null."


def illegal_transition_error(arguments, allowed_next_steps):
    """Report an invalid node before a missing status so the model can fix both."""
    if not isinstance(arguments, dict):
        return None
    requested = str(arguments.get("next_step_id") or "").strip()
    if not requested or requested in {str(x) for x in (allowed_next_steps or ())}:
        return None
    legal = sorted(str(x) for x in (allowed_next_steps or ()))
    return ModuleResult(success=False, error={
        "code": "INVALID_TRANSITION",
        "message": "The next step is not an allowed transition for this SOP. " + transition_detail(requested, legal),
        # The model sees public error details, not private extensions.
        "details": {"allowed_next_steps": legal, "requested_next_step_id": requested}})


def infer_step_status(arguments, *, allowed_next_steps):
    """Infer completion only from a valid transition with no explicit status.

    Without a valid successor we cannot distinguish failure from a request
    for user input. Let schema validation report the missing status instead.
    """
    if not isinstance(arguments, dict) or arguments.get("status"):
        return arguments, None
    nxt = str(arguments.get("next_step_id") or "").strip()
    if not nxt or nxt not in set(allowed_next_steps or ()):
        return arguments, None
    fixed = {**arguments, "status": "completed"}
    return fixed, {"cause": "missing_status_with_valid_next_step",
                   "inferred": "completed", "next_step_id": nxt}


class SopResultValidator:
    def __init__(self, requirement):
        self.requirement = requirement

    def submit(self, arguments, *, allowed_next_steps, capability_results, citations, evidence) -> ModuleResult:
        if self.requirement.kind != "sop":
            return ModuleResult.fail(
                "CONTROL_UNAVAILABLE", "For ordinary chat, reply directly without submitting an SOP step."
            )
        next_step = str(arguments.get("next_step_id") or "").strip() or None
        if next_step and next_step not in allowed_next_steps:
            # Return valid node IDs in the error so the model can correct the transition.
            err = illegal_transition_error(arguments, allowed_next_steps)
            return err if err is not None else ModuleResult.fail(
                "INVALID_TRANSITION", "The next step is not an allowed transition for this SOP. ")
        if arguments["status"] == "completed":
            from app.session.slot_policy import missing_step_slots

            missing_slots = missing_step_slots(self.requirement, arguments.get("slot_updates"))
            if missing_slots:
                return ModuleResult.fail("REQUIRED_SLOT_MISSING", "Required fields are missing from this step: " + ",".join(missing_slots),
                                         extensions={"details": {"missing_slots": missing_slots}})
            from staffdeck_harness.runtime.completion import missing_capabilities

            missing = missing_capabilities(
                self.requirement, capability_results, citations, evidence
            )
            if missing:
                return ModuleResult.fail(
                    "REQUIRED_CAPABILITY_NOT_INVOKED",
                    "Required capabilities have not succeeded: " + ", ".join(missing)
                    + ". For business tools, call mcp__staffdeck__tool_invoke with a tool_id "
                    "from the resources listed for this step. Do not guess a capability_invoke "
                    "operation. If blocked, report failed or awaiting_user instead of completed.",
                )
        return ModuleResult.ok({**arguments, "next_step_id": next_step})
