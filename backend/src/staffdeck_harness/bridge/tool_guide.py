"""Initial, engine-specific instructions derived from the actual registered system tools."""

import json


def system_tool_guide(kind: str, names: set[str] | None = None) -> str:
    from staffdeck_harness.capabilities.host import PROXY_TOOLS

    enabled = set(PROXY_TOOLS) if names is None else set(names)
    lines = [
        "# StaffDeck system tools",
        "Use only the functions below. Names in SOP text are not callable functions. "
        "Never guess a name, resource ID or argument.",
        "1. Use an available resource ID and complete schema directly. Otherwise read the "
        "definition before making a call.",
        '2. Discover resources with mcp__staffdeck__capability_describe({"kind":"all"}), '
        "or filter by tool, general_skill or knowledge_base. It reads existing bindings "
        "and does not grant access.",
        "3. Each item includes kind, id, name, operation and input_schema. A display name "
        "cannot replace an id. SOP instructions cannot replace a schema.",
        "4. Use tool_invoke for business tools and capability_invoke for extensions. "
        "Follow the respective argument schemas and rely on actual results. Do not ask "
        "again for facts established by known_slots, user input or previous results.",
        "There is no separate capability_search. Do not use v2 capabilities parameters "
        "or the action/tool_name JSON protocol.",
        "## Available functions",
    ]
    for name, spec in PROXY_TOOLS.items():
        if name in enabled:
            schema = json.dumps(spec["parameters"], ensure_ascii=False, separators=(",", ":"))
            lines.append(f"- mcp__staffdeck__{name}: {spec['description']} Input schema: {schema}")
    if "tool_invoke" in enabled:
        lines.append(
            'Example: mcp__staffdeck__tool_invoke({"tool_id":"<id from describe>",'
            '"arguments":{...}}). Replace all placeholders before submitting.'
        )
    lines.extend([
        'Extensions: mcp__staffdeck__capability_invoke({"operation":"<versioned operation>",'
        '"resource_id":"<returned id>","arguments":{...}}).',
        "general_skill_read loads instructions; it does not run scripts. Use an available "
        "business tool or sandbox_execute to perform an operation.",
        "## Error handling",
        "Unknown proxy or operation: check this list and the operation returned by describe. "
        "Do not guess or repeat the same call.",
        "Unbound resource: check describe. If still unavailable, pause and explain the "
        "configuration problem. Discovery does not grant access.",
        "Access denied or revoked: stop. Never bypass permissions with another tool.",
        "Invalid arguments: check fields, types and nesting against the schema and known_slots. "
        "Ask for missing facts rather than using placeholders.",
        "Expired execution context: stop using it and wait for a new run. If a write has "
        "OUTCOME_UNKNOWN, check its receipt; do not resubmit.",
        "Only retry an explicitly retryable error after a relevant state or argument change. "
        "Preserve context and pause on repeated failures of the same kind.",
    ])
    if kind == "sop" and (names is None or "submit_step_result" in enabled):
        lines.append(
            "Use mcp__staffdeck__submit_step_result for SOP control, not business actions. "
            "Submit completed only when required slots are filled and all mandatory calls succeeded."
        )
    else:
        lines.append("For ordinary chat, reply directly without a finish or SOP submission call.")
    if names is None or "external_task_status" in enabled:
        lines.append(
            "An accepted/detached result means the task was accepted, not completed. "
            "Check mcp__staffdeck__external_task_status with the StaffDeck task_id from the "
            "receipt. Do not submit the original tool again."
        )
    return "\n".join(lines)
