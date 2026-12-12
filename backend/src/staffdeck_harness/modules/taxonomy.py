"""Big-module / small-module taxonomy.

The runtime registry is flat (one manifest per pluggable thing). The product
view groups those into the eight business modules of the reference
architecture, each with its sub-modules. This mapping is *data*, kept in one
place, so the admin API and the frontend tree render the same hierarchy, and
a deployment can re-parent a plugin without touching code paths that run.

    Big module ─── Sub-module ─── registry slot(s) / module ids

Kind letters follow the design: A code plugin, C content package, T trusted
service, K kernel.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Literal, Mapping

from staffdeck_harness.contracts.manifest import SlotName

PlacementSource = Literal["override", "taxonomy", "manifest", "slot", "none"]
UNPLACED_BIG = "unplaced"
UNPLACED_SUB = "unplaced.all"


@dataclass(frozen=True)
class SubModule:
    id: str
    name: str
    description: str
    kind: str                                      # A | C | T | K (dominant kind)
    slots: tuple[SlotName, ...] = ()               # registry slots that belong here
    module_ids: tuple[str, ...] = ()               # explicit registry modules that belong here
    legacy: tuple[str, ...] = ()                   # legacy backend areas this wraps (informational)


@dataclass(frozen=True)
class BigModule:
    id: str
    name: str
    description: str
    root: str                                      # the "root" node label from the diagram
    order: int
    subs: tuple[SubModule, ...] = ()
    pep: bool = True                               # guarded by the unified PEP
    edges: tuple[tuple[str, str], ...] = field(default_factory=tuple)  # (target big-module id, label)


TAXONOMY: tuple[BigModule, ...] = (
    BigModule(
        id="staff", name="Employee management", root="Employee definition and assembly", order=1,
        description="Configure roles, models, capabilities, workflows, channels and teams, then publish employees.",
        subs=(
            SubModule("staff.profile", "Employee profile", "Configure roles, communication styles and model selection.", "C", slots=(SlotName.STAFF_MODEL_ROUTE,), module_ids=("staff.persona", "staff.model_route"), legacy=("app.agents", "app.api.agents", "app.api.model_configs")),
            SubModule("staff.binding", "Resource assignments", "Assign capabilities, workflows, channels and teams. Changes take effect on the next turn.", "C", slots=(SlotName.STAFF_SOP,), module_ids=("composition.projection", "source.staff.local", "source.sop.local", "source.identity.local", "resource.catalog.local"), legacy=("agent_resource_bindings", "agent_model_bindings", "channel_bindings")),
            SubModule("staff.publish", "Publication and versions", "Validate configurations and publish or withdraw a version.", "K", module_ids=("composition.compiler",), legacy=("staffdeck_harness.composition.compiler",)),
        ),
        edges=(("sop", "Assign workflows"), ("interaction", "Configure interactions"), ("runtime", "Start execution")),
    ),
    BigModule(
        id="sop", name="Workflows", root="SOP management and execution", order=2,
        description="Define procedures and control how employees progress through them.",
        subs=(
            SubModule("sop.definition", "Workflow definitions", "Draft, publish and share steps, transitions, triggers and required capabilities.", "C", slots=(SlotName.SOP_SLOT_KNOWLEDGE, SlotName.SOP_SLOT_SKILL, SlotName.SOP_SLOT_ACTION, SlotName.SOP_SLOT_CONTROL), module_ids=("sop.definition", "sop.slots"), legacy=("app.skills", "app.api.skills")),
            SubModule("sop.runtime", "Execution and recovery", "Manage workflow instances, advance nodes and resume suspended tasks.", "T", slots=(SlotName.RUNTIME_SOP,), module_ids=("sop.runtime",), legacy=("staffdeck_harness.sop",)),
            SubModule("sop.supervision", "Workflow supervision", "Load the current step before execution and validate its output afterward.", "T", slots=(SlotName.STAFF_INTERACTION,), module_ids=("interaction.default",), legacy=("staffdeck_harness.interactions",)),
        ),
        edges=(("capability", "Resolve requirements"), ("runtime", "Provide step context")),
    ),
    BigModule(
        id="capability", name="Capabilities", root="Capability center", order=3,
        description="Search knowledge, use skills and tools, run commands and manage files. Every call is authorized and recorded.",
        subs=(
            SubModule("capability.knowledge", "Knowledge bases", "Index documents, retrieve relevant facts and cite sources.", "A", module_ids=("knowledge.local",), legacy=("app.knowledge",)),
            SubModule("capability.skill", "General skills", "Extend employee capabilities with skill packages.", "A", module_ids=("general_skill.local",), legacy=("app.general_skills",)),
            SubModule("capability.tool", "Business tools", "Call HTTP endpoints, MCP services or other agents.", "A", module_ids=("tool.local",), legacy=("app.tools",)),
            SubModule("capability.memory", "Memory", "Recall user and employee context and save new memories after chat.", "T", slots=(SlotName.RUNTIME_MEMORY,), module_ids=("memory.default",), legacy=("app.memory",)),
            SubModule("capability.execution", "Workspace and artifacts", "Control command execution, file access and artifact collection.", "T", module_ids=("sandbox.local",), legacy=("app.harness",)),
        ),
    ),
    BigModule(
        id="interaction", name="Interaction and collaboration", root="Human and team support", order=4,
        description="Assign work, notify handlers, wait for replies and coordinate teams.",
        subs=(
            SubModule("interaction.notification", "Notifications and replies", "Notify handlers and receive replies through the console and messaging channels.", "A", slots=(SlotName.HANDOFF_NOTIFIER, SlotName.HANDOFF_REPLY_ENDPOINT)),
            SubModule("interaction.human_task", "Handoff assignments", "Create tasks that require a human decision and assign a handler.", "T", slots=(SlotName.HANDOFF_ASSIGNMENT,), legacy=("app.core.human_handoff_service",)),
            SubModule("interaction.resume", "Interruption and resumption", "Pause while waiting for human input and resume when the reply arrives.", "T", module_ids=("handoff.core", "runtime.cancellation"), legacy=("app.api.chat._apply_handoff_reply",)),
            SubModule("interaction.team", "Team collaboration", "Delegate work to other employees in the team.", "A", slots=(SlotName.STAFF_TEAM,), module_ids=("team.provider",), legacy=("app.teams",)),
        ),
    ),
    BigModule(
        id="channel", name="Channels and triggers", root="Message delivery", order=5,
        description="Connect messaging platforms, the console, API and scheduled tasks.",
        subs=(
            SubModule("channel.im", "Messaging platforms", "Connect Feishu, DingTalk, WeCom and WeChat.", "A", slots=(SlotName.STAFF_CHANNEL,), legacy=("app.channels.adapters",)),
            SubModule("channel.external", "Web, API and CLI", "Accept requests from web chat, the public API and the command line.", "A", slots=(SlotName.STAFF_INGRESS,), module_ids=("ingress.web", "ingress.public_api"), legacy=("app.api.chat", "app.public_api")),
            SubModule("channel.scheduler", "Scheduled tasks", "Start work at configured times.", "A", module_ids=("ingress.scheduler",), legacy=("app.scheduled_tasks",)),
            SubModule("channel.message", "Message delivery", "Receive, deduplicate and route messages and deliver replies.", "T", module_ids=("channel.host",), legacy=("app.channels.service_durable_inbox", "app.channels.service_outbox")),
        ),
        edges=(("staff", "Select digital employee"),),
    ),
    BigModule(
        id="runtime", name="Conversation runtime", root="Execution coordinator", order=6,
        description="Receive requests, plan tasks, invoke capabilities and generate replies.",
        subs=(
            SubModule("runtime.coordinator", "Conversation coordinator", "Manage sessions, turns, workflow progress and responses.", "K", slots=(SlotName.RUNTIME_KERNEL,), module_ids=("runtime.coordinator",), legacy=("app.core.agent_loop", "app.core.harness_v2_engine")),
            SubModule("runtime.bridge", "Execution engine", "Provide a common AgentLoop interface with one active implementation.", "T", slots=(SlotName.RUNTIME_ENGINE,), legacy=("staffdeck_harness.bridge",)),
            SubModule("runtime.services", "Runtime services", "Provide session storage, tenant context and service connections.", "T", slots=(SlotName.RUNTIME_SERVICES, SlotName.RUNTIME_TRANSPORT, SlotName.RUNTIME_WORKSPACE, SlotName.RUNTIME_EXECUTION)),
            SubModule("runtime.agentloop", "Execution core", "Run the StaffDeck execution service in a separate process.", "K", module_ids=("harness_v3.core",)),
        ),
        edges=(("capability", "Invoke capability"), ("interaction", "Notification, forwarding or awaiting response"), ("channel", "Deliver reply"), ("governance", "Record events")),
    ),
    BigModule(
        id="governance", name="Operations", root="Monitoring and feedback", order=7,
        description="Review execution records, collect feedback and resolve incidents.",
        subs=(
            SubModule("governance.trace", "Execution traces", "Review how each turn was processed.", "T", module_ids=("observer.trace",), legacy=("app.observability", "app.api.traces")),
            SubModule("governance.feedback", "Feedback and improvement", "Collect feedback for analysis and improvement.", "A", module_ids=("observer.feedback",), legacy=("app.feedback", "app.api.evolution")),
            SubModule("governance.monitoring", "Invocation monitoring", "Record capability calls and review uncertain outcomes.", "T", module_ids=("ledger.invocation",), legacy=("harness_invocations", "app.core.harness_recovery")),
        ),
    ),
    BigModule(
        id="permission", name="Authorization", root="Policy enforcement", order=8, pep=False,
        description="Apply the selected deployment policy to every module.",
        subs=(
            SubModule("permission.oss_local", "Local authorization", "Check tenant, role, ownership and bindings.", "K", module_ids=("security.oss_local",), legacy=("app.security.permissions",)),
            SubModule("permission.business_base", "Enterprise authorization", "Delegate access decisions to the enterprise permission service.", "K", module_ids=("security.business_base",)),
        ),
    ),
)


def big_module_ids() -> list[str]:
    return [b.id for b in sorted(TAXONOMY, key=lambda b: b.order)]


SUB_INDEX: dict[str, tuple[BigModule, SubModule]] = {sub.id: (big, sub) for big in TAXONOMY for sub in big.subs}


def sub_ids() -> list[str]:
    return [sub.id for big in sorted(TAXONOMY, key=lambda b: b.order) for sub in big.subs]


def resolve_placement(module_id: str, slot: SlotName | None, *, category: str = "", override: str | None = None) -> tuple[BigModule, SubModule, PlacementSource] | None:
    """Where a module is displayed: operator override > curated taxonomy > manifest category > slot default."""

    if override and override in SUB_INDEX:
        big, sub = SUB_INDEX[override]
        return big, sub, "override"
    for big in TAXONOMY:
        for sub in big.subs:
            if module_id in sub.module_ids:
                return big, sub, "taxonomy"
    if category and category in SUB_INDEX:
        big, sub = SUB_INDEX[category]
        return big, sub, "manifest"
    if slot is not None:
        for big in TAXONOMY:
            for sub in big.subs:
                if slot in sub.slots:
                    return big, sub, "slot"
    return None


def sub_for(module_id: str, slot: SlotName) -> tuple[BigModule, SubModule] | None:
    hit = resolve_placement(module_id, slot)
    return (hit[0], hit[1]) if hit else None


FIXED_SLOTS = {SlotName.RUNTIME_ENGINE.value, SlotName.SECURITY_PEP.value}


def movable(module: Mapping) -> bool:
    """Engines / PEP providers and kernel entries stay where the taxonomy puts them."""

    return module.get("kind") != "K" and module.get("slot") not in FIXED_SLOTS


def tree(registry_modules: Iterable[dict], placements: Mapping[str, str] | None = None) -> list[dict]:
    """Merge the flat registry listing into the taxonomy tree for the API.

    ``placements`` are operator overrides (module_id → sub id) from the saved
    assembly; they only affect display, never resolution, so they need no
    restart.
    """

    placements = dict(placements or {})
    by_key: dict[tuple[str, str], list[dict]] = {}
    unplaced: list[dict] = []
    for raw in registry_modules:
        m = dict(raw)
        try:
            slot: SlotName | None = SlotName(m["slot"])
        except ValueError:
            slot = None
        m["movable"] = movable(m)
        override = placements.get(m["module_id"]) if m["movable"] else None
        hit = resolve_placement(m["module_id"], slot, category=str(m.get("category") or ""), override=override)
        if hit is None:
            m["placement"] = {"big_id": UNPLACED_BIG, "sub_id": UNPLACED_SUB, "source": "none"}
            unplaced.append(m)
            continue
        big, sub, source = hit
        m["placement"] = {"big_id": big.id, "sub_id": sub.id, "source": source}
        by_key.setdefault((big.id, sub.id), []).append(m)
    out: list[dict] = []
    for big in sorted(TAXONOMY, key=lambda b: b.order):
        subs = []
        for sub in big.subs:
            mods = by_key.get((big.id, sub.id), [])
            subs.append({
                "id": sub.id, "name": sub.name, "description": sub.description, "kind": sub.kind,
                "slots": [s.value for s in sub.slots], "legacy": list(sub.legacy),
                "modules": mods, "enabled": sum(1 for x in mods if x.get("enabled")), "total": len(mods),
            })
        out.append({
            "id": big.id, "name": big.name, "root": big.root, "description": big.description, "order": big.order, "pep": big.pep,
            "edges": [{"to": target, "label": label} for target, label in big.edges],
            "subs": subs,
            "enabled": sum(s["enabled"] for s in subs), "total": sum(s["total"] for s in subs),
        })
    if unplaced:
        out.append({
            "id": UNPLACED_BIG, "name": "Uncategorized modules", "root": "Uncategorized", "order": 99, "pep": False, "edges": [], "hint": "placeable",
            "description": "These installed modules have no category. Choose a category for each module. Changes take effect immediately.",
            "subs": [{"id": UNPLACED_SUB, "name": "Uncategorized", "description": "", "kind": "A", "slots": [], "legacy": [], "modules": unplaced, "enabled": sum(1 for x in unplaced if x.get("enabled")), "total": len(unplaced)}],
            "enabled": sum(1 for x in unplaced if x.get("enabled")), "total": len(unplaced),
        })
    return out


def tree_options() -> list[dict]:
    """Flat list of selectable sub-modules for the placement picker."""

    return [{"sub_id": sub.id, "big_id": big.id, "label": f"{big.name} › {sub.name}"} for big in sorted(TAXONOMY, key=lambda b: b.order) for sub in big.subs]
