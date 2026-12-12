"""Show the tools available to a step and explain how to recover from a wrong call.

One trace had 11 REQUIRED_CAPABILITY_NOT_INVOKED and two UNSUPPORTED_CAPABILITY
errors because the model had to guess which tool ID and operation to use.
"""
from app.core.task_request_compiler import TaskRequirement
from staffdeck_harness.bridge.task_agent import _bound_resource_hint, _step_prompt
from staffdeck_harness.composition.compiler import CompositionCompiler
from staffdeck_harness.interactions.pipeline_host import PipelineState
from staffdeck_harness.capabilities.host import PROXY_TOOLS
from tests_harness.test_capability_host_hardening import (  # noqa: F401
    db as db, _cap, _ctx, _host, _install_registry, _RecordingProvider, _staff, _tool)

RES = [
    {"kind": "tool", "id": "tool_gwas", "name": "breeding_demo_mcp.gwas.run",
     "input_schema": {"type": "object", "properties": {"dataset": {}, "trait": {}, "model": {}},
                      "required": ["trait"]}},
    {"kind": "tool", "id": "tool_locus", "name": "breeding_demo_mcp.locus.aggregate",
     "input_schema": {"type": "object", "properties": {"top_n": {}}}},
    {"kind": "knowledge_base", "id": "kb_1", "name": "Excluded knowledge base",
     "input_schema": {"type": "object", "properties": {"query": {}}}},
]


def _req(**kw):
    base = dict(task_frame_id="tf1", kind="sop", goal="Identify the primary gene",
                required_capability_names=["breeding_demo_mcp.gwas.run"])
    base.update(kw)
    return TaskRequirement(**base)


def test_hint_lists_tool_ids_and_marks_the_required_one():
    hint = _bound_resource_hint(_req(), RES)
    assert "tool_id=tool_gwas" in hint and "tool_id=tool_locus" in hint
    assert "breeding_demo_mcp.gwas.run [Required for this step" in hint
    assert hint.count("[Required for this step") == 1
    assert "required=['trait']" in hint
    assert "Excluded knowledge base" not in hint
    assert "Do not guess an operation with capability_invoke" in hint


def test_hint_is_empty_without_tools():
    assert _bound_resource_hint(_req(), []) == ""
    assert _bound_resource_hint(_req(), None) == ""


def test_step_prompt_injects_resources_for_sop_steps():
    snap = CompositionCompiler(hooks=()).compile(_staff())
    prompt = _step_prompt(_req(current_user_message="Run"), PipelineState(snap), [], "",
                          system_tools=set(PROXY_TOOLS), bound_resources=RES)
    assert "# Business resources available for this step" in prompt
    assert "tool_id=tool_gwas" in prompt
    assert prompt.index("# Business resources available for this step") < prompt.index("# Execution rules")


def test_conversation_steps_do_not_get_the_sop_resource_block():
    snap = CompositionCompiler(hooks=()).compile(_staff())
    prompt = _step_prompt(TaskRequirement(task_frame_id="tf2", kind="conversation", goal="chat",
                                        current_user_message="Hello"), PipelineState(snap), [], "",
                          system_tools=set(PROXY_TOOLS), bound_resources=RES)
    assert "# Business resources available for this step" not in prompt


def test_missing_capability_error_points_at_tool_invoke(db, monkeypatch):
    tool = _tool(db, "tool_need")
    from app.agents.branching import ensure_private_resource_binding
    ensure_private_resource_binding(db, "t1", "a1", "tool", tool.id)
    db.commit()
    _install_registry(monkeypatch, _RecordingProvider())
    cap = _host(db, CompositionCompiler(hooks=()).compile(_staff([_cap("tool", tool.id)])))
    from staffdeck_harness.bridge.control import ExecutionHost
    runtime = ExecutionHost(cap, _req())
    result, _ = runtime.invoke_proxy(
        "submit_step_result", {"status": "completed", "reply_fragment": "done",
                               "next_step_id": None}, _ctx())
    assert not result.success and result.error["code"] == "REQUIRED_CAPABILITY_NOT_INVOKED"
    assert "tool_invoke" in result.error["message"]
    assert "failed or awaiting_user instead of completed" in result.error["message"]


def test_unsupported_capability_error_points_at_tool_invoke(db, monkeypatch):
    _install_registry(monkeypatch, _RecordingProvider())
    host = _host(db, CompositionCompiler(hooks=()).compile(_staff()))
    result, _ = host.invoke_proxy("capability_invoke", {"operation": "not.registered/v1",
                                                       "resource_id": "x", "arguments": {}}, _ctx())
    assert result.error["code"] == "UNSUPPORTED_CAPABILITY"
    assert "tool_invoke with tool_id" in result.error["message"]
    assert result.error["next_action"] == "capability_describe"
