from __future__ import annotations

from app.channels.storage import channel_session

import logging
import threading
import time
from datetime import timedelta

from sqlalchemy import func, or_, update
from sqlmodel import Session, select

from app.channels.adapters.base import channel_reaction_token
from app.channels.service_durable_inbox import reaction_target
from app.channels.service_identity import external_account_scope
from app.config import get_settings
from app.db import engine
from app.db.models import (
    ChannelBinding,
    ChannelBindingAgent,
    ChannelDelivery,
    ChannelIdentity,
    ChannelInboundEvent,
    ChatSession,
    HumanHandoffRequest,
    Message,
    User,
    new_id,
    utc_now,
)
from app.session.origin import PILOTDECK_GROUP_CHAT_CHANNEL

logger = logging.getLogger(__name__)

_DELIVERY_BATCH_SIZE = 20
_REACTION_KINDS = {"reaction_add", "reaction_remove"}
# Only reclaim sending rows older than the lease, so overlapping startups cannot resend a live delivery.
SENDING_STALE_SECONDS = 120
STUCK_RESET_INTERVAL_SECONDS = 60
_delivery_thread: threading.Thread | None = None
_reaction_delivery_thread: threading.Thread | None = None
_delivery_stop = threading.Event()
_FEISHU_DEDUP_RECOVERY_SECONDS = 55 * 60
_NON_DELIVERY_CHANNELS = {
    "public_api",
    PILOTDECK_GROUP_CHAT_CHANNEL,
    "skill_test",
}
# Keep internal fields out of handoff notices.
_INTERNAL_SLOT_KEYS = frozenset(
    {"handoff_confirmed", "message_content", "_tool_results"}
)


def _stage_failed_delivery(
    db: Session,
    chat_session: ChatSession,
    message: Message,
    *,
    binding_id: str,
    target: dict,
    error: str,
    idempotency_key: str | None = None,
) -> None:
    stable_key = idempotency_key or message.id
    existing = db.exec(
        select(ChannelDelivery).where(ChannelDelivery.idempotency_key == stable_key)
    ).first()
    if existing:
        return
    db.add(
        ChannelDelivery(
            tenant_id=chat_session.tenant_id,
            binding_id=binding_id,
            session_id=chat_session.id,
            message_id=message.id,
            target_json=dict(target),
            kind="reply",
            text=message.content,
            status="failed",
            next_attempt_at=None,
            last_error=error,
            idempotency_key=stable_key,
        )
    )


def _message_client_turn_id(db: Session, message: Message) -> str:
    metadata = message.metadata_json or {}
    user_message_id = str(metadata.get("user_message_id") or "").strip()
    user_message = db.get(Message, user_message_id) if user_message_id else None
    return str(
        ((user_message.metadata_json or {}) if user_message else {}).get("client_turn_id")
        or metadata.get("client_turn_id")
        or ""
    ).strip()


def _reply_idempotency_key(db: Session, binding_id: str, message: Message) -> str:
    metadata = message.metadata_json or {}
    team_run_id = metadata.get("team_run_id")
    if metadata.get("team_synthesis") is True and team_run_id:
        # A team run sends a final answer after acknowledging the same inbound turn.
        return f"channel-team-synthesis:{binding_id}:{team_run_id}"
    client_turn_id = _message_client_turn_id(db, message)
    if client_turn_id:
        return f"channel-reply:{binding_id}:{client_turn_id}"
    return message.id


def _immutable_delivery_target(
    db: Session,
    binding: ChannelBinding,
    chat_session: ChatSession,
    message: Message,
) -> dict:
    client_turn_id = _message_client_turn_id(db, message)
    if not client_turn_id:
        # Legacy sessions may not carry a turn id. Snapshot the target at staging time;
        # delivery workers must never read the mutable session target later.
        return dict(chat_session.channel_target_json or {})
    event = db.exec(
        select(ChannelInboundEvent).where(
            ChannelInboundEvent.binding_id == binding.id,
            ChannelInboundEvent.event_id == client_turn_id,
        )
    ).first()
    if event:
        return dict(event.target_json or {})
    return dict(chat_session.channel_target_json or {})


def _find_active_binding_for_agent(db: Session, chat_session: ChatSession) -> ChannelBinding | None:
    """Find an active binding for a legacy session by its stable account key."""
    account_key = str(chat_session.channel_account_key or "").strip()
    if not account_key:
        return None
    candidates = db.exec(
        select(ChannelBinding)
        .where(
            ChannelBinding.tenant_id == chat_session.tenant_id,
            ChannelBinding.channel == chat_session.channel,
            ChannelBinding.status == "active",
            ChannelBinding.external_account_key == account_key,
        )
        .order_by(ChannelBinding.created_at)
    ).all()
    if not candidates:
        return None
    binding_ids = [row.id for row in candidates]
    mount_rows = db.exec(
        select(ChannelBindingAgent).where(ChannelBindingAgent.binding_id.in_(binding_ids))
    ).all()
    mounts_by_binding: dict[str, set[str]] = {}
    for row in mount_rows:
        mounts_by_binding.setdefault(row.binding_id, set()).add(row.agent_id)
    for candidate in candidates:
        agent_ids = mounts_by_binding.get(candidate.id) or {candidate.agent_id}
        if chat_session.agent_id in agent_ids:
            return candidate
    return None


def stage_channel_delivery(db: Session, chat_session: ChatSession, message: Message) -> None:
    """Stage the reply in the same database transaction as the conversation update."""
    try:
        channel = str(getattr(chat_session, "channel", None) or "").strip()
        if not channel or channel in _NON_DELIVERY_CHANNELS:
            return
        # Never fall back to another binding with a different destination or context token.
        binding = None
        binding_id = getattr(chat_session, "channel_binding_id", None)
        if binding_id:
            binding = db.get(ChannelBinding, binding_id)
            if not binding or binding.status != "active":
                _stage_failed_delivery(
                    db,
                    chat_session,
                    message,
                    binding_id=binding_id,
                    target=dict(chat_session.channel_target_json or {}),
                    error="binding_missing_or_inactive",
                )
                return
            if binding.tenant_id != chat_session.tenant_id or binding.channel != chat_session.channel:
                raise RuntimeError("The channel session and binding must use the same tenant and channel.")
            if (
                not chat_session.channel_account_key
                or chat_session.channel_account_key != binding.external_account_key
            ):
                raise RuntimeError("Channel session and binding accounts do not match.")
        else:
            binding = _find_active_binding_for_agent(db, chat_session)
        if not binding:
            raise RuntimeError("No valid binding was found for the channel session.")
        from staffdeck_harness.channels.host import authorize_send

        authorize_send(binding)
        if not binding_id:
            # Persist the resolved binding so future deliveries can use it directly.
            conflicting_session = db.exec(
                select(ChatSession).where(
                    ChatSession.id != chat_session.id,
                    ChatSession.agent_id == chat_session.agent_id,
                    ChatSession.channel == chat_session.channel,
                    ChatSession.channel_binding_id == binding.id,
                    ChatSession.external_conv_id == chat_session.external_conv_id,
                )
            ).first()
            if conflicting_session:
                logger.warning(
                    "Conflicting legacy channel binding. Skipping delivery session=%s existing=%s binding=%s",
                    chat_session.id,
                    conflicting_session.id,
                    binding.id,
                )
                raise RuntimeError("Conflicting legacy channel binding")
            chat_session.channel_binding_id = binding.id
            db.add(chat_session)
            db.flush()
        target = _immutable_delivery_target(db, binding, chat_session, message)
        idempotency_key = _reply_idempotency_key(db, binding.id, message)
        existing = db.exec(
            select(ChannelDelivery).where(
                ChannelDelivery.idempotency_key == idempotency_key
            )
        ).first()
        if existing:
            return
        if binding.channel == "feishu":
            valid_target = bool(target.get("message_id") or target.get("receive_id"))
        elif binding.channel == "wechat_kf":
            valid_target = bool(target.get("to_user_id") and target.get("open_kfid"))
        else:
            valid_target = bool(target.get("to_user_id") and target.get("context_token"))
        if not valid_target:
            _stage_failed_delivery(
                db,
                chat_session,
                message,
                binding_id=binding.id,
                target=target,
                error="delivery_target_missing",
                idempotency_key=idempotency_key,
            )
            return
        db.add(
            ChannelDelivery(
                tenant_id=chat_session.tenant_id,
                binding_id=binding.id,
                session_id=chat_session.id,
                message_id=message.id,
                target_json=target,
                kind="reply",
                text=message.content,
                status="pending",
                next_attempt_at=utc_now(),
                idempotency_key=idempotency_key,
            )
        )
    except Exception:
        logger.exception("Channel delivery registration failed session=%s", getattr(chat_session, "id", None))
        if getattr(chat_session, "channel", None):
            raise


def _deliver_due(db: Session, *, reaction_lane: bool = False) -> int:
    now = utc_now()
    statement = (
        select(ChannelDelivery)
        .where(ChannelDelivery.status == "pending")
        .where(ChannelDelivery.next_attempt_at.is_not(None))
        .where(ChannelDelivery.next_attempt_at <= now)
        .order_by(ChannelDelivery.created_at)
        .limit(_DELIVERY_BATCH_SIZE)
    )
    if reaction_lane:
        statement = statement.where(ChannelDelivery.kind.in_(_REACTION_KINDS))
    else:
        statement = statement.where(ChannelDelivery.kind.notin_(_REACTION_KINDS))
    due_ids = db.exec(statement.with_only_columns(ChannelDelivery.id)).all()
    claimed = 0
    for delivery_id in due_ids:
        delivery = _claim_delivery(db, delivery_id, now=now, reaction_lane=reaction_lane)
        if delivery is None:
            continue
        claimed += 1
        _deliver_one(db, delivery)
    return claimed


def _claim_delivery(
    db: Session,
    delivery_id: str,
    *,
    now,
    reaction_lane: bool,
) -> ChannelDelivery | None:
    owner = new_id("delivery-owner")
    claim = (
        update(ChannelDelivery)
        .where(
            ChannelDelivery.id == delivery_id,
            ChannelDelivery.status == "pending",
            ChannelDelivery.next_attempt_at.is_not(None),
            ChannelDelivery.next_attempt_at <= now,
        )
        .values(
            status="sending",
            attempts=ChannelDelivery.attempts + 1,
            first_attempt_at=func.coalesce(ChannelDelivery.first_attempt_at, now),
            # Record the claim time for the stale delivery sweep.
            sending_since=now,
            delivery_owner=owner,
            delivery_generation=ChannelDelivery.delivery_generation + 1,
            updated_at=now,
        )
    )
    if reaction_lane:
        claim = claim.where(ChannelDelivery.kind.in_(_REACTION_KINDS))
    else:
        claim = claim.where(ChannelDelivery.kind.notin_(_REACTION_KINDS))
    result = db.exec(claim)
    db.commit()
    if result.rowcount != 1:
        return None
    return db.get(ChannelDelivery, delivery_id)


def _finish_delivery_claim(
    db: Session,
    delivery: ChannelDelivery,
    *,
    status: str,
    last_error: str | None,
    next_attempt_at=None,
    delivered_at=None,
) -> bool:
    """Commit a delivery outcome only for the worker generation that owns it."""
    result = db.exec(
        update(ChannelDelivery)
        .where(
            ChannelDelivery.id == delivery.id,
            ChannelDelivery.status == "sending",
            ChannelDelivery.delivery_owner == delivery.delivery_owner,
            ChannelDelivery.delivery_generation == delivery.delivery_generation,
        )
        .values(
            status=status,
            last_error=last_error,
            next_attempt_at=next_attempt_at,
            delivered_at=delivered_at,
            sending_since=None,
            delivery_owner=None,
            updated_at=utc_now(),
        )
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return result.rowcount == 1


def _reaction_event_for_delivery(
    db: Session,
    delivery: ChannelDelivery,
    channel: str,
) -> ChannelInboundEvent | None:
    target = dict(delivery.target_json or {})
    message_id = str(target.get("message_id") or "").strip()
    if not message_id:
        return None

    def valid(event: ChannelInboundEvent | None) -> bool:
        return bool(
            event
            and event.binding_id == delivery.binding_id
            and event.tenant_id == delivery.tenant_id
            and event.channel == channel
            and event.event_id == message_id
        )

    event_pk = str(target.get("event_pk") or "").strip()
    event = db.get(ChannelInboundEvent, event_pk) if event_pk else None
    if event_pk:
        return event if valid(event) else None
    return db.exec(
        select(ChannelInboundEvent).where(
            ChannelInboundEvent.tenant_id == delivery.tenant_id,
            ChannelInboundEvent.binding_id == delivery.binding_id,
            ChannelInboundEvent.channel == channel,
            ChannelInboundEvent.event_id == message_id,
        )
    ).first()


def _stage_reaction_removal(
    db: Session,
    delivery: ChannelDelivery,
    event: ChannelInboundEvent,
) -> None:
    reaction_id = str(event.reaction_id or "").strip()
    if not reaction_id:
        return
    idempotency_key = f"{event.channel}-reaction-remove:{event.id}:{reaction_id}"
    existing = db.exec(
        select(ChannelDelivery).where(ChannelDelivery.idempotency_key == idempotency_key)
    ).first()
    if existing:
        return
    token = channel_reaction_token(event.channel) or ""
    # Providers that need a reaction token get it from their own adapter.
    removal_target = {**reaction_target(event), "reaction_id": reaction_id}
    if token:
        removal_target["reaction_token"] = token
    db.add(
        ChannelDelivery(
            tenant_id=delivery.tenant_id,
            binding_id=delivery.binding_id,
            session_id=f"event:{event.id}",
            message_id=None,
            target_json=removal_target,
            kind="reaction_remove",
            text=token,
            status="pending",
            next_attempt_at=utc_now(),
            idempotency_key=idempotency_key,
        )
    )


def _event_has_delivered_response(
    db: Session,
    event: ChannelInboundEvent,
) -> bool:
    deliveries = db.exec(
        select(ChannelDelivery).where(
            ChannelDelivery.binding_id == event.binding_id,
            ChannelDelivery.status == "delivered",
        )
    ).all()
    for row in deliveries:
        if row.kind in _REACTION_KINDS:
            continue
        target = row.target_json or {}
        is_final = row.kind in {"reply", "error_notice"} or bool(
            target.get("reaction_final")
        )
        if is_final and str(target.get("message_id") or "") == event.event_id:
            return True
    return False


def _deliver_one(db: Session, delivery: ChannelDelivery) -> None:
    from app.channels import binding_lifecycle_lock

    with binding_lifecycle_lock(delivery.binding_id):
        db.expire(delivery)
        db.refresh(delivery)
        if delivery.status != "sending":
            return
        _deliver_one_locked(db, delivery)


def _deliver_one_locked(db: Session, delivery: ChannelDelivery) -> None:
    from app.channels.adapters import get_channel_adapter

    settings = get_settings()
    binding = db.get(ChannelBinding, delivery.binding_id)
    # Allow cleanup of any remaining reactions after a binding has been disabled.
    allow_inactive_reaction = bool(
        binding
        and channel_reaction_token(binding.channel)
        and binding.credentials_enc
        and (
            delivery.kind == "reaction_remove"
            or (delivery.kind == "reaction_add" and delivery.attempts > 1)
        )
    )
    invalid_binding = (
        not binding
        or binding.tenant_id != delivery.tenant_id
        or (binding.status != "active" and not allow_inactive_reaction)
    )
    if invalid_binding:
        _finish_delivery_claim(
            db,
            delivery,
            status="failed",
            last_error="Channel binding does not exist or is disabled",
        )
        return
    reaction_event = None
    if delivery.kind in _REACTION_KINDS:
        if not channel_reaction_token(binding.channel):
            _finish_delivery_claim(
                db,
                delivery,
                status="failed",
                last_error="This channel does not support reactions.",
            )
            return
        reaction_event = _reaction_event_for_delivery(db, delivery, binding.channel)
        if not reaction_event:
            _finish_delivery_claim(
                db,
                delivery,
                status="failed",
                last_error="Invalid reaction event scope.",
            )
            return
    if (
        binding.channel == "feishu"
        and delivery.kind not in _REACTION_KINDS
        and delivery.attempts > 0
        and delivery.first_attempt_at is not None
        and (utc_now() - delivery.first_attempt_at).total_seconds()
        > _FEISHU_DEDUP_RECOVERY_SECONDS
    ):
        _finish_delivery_claim(
            db,
            delivery,
            status="failed",
            last_error="remote_state_unknown",
        )
        return
    if delivery.kind == "reply":
        chat_session = db.get(ChatSession, delivery.session_id)
        invalid_session = (
            not chat_session
            or chat_session.tenant_id != delivery.tenant_id
            or binding.tenant_id != delivery.tenant_id
            or chat_session.channel_binding_id != binding.id
            or chat_session.channel != binding.channel
            or not chat_session.channel_account_key
            or chat_session.channel_account_key != binding.external_account_key
        )
        if invalid_session:
            _finish_delivery_claim(
                db,
                delivery,
                status="failed",
                last_error="Channel session and binding accounts do not match.",
            )
            return
    try:
        adapter = get_channel_adapter(binding.channel)
        from staffdeck_harness.channels.host import authorize_send

        authorize_send(binding, cleanup=allow_inactive_reaction)
        target = dict(delivery.target_json or {})
        sent_message_id: str | None = None
        if delivery.kind == "reaction_add":
            add_reaction = getattr(adapter, "add_reaction", None)
            if not callable(add_reaction):
                raise RuntimeError("This channel adapter does not support reactions.")
            reaction_id = None
            # Non-idempotent adapters must check for an existing reaction before retrying.
            if delivery.attempts > 1 and not getattr(
                adapter, "reaction_attach_idempotent", False
            ):
                find_reaction = getattr(adapter, "find_own_reaction", None)
                if not callable(find_reaction):
                    raise RuntimeError("This channel adapter cannot recover reactions.")
                reaction_id = find_reaction(binding, target, delivery.text)
            if not reaction_id and binding.status == "active":
                reaction_id = add_reaction(binding, target, delivery.text)
            if reaction_id:
                reaction_event.reaction_id = reaction_id
                reaction_event.updated_at = utc_now()
                db.add(reaction_event)
                if binding.status != "active" or _event_has_delivered_response(
                    db, reaction_event
                ):
                    _stage_reaction_removal(db, delivery, reaction_event)
        elif delivery.kind == "reaction_remove":
            remove_reaction = getattr(adapter, "remove_reaction", None)
            if not callable(remove_reaction):
                raise RuntimeError("This channel adapter cannot remove reactions.")
            remove_reaction(binding, target, str(target.get("reaction_id") or ""))
            if reaction_event.reaction_id == str(target.get("reaction_id") or ""):
                reaction_event.reaction_id = None
                reaction_event.updated_at = utc_now()
                db.add(reaction_event)
        else:
            sent_message_id = adapter.send(
                binding,
                target,
                delivery.text,
                idempotency_key=delivery.idempotency_key,
            )
    except Exception as exc:
        last_error = str(exc)[:500]
        retryable = bool(getattr(exc, "retryable", True))
        if not retryable or delivery.attempts >= settings.channel_delivery_max_attempts:
            status = "failed"
            next_attempt_at = None
        else:
            delay = min(2**delivery.attempts, 300)
            status = "pending"
            next_attempt_at = utc_now() + timedelta(seconds=delay)
        _finish_delivery_claim(
            db,
            delivery,
            status=status,
            last_error=last_error,
            next_attempt_at=next_attempt_at,
        )
        logger.warning("Channel delivery failed on attempt %s delivery=%s: %s", delivery.attempts, delivery.id, exc)
        return
    # Record notification and receipt IDs so Feishu replies can be linked to the correct request.
    if delivery.kind in {"handoff_notice", "handoff_ack"} and sent_message_id:
        delivery.message_id = sent_message_id
        if delivery.kind == "handoff_notice":
            _write_handoff_notify_message_id(db, delivery, sent_message_id)
    if channel_reaction_token(binding.channel) and delivery.kind not in _REACTION_KINDS:
        event = _reaction_event_for_delivery(db, delivery, binding.channel)
        target = delivery.target_json or {}
        is_final = delivery.kind in {"reply", "error_notice"} or bool(
            target.get("reaction_final")
        )
        if event and is_final:
            _stage_reaction_removal(db, delivery, event)
    _finish_delivery_claim(
        db,
        delivery,
        status="delivered",
        last_error=None,
        delivered_at=utc_now(),
    )


def cleanup_channel_reactions_before_binding_delete(
    db: Session,
    binding: ChannelBinding,
) -> None:
    """Delete known remote reactions before their binding credentials are removed."""
    token = channel_reaction_token(binding.channel)
    if not token:
        return
    from app.channels.adapters import get_channel_adapter

    uncertain_adds = db.exec(
        select(ChannelDelivery).where(
            ChannelDelivery.tenant_id == binding.tenant_id,
            ChannelDelivery.binding_id == binding.id,
            ChannelDelivery.kind == "reaction_add",
            ChannelDelivery.attempts > 0,
            ChannelDelivery.status.in_({"pending", "sending", "failed"}),
        )
    ).all()
    adapter = get_channel_adapter(binding.channel)
    remove_reaction = getattr(adapter, "remove_reaction", None)
    if not callable(remove_reaction):
        raise RuntimeError("This channel adapter cannot remove reactions.")
    # Idempotent adapters can remove the reaction using the original parameters.
    attach_idempotent = bool(getattr(adapter, "reaction_attach_idempotent", False))
    find_reaction = getattr(adapter, "find_own_reaction", None)
    if not attach_idempotent and not callable(find_reaction):
        raise RuntimeError("This channel adapter cannot recover reactions.")
    event_by_id = {
        event.id: event
        for event in db.exec(
            select(ChannelInboundEvent).where(
                ChannelInboundEvent.tenant_id == binding.tenant_id,
                ChannelInboundEvent.binding_id == binding.id,
                ChannelInboundEvent.channel == binding.channel,
            )
        ).all()
    }
    for delivery in uncertain_adds:
        event = event_by_id.get(str((delivery.target_json or {}).get("event_pk") or ""))
        if not event:
            raise RuntimeError("Invalid reaction event scope.")
        if event.reaction_id:
            continue
        message_id = str((delivery.target_json or {}).get("message_id") or "").strip()
        if not message_id or message_id != event.event_id:
            raise RuntimeError("Invalid reaction event scope.")
        target = reaction_target(event)
        if attach_idempotent:
            remove_reaction(binding, target, "")
            continue
        reaction_id = find_reaction(binding, target, delivery.text)
        if reaction_id:
            remove_reaction(binding, target, reaction_id)
    events = db.exec(
        select(ChannelInboundEvent).where(
            ChannelInboundEvent.tenant_id == binding.tenant_id,
            ChannelInboundEvent.binding_id == binding.id,
            ChannelInboundEvent.channel == binding.channel,
            ChannelInboundEvent.reaction_id.is_not(None),
        )
    ).all()
    for event in events:
        reaction_id = str(event.reaction_id or "").strip()
        if not reaction_id:
            continue
        remove_reaction(binding, reaction_target(event), reaction_id)
        event.reaction_id = None
        event.updated_at = utc_now()
        db.add(event)
    db.flush()


def _reset_stuck_deliveries(db: Session, *, reaction_lane: bool = False) -> None:
    now = utc_now()
    stale_before = now - timedelta(seconds=SENDING_STALE_SECONDS)
    statement = select(ChannelDelivery).where(
        ChannelDelivery.status == "sending",
        or_(
            ChannelDelivery.sending_since.is_(None),
            ChannelDelivery.sending_since <= stale_before,
        ),
    )
    if reaction_lane:
        statement = statement.where(ChannelDelivery.kind.in_(_REACTION_KINDS))
    else:
        statement = statement.where(ChannelDelivery.kind.notin_(_REACTION_KINDS))
    stuck = db.exec(statement).all()
    for row in stuck:
        # A reply send that outlived its lease has an unknown remote outcome. Replaying it
        # is not safe for providers that do not offer a verifiable idempotent receipt.
        if row.kind not in _REACTION_KINDS:
            row.status = "failed"
            row.last_error = "remote_state_unknown"
            row.next_attempt_at = None
            row.delivery_owner = None
            row.delivery_generation += 1
            row.updated_at = now
            db.add(row)
            continue
        # Reaction adapters have explicit recovery semantics (lookup or idempotent attach),
        # so a new generation may safely take over.
        row.status = "pending"
        row.sending_since = None
        row.delivery_owner = None
        row.delivery_generation += 1
        row.next_attempt_at = now
        row.updated_at = now
        db.add(row)
    if stuck:
        db.commit()


def run_delivery_daemon(
    *,
    once: bool = False,
    poll_seconds: float | None = None,
    db_engine=None,
) -> None:
    _run_delivery_lane(
        once=once,
        poll_seconds=poll_seconds,
        db_engine=db_engine,
        reaction_lane=False,
    )


def run_reaction_delivery_daemon(
    *,
    once: bool = False,
    poll_seconds: float | None = None,
    db_engine=None,
) -> None:
    _run_delivery_lane(
        once=once,
        poll_seconds=poll_seconds,
        db_engine=db_engine,
        reaction_lane=True,
    )


def _run_delivery_lane(
    *,
    once: bool,
    poll_seconds: float | None,
    db_engine,
    reaction_lane: bool,
) -> None:
    use_engine = db_engine or engine
    interval = poll_seconds if poll_seconds is not None else get_settings().channel_delivery_poll_seconds
    with channel_session(use_engine) as db:
        _reset_stuck_deliveries(db, reaction_lane=reaction_lane)
    last_reset = time.monotonic()
    while True:
        try:
            with channel_session(use_engine) as db:
                # No other delivery in this lane is in flight. Reconcile abandoned claims.
                if time.monotonic() - last_reset >= STUCK_RESET_INTERVAL_SECONDS:
                    last_reset = time.monotonic()
                    _reset_stuck_deliveries(db, reaction_lane=reaction_lane)
                _deliver_due(db, reaction_lane=reaction_lane)
        except Exception:
            logger.exception("Channel delivery worker iteration failed")
        if once or _delivery_stop.is_set():
            return
        if _delivery_stop.wait(max(0.2, interval)):
            return


def start_delivery_daemon(*, db_engine=None) -> None:
    global _delivery_thread, _reaction_delivery_thread
    _delivery_stop.clear()
    if not (_delivery_thread and _delivery_thread.is_alive()):
        _delivery_thread = threading.Thread(
            target=run_delivery_daemon,
            kwargs={"db_engine": db_engine},
            name="staffdeck-channel-delivery",
            daemon=True,
        )
        _delivery_thread.start()
    if not (_reaction_delivery_thread and _reaction_delivery_thread.is_alive()):
        _reaction_delivery_thread = threading.Thread(
            target=run_reaction_delivery_daemon,
            kwargs={"db_engine": db_engine},
            name="staffdeck-channel-reaction-delivery",
            daemon=True,
        )
        _reaction_delivery_thread.start()


def stop_delivery_daemon(timeout_seconds: float = 5.0) -> bool:
    global _delivery_thread, _reaction_delivery_thread
    _delivery_stop.set()
    threads = [_delivery_thread, _reaction_delivery_thread]
    deadline = utc_now() + timedelta(seconds=max(0.0, timeout_seconds))
    for thread in threads:
        if thread and thread.is_alive():
            remaining = max(0.0, (deadline - utc_now()).total_seconds())
            thread.join(timeout=remaining)
    stopped = not any(thread and thread.is_alive() for thread in threads)
    if stopped:
        _delivery_thread = None
        _reaction_delivery_thread = None
    return stopped


def notify_binding_creator(db: Session, binding: ChannelBinding, text: str) -> None:
    """Queue an alert for the binding creator using their identity on this channel."""
    try:
        if not binding.created_by_user_id:
            return
        scope = external_account_scope(db, binding)
        identity = db.exec(
            select(ChannelIdentity).where(
                ChannelIdentity.tenant_id == binding.tenant_id,
                ChannelIdentity.channel == binding.channel,
                ChannelIdentity.external_account_scope == scope,
                ChannelIdentity.staffdeck_user_id == binding.created_by_user_id,
            )
        ).first()
        if not identity:
            logger.info(
                "No channel identity found for the binding creator binding=%s scope=%s",
                binding.id,
                scope,
            )
            return
        chat_session = db.exec(
            select(ChatSession)
            .where(
                ChatSession.tenant_id == binding.tenant_id,
                ChatSession.channel == binding.channel,
                # Never use a target from another account, even if the creator is the same.
                ChatSession.channel_binding_id == binding.id,
                ChatSession.user_id == binding.created_by_user_id,
                ChatSession.external_conv_id.is_not(None),
            )
            .order_by(ChatSession.updated_at.desc())
            .limit(1)
        ).first()
        if chat_session and (chat_session.channel_target_json or {}).get("to_user_id"):
            target = dict(chat_session.channel_target_json)
            session_id = chat_session.id
        else:
            target = {"to_user_id": identity.external_user_id, "context_token": ""}
            session_id = f"alert:{identity.id}"
        db.add(
            ChannelDelivery(
                tenant_id=binding.tenant_id,
                binding_id=binding.id,
                session_id=session_id,
                message_id=None,
                target_json=target,
                kind="admin_alert",
                text=text,
                status="pending",
                next_attempt_at=utc_now(),
                idempotency_key=new_id("chalert"),
            )
        )
        db.commit()
    except Exception:
        logger.exception("Could not queue the channel alert binding=%s", binding.id)


def _resolve_assignee_feishu_open_id(
    db: Session,
    binding: ChannelBinding,
    assignee_user_id: str | None,
) -> str | None:
    """Look up the assignee's Feishu open_id in the current account scope."""
    scope = external_account_scope(db, binding)
    if assignee_user_id:
        identity = db.exec(
            select(ChannelIdentity).where(
                ChannelIdentity.tenant_id == binding.tenant_id,
                ChannelIdentity.channel == "feishu",
                ChannelIdentity.external_account_scope == scope,
                ChannelIdentity.staffdeck_user_id == assignee_user_id,
            )
        ).first()
        if identity and identity.external_user_id:
            return identity.external_user_id
    return None


def resolve_assignee_channel_identity(
    db: Session,
    binding: ChannelBinding,
    assignee_user_id: str | None,
) -> ChannelIdentity | None:
    """Resolve the assignee's direct identity for this channel and binding scope."""
    scope = external_account_scope(db, binding)
    if not assignee_user_id:
        return None
    identity = db.exec(
        select(ChannelIdentity).where(
            ChannelIdentity.tenant_id == binding.tenant_id,
            ChannelIdentity.channel == binding.channel,
            ChannelIdentity.external_account_scope == scope,
            ChannelIdentity.staffdeck_user_id == assignee_user_id,
            ~ChannelIdentity.external_user_id.startswith("group:"),
        )
    ).first()
    return identity or None


# Only adapters that can initiate a private conversation can deliver handoff notices.
HANDOFF_NOTIFY_CHANNELS = frozenset({"feishu", "wecom"})
# Suppress rapid repeats but allow a reminder for a long-running request.
HANDOFF_NOTIFY_RETRY_SECONDS = 300

# Build the delivery target for the selected notification channel.
_HANDOFF_NOTIFY_TARGET_BUILDERS = {
    "feishu": lambda external_user_id, handoff_id: {
        "receive_id_type": "open_id",
        "receive_id": external_user_id,
        "handoff_id": handoff_id,
    },
    "wecom": lambda external_user_id, handoff_id: {
        "to_user_id": external_user_id,
        "handoff_id": handoff_id,
    },
}


def resolve_handoff_notify_binding(
    db: Session,
    tenant_id: str,
    notify_channel: str,
) -> ChannelBinding | None:
    """Choose a binding that supports the assignee's notification preference."""
    notify_channel = str(notify_channel or "").strip()
    if not notify_channel or notify_channel == "web":
        return None
    bindings = db.exec(
        select(ChannelBinding).where(
            ChannelBinding.tenant_id == tenant_id,
            ChannelBinding.channel == notify_channel,
            ChannelBinding.status == "active",
        )
    ).all()
    return next((row for row in bindings if not row.team_id), None)


def _write_handoff_notify_message_id(
    db: Session,
    delivery: ChannelDelivery,
    message_id: str,
) -> None:
    """Store the provider's message ID on the handoff after notification delivery."""
    target = delivery.target_json or {}
    handoff_id = str(target.get("handoff_id") or "").strip()
    if not handoff_id:
        return
    handoff = db.get(HumanHandoffRequest, handoff_id)
    if not handoff or handoff.tenant_id != delivery.tenant_id:
        return
    handoff.notify_message_id = message_id
    handoff.updated_at = utc_now()
    db.add(handoff)


def _resolve_inquirer_display_name(
    db: Session,
    session: ChatSession,
    binding: ChannelBinding,
) -> str:
    """Prefer the requester's channel display name, falling back to their StaffDeck profile."""
    if not session.user_id:
        return ""
    scope = external_account_scope(db, binding)
    identity = db.exec(
        select(ChannelIdentity).where(
            ChannelIdentity.staffdeck_user_id == session.user_id,
            ChannelIdentity.channel == binding.channel,
            ChannelIdentity.external_account_scope == scope,
        )
    ).first()
    if identity and identity.display_name:
        return identity.display_name.strip()
    user = db.get(User, session.user_id)
    if user:
        return str(user.display_name or user.username or "").strip()
    return ""


def _build_handoff_problem_description(
    db: Session,
    handoff: HumanHandoffRequest,
    binding: ChannelBinding,
) -> str:
    """Summarize the question and collected information for the assigned reviewer."""
    parts: list[str] = []
    # Identify the workflow step.
    metadata = handoff.metadata_json or {}
    step = metadata.get("step") if isinstance(metadata, dict) else None
    if isinstance(step, dict):
        step_name = str(step.get("name") or "").strip()
        if step_name:
            parts.append(f"[{step_name}]")
    # Include the requester, latest message and collected field values.
    session = db.get(ChatSession, handoff.session_id)
    if session:
        inquirer = _resolve_inquirer_display_name(db, session, binding)
        if inquirer:
            parts.append(f"Requester: {inquirer}")
        user_msg = db.exec(
            select(Message)
            .where(
                Message.session_id == handoff.session_id,
                Message.role == "user",
            )
            .order_by(Message.created_at.desc())
        ).first()
        if user_msg and user_msg.content.strip():
            parts.append(user_msg.content.strip()[:300])
        slots = session.slots_json or {}
        if isinstance(slots, dict) and slots:
            slot_lines = [
                f"  {k}: {v}"
                for k, v in slots.items()
                if v and k not in _INTERNAL_SLOT_KEYS
            ]
            if slot_lines:
                parts.append("Information collected:\n" + "\n".join(slot_lines))
    if not parts:
        fallback = (handoff.pending_question or "").strip()
        if fallback:
            return fallback[:600]
        return "This SOP needs human confirmation to continue."
    # Keep the notice in one message so the reply references the correct notification ID.
    return "\n".join(parts)[:600]


def notify_handoff_assignee(
    db: Session,
    binding: ChannelBinding,
    handoff: HumanHandoffRequest,
    pending_question: str,
    context_summary: str,
) -> None:
    """Queue a private notice for the assignee using the selected channel's target format."""
    try:
        from app.channels.adapters import get_channel_adapter

        adapter = get_channel_adapter(binding.channel)
        build_target = getattr(adapter, "handoff_target", None)
        if not callable(build_target):
            logger.info(
                "Skipping handoff notification: channel does not support direct messages handoff=%s binding=%s channel=%s",
                handoff.id,
                binding.id,
                binding.channel,
            )
            return
        existing_notice = db.exec(
            select(ChannelDelivery).where(
                ChannelDelivery.tenant_id == binding.tenant_id,
                ChannelDelivery.binding_id == binding.id,
                ChannelDelivery.kind == "handoff_notice",
                ChannelDelivery.session_id == f"handoff:{handoff.id}",
            ).order_by(ChannelDelivery.created_at.desc())
        ).first()
        if existing_notice and (
            existing_notice.status == "pending"
            or (
                existing_notice.status == "delivered"
                and (utc_now() - existing_notice.created_at).total_seconds()
                < HANDOFF_NOTIFY_RETRY_SECONDS
            )
        ):
            return
        identity = resolve_assignee_channel_identity(db, binding, handoff.assignee_user_id)
        external_user_id = identity.external_user_id if identity else None
        if not external_user_id:
            logger.info(
                "Skipping handoff notification: no direct identity for this assignee in the binding scope handoff=%s binding=%s assignee=%s",
                handoff.id,
                binding.id,
                handoff.assignee_user_id,
            )
            return
        from staffdeck_harness.runtime.identity_directory import user_names
        name = user_names(db, binding.tenant_id, [handoff.assignee_user_id]).get(handoff.assignee_user_id, '') if handoff.assignee_user_id else ''
        problem_description = _build_handoff_problem_description(db, handoff, binding)
        text_parts = [
            f"[Handoff] Assigned to {name}" if name else "[Handoff] A request needs your attention.",
            "",
            "Problem: " + problem_description,
        ]
        if context_summary:
            text_parts.append("")
            text_parts.append("Context:")
            text_parts.append(context_summary[:800])
        text_parts.append("")
        text_parts.append(
            getattr(adapter, "handoff_reply_hint", None)
            or f"Send /handoff_reply {handoff.id} <message> to reply to this request."
        )
        text = "\n".join(text_parts)
        target = build_target(external_user_id, handoff.id)
        target["handoff_id"] = handoff.id
        db.add(
            ChannelDelivery(
                tenant_id=binding.tenant_id,
                binding_id=binding.id,
                session_id=f"handoff:{handoff.id}",
                message_id=None,
                target_json=target,
                kind="handoff_notice",
                text=text,
                status="pending",
                next_attempt_at=utc_now(),
                idempotency_key=new_id("hnotice"),
            )
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Could not queue handoff notification handoff=%s binding=%s", handoff.id, binding.id)
