"""Kernel (K) and trusted (T) modules that are not swappable but are still *registered*.

Registering them serves three purposes:

1. the module tree is complete — every leaf of the reference architecture is a
   real registry entry with a manifest, contract version and PEP marker;
2. ``seal()`` validates their contracts and dependencies like any other module;
3. they can be *disabled* for a deployment (e.g. no scheduler, no team
   delegation) without code changes — but never replaced by a tenant plugin.

Each provider object exposes a small, explicit surface so the host that owns
the concept can resolve it from the registry instead of importing it.
"""

from __future__ import annotations

from typing import Any, Mapping

from staffdeck_harness.contracts.manifest import ModuleKind, SlotName
from staffdeck_harness.modules.registry import ModuleRegistry, manifest
from staffdeck_harness.sop.module import SopRuntimeModule  # noqa: F401 compatibility export


class PersonaModule:
    module_id = "staff.persona"

    def render(self, db: Any, tenant_id: str, agent: Any) -> str | None:
        from staffdeck_harness.composition.staff import _persona

        return _persona(db, tenant_id, agent)


class ModelRouteModule:
    module_id = "staff.model_route"

    def route(self, db: Any, tenant_id: str, agent_id: str | None) -> Mapping[str, str]:
        from staffdeck_harness.composition.projection import agent_model_route

        return agent_model_route(db, tenant_id, agent_id)


class CompositionProjectionModule:
    module_id = "composition.projection"

    def project(self, db: Any, tenant_id: str, agent_id: str | None):
        from staffdeck_harness.composition.staff import project_staff

        return project_staff(db, tenant_id, agent_id)


class CompositionCompilerModule:
    module_id = "composition.compiler"

    def compile(self, staff: Any, **kw: Any):
        from staffdeck_harness.composition.compiler import CompositionCompiler

        return CompositionCompiler().compile(staff, **kw)


class SopDefinitionModule:
    module_id = "sop.definition"

    def slots(self, content: Mapping[str, Any]):
        from staffdeck_harness.composition.slots import sop_slots

        return sop_slots(content)


class SopSlotResolverModule:
    module_id = "sop.slots"

    def resolve(self, declarations: Any, staff_bindings: Mapping[str, str], **kw: Any):
        from staffdeck_harness.composition.slots import resolve_slots

        return resolve_slots(declarations, staff_bindings, **kw)


class HandoffCoreModule:
    module_id = "handoff.core"

    def build(self, db: Any, guard: Any):
        from staffdeck_harness.handoff.core import build_handoff_core

        return build_handoff_core(db, guard)


class CancellationModule:
    module_id = "runtime.cancellation"

    def is_cancelled(self, session_id: str, turn_id: str, *, db: Any = None) -> bool:
        from app.core.cancellation import is_chat_turn_cancelled

        return is_chat_turn_cancelled(session_id, turn_id, db=db)


class TeamProviderModule:
    module_id = "team.provider"

    def planner_context(self, db: Any, team: Any):
        from app.teams.wakeup import build_team_planner_context

        return build_team_planner_context(db, team)

    def publish(self, db: Any, **kwargs: Any):
        from app.teams.wakeup import publish_team_planner_frames

        return publish_team_planner_frames(db, **kwargs)


class WebIngressModule:
    module_id = "ingress.web"
    routes = ("/api/chat/turn", "/api/chat/stream")

    def accept(self, request: Any):
        return request


class PublicApiIngressModule(WebIngressModule):
    module_id = "ingress.public_api"
    routes = ("/api/v1/*",)


class SchedulerIngressModule(WebIngressModule):
    module_id = "ingress.scheduler"

    def dispatch(self, *a: Any, **kw: Any):
        from app.scheduled_tasks.service import start_scheduled_task_async

        return start_scheduled_task_async(*a, **kw)


class ChannelHostModule:
    module_id = "channel.host"

    def __init__(self, registry=None):
        self.registry = registry

    def preflight_module(self, config):
        if self.registry is None:
            return
        # The routing host is also used by web/team workflows. Its presence
        # alone does not mean a native channel consumer is installed/enabled.
        if not any(item.manifest.module_id != self.module_id and callable(getattr(item.provider, 'normalize', None))
                   for item in self.registry.providers(SlotName.STAFF_CHANNEL)):
            return
        identity = self.registry.provider(SlotName.IDENTITY_SOURCE)
        check = getattr(identity.provider, "preflight_channel", None) if identity else None
        if callable(check):
            check()

    def build(self, db: Any, profile: Any):
        from staffdeck_harness.channels.host import ChannelHost

        return ChannelHost(db, profile)


class RuntimeCoordinatorModule:
    module_id = "runtime.coordinator"

    def loop(self, db: Any, **kw: Any):
        from app.core.agent_loop import AgentLoop

        return AgentLoop(db, **kw)


class HarnessV3CoreModule:
    """The external Harness v3 engine itself (Node). Version pinned by the vendored checkout."""

    module_id = "harness_v3.core"

    def __init__(self, root: str = "") -> None:
        self.root = root

    def version(self) -> str:
        import json
        import os
        from pathlib import Path

        root = self.root or os.environ.get("HARNESS_V3_ROOT", "")
        try:
            return str(json.loads(Path(root, "apps", "cli", "package.json").read_text()).get("version") or "unknown")
        except Exception:
            return "unknown"


class InvocationLedgerModule:
    module_id = "ledger.invocation"
    name = "ledger.invocation"

    def ledger(self, db: Any):
        from staffdeck_harness.capabilities.ledger import InvocationLedger

        return InvocationLedger(db)

    def on_event(self, tenant_id: str, session_id: str, event_type: str, payload: Any) -> None:
        # The ledger is written by the capability host itself; as an observer it only listens.
        return None


def register(registry: ModuleRegistry, ctx: Mapping[str, Any]) -> None:
    K, T = ModuleKind.KERNEL, ModuleKind.TRUSTED
    registry.install(manifest("staff.persona", "Employee persona", summary="Defines the role, personality and communication style of each employee.", kind=K, slots=[SlotName.STAFF_MODEL_ROUTE]), PersonaModule(), slot=SlotName.STAFF_MODEL_ROUTE)
    registry.install(manifest("staff.model_route", "Model routing", summary="Chooses models for default responses, routing and step execution.", kind=K, slots=[SlotName.STAFF_MODEL_ROUTE], provides=["model.use/v1"], policy_actions=["model.use/v1"]), ModelRouteModule(), slot=SlotName.STAFF_MODEL_ROUTE)
    registry.mark_guarded(SlotName.STAFF_MODEL_ROUTE)
    registry.install(manifest("composition.projection", "Employee configuration", summary="Combines the employee profile, models, resources, workflows, channels and teams.", kind=K, slots=[SlotName.STAFF_SOP]), CompositionProjectionModule(), slot=SlotName.STAFF_SOP)
    registry.install(manifest("composition.compiler", "Validate and publish", summary="Checks the employee configuration and builds a version for conversations.", kind=K, slots=[SlotName.STAFF_SOP]), CompositionCompilerModule(), slot=SlotName.STAFF_SOP)
    registry.install(manifest("sop.definition", "Workflow definition", summary="Defines workflow steps, transitions, triggers and required resources.", kind=ModuleKind.CONTENT, slots=[SlotName.SOP_SLOT_CONTROL], provides=["sop.execute/v1"], policy_actions=["sop.execute/v1"]), SopDefinitionModule(), slot=SlotName.SOP_SLOT_CONTROL)
    registry.install(manifest("sop.slots", "Workflow resources", summary="Matches workflow requirements to the resources assigned to the employee.", kind=K, slots=[SlotName.SOP_SLOT_CONTROL]), SopSlotResolverModule(), slot=SlotName.SOP_SLOT_CONTROL)
    registry.mark_guarded(SlotName.SOP_SLOT_CONTROL)
    registry.install(manifest("sop.runtime", "Workflow execution", summary="Runs, pauses and resumes each workflow instance.", kind=T, slots=[SlotName.RUNTIME_SOP], provides=["sop.lifecycle/v2"], policy_actions=["sop.execute/v1"], metadata={"switchable": True}), SopRuntimeModule(), slot=SlotName.RUNTIME_SOP)
    registry.mark_guarded(SlotName.RUNTIME_SOP)
    registry.install(manifest("handoff.core", "Human handoff", summary="Tracks requests for human assistance and resumes the conversation after a reply.", kind=T, slots=[SlotName.HANDOFF_ASSIGNMENT], provides=["handoff.request/v1", "handoff.assign/v1", "handoff.reply/v1"], policy_actions=["handoff.request/v1", "handoff.assign/v1", "handoff.reply/v1"]), HandoffCoreModule(), slot=SlotName.HANDOFF_ASSIGNMENT)
    registry.install(manifest("runtime.cancellation", "Cancel and resume", summary="Handles interruptions and saves the context needed to continue a task.", kind=T, slots=[SlotName.HANDOFF_ASSIGNMENT]), CancellationModule(), slot=SlotName.HANDOFF_ASSIGNMENT)
    registry.install(manifest("team.provider", "Team collaboration", summary="Coordinates employees working together on shared tasks.", kind=ModuleKind.CODE, slots=[SlotName.STAFF_TEAM], provides=["team.delegate/v1"], policy_actions=["team.delegate/v1"], metadata={"requires_slots": ["source.staff", "source.identity", "runtime.services"]}), TeamProviderModule(), slot=SlotName.STAFF_TEAM)
    registry.mark_guarded(SlotName.STAFF_TEAM)
    registry.install(manifest("ingress.web", "Web chat", summary="Receives requests from the web console and streams responses.", kind=ModuleKind.CODE, slots=[SlotName.STAFF_INGRESS], provides=["runtime.turn/v1"], policy_actions=["staff.use/v1"]), WebIngressModule(), slot=SlotName.STAFF_INGRESS)
    registry.install(manifest("ingress.public_api", "Public API", summary="Accepts conversation requests from external applications.", kind=ModuleKind.CODE, slots=[SlotName.STAFF_INGRESS], provides=["runtime.turn/v1"], policy_actions=["staff.use/v1"]), PublicApiIngressModule(), slot=SlotName.STAFF_INGRESS)
    registry.install(manifest("ingress.scheduler", "Scheduled tasks", summary="Starts tasks according to the configured schedule.", kind=ModuleKind.CODE, slots=[SlotName.STAFF_INGRESS], provides=["runtime.turn/v1"], policy_actions=["staff.use/v1"]), SchedulerIngressModule(), slot=SlotName.STAFF_INGRESS)
    registry.mark_guarded(SlotName.STAFF_INGRESS)
    registry.install(manifest("channel.host", "Message routing", summary="Receives incoming messages and routes replies to the originating channel.", kind=T, slots=[SlotName.STAFF_CHANNEL], provides=["channel.receive/v1", "channel.send/v1"], policy_actions=["channel.receive/v1", "channel.send/v1"], metadata={"exports_features": ["channel.routing"], "requires_features": ["runtime.background_sessions"]}), ChannelHostModule(registry), slot=SlotName.STAFF_CHANNEL)
    registry.install(manifest("runtime.coordinator", "Conversation coordinator", summary="Manages each turn, from task planning and workflow progress to the final reply.", kind=K, slots=[SlotName.RUNTIME_KERNEL]), RuntimeCoordinatorModule(), slot=SlotName.RUNTIME_KERNEL)
    registry.install(manifest("harness_v3.core", "Harness v3 core", summary="Runs the StaffDeck task loop in a separate process.", kind=K, slots=[SlotName.RUNTIME_KERNEL]), HarnessV3CoreModule(str(getattr(ctx.get("settings"), "harness_v3_root", "") or "")), slot=SlotName.RUNTIME_KERNEL, enabled=bool(getattr(ctx.get("settings"), "harness_v3_enabled", False)))
    registry.install(manifest("ledger.invocation", "Invocation log", summary="Records each capability call, its status and its result.", kind=T, slots=[SlotName.EVENT_OBSERVER], provides=["event.observe/v1"]), InvocationLedgerModule(), slot=SlotName.EVENT_OBSERVER)
