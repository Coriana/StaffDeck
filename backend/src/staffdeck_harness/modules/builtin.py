"""Built-in modules: the shipped implementation of every slot in the architecture.

Each entry is *one* manifest + *one* provider object. Deployments may disable
any of them (``harness_disabled_modules``) and third parties add more through the
``staffdeck_harness.modules`` entry-point group. Hosts resolve providers from the
registry, never by import.

Provider object contracts (duck-typed, documented on the host that consumes them):

- capability providers   ``invoke(host, inv) -> ModuleResult``   (see capabilities.host)
- interaction modules     ``handlers: dict[str, Handler]``       (see interactions.pipeline_host)
- handoff modules         ``AssignmentStrategy`` / ``Notifier`` / ``ReplyResolver``
- channel adapters        the legacy ``ChannelAdapter`` Protocol object
- observers               ``on_event(tenant_id, session_id, event_type, payload)``
- engines                 ``open(loop, request, agent_id) -> HarnessV2Engine``
- security profiles       ``build(settings) -> SecurityProfile``
"""

from __future__ import annotations

from typing import Any, Mapping

from staffdeck_harness.composition.compiler import DEFAULT_HOOKS
from staffdeck_harness.contracts.manifest import ModuleKind, SlotName
from staffdeck_harness.modules.registry import ModuleRegistry, manifest

CHANNEL_LABEL = {"feishu": "Feishu", "dingtalk": "DingTalk", "wecom": "WeCom", "wechat": "WeChat", "wechat_kf": "WeChat Customer Service"}


# --------------------------------------------------------------------------- capability providers

class LocalCapabilityProvider:
    """Public SPI adapter: storage and implementation remain behind the host service port."""

    def invoke(self, context: Any, inv: Any) -> Any:
        return context.call_local()

    def http_definition(self, context, inv):
        return context.local_http_definition() if context.local_http_definition else None


class KnowledgeProvider(LocalCapabilityProvider):
    module_id = "knowledge.local"

    def publication_targets(self, context):
        from app.api.knowledge_bases import list_knowledge_bases
        from app.security.api_policy import resource_ref
        from app.security.module_policy import require_resource
        from fastapi import HTTPException
        targets = []
        for row in list_knowledge_bases(tenant_id=context.user.tenant_id, agent_id=None, db=context.db):
            ref = resource_ref(context.db, context.user.tenant_id, "knowledge_base", row.id)
            if ref is None or row.status != "active":
                continue
            try:
                require_resource(context.user, ref, "manage", module="knowledge")
            except HTTPException as exc:
                if exc.status_code != 403:
                    raise
                continue
            targets.append({"id": row.id, "name": row.name})
        from staffdeck_harness.contracts.security import ResourceRef
        try:
            require_resource(context.user, ResourceRef("knowledge_base", "new-default-knowledge-base", context.user.tenant_id),
                             "create", module="knowledge")
            default_allowed = True
        except HTTPException as exc:
            if exc.status_code != 403:
                raise
            default_allowed = False
        return {"targets": targets, "can_use_default": default_allowed}

    def publish_document(self, context, payload):
        from app.security.api_policy import resource_ref
        from app.security.module_policy import require_resource
        from staffdeck_harness.contracts.security import ResourceRef
        from fastapi import HTTPException
        target_id = payload.get("knowledge_base_id")
        ref = resource_ref(context.db, context.user.tenant_id, "knowledge_base", target_id) if target_id else ResourceRef(
            "knowledge_base", "new-default-knowledge-base", context.user.tenant_id)
        if ref is None:
            raise HTTPException(404, "The target knowledge base does not exist.")
        require_resource(context.user, ref, "edit" if target_id else "create", module="knowledge")
        from app.api.knowledge import upload_document
        from app.knowledge.schema import KnowledgeDocumentUploadRequest
        result = upload_document(KnowledgeDocumentUploadRequest.model_validate(payload),
                                 agent_id=None, db=context.db, current_user=context.user)
        return result.model_dump(mode="json")


class GeneralSkillProvider(LocalCapabilityProvider):
    module_id = "general_skill.local"


class ToolProvider(LocalCapabilityProvider):
    module_id = "tool.local"

    def http_definition(self, context, inv):
        if inv.binding_id == 'lark_cli':
            return None
        return super().http_definition(context, inv)


class SandboxProvider(LocalCapabilityProvider):
    module_id = "sandbox.local"


# --------------------------------------------------------------------------- interactions

class DefaultInteractions:
    """Persona / memory / SOP slice / allowlist / ledger / citations / supervisor / handoff-detect."""

    module_id = "interaction.default"

    @property
    def handlers(self) -> Mapping[str, Any]:
        from staffdeck_harness.interactions.pipeline_host import DEFAULT_HANDLERS

        return DEFAULT_HANDLERS


class InteractionComponent:
    def __init__(self, handler: str):
        from staffdeck_harness.interactions.pipeline_host import DEFAULT_HANDLERS

        self.handlers = {handler: DEFAULT_HANDLERS[handler]}


# --------------------------------------------------------------------------- observers

class TraceObserver:
    """Mirrors relayed Harness v3 events into the legacy trace vocabulary (already done by the relay's trace sink); kept as the canonical observer id."""

    name = "observer.trace"

    def on_event(self, tenant_id: str, session_id: str, event_type: str, payload: Mapping[str, Any]) -> None:
        return None


class FeedbackObserver:
    name = "observer.feedback"

    def on_event(self, tenant_id: str, session_id: str, event_type: str, payload: Mapping[str, Any]) -> None:
        # Feedback analysis is enqueued by the legacy finalize path; the observer exists so a
        # deployment can swap in a different consumer without touching the relay.
        return None


# --------------------------------------------------------------------------- engines

class HarnessV3BridgeEngine:
    module_id = "engine.harness_v3"

    def open(self, loop: Any, request: Any, agent_id: str | None) -> Any:
        from app.config import get_settings
        from staffdeck_harness.bridge.engine_host import HarnessV3Engine, get_runtime

        return HarnessV3Engine(loop, runtime=get_runtime(get_settings()))


# --------------------------------------------------------------------------- security

class OssLocalProfileModule:
    module_id = "security.oss_local"

    def build(self, settings: Any) -> Any:
        from staffdeck_harness.security.oss_local import build_oss_local_profile

        return build_oss_local_profile()


class BusinessBaseProfileModule:
    module_id = "security.business_base"

    def build(self, settings: Any) -> Any:
        from staffdeck_harness.security.profile import build_profile

        return build_profile(settings)


def register(registry: ModuleRegistry, ctx: Mapping[str, Any]) -> None:
    from staffdeck_harness.modules import kernel
    from staffdeck_harness.composition.local_sources import register_sources

    register_sources(registry)
    from staffdeck_harness.runtime.workspace import LocalWorkspaceModule
    registry.install(manifest("workspace.local", "Local workspace", kind=ModuleKind.TRUSTED,
        slots=[SlotName.RUNTIME_WORKSPACE], metadata={"switchable": True,
            "exports_features": ["workspace.files", "workspace.commands", "workspace.packages", "workspace.artifacts"]}),
        LocalWorkspaceModule(), slot=SlotName.RUNTIME_WORKSPACE)
    from staffdeck_harness.runtime.services import LocalRuntimeServicesModule
    registry.install(manifest("runtime.services.local", "Local run data service", kind=ModuleKind.TRUSTED,
        slots=[SlotName.RUNTIME_SERVICES], metadata={"switchable": True,
        "exports_features": ["storage.oss.runtime", "storage.oss.resources", "runtime.background_sessions", "runtime.execution-records/v1"]}),
        LocalRuntimeServicesModule(), slot=SlotName.RUNTIME_SERVICES)

    settings = ctx.get("settings")
    from staffdeck_harness.runtime.control_auth import _load
    control_spec = str(getattr(settings, "harness_control_auth_provider", "") or "")
    control_auth = _load(control_spec) if control_spec else None
    registry.install(manifest("control.authentication", "Control authentication (Deployment Configuration)", kind=ModuleKind.KERNEL,
        slots=[SlotName.RUNTIME_KERNEL], metadata={"exports_features":
            list(getattr(control_auth, "features", ())) if control_auth else ["control.identity.local"]}),
        control_auth, slot=SlotName.RUNTIME_KERNEL)
    profile_name = str(getattr(settings, "security_profile", None) or "OSS_LOCAL").upper()

    # L3 capability providers (attach to staff.capability; SOP slots reuse them through the compiler)
    registry.install(manifest("knowledge.local", "Knowledge retrieval", summary="Searches the knowledge bases assigned to the employee and returns sources.", kind=ModuleKind.CODE, slots=[SlotName.STAFF_CAPABILITY, SlotName.SOP_SLOT_KNOWLEDGE], provides=["knowledge.search/v1"], policy_actions=["knowledge.search/v1"]), KnowledgeProvider(), slot=SlotName.STAFF_CAPABILITY)
    registry.install(manifest("general_skill.local", "General skills", summary="Loads instructions and files from the skill packages assigned to the employee.", kind=ModuleKind.CODE, slots=[SlotName.STAFF_CAPABILITY, SlotName.SOP_SLOT_SKILL], provides=["general_skill.consume/v1"], policy_actions=["general_skill.consume/v1"]), GeneralSkillProvider(), slot=SlotName.STAFF_CAPABILITY)
    registry.install(manifest("tool.local", "Business tools", summary="Calls HTTP endpoints, MCP services and other agents.", kind=ModuleKind.CODE, slots=[SlotName.STAFF_CAPABILITY, SlotName.SOP_SLOT_ACTION], provides=["tool.invoke/v1", "mcp.invoke/v1", "a2a.invoke/v1"], policy_actions=["tool.invoke/v1", "mcp.invoke/v1", "a2a.invoke/v1"]), ToolProvider(), slot=SlotName.STAFF_CAPABILITY)
    registry.install(manifest("sandbox.local", "Execution sandbox", summary="Runs commands, reads and writes files and collects artifacts in an isolated workspace.", kind=ModuleKind.TRUSTED, slots=[SlotName.STAFF_CAPABILITY, SlotName.SOP_SLOT_ACTION], provides=["sandbox.execute/v1", "artifact.publish/v1"], policy_actions=["sandbox.execute/v1"], metadata={"switchable": True, "resource_free": True}), SandboxProvider(), slot=SlotName.STAFF_CAPABILITY)
    registry.mark_guarded(SlotName.STAFF_CAPABILITY)
    for module_id in ('knowledge.local', 'general_skill.local', 'tool.local'):
        item = registry.get(module_id)
        registry.replace_provider(module_id, item.provider, metadata={
            'catalog_contract': 'catalog.descriptor.local/v1',
            'resource_namespaces': ['local']})

    # L4 interactions (hooks)
    components = {h.handler: f"interaction.{h.handler.replace('.', '_')}" for h in DEFAULT_HOOKS}
    labels = {
        "persona": "Employee persona", "memory.recall": "Memory recall",
        "sop.execution_slice": "Current workflow step", "activation.allowlist": "Activation scope",
        "capability.pep": "Authorization check", "ledger.record": "Invocation log",
        "citations.collect": "Knowledge citations", "sop.output_supervisor": "Workflow output review",
        "handoff.detect": "Handoff detection",
    }
    registry.install(manifest("interaction.default", "Default conversation rules", summary="Combines persona, memory, workflow, authorization, supervision and handoff hooks.", kind=ModuleKind.CODE, slots=[SlotName.STAFF_INTERACTION], provides=["hook.contribute/v1"], hooks=DEFAULT_HOOKS, metadata={"members": list(components.values())}), DefaultInteractions(), slot=SlotName.STAFF_INTERACTION)
    for hook in DEFAULT_HOOKS:
        registry.install(manifest(components[hook.handler], labels[hook.handler], kind=ModuleKind.CODE, slots=[SlotName.STAFF_INTERACTION], provides=["hook.contribute/v1"], hooks=[hook]), InteractionComponent(hook.handler), slot=SlotName.STAFF_INTERACTION)

    # L4 runtime memory (recall provider; capture stays async for the builtin). Not wrapped in
    # try/except on purpose: a memory module that fails to register must fail the assembly loudly.
    from staffdeck_harness.memory import install as install_memory

    install_memory(registry, settings)
    registry.mark_guarded(SlotName.RUNTIME_MEMORY)

    # L4 handoff slots
    from staffdeck_harness.handoff.core import ChannelCommandReplyResolver, ChannelNotifier, DefaultAssignment, WebInboxNotifier, WebReplyResolver

    registry.install(manifest("handoff.assignment.default", "Default handoff assignment", summary="Selects a handler when a task requires human assistance.", kind=ModuleKind.CODE, slots=[SlotName.HANDOFF_ASSIGNMENT], provides=["handoff.assign/v1"]), DefaultAssignment(), slot=SlotName.HANDOFF_ASSIGNMENT)
    registry.install(manifest("handoff.notifier.web", "Inbox notifications", summary="Notifies handlers through the web inbox.", kind=ModuleKind.CODE, slots=[SlotName.HANDOFF_NOTIFIER], provides=["handoff.request/v1"]), WebInboxNotifier(), slot=SlotName.HANDOFF_NOTIFIER)
    try:
        from app.channels.service_outbox import HANDOFF_NOTIFY_CHANNELS
    except Exception:  # channel package optional
        HANDOFF_NOTIFY_CHANNELS = frozenset()
    for ch in ("feishu", "dingtalk", "wecom", "wechat"):
        supported = ch in HANDOFF_NOTIFY_CHANNELS
        summary = (
            f"Notifies handlers through {CHANNEL_LABEL[ch]}."
            if supported else f"Direct notifications are unavailable for {CHANNEL_LABEL[ch]}."
        )
        registry.install(manifest(f"handoff.notifier.{ch}", f"{CHANNEL_LABEL[ch]} Notification", summary=summary, kind=ModuleKind.CODE, slots=[SlotName.HANDOFF_NOTIFIER], provides=["handoff.request/v1"], metadata={"supported": supported}), ChannelNotifier(ch), slot=SlotName.HANDOFF_NOTIFIER, enabled=supported)
    registry.install(manifest("handoff.reply.web", "Web replies", summary="Resumes the employee conversation after a handler replies in the console.", kind=ModuleKind.CODE, slots=[SlotName.HANDOFF_REPLY_ENDPOINT], provides=["handoff.reply/v1"], policy_actions=["handoff.reply/v1"]), WebReplyResolver(), slot=SlotName.HANDOFF_REPLY_ENDPOINT)
    registry.install(manifest("handoff.reply.channel_command", "Channel replies", summary="Accepts a handler reply through a linked messaging channel.", kind=ModuleKind.CODE, slots=[SlotName.HANDOFF_REPLY_ENDPOINT], provides=["handoff.reply/v1"], policy_actions=["handoff.reply/v1"]), ChannelCommandReplyResolver(), slot=SlotName.HANDOFF_REPLY_ENDPOINT)
    registry.mark_guarded(SlotName.HANDOFF_REPLY_ENDPOINT)
    registry.mark_guarded(SlotName.HANDOFF_ASSIGNMENT)
    registry.mark_guarded(SlotName.HANDOFF_NOTIFIER)

    # L5 channel adapters (legacy registry objects, surfaced as modules)
    try:
        from app.channels.adapters.base import get_builtin_channel_adapter
        import app.channels.adapters.dingtalk, app.channels.adapters.feishu, app.channels.adapters.wechat, app.channels.adapters.wechat_kf, app.channels.adapters.wecom  # noqa: E401,F401  registration side effects

        for ch in ("feishu", "dingtalk", "wecom", "wechat", "wechat_kf"):
            try:
                adapter = get_builtin_channel_adapter(ch)
            except ValueError:
                continue
            registry.install(manifest(f"channel.{ch}", f"{CHANNEL_LABEL.get(ch, ch)} Access", summary=f"Receives messages and delivers replies through {CHANNEL_LABEL.get(ch, ch)}.", kind=ModuleKind.CODE, slots=[SlotName.STAFF_CHANNEL], provides=["channel.receive/v1", "channel.send/v1"], policy_actions=["channel.receive/v1", "channel.send/v1"], metadata={"requires_features": ["runtime.background_sessions", "channel.routing"]}), adapter, slot=SlotName.STAFF_CHANNEL)
    except Exception:  # channel package optional in some deployments
        pass
    registry.mark_guarded(SlotName.STAFF_CHANNEL)

    # observers
    registry.install(manifest("observer.trace", "Execution traces", summary="Records the execution of each turn for later review.", kind=ModuleKind.TRUSTED, slots=[SlotName.EVENT_OBSERVER], provides=["event.observe/v1"]), TraceObserver(), slot=SlotName.EVENT_OBSERVER)
    registry.install(manifest("observer.feedback", "Feedback collection", summary="Collects user feedback to guide improvements.", kind=ModuleKind.CODE, slots=[SlotName.EVENT_OBSERVER], provides=["event.observe/v1"]), FeedbackObserver(), slot=SlotName.EVENT_OBSERVER)

    # engines: exactly one active
    registry.install(manifest("engine.harness_v3", "StaffDeck execution service", summary="Runs the unified task loop in an independent process.", kind=ModuleKind.TRUSTED, slots=[SlotName.RUNTIME_ENGINE], provides=["runtime.turn/v1"], policy_actions=["staff.use/v1"]), HarnessV3BridgeEngine(), slot=SlotName.RUNTIME_ENGINE)
    registry.mark_guarded(SlotName.RUNTIME_ENGINE)

    # security: exactly one active
    registry.install(manifest("security.oss_local", "Local authorization", summary="Checks tenant, role, employee ownership and assigned resources.", kind=ModuleKind.KERNEL, slots=[SlotName.SECURITY_PEP]), OssLocalProfileModule(), slot=SlotName.SECURITY_PEP, enabled=profile_name == "OSS_LOCAL")
    registry.install(manifest("security.business_base", "Enterprise authorization", summary="Checks the enterprise permission service. Rejects requests if authorization is unavailable.", kind=ModuleKind.KERNEL, slots=[SlotName.SECURITY_PEP]), BusinessBaseProfileModule(), slot=SlotName.SECURITY_PEP, enabled=profile_name == "BUSINESS_BASE")

    # Kernel / trusted leaves: registered so the module tree is complete and disable-able, never swappable.
    kernel.register(registry, ctx)
    for mid, name in (("security.oss_local", "OSS_LOCAL"), ("security.business_base", "BUSINESS_BASE")):
        item = registry.get(mid)
        registry.replace_provider(mid, item.provider, metadata={"security_profile": name})
