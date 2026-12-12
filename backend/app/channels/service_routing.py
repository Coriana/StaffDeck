from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import or_, update
from sqlmodel import Session, select

from app.channels.service_identity import channel_label
from app.db.models import (
    ChannelBinding,
    ChannelBindingAgent,
    ChannelConvState,
    utc_now,
)

COMMAND_PREFIX = "/"

def help_text(channel: str) -> str:
    label = channel_label(channel)
    return (
        "Available commands:\n"
        "/list — List available employees\n"
        "/switch <name> — Switch employees\n"
        "/current — Show the current employee\n"
        "/handoff_reply <message> — Reply to a human handoff notification\n"
        f"/bind <code> — Link your {label} account to StaffDeck\n"
        f"/unbind — Unlink your {label} account from StaffDeck\n"
        "/help — Show these commands"
    )


# Legacy WeChat callers use the constant. Runtime replies use the binding's channel.
HELP_TEXT = help_text("wechat")


@dataclass
class ChannelCommand:
    kind: str  # list/current/help/switch/bind/unbind/handoff_reply
    query: str = ""


def parse_command(text: str) -> ChannelCommand | None:
    """Parse a case-insensitive slash command without changing the argument."""
    stripped = (text or "").strip()
    if not stripped.startswith(COMMAND_PREFIX):
        return None
    body = stripped[1:].strip()
    lowered = body.casefold()
    if lowered in {"list", "current", "help", "unbind"}:
        return ChannelCommand(kind=lowered)
    parts = body.split(maxsplit=1)
    if parts and parts[0].casefold() in {"bind", "switch", "handoff_reply"}:
        return ChannelCommand(kind=parts[0].casefold(), query=parts[1] if len(parts) == 2 else "")
    if len(parts) == 1 and body not in {"?", "？"}:
        return ChannelCommand(kind="switch", query=body)
    return ChannelCommand(kind="help")


def mounted_agents(db: Session, binding: ChannelBinding) -> list[ChannelBindingAgent]:
    """Exclude deleted employees. Use the original binding if no valid mounts remain."""
    rows = db.exec(
        select(ChannelBindingAgent)
        .where(ChannelBindingAgent.binding_id == binding.id,
               ChannelBindingAgent.tenant_id == binding.tenant_id)
        .order_by(ChannelBindingAgent.sort_order, ChannelBindingAgent.created_at)
    ).all()
    if rows:
        alive_ids = set(
            agent_names(db, binding.tenant_id, [row.agent_id for row in rows])
        )
        mounted = [row for row in rows if row.agent_id in alive_ids]
        if mounted:
            return mounted
    return [
        ChannelBindingAgent(
            tenant_id=binding.tenant_id,
            binding_id=binding.id,
            agent_id=binding.agent_id,
            is_default=True,
            sort_order=0,
        )
    ]


def default_agent_id(mounts: list[ChannelBindingAgent]) -> str:
    for mount in mounts:
        if mount.is_default:
            return mount.agent_id
    return mounts[0].agent_id


def agent_names(db: Session, tenant_id: str, agent_ids: list[str]) -> dict[str, str]:
    from staffdeck_harness.runtime.staff_directory import staff_names
    return staff_names(db, tenant_id, agent_ids)


def _get_conv_state(db: Session, binding: ChannelBinding, external_conv_id: str) -> ChannelConvState | None:
    return db.exec(
        select(ChannelConvState).where(
            ChannelConvState.binding_id == binding.id,
            ChannelConvState.external_conv_id == external_conv_id,
        )
    ).first()


def resolve_current_agent(
    db: Session,
    binding: ChannelBinding,
    external_conv_id: str,
) -> tuple[str, bool]:
    """Return the current employee ID and whether a stale selection was reset."""
    mounts = mounted_agents(db, binding)
    fallback = default_agent_id(mounts)
    state = _get_conv_state(db, binding, external_conv_id)
    if not state:
        db.add(
            ChannelConvState(
                tenant_id=binding.tenant_id,
                binding_id=binding.id,
                external_conv_id=external_conv_id,
                current_agent_id=fallback,
            )
        )
        db.flush()
        return fallback, False
    mounted_ids = {mount.agent_id for mount in mounts}
    if state.current_agent_id not in mounted_ids:
        state.current_agent_id = fallback
        state.updated_at = utc_now()
        db.add(state)
        db.flush()
        return fallback, True
    return state.current_agent_id, False


def set_current_agent(
    db: Session,
    binding: ChannelBinding,
    external_conv_id: str,
    agent_id: str,
    *,
    pin_until=None,
) -> None:
    """Update the route and optionally pin a manual choice until pin_until."""
    state = _get_conv_state(db, binding, external_conv_id)
    if state:
        state.current_agent_id = agent_id
        state.routing_revision += 1
        state.updated_at = utc_now()
        if pin_until is not None:
            state.manual_pin_until = pin_until
    else:
        state = ChannelConvState(
            tenant_id=binding.tenant_id,
            binding_id=binding.id,
            external_conv_id=external_conv_id,
            current_agent_id=agent_id,
            manual_pin_until=pin_until,
        )
    db.add(state)
    db.flush()


def route_revision(
    db: Session,
    binding: ChannelBinding,
    external_conv_id: str,
) -> tuple[str, int] | None:
    """Return the current route pointer and its compare-and-set revision."""
    state = _get_conv_state(db, binding, external_conv_id)
    if not state:
        return None
    return state.current_agent_id, state.routing_revision


def compare_and_set_current_agent(
    db: Session,
    binding: ChannelBinding,
    external_conv_id: str,
    *,
    expected_agent_id: str,
    expected_revision: int,
    agent_id: str,
) -> bool:
    """Apply an automatic route only while the inspected route is still current."""
    now = utc_now()
    result = db.exec(
        update(ChannelConvState)
        .where(
            ChannelConvState.binding_id == binding.id,
            ChannelConvState.external_conv_id == external_conv_id,
            ChannelConvState.current_agent_id == expected_agent_id,
            ChannelConvState.routing_revision == expected_revision,
            or_(
                ChannelConvState.manual_pin_until.is_(None),
                ChannelConvState.manual_pin_until <= now,
            ),
        )
        .values(
            current_agent_id=agent_id,
            routing_revision=ChannelConvState.routing_revision + 1,
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    db.flush()
    return result.rowcount == 1


def manual_pin_active(db: Session, binding: ChannelBinding, external_conv_id: str) -> bool:
    """Whether automatic routing should still respect the manual choice."""
    state = _get_conv_state(db, binding, external_conv_id)
    return bool(state and state.manual_pin_until and state.manual_pin_until > utc_now())


def _display_name(names: dict[str, str], agent_id: str) -> str:
    return names.get(agent_id) or agent_id


def run_command(db: Session, binding: ChannelBinding, external_conv_id: str, cmd: ChannelCommand) -> str:
    """Run a channel command and return the reply."""
    mounts = mounted_agents(db, binding)
    names = agent_names(db, binding.tenant_id, [mount.agent_id for mount in mounts])
    current_id, _ = resolve_current_agent(db, binding, external_conv_id)
    if cmd.kind == "list":
        lines = ["Available employees:"]
        for index, mount in enumerate(mounts, start=1):
            marks = []
            if mount.is_default:
                marks.append("Default")
            if mount.agent_id == current_id:
                marks.append("Current")
            suffix = f" ({'/'.join(marks)})" if marks else ""
            lines.append(f"{index}. {_display_name(names, mount.agent_id)}{suffix}")
        lines.append("Use /switch <name> to switch or /current to see the current employee.")
        return "\n".join(lines)
    if cmd.kind == "current":
        return f"Current employee: {_display_name(names, current_id)}. Use /list to see all."
    if cmd.kind == "switch":
        if not cmd.query:
            return "Usage: /switch <name>. Use /list to see available employees."
        lowered = cmd.query.casefold()
        target = next(
            (
                mount
                for mount in mounts
                if _display_name(names, mount.agent_id).casefold() == lowered
            ),
            None,
        )
        if not target:
            return f"Employee not found: {cmd.query}. Use /list to see available employees."
        target_name = _display_name(names, target.agent_id)
        if target.agent_id == current_id:
            return f"Already chatting with {target_name}."
        # Keep automatic routing from overriding a manual choice for ten minutes.
        set_current_agent(
            db, binding, external_conv_id, target.agent_id, pin_until=utc_now() + timedelta(minutes=10)
        )
        return f"Switched to {target_name}. Each employee has a separate history. Use /list to see all."
    return help_text(binding.channel)
