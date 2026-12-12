from __future__ import annotations

from app.channels.storage import channel_session
from staffdeck_harness.runtime.identity_directory import is_internal_actor

import logging
import os
import threading
import time
from datetime import timedelta

from sqlalchemy import or_, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.channels.adapters.base import (
    ChannelInbound,
    channel_reaction_token,
    get_channel_adapter,
)
from app.channels.adapters.wechat import normalize_wechat_message
from app.channels.service_autoroute import maybe_auto_route, record_auto_route_event
from app.channels.service_durable_inbox import reaction_target
from app.channels.service_identity import (
    channel_label,
    external_account_scope,
    external_identity_for_message,
    find_channel_identity,
    resolve_or_provision_user,
    unbind_external_identity,
)
from app.channels.service_routing import (
    ChannelCommand,
    agent_names,
    parse_command,
    resolve_current_agent,
    run_command,
)
from app.channels.service_session import find_or_create_channel_session
from app.config import get_settings
from app.db import engine
from app.db.models import (
    AgentEvent,
    ChannelBindCode,
    ChannelBinding,
    ChannelDelivery,
    ChannelIdentity,
    ChannelInboundEvent,
    ChatSession,
    HumanHandoffRequest,
    MemoryRecord,
    Message,
    Team,
    User,
    WeChatKfAccount,
    new_id,
    utc_now,
)
from app.observability.spans import bind_span_sink
from app.session.session_schema import ChatTurnRequest

logger = logging.getLogger(__name__)

ERROR_NOTICE_TEXT = "Please try again later."
INTERRUPTED_NOTICE_TEXT = "Processing was interrupted. Please resend your last message."
# A successful handoff reply queues its own receipt. Suppress the generic notice.
_HANDOFF_REPLY_HANDLED: object = object()
_DEDUP_LOOKBACK = 50
_processor_run_pid: int | None = None
_processor_run_id: str | None = None
_processor_run_guard = threading.Lock()
_staged_inbound_thread: threading.Thread | None = None
_staged_inbound_stop = threading.Event()
_staged_inbound_wake = threading.Event()
_binding_intake_condition = threading.Condition()
_binding_intake_active: dict[str, int] = {}
_binding_intake_paused: set[str] = set()
_INBOUND_LEASE_SECONDS = 15 * 60


def _inbound_lease_deadline():
    return utc_now() + timedelta(seconds=_INBOUND_LEASE_SECONDS)


def current_processor_run_id() -> str:
    global _processor_run_pid, _processor_run_id
    pid = os.getpid()
    if _processor_run_pid == pid and _processor_run_id:
        return _processor_run_id
    with _processor_run_guard:
        if _processor_run_pid != pid or not _processor_run_id:
            _processor_run_pid = pid
            _processor_run_id = new_id("chnrun")
        return _processor_run_id

# Serialize inbound events for each conversation within this process.
_session_locks: dict[str, threading.Lock] = {}
_session_locks_guard = threading.Lock()

# Count failed /bind attempts separately for each tenant, channel, account scope and user.
_BIND_FAILURE_LIMIT = 5
_BIND_FAILURE_COOLDOWN_SECONDS = 600.0
_BIND_FAILURE_TTL_SECONDS = 3600.0
_BIND_FAILURE_MAX_ENTRIES = 10000
_BIND_COOLDOWN_TEXT = "Too many attempts. Try again in 10 minutes."
_bind_failures: dict[tuple[str, str, str, str], tuple[int, float]] = {}
_bind_failures_lock = threading.Lock()


def _prune_bind_failures(now: float) -> None:
    """Expire stale counters and evict the oldest entries when the table exceeds its limit."""
    expired = [
        key
        for key, (_failures, since) in _bind_failures.items()
        if now - since > _BIND_FAILURE_TTL_SECONDS
    ]
    for key in expired:
        _bind_failures.pop(key, None)
    overflow = len(_bind_failures) - _BIND_FAILURE_MAX_ENTRIES
    if overflow > 0:
        oldest = sorted(_bind_failures, key=lambda key: _bind_failures[key][1])
        for key in oldest[:overflow]:
            _bind_failures.pop(key, None)


def _bind_cooldown_remaining(
    tenant_id: str, channel: str, account_scope: str, external_id: str
) -> float:
    """Return the remaining cooldown in seconds. Reset the counter when the cooldown ends."""
    now = time.monotonic()
    with _bind_failures_lock:
        key = (tenant_id, channel, account_scope, external_id)
        failures, since = _bind_failures.get(key, (0, 0.0))
        if failures < _BIND_FAILURE_LIMIT:
            return 0.0
        remaining = _BIND_FAILURE_COOLDOWN_SECONDS - (now - since)
        if remaining > 0:
            return remaining
        _bind_failures.pop(key, None)
    return 0.0


def _record_bind_failure(tenant_id: str, channel: str, account_scope: str, external_id: str) -> None:
    now = time.monotonic()
    with _bind_failures_lock:
        key = (tenant_id, channel, account_scope, external_id)
        failures, _since = _bind_failures.get(key, (0, 0.0))
        _bind_failures[key] = (failures + 1, now)
        # Evict after insertion so a newly recorded failure is not selected for removal.
        _prune_bind_failures(now)


def _reset_bind_failures(tenant_id: str, channel: str, account_scope: str, external_id: str) -> None:
    with _bind_failures_lock:
        _bind_failures.pop((tenant_id, channel, account_scope, external_id), None)


def _claim_stale_event(db: Session, event_id: str) -> bool:
    """Claim the event atomically. Do not use elapsed time to reclaim a live process's event."""
    run_id = current_processor_run_id()
    result = db.exec(
        update(ChannelInboundEvent)
        .where(
            ChannelInboundEvent.id == event_id,
            ChannelInboundEvent.status == "processing",
            or_(
                ChannelInboundEvent.processor_run_id.is_(None),
                ChannelInboundEvent.processor_run_id != run_id,
            ),
            or_(
                ChannelInboundEvent.processor_run_id.is_(None),
                ChannelInboundEvent.processor_lease_expires_at.is_(None),
                ChannelInboundEvent.processor_lease_expires_at <= utc_now(),
            ),
        )
        .values(
            processor_run_id=run_id,
            processor_lease_expires_at=_inbound_lease_deadline(),
            updated_at=utc_now(),
        )
    )
    db.commit()
    return result.rowcount == 1


def claim_staged_inbound(event_id: str, *, db_engine=None) -> bool:
    """Atomically claim one durable received event for this processor generation."""
    use_engine = db_engine or engine
    with channel_session(use_engine) as db:
        result = db.exec(
            update(ChannelInboundEvent)
            .where(
                ChannelInboundEvent.id == event_id,
                ChannelInboundEvent.channel.in_({"feishu", "wecom", "dingtalk", "wechat_kf"}),
                ChannelInboundEvent.status == "received",
            )
            .values(
                status="processing",
                processor_run_id=current_processor_run_id(),
                processor_lease_expires_at=_inbound_lease_deadline(),
                updated_at=utc_now(),
            )
        )
        db.commit()
        return result.rowcount == 1


def _finish_owned_inbound(
    db: Session,
    event_id: str,
    *,
    status: str,
    error: str | None = None,
    processed: bool = False,
) -> bool:
    """Finish/release an inbound event only while this process still owns its lease."""
    values = {
        "status": status,
        "error": error,
        "processor_run_id": None,
        "processor_lease_expires_at": None,
        "updated_at": utc_now(),
    }
    if processed:
        values["processed_at"] = utc_now()
    result = db.exec(
        update(ChannelInboundEvent)
        .where(
            ChannelInboundEvent.id == event_id,
            ChannelInboundEvent.status == "processing",
            ChannelInboundEvent.processor_run_id == current_processor_run_id(),
        )
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return result.rowcount == 1


def pause_binding_intake(binding_id: str, timeout_seconds: float = 5.0) -> bool:
    """Fence new durable work and wait for an already-running turn to leave."""
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    with _binding_intake_condition:
        _binding_intake_paused.add(binding_id)
        while _binding_intake_active.get(binding_id, 0):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            _binding_intake_condition.wait(timeout=remaining)
        return True


def resume_binding_intake(binding_id: str) -> None:
    with _binding_intake_condition:
        _binding_intake_paused.discard(binding_id)
        _binding_intake_condition.notify_all()


def _enter_binding_intake(binding_id: str) -> bool:
    with _binding_intake_condition:
        if binding_id in _binding_intake_paused:
            return False
        _binding_intake_active[binding_id] = _binding_intake_active.get(binding_id, 0) + 1
        return True


def _leave_binding_intake(binding_id: str) -> None:
    with _binding_intake_condition:
        remaining = _binding_intake_active.get(binding_id, 0) - 1
        if remaining > 0:
            _binding_intake_active[binding_id] = remaining
        else:
            _binding_intake_active.pop(binding_id, None)
        _binding_intake_condition.notify_all()


def _release_stale_event_claim(db_engine, event_id: str) -> None:
    """Release only this process's claim after recovery infrastructure fails."""
    run_id = current_processor_run_id()
    with channel_session(db_engine) as db:
        db.exec(
            update(ChannelInboundEvent)
            .where(
                ChannelInboundEvent.id == event_id,
                ChannelInboundEvent.status == "processing",
                ChannelInboundEvent.processor_run_id == run_id,
            )
            .values(
                processor_run_id=None,
                processor_lease_expires_at=None,
                updated_at=utc_now(),
            )
        )
        db.commit()


def _release_stale_event_claim_by_key(
    db_engine,
    binding_id: str,
    external_event_id: str,
) -> None:
    """Release the currently surviving row after delete-and-recreate recovery fails."""
    run_id = current_processor_run_id()
    with channel_session(db_engine) as db:
        db.exec(
            update(ChannelInboundEvent)
            .where(
                ChannelInboundEvent.binding_id == binding_id,
                ChannelInboundEvent.event_id == external_event_id,
                ChannelInboundEvent.status == "processing",
                ChannelInboundEvent.processor_run_id == run_id,
            )
            .values(
                processor_run_id=None,
                processor_lease_expires_at=None,
                updated_at=utc_now(),
            )
        )
        db.commit()


def _session_lock(session_id: str) -> threading.Lock:
    with _session_locks_guard:
        lock = _session_locks.get(session_id)
        if lock is None:
            lock = threading.Lock()
            _session_locks[session_id] = lock
        return lock


def _user_message_with_client_turn_exists(
    db: Session,
    session_id: str,
    client_turn_id: str,
    tenant_id: str,
) -> bool:
    rows = db.exec(
        select(Message)
        .where(
            Message.tenant_id == tenant_id,
            Message.session_id == session_id,
            Message.role == "user",
        )
        .order_by(Message.created_at.desc())
        .limit(_DEDUP_LOOKBACK)
    ).all()
    for row in rows:
        if str((row.metadata_json or {}).get("client_turn_id") or "") == client_turn_id:
            return True
    return False


def _find_turn_user_message_in_conv(
    db: Session,
    binding: ChannelBinding,
    external_conv_id: str,
    client_turn_id: str,
) -> Message | None:
    """Find the turn's user message in this tenant's bound conversation."""
    sessions = db.exec(
        select(ChatSession).where(
            ChatSession.tenant_id == binding.tenant_id,
            ChatSession.channel == binding.channel,
            ChatSession.channel_binding_id == binding.id,
        )
    ).all()
    legacy_prefixes = (
        "legacy_ambiguous_identity:",
        "legacy_cross_tenant:",
        "legacy_identity_mismatch:",
    )
    session_ids = []
    for chat_session in sessions:
        stored_conv = str(chat_session.external_conv_id or "")
        if stored_conv == external_conv_id:
            session_ids.append(chat_session.id)
            continue
        if stored_conv.startswith(legacy_prefixes):
            legacy_parts = stored_conv.split(":", 2)
            if len(legacy_parts) == 3 and legacy_parts[2] == external_conv_id:
                session_ids.append(chat_session.id)
    for session_id in session_ids:
        rows = db.exec(
            select(Message)
            .where(
                Message.tenant_id == binding.tenant_id,
                Message.session_id == session_id,
                Message.role == "user",
            )
            .order_by(Message.created_at.desc())
            .limit(_DEDUP_LOOKBACK)
        ).all()
        for row in rows:
            if str((row.metadata_json or {}).get("client_turn_id") or "") == client_turn_id:
                return row
    return None


def _client_turn_seen_in_conv(
    db: Session,
    binding: ChannelBinding,
    external_conv_id: str,
    client_turn_id: str,
) -> bool:
    """Check for an existing message across employees during crash recovery."""
    return _find_turn_user_message_in_conv(db, binding, external_conv_id, client_turn_id) is not None


def _turn_reply_exists(db: Session, binding: ChannelBinding, user_message: Message) -> bool:
    """Check whether a reply referencing the user message has been persisted."""
    rows = db.exec(
        select(Message)
        .where(
            Message.tenant_id == binding.tenant_id,
            Message.session_id == user_message.session_id,
            Message.role == "assistant",
        )
        .order_by(Message.created_at)
    ).all()
    for row in rows:
        metadata = row.metadata_json or {}
        turn_ids = {
            str(metadata.get("turn_id") or "").strip(),
            str(metadata.get("user_message_id") or "").strip(),
            str(metadata.get("client_turn_id") or "").strip(),
        }
        if user_message.id in turn_ids:
            return True
    return False


def _stage_error_notice(db: Session, binding: ChannelBinding, chat_session: ChatSession) -> None:
    target = dict(chat_session.channel_target_json or {})
    if not _valid_notice_target(binding.channel, target):
        return
    db.add(
        ChannelDelivery(
            tenant_id=binding.tenant_id,
            binding_id=binding.id,
            session_id=chat_session.id,
            message_id=None,
            target_json=target,
            kind="error_notice",
            text=ERROR_NOTICE_TEXT,
            status="pending",
            next_attempt_at=utc_now(),
            idempotency_key=new_id("chnotice"),
        )
    )


def _stage_interrupted_notice(
    db: Session,
    binding: ChannelBinding,
    session_id: str,
    target: dict,
    event_id: str,
) -> None:
    idempotency_key = f"channel-interrupted:{binding.id}:{event_id}"
    existing = db.exec(
        select(ChannelDelivery).where(ChannelDelivery.idempotency_key == idempotency_key)
    ).first()
    if existing:
        return
    db.add(
        ChannelDelivery(
            tenant_id=binding.tenant_id,
            binding_id=binding.id,
            session_id=session_id,
            message_id=None,
            target_json=dict(target),
            kind="error_notice",
            text=INTERRUPTED_NOTICE_TEXT,
            status="pending",
            next_attempt_at=utc_now(),
            idempotency_key=idempotency_key,
        )
    )


def _stage_notice(
    db: Session,
    binding: ChannelBinding,
    external_conv_id: str,
    target: dict,
    text: str,
    *,
    final_for_event: bool = False,
    idempotency_key: str | None = None,
) -> None:
    """Queue a command response or system notice using a conv: placeholder for the session."""
    if not _valid_notice_target(binding.channel, target):
        return
    delivery_target = dict(target)
    if final_for_event:
        delivery_target["reaction_final"] = True
    db.add(
        ChannelDelivery(
            tenant_id=binding.tenant_id,
            binding_id=binding.id,
            session_id=f"conv:{external_conv_id}",
            message_id=None,
            target_json=delivery_target,
            kind="notice",
            text=text,
            status="pending",
            next_attempt_at=utc_now(),
            idempotency_key=idempotency_key or new_id("chnotice"),
        )
    )


_NEGATIVE_NAME_CACHE_TTL = 300  # 5 minutes
_negative_name_cache: dict[str, float] = {}
_negative_name_cache_lock = threading.Lock()


def _build_name_resolver(binding: ChannelBinding):
    """Resolve Feishu display names, caching misses briefly to avoid repeated contact requests."""
    if binding.channel != "feishu":
        return None

    def _resolve(open_id: str) -> str | None:
        now = time.time()
        with _negative_name_cache_lock:
            expiry = _negative_name_cache.get(open_id)
            if expiry and now < expiry:
                return None
        try:
            from app.channels.adapters.feishu import FeishuAdapter

            adapter = FeishuAdapter()
            name = adapter.get_user_name(binding, open_id)
            if name:
                with _negative_name_cache_lock:
                    _negative_name_cache.pop(open_id, None)
                return name
            # Skip recently failed lookups until the negative cache entry expires.
            with _negative_name_cache_lock:
                _negative_name_cache[open_id] = now + _NEGATIVE_NAME_CACHE_TTL
            return None
        except Exception:
            logger.debug("feishu get_user_name failed for %s", open_id, exc_info=True)
            with _negative_name_cache_lock:
                _negative_name_cache[open_id] = now + _NEGATIVE_NAME_CACHE_TTL
            return None

    return _resolve


def _valid_notice_target(channel: str, target: dict) -> bool:
    if channel == "feishu":
        return bool(target.get("message_id") or target.get("receive_id"))
    if channel == "wechat_kf":
        return bool(target.get("to_user_id") and target.get("open_kfid"))
    return bool(target.get("to_user_id") and target.get("context_token"))


def _reaction_staging_enabled(channel: str) -> bool:
    """Enable DingTalk reactions only after verifying the reaction IDs and permissions."""
    if channel == "dingtalk":
        return get_settings().channel_dingtalk_reaction_enabled
    return True


def _stage_received_reaction(
    db: Session,
    binding: ChannelBinding,
    event: ChannelInboundEvent,
) -> None:
    """Queue the processing reaction only when the channel supports it."""
    token = channel_reaction_token(binding.channel)
    if not token or not _reaction_staging_enabled(binding.channel):
        return
    idempotency_key = f"{binding.channel}-reaction-add:{binding.id}:{event.event_id}"
    existing = db.exec(
        select(ChannelDelivery).where(ChannelDelivery.idempotency_key == idempotency_key)
    ).first()
    if existing:
        return
    db.add(
        ChannelDelivery(
            tenant_id=binding.tenant_id,
            binding_id=binding.id,
            session_id=f"event:{event.id}",
            message_id=None,
            target_json=reaction_target(event),
            kind="reaction_add",
            text=token,
            status="pending",
            next_attempt_at=utc_now(),
            idempotency_key=idempotency_key,
        )
    )


def _message_text(binding: ChannelBinding, inbound: ChannelInbound) -> str:
    text = inbound.text.strip()
    if not text and inbound.attachments:
        text = "Read and summarize in one sentence."
    if not inbound.is_group:
        return text
    sender_label = inbound.sender_name or external_identity_for_message(
        binding.channel,
        is_group=False,
        conv_key="",
        from_user_id=inbound.from_user_id,
    )[1]
    return f"[Sender: {sender_label}]\n{text}"


def _run_bind_command(
    db: Session,
    binding: ChannelBinding,
    inbound: ChannelInbound,
    cmd: ChannelCommand,
) -> str:
    """Only direct messages can link or unlink an account."""
    if inbound.is_group:
        return "Direct messages only. Send /bind or /unbind in a private chat."
    if cmd.kind == "bind":
        return _bind_external_identity(db, binding, inbound, cmd.query)
    return _unbind_external_identity(db, binding, inbound)


def _migrate_sessions(
    db: Session,
    binding: ChannelBinding,
    *,
    from_user_id: str,
    to_user: User,
    external_conv_id: str | None = None,
) -> set[str]:
    """Transfer direct conversations to the linked user and return the affected session IDs."""
    conditions = [ChatSession.user_id == from_user_id, ChatSession.channel == binding.channel]
    if external_conv_id is not None:
        conditions.append(ChatSession.external_conv_id == external_conv_id)
    sessions = db.exec(select(ChatSession).where(*conditions)).all()
    session_ids: set[str] = set()
    for row in sessions:
        row.user_id = to_user.id
        db.add(row)
        session_ids.add(row.id)
    return session_ids


def _migrate_memories(
    db: Session,
    *,
    from_user_id: str,
    to_user: User,
    session_ids: set[str] | None = None,
) -> None:
    """Transfer memory and update the username. A missing session filter selects all memories."""
    conditions = [MemoryRecord.user_id == from_user_id]
    if session_ids is not None:
        if not session_ids:
            return
        conditions.append(MemoryRecord.session_id.in_(session_ids))
    memories = db.exec(select(MemoryRecord).where(*conditions)).all()
    for row in memories:
        row.user_id = to_user.id
        row.username = to_user.username
        db.add(row)


def _claim_bind_code(
    db: Session,
    binding: ChannelBinding,
    record: ChannelBindCode,
    submitted_code: str,
    now,
) -> bool:
    claim = db.exec(
        update(ChannelBindCode)
        .where(
            ChannelBindCode.tenant_id == binding.tenant_id,
            ChannelBindCode.id == record.id,
            ChannelBindCode.code == submitted_code,
            ChannelBindCode.used_at.is_(None),
            ChannelBindCode.expires_at > now,
        )
        .values(used_at=now)
    )
    return claim.rowcount == 1


def _bind_external_identity(
    db: Session,
    binding: ChannelBinding,
    inbound: ChannelInbound,
    code: str,
) -> str:
    code = (code or "").strip()
    if not code:
        return "Usage: /bind <6-digit code>. Generate a code in the StaffDeck web app."
    external_id = inbound.from_user_id
    scope = external_account_scope(db, binding)
    # Apply the cooldown to the full identity so unrelated accounts remain independent.
    if _bind_cooldown_remaining(binding.tenant_id, binding.channel, scope, external_id) > 0:
        return _BIND_COOLDOWN_TEXT
    now = utc_now()
    record = db.exec(
        select(ChannelBindCode)
        .where(
            ChannelBindCode.tenant_id == binding.tenant_id,
            ChannelBindCode.code == code,
        )
    ).first()
    if not record or record.used_at is not None or record.expires_at <= now:
        _record_bind_failure(binding.tenant_id, binding.channel, scope, external_id)
        return "Invalid or expired code. Generate a new code in the StaffDeck web app."
    from fastapi import HTTPException
    from staffdeck_harness.runtime.identity_directory import require_internal_member
    try:
        owner = require_internal_member(db, binding.tenant_id, record.user_id, materialize=True)
    except HTTPException as exc:
        if exc.status_code == 503:
            return "The identity service is unavailable. Your code is still valid. Try again later."
        if isinstance(exc.detail, dict) and exc.detail.get('code') == 'MEMBER_DISABLED':
            return "This member account is disabled and cannot be linked."
        _record_bind_failure(binding.tenant_id, binding.channel, scope, external_id)
        return "Account unavailable. Generate a new code in the StaffDeck web app."

    identity = find_channel_identity(db, binding.tenant_id, binding.channel, external_id, scope)
    old_user_id = identity.staffdeck_user_id if identity else None
    if old_user_id and old_user_id != owner.id:
        current = db.get(User, old_user_id)
        if is_internal_actor(current):
            display = current.display_name or current.username
            label = channel_label(binding.channel)
            return f"Linked to “{display}”. Send /unbind before linking another {label} account."

    if not _claim_bind_code(db, binding, record, code, now):
        db.rollback()
        _record_bind_failure(binding.tenant_id, binding.channel, scope, external_id)
        return "Invalid or expired code. Generate a new code in the StaffDeck web app."
    _reset_bind_failures(binding.tenant_id, binding.channel, scope, external_id)

    # Point the identity at the linked account and replace its generated display name.
    if identity:
        identity.staffdeck_user_id = owner.id
        identity.display_name = owner.display_name or owner.username
        identity.updated_at = utc_now()
    else:
        identity = ChannelIdentity(
            tenant_id=binding.tenant_id,
            channel=binding.channel,
            external_account_scope=scope,
            external_user_id=external_id,
            staffdeck_user_id=owner.id,
            display_name=owner.display_name or owner.username,
        )
    db.add(identity)
    # Transfer conversations and memories belonging to the original account.
    if old_user_id and old_user_id != owner.id:
        _migrate_sessions(db, binding, from_user_id=old_user_id, to_user=owner)
        _migrate_memories(db, from_user_id=old_user_id, to_user=owner)
    display = owner.display_name or owner.username
    label = channel_label(binding.channel)
    return f"Linked {label} to “{display}”. Chat history and memory are now shared with StaffDeck."


def _unbind_external_identity(
    db: Session,
    binding: ChannelBinding,
    inbound: ChannelInbound,
) -> str:
    scope = external_account_scope(db, binding)
    current = unbind_external_identity(
        db, binding.tenant_id, binding.channel, inbound.from_user_id, scope
    )
    label = channel_label(binding.channel)
    if not current:
        return f"Not bound. This {label} account is already separate from StaffDeck."
    display = current.display_name or current.username
    return f"Unlinked “{display}”. Future chats will use a separate {label} guest account."


def _send_wechat_typing(
    binding: ChannelBinding,
    ilink_user_id: str,
    context_token: str,
    status: int,
    *,
    db_engine=None,
    client_factory=None,
) -> None:
    """Send a typing indicator when supported; retain the WeChat compatibility path."""
    try:
        adapter = get_channel_adapter(binding.channel)
        send_typing = getattr(adapter, "send_typing", None)
        if not callable(send_typing):
            return
        send_typing(
            binding,
            {"to_user_id": ilink_user_id, "context_token": context_token},
            status,
            db_engine=db_engine,
            client_factory=client_factory,
        )
    except Exception:
        logger.debug("Ignoring typing indicator failure binding=%s status=%s", binding.id, status, exc_info=True)


def _normalize_compat(binding: ChannelBinding, raw: dict) -> ChannelInbound | None:
    """Normalize legacy raw events. New adapters pass ChannelInbound directly."""
    if binding.channel == "wechat":
        config = dict(binding.config_json or {})
        return normalize_wechat_message(raw, ilink_bot_id=str(config.get("ilink_bot_id") or ""))
    if binding.channel == "wecom":
        from app.channels.adapters.wecom import normalize_wecom_frame

        return normalize_wecom_frame(raw, account_scope=external_account_scope(None, binding))
    adapter = get_channel_adapter(binding.channel)
    return adapter.normalize(raw)


def _feishu_reply_message_ids(inbound: ChannelInbound) -> list[str]:
    """Return direct-parent and topic-root ids for reliable handoff matching."""
    ids: list[str] = []
    parent_id = str(inbound.parent_id or "").strip()
    if parent_id:
        ids.append(parent_id)
    raw_message = (inbound.raw or {}).get("message")
    if isinstance(raw_message, dict):
        root_id = str(raw_message.get("root_id") or "").strip()
        if root_id and root_id not in ids:
            ids.append(root_id)
    return ids


def _stage_feishu_assignee_reply(
    db: Session,
    binding: ChannelBinding,
    inbound: ChannelInbound,
    event: ChannelInboundEvent,
    session_id: str,
    text: str,
) -> None:
    """Queue a handoff acknowledgement and finish processing the inbound event."""
    db.add(
        ChannelDelivery(
            tenant_id=binding.tenant_id,
            binding_id=binding.id,
            session_id=session_id,
            message_id=None,
            target_json={
                "receive_id_type": "open_id",
                "receive_id": inbound.from_user_id,
            },
            kind="handoff_ack",
            text=text,
            status="pending",
            next_attempt_at=utc_now(),
            idempotency_key=new_id("hreplyack"),
        )
    )
    event.status = "done"
    event.processed_at = utc_now()
    event.updated_at = utc_now()
    db.add(event)
    db.commit()


def _try_handle_feishu_handoff_reply(
    db: Session,
    binding: ChannelBinding,
    inbound: ChannelInbound,
    event: ChannelInboundEvent,
    target: dict,
) -> bool:
    """Match a quoted Feishu notification to its intended recipient before recording the reply."""
    reply_ids = _feishu_reply_message_ids(inbound)
    if not reply_ids:
        return False
    delivery = db.exec(
        select(ChannelDelivery).where(
            ChannelDelivery.tenant_id == binding.tenant_id,
            ChannelDelivery.binding_id == binding.id,
            ChannelDelivery.kind.in_(("handoff_notice", "handoff_ack")),
            ChannelDelivery.message_id.in_(reply_ids),
            ChannelDelivery.status == "delivered",
        )
    ).first()
    if not delivery:
        return False
    delivery_target = delivery.target_json or {}
    delivery_receive_id = str(delivery_target.get("receive_id") or "").strip()
    if not delivery_receive_id or delivery_receive_id != inbound.from_user_id:
        return False
    handoff_id = str(delivery_target.get("handoff_id") or "").strip()
    if not handoff_id and str(delivery.session_id or "").startswith("handoff:"):
        handoff_id = str(delivery.session_id).split(":", 1)[1].strip()
    handoff = db.get(HumanHandoffRequest, handoff_id) if handoff_id else None
    if not handoff or handoff.tenant_id != binding.tenant_id:
        return False
    reply_text = (inbound.text or "").strip()
    if handoff.status != "pending":
        # Consume invalid or already handled replies rather than starting a new chat.
        _stage_feishu_assignee_reply(
            db,
            binding,
            inbound,
            event,
            delivery.session_id,
            "Processed already. This request no longer needs a reply.",
        )
        logger.info(
            "Processed Feishu handoff reply handoff=%s from=%s",
            handoff.id,
            inbound.from_user_id,
        )
        return True
    if not reply_text:
        # Ask for a text reply when the quoted message contains only attachments.
        _stage_feishu_assignee_reply(
            db,
            binding,
            inbound,
            event,
            delivery.session_id,
            "Please reply to the handoff notification with a text message.",
        )
        return True
    # Resolve the assignee within the binding's account scope.
    scope = external_account_scope(db, binding)
    identity = db.exec(
        select(ChannelIdentity).where(
            ChannelIdentity.tenant_id == binding.tenant_id,
            ChannelIdentity.channel == "feishu",
            ChannelIdentity.external_account_scope == scope,
            ChannelIdentity.external_user_id == inbound.from_user_id,
        )
    ).first()
    answered_by = identity.staffdeck_user_id if identity else handoff.assignee_user_id
    from app.core.handoff_reply_service import apply_handoff_reply as _apply_handoff_reply

    _apply_handoff_reply(
        db,
        handoff,
        reply_text,
        answered_by_user_id=answered_by,
        source="feishu",
    )
    # Acknowledge the handler through the outbox.
    _stage_feishu_assignee_reply(
        db,
        binding,
        inbound,
        event,
        delivery.session_id,
        f"Reply received. Resuming the SOP. Preview: {reply_text[:120]}",
    )
    logger.info(
        "Matched Feishu handoff reply handoff=%s assignee=%s",
        handoff.id,
        answered_by,
    )
    return True


def _run_handoff_reply_command(
    db: Session,
    binding: ChannelBinding,
    inbound: ChannelInbound,
    command: ChannelCommand,
    *,
    target: dict | None = None,
) -> str:
    """Match a /handoff_reply to a pending request assigned to the sender. Require a specific match when more than one request is open."""
    reply_text = command.query.strip()
    if not reply_text:
        return (
            "Usage: /handoff_reply <message>. On WeCom, use /handoff_reply <handoff_id> <message>.\n"
            "Your reply resumes the SOP. On Feishu, you can reply directly to the notification."
        )
    if "<message>" in reply_text:
        return (
            "Replace <message> with your reply. Example: /handoff_reply The issue is resolved."
        )
    # Resolve the sender in the current binding's account scope.
    scope = external_account_scope(db, binding)
    identity = db.exec(
        select(ChannelIdentity).where(
            ChannelIdentity.tenant_id == binding.tenant_id,
            ChannelIdentity.channel == binding.channel,
            ChannelIdentity.external_account_scope == scope,
            ChannelIdentity.external_user_id == inbound.from_user_id,
        )
    ).first()
    assignee_user_id = identity.staffdeck_user_id if identity else None
    if not assignee_user_id:
        return (
            "Not bound to an assignee. Link your account to StaffDeck before replying."
        )

    handoff: HumanHandoffRequest | None = None
    # WeCom lacks a reliable quoted message ID. Include the handoff ID to disambiguate requests.
    command_parts = reply_text.split(maxsplit=1)
    explicit_handoff_id = (
        command_parts[0].strip()
        if binding.channel == "wecom" and len(command_parts) == 2
        else ""
    )
    if explicit_handoff_id.startswith("handoff_"):
        candidate = db.get(HumanHandoffRequest, explicit_handoff_id)
        if (
            not candidate
            or candidate.tenant_id != binding.tenant_id
            or candidate.status != "pending"
            or candidate.assignee_user_id != assignee_user_id
        ):
            return "Not found. Check the handoff ID and make sure the request is assigned to you."
        reply_text = command_parts[1].strip()
        if not reply_text:
            return "Enter your reply after the handoff ID."
        notice = db.exec(
            select(ChannelDelivery)
            .where(
                ChannelDelivery.tenant_id == binding.tenant_id,
                ChannelDelivery.binding_id == binding.id,
                ChannelDelivery.kind == "handoff_notice",
                ChannelDelivery.session_id == f"handoff:{candidate.id}",
                ChannelDelivery.status == "delivered",
            )
            .order_by(ChannelDelivery.created_at.desc())
        ).first()
        if not notice or str((notice.target_json or {}).get("to_user_id") or "").strip() != inbound.from_user_id:
            return "This handoff was not sent to your current WeCom account."
        handoff = candidate
    # First match the referenced notification by the parent message ID.
    reply_ids = _feishu_reply_message_ids(inbound)
    if reply_ids:
        handoff = db.exec(
            select(HumanHandoffRequest).where(
                HumanHandoffRequest.tenant_id == binding.tenant_id,
                HumanHandoffRequest.notify_message_id.in_(reply_ids),
                HumanHandoffRequest.status == "pending",
            )
        ).first()
        if not handoff:
            return "Not found. The quoted notification has no pending handoff."
        notice = db.exec(
            select(ChannelDelivery).where(
                ChannelDelivery.tenant_id == binding.tenant_id,
                ChannelDelivery.binding_id == binding.id,
                ChannelDelivery.kind == "handoff_notice",
                ChannelDelivery.session_id == f"handoff:{handoff.id}",
                ChannelDelivery.message_id.in_(reply_ids),
                ChannelDelivery.status == "delivered",
            )
        ).first()
        notice_target = notice.target_json if notice else {}
        if (
            not notice
            or str(notice_target.get("receive_id") or "").strip()
            != inbound.from_user_id
            or handoff.assignee_user_id != assignee_user_id
        ):
            # Check both the intended recipient and the current linked StaffDeck account.
            return "Only the assigned handler can reply to this handoff."

    # For WeCom, find the most recent notification to this identity in the current account.
    if not handoff and binding.channel == "wecom":
        notices = db.exec(
            select(ChannelDelivery)
            .where(
                ChannelDelivery.tenant_id == binding.tenant_id,
                ChannelDelivery.binding_id == binding.id,
                ChannelDelivery.kind == "handoff_notice",
                ChannelDelivery.status == "delivered",
            )
            .order_by(ChannelDelivery.created_at.desc())
        ).all()
        for notice in notices:
            target = notice.target_json or {}
            if str(target.get("to_user_id") or "").strip() != inbound.from_user_id:
                continue
            handoff_id = str(target.get("handoff_id") or "").strip()
            candidate = db.get(HumanHandoffRequest, handoff_id) if handoff_id else None
            if (
                candidate
                and candidate.tenant_id == binding.tenant_id
                and candidate.status == "pending"
                and candidate.assignee_user_id == assignee_user_id
            ):
                handoff = candidate
                break

    # Without a matching notification, proceed only if the assignee has one pending request.
    if not handoff:
        pending = db.exec(
            select(HumanHandoffRequest).where(
                HumanHandoffRequest.tenant_id == binding.tenant_id,
                HumanHandoffRequest.assignee_user_id == assignee_user_id,
                HumanHandoffRequest.status == "pending",
            ).order_by(HumanHandoffRequest.created_at.desc())
        ).all()
        if not pending:
            return "Not found. The handoff may have been resolved or expired."
        if len(pending) > 1:
            return (
                "Multiple pending handoffs. Reply directly to the relevant notification."
            )
        handoff = pending[0]

    from app.core.handoff_reply_service import apply_handoff_reply as _apply_handoff_reply

    answered_by = assignee_user_id or handoff.assignee_user_id
    _apply_handoff_reply(
        db,
        handoff,
        reply_text,
        answered_by_user_id=answered_by,
        source=binding.channel,
    )
    # Preserve private acknowledgements on Feishu and WeCom. Other adapters
    # need the inbound route, such as the DingTalk session webhook.
    if binding.channel == "wecom":
        ack_target = {"to_user_id": inbound.from_user_id}
    elif binding.channel == "feishu":
        ack_target = {"receive_id_type": "open_id", "receive_id": inbound.from_user_id}
    else:
        ack_target = dict(target or {})
    ack_text = "Reply received. Resuming the SOP."
    if not inbound.is_group or binding.channel in {"feishu", "wecom"}:
        ack_text += f" Preview: {reply_text[:120]}"
    db.add(
        ChannelDelivery(
            tenant_id=binding.tenant_id,
            binding_id=binding.id,
            session_id=f"handoff:{handoff.id}",
            message_id=None,
            target_json=ack_target,
            kind="handoff_ack",
            text=ack_text,
            status="pending",
            next_attempt_at=utc_now(),
            idempotency_key=new_id("hreplyack"),
        )
    )
    db.commit()
    logger.info(
        "/handoff_reply Hit handoff=%s from=%s",
        handoff.id,
        inbound.from_user_id,
    )
    return _HANDOFF_REPLY_HANDLED


def process_inbound(
    binding: ChannelBinding,
    msg: dict | ChannelInbound,
    *,
    db_engine=None,
    staged_event_pk: str | None = None,
) -> bool:
    state = {}
    try:
        return _process_inbound(binding, msg, db_engine=db_engine, staged_event_pk=staged_event_pk,
                                _failure_context=state)
    except Exception as exc:
        # Durable adapters already have a claim/recovery boundary. Raw polling
        # adapters need the same protection before a conversation turn starts.
        if staged_event_pk is None and state.get('event_pk') and state.get('inbound'):
            _recover_preparation_failure(binding, state, exc, db_engine=db_engine)
        raise


def _recover_preparation_failure(binding, state, exc, *, db_engine=None):
    from fastapi import HTTPException
    from staffdeck_harness.contracts.errors import PermissionDenied
    use_engine = db_engine or engine
    inbound = state['inbound']
    with channel_session(use_engine) as db:
        event = db.get(ChannelInboundEvent, state['event_pk'])
        # Never release another call's event, even in the same worker process.
        if (event is None or event.binding_id != binding.id or event.tenant_id != binding.tenant_id
                or event.status != 'processing' or event.processor_run_id != current_processor_run_id()):
            return
        turn = _find_turn_user_message_in_conv(db, binding, inbound.external_conv_id, inbound.event_id)
        if turn is not None:
            if _turn_reply_exists(db, binding, turn):
                _finish_owned_inbound(db, event.id, status='done', processed=True)
            elif _finish_owned_inbound(db, event.id, status='failed', error='process_exit_incomplete_turn'):
                _stage_interrupted_notice(db, binding, turn.session_id, dict(event.target_json or {}), inbound.event_id)
                db.commit()
            return
        denied = isinstance(exc, PermissionDenied) or isinstance(exc, HTTPException) and exc.status_code in {400, 401, 403, 404, 422}
        if denied:
            if _finish_owned_inbound(db, event.id, status='failed', error='CHANNEL_PREPARATION_DENIED', processed=True):
                _stage_notice(db, binding, inbound.external_conv_id, dict(event.target_json or {}),
                    'This channel cannot process the request. Ask an administrator to check employee assignments and access. Error code: CHANNEL_PREPARATION_DENIED',
                    final_for_event=True, idempotency_key=f'channel-preparation:{event.id}')
                db.commit()
            return
        # No turn has started: release the claim so the existing poll retry or
        # stale-event sweep can safely retry. Never advance its cursor here.
        db.exec(update(ChannelInboundEvent).where(
            ChannelInboundEvent.id == event.id, ChannelInboundEvent.status == 'processing',
            ChannelInboundEvent.processor_run_id == current_processor_run_id()).values(
                processor_run_id=None, processor_lease_expires_at=None,
                error='CHANNEL_PREPARATION_FAILED', updated_at=utc_now()))
        db.commit()


def _process_inbound(
    binding: ChannelBinding,
    msg: dict | ChannelInbound,
    *,
    db_engine=None,
    staged_event_pk: str | None = None,
    _failure_context: dict | None = None,
) -> bool:
    """Deduplicate an inbound event, resolve the sender and process a turn in conversation order."""
    use_engine = db_engine or engine
    if isinstance(msg, ChannelInbound):
        inbound = msg
    else:
        inbound = _normalize_compat(binding, msg)
    if inbound is None:
        return False
    if _failure_context is not None:
        _failure_context['inbound'] = inbound
    # Refresh the account scope because the adapter may still have its startup settings.
    scope = external_account_scope(None, binding)
    if binding.channel == "wechat_kf":
        corp_id = str((binding.config_json or {}).get("corp_id") or "").strip()
        scope = f"{corp_id}:{inbound.to_user_id}" if corp_id and inbound.to_user_id else scope
    inbound.account_scope = scope
    command = parse_command(inbound.text)
    target = {
        "to_user_id": inbound.conv_key if inbound.is_group else inbound.from_user_id,
        "context_token": inbound.context_token,
    }
    if inbound.is_group:
        target["reply_to_user_id"] = inbound.from_user_id
        target["is_group"] = True
        target["reply_quote"] = {
            "sender_name": inbound.sender_name or inbound.from_user_id,
            "text": inbound.text,
        }

    with channel_session(use_engine) as db:
        event = db.get(ChannelInboundEvent, staged_event_pk) if staged_event_pk else None
        if staged_event_pk:
            if (
                not event
                or event.binding_id != binding.id
                or event.event_id != inbound.event_id
                or event.status != "processing"
                or event.processor_run_id != current_processor_run_id()
            ):
                return False
        if event:
            target = {
                **target,
                **dict(event.target_json or {}),
            }
        kf_account = None
        if binding.channel == "wechat_kf":
            kf_account = db.exec(
                select(WeChatKfAccount).where(
                    WeChatKfAccount.binding_id == binding.id,
                    WeChatKfAccount.open_kfid == inbound.to_user_id,
                    WeChatKfAccount.status == "active",
                )
            ).first()
            if not kf_account:
                event.status = "failed"
                event.error = "wechat_kf_account_not_bound"
                event.updated_at = utc_now()
                db.add(event)
                db.commit()
                return False
        if not event:
            event = ChannelInboundEvent(
                tenant_id=binding.tenant_id,
                binding_id=binding.id,
                channel=binding.channel,
                event_id=inbound.event_id,
                payload_json=inbound.raw,
                config_revision=binding.config_revision,
                target_json=target,
                status="processing",
                processor_run_id=current_processor_run_id(),
                processor_lease_expires_at=_inbound_lease_deadline(),
            )
            if _failure_context is not None:
                _failure_context['event_pk'] = event.id
            db.add(event)
            try:
                db.commit()
            except IntegrityError:
            # A duplicate binding and event ID usually means the message has already been processed.
                db.rollback()
                stale = db.exec(
                    select(ChannelInboundEvent).where(
                        ChannelInboundEvent.binding_id == binding.id,
                        ChannelInboundEvent.event_id == inbound.event_id,
                    )
                ).first()
                if (
                    stale
                    and stale.status == "processing"
                    and _claim_stale_event(db, stale.id)
                ):
                    claimed_id = stale.id
                    try:
                        stale = db.get(ChannelInboundEvent, claimed_id)
                        turn_message = _find_turn_user_message_in_conv(
                            db, binding, inbound.external_conv_id, inbound.event_id
                        )
                        if not turn_message:
                        # If no message was saved before a crash, reclaim the event.
                            logger.warning(
                                "Reclaiming stalled inbox event binding=%s event=%s (status=%s, updated_at=%s)",
                                binding.id,
                                inbound.event_id,
                                stale.status,
                                stale.updated_at,
                            )
                            db.delete(stale)
                            db.commit()
                            return process_inbound(binding, inbound, db_engine=db_engine)
                        if not _turn_reply_exists(db, binding, turn_message):
                        # Never repeat a partially executed turn. Mark it failed and notify the sender.
                            logger.warning(
                                "Unfinished inbox turn after interruption. Marking as failed binding=%s event=%s",
                                binding.id,
                                inbound.event_id,
                            )
                            stale.status = "failed"
                            stale.error = "process_exit_incomplete_turn"
                            stale.updated_at = utc_now()
                            db.add(stale)
                            _stage_interrupted_notice(
                                db,
                                binding,
                                turn_message.session_id,
                                target,
                                inbound.event_id,
                            )
                            db.commit()
                        else:
                            stale.status = "done"
                            stale.error = None
                            stale.processed_at = utc_now()
                            stale.updated_at = utc_now()
                            db.add(stale)
                            db.commit()
                    except Exception:
                        db.rollback()
                        _release_stale_event_claim_by_key(
                            use_engine,
                            binding.id,
                            inbound.event_id,
                        )
                        raise
                return False

        # Handle commands before session creation so they never reach the agent.
        if command:
            if command.kind in {"bind", "unbind"}:
                reply = _run_bind_command(db, binding, inbound, command)
            elif command.kind == "handoff_reply":
                reply = _run_handoff_reply_command(db, binding, inbound, command, target=target)
            elif binding.team_id:
                # Team bindings go to the current leader and do not allow individual employee switches.
                reply = "This channel is linked to a team. All messages go to the project lead, so you cannot switch employees."
            else:
                reply = run_command(db, binding, inbound.external_conv_id, command)
            # Successful replies have already queued a handoff acknowledgement.
            if reply is not _HANDOFF_REPLY_HANDLED:
                _stage_notice(
                    db,
                    binding,
                    inbound.external_conv_id,
                    target,
                    reply,
                    final_for_event=True,
                )
            event.status = "done"
            event.processed_at = utc_now()
            event.updated_at = utc_now()
            db.add(event)
            db.commit()
            return False

        # On Feishu a quoted reply can complete a handoff without the command prefix.
        if (
            binding.channel == "feishu"
            and not inbound.is_group
            and inbound.parent_id
            and not command
        ):
            if _try_handle_feishu_handoff_reply(db, binding, inbound, event, target):
                return False

        external_id, display_name = external_identity_for_message(
            binding.channel,
            is_group=inbound.is_group,
            conv_key=inbound.conv_key,
            from_user_id=inbound.from_user_id,
            account_scope=scope,
        )
        user = resolve_or_provision_user(
            db,
            binding.tenant_id,
            binding.channel,
            external_id,
            display_name,
            scope,
            name_resolver=_build_name_resolver(binding),
        )
        from staffdeck_harness.channels.host import ChannelHost
        from staffdeck_harness.security.profile import get_profile
        from app.config import get_settings

        # The actual Staff may still be resolved by routing/team leadership below. Here enforce
        # transport/identity; EngineHost and TurnCoordinator guard the final resolved Staff.
        receive = ChannelHost(db, get_profile(get_settings())).authorize_receive(binding, inbound, user, check_staff=False)
        if not receive.allowed:
            event.status = "failed"
            event.error = "channel_receive_denied: " + receive.reason
            event.processed_at = utc_now()
            db.add(event)
            db.commit()
            return False
        # Find prior sessions by external conversation ID before applying account isolation.
        if _client_turn_seen_in_conv(
            db,
            binding,
            inbound.external_conv_id,
            inbound.event_id,
        ):
            event.status = "done"
            event.processed_at = utc_now()
            event.updated_at = utc_now()
            db.add(event)
            db.commit()
            return False
        team: Team | None = None
        team_leader_agent_id: str | None = None
        route_team_id = kf_account.team_id if kf_account else binding.team_id
        route_agent_id = kf_account.agent_id if kf_account else None
        if route_team_id:
            # Team bindings always route to the current leader, bypassing employee auto-routing.
            from app.teams.service import get_team_leader

            team_row = db.get(Team, route_team_id)
            if team_row and team_row.tenant_id == binding.tenant_id and team_row.status == "active":
                team = team_row
            team_notice: str | None = None
            if team is None:
                team_notice = "The team linked to this channel is unavailable. Ask an administrator to update the binding."
            else:
                leader = get_team_leader(db, team.id)
                if leader is None:
                    team_notice = f"No leader is assigned to “{team.name}”. Select a team leader in StaffDeck and try again."
                else:
                    team_leader_agent_id = leader.agent_id
            if team_notice is not None:
                _stage_notice(
                    db,
                    binding,
                    inbound.external_conv_id,
                    target,
                    team_notice,
                    final_for_event=True,
                )
                event.status = "done"
                event.processed_at = utc_now()
                event.updated_at = utc_now()
                db.add(event)
                db.commit()
                return False
        if team is not None:
            current_agent_id = team_leader_agent_id
            pointer_reset = False
            route_decision = None
            chat_session = find_or_create_channel_session(
                db,
                binding,
                user,
                current_agent_id,
                inbound.external_conv_id,
                inbound.text,
                team_id=team.id,
                team_title=f"Team {team.name} · TL Chat",
            )
        elif route_agent_id:
            current_agent_id = route_agent_id
            pointer_reset = False
            route_decision = None
            chat_session = find_or_create_channel_session(
                db, binding, user, current_agent_id, inbound.external_conv_id, inbound.text
            )
        else:
            current_agent_id, pointer_reset = resolve_current_agent(db, binding, inbound.external_conv_id)
            pre_route_agent_id = current_agent_id
            # Routing is tool-less inference under the current mounted employee's
            # verified identity. A switch receives its own scope again below.
            from app.channels.service_autoroute import auto_route_enabled
            from app.channels.service_routing import mounted_agents
            if auto_route_enabled(binding) and len(mounted_agents(db, binding)) > 1:
                from staffdeck_harness.security.profile import get_profile
                db.info['staffdeck_actor_id'] = user.id
                if callable(getattr(get_profile(get_settings()).identity, 'channel_subject', None)):
                    from app.channels.execution_scope import prepare_channel_execution
                    from app.channels.service_session import find_channel_session
                    routing_session = find_channel_session(db, binding, current_agent_id, inbound.external_conv_id)
                    if routing_session is None:
                        routing_session = find_or_create_channel_session(
                            db, binding, user, current_agent_id, inbound.external_conv_id, inbound.text)
                    prepare_channel_execution(db, binding, event, routing_session, user, inbound)
            # Attempt intent-based routing subject to the current lock and assignment rules.
            route_decision = maybe_auto_route(db, binding, current_agent_id, inbound.external_conv_id, inbound.text)
            if route_decision and route_decision.switched:
                current_agent_id = route_decision.agent_id
            chat_session = find_or_create_channel_session(
                db, binding, user, current_agent_id, inbound.external_conv_id, inbound.text
            )
        from staffdeck_harness.runtime.staff_directory import optional_staff_profile

        staff = optional_staff_profile(db, binding.tenant_id, current_agent_id)
        if staff and staff.ref.attributes.get("personal_twin") and (
            inbound.is_group or staff.ref.attributes.get("owner_user_id") != user.id
        ):
            _stage_notice(
                db, binding, inbound.external_conv_id, target,
                "Only the owner can message a personal twin in a private chat.",
                final_for_event=True,
            )
            event.status = "done"
            event.processed_at = utc_now()
            event.updated_at = utc_now()
            db.add(event)
            db.commit()
            return False
        # Reply in the group conversation and identify the original sender.
        chat_session.channel_target_json = target
        db.add(chat_session)
        if route_decision and route_decision.switched:
            names = agent_names(db, binding.tenant_id, [current_agent_id])
            routed_name = names.get(current_agent_id) or current_agent_id
            _stage_notice(
                db,
                binding,
                inbound.external_conv_id,
                target,
                f"Switched to {routed_name}. Send /list to see all employees."
            )
        if route_decision:
            record_auto_route_event(db, binding, chat_session.id, route_decision, pre_route_agent_id)
        if pointer_reset:
            # Notify the sender when the selected employee is no longer available.
            names = agent_names(db, binding.tenant_id, [current_agent_id])
            fallback_name = names.get(current_agent_id) or current_agent_id
            _stage_notice(
                db,
                binding,
                inbound.external_conv_id,
                target,
                f"The current employee is offline. Switched back to {fallback_name}."
            )
        if _user_message_with_client_turn_exists(db, chat_session.id, inbound.event_id, binding.tenant_id):
            # Crash recovery: the user message for this event already exists.
            event.status = "done"
            event.processed_at = utc_now()
            event.updated_at = utc_now()
            db.add(event)
            db.commit()
            return False
        db.commit()
        session_id = chat_session.id
        event_id = event.id
        user_id = user.id
        turn_team_id = team.id if team is not None else None

    with _session_lock(session_id):
        with channel_session(use_engine) as db:
            event = db.get(ChannelInboundEvent, event_id)
            chat_session = db.get(ChatSession, session_id)
            if not event or not chat_session:
                return False
            from app.channels.execution_scope import prepare_channel_execution
            live_binding = db.get(ChannelBinding, event.binding_id)
            actor = db.get(User, user_id)
            if live_binding is None or actor is None:
                return False
            prepare_channel_execution(db, live_binding, event, chat_session, actor, inbound)
            from app.core.agent_loop import AgentLoop

            attachments: list = []
            if inbound.attachments:
                from app.channels.attachment_bridge import inbound_attachments_to_chat

                try:
                    attachments = inbound_attachments_to_chat(
                        binding,
                        inbound,
                        db_engine=use_engine,
                        tenant_id=binding.tenant_id,
                        user_id=user_id,
                    )
                except Exception:
                    logger.exception(
                        "Download of channel attachment failed binding=%s event=%s",
                        binding.id,
                        inbound.event_id,
                    )
            # Reload the team in this database session.
            team = db.get(Team, turn_team_id) if turn_team_id else None
            user_message = _message_text(binding, inbound)
            context_injection = None
            interaction_mode = "normal"
            if team is not None:
                # Include the team roster, open tasks, shared notes and assignment format.
                from app.teams.wakeup import build_tl_chat_context

                context_injection = build_tl_chat_context(db, team, user_message)
                interaction_mode = "team_tl"
            request = ChatTurnRequest(
                tenant_id=binding.tenant_id,
                session_id=session_id,
                agent_id=current_agent_id,
                user_id=user_id,
                message=user_message,
                context_injection=context_injection,
                channel=binding.channel,
                client_turn_id=inbound.event_id,
                attachments=attachments,
                interaction_mode=interaction_mode,
            )
            _send_wechat_typing(binding, inbound.from_user_id, inbound.context_token, 1, db_engine=use_engine)
            stream_sink = None
            if binding.channel == "wecom" and isinstance(inbound.raw, dict):
                adapter = get_channel_adapter(binding.channel)
                create_stream_reply = getattr(adapter, "create_stream_reply", None)
                if callable(create_stream_reply):
                    try:
                        stream_sink = create_stream_reply(binding, inbound.raw)
                    except Exception:
                        logger.exception(
                            "Microflow response initialization failed binding=%s event=%s",
                            binding.id,
                            inbound.event_id,
                        )
            from app.channels.feishu_trace import FeishuTraceStreamer, is_feishu_trace_enabled

            trace_streamer: FeishuTraceStreamer | None = None
            if is_feishu_trace_enabled(binding):
                trace_streamer = FeishuTraceStreamer(
                    binding,
                    target,
                    inbound.event_id,
                    db=db,
                )
                trace_streamer.start()
            try:
                def persist_span(event_type: str, payload: dict[str, object]) -> None:
                    event_payload = dict(payload)
                    event_payload.setdefault("client_turn_id", inbound.event_id)
                    db.add(
                        AgentEvent(
                            tenant_id=binding.tenant_id,
                            session_id=session_id,
                            event_type=event_type,
                            payload_json=event_payload,
                        )
                    )
                    db.commit()

                with bind_span_sink(persist_span):
                    event_sink = trace_streamer.on_event if trace_streamer else None
                    if stream_sink is not None:
                        original_event_sink = event_sink

                        def event_sink(event_type: str, payload: dict[str, object]) -> None:
                            stream_sink.on_event(event_type, payload)
                            if original_event_sink:
                                original_event_sink(event_type, payload)

                    agent_loop_kwargs = {
                        "event_sink": event_sink,
                    }
                    if stream_sink is not None:
                        agent_loop_kwargs["stream_sink"] = stream_sink
                    response = AgentLoop(db, **agent_loop_kwargs).handle_turn(request)
            except Exception as exc:
                logger.exception("Channel entry station processing failed binding=%s event=%s", binding.id, inbound.event_id)
                if trace_streamer:
                    trace_streamer.abort(str(exc)[:200])
                if stream_sink is not None:
                    abort_stream = getattr(stream_sink, "abort", None)
                    if callable(abort_stream):
                        abort_stream()
                db.rollback()
                event = db.get(ChannelInboundEvent, event_id)
                chat_session = db.get(ChatSession, session_id)
                if not event or not chat_session:
                    return False
                if _finish_owned_inbound(
                    db,
                    event_id,
                    status="failed",
                    error=str(exc)[:500],
                ):
                    _stage_error_notice(db, binding, chat_session)
                    db.commit()
                return False
            finally:
                _send_wechat_typing(binding, inbound.from_user_id, inbound.context_token, 2, db_engine=use_engine)
            runtime_error_code = getattr(response, "runtime_error_code", None)
            response_reply = str(getattr(response, "reply", "") or "")
            if isinstance(response, dict):
                runtime_error_code = response.get("runtime_error_code")
                response_reply = str(response.get("reply") or "")
                if runtime_error_code is None and response_reply in {
                    "HARNESS_TURN_CONFLICT",
                    "HARNESS_SESSION_BUSY",
                }:
                    # Compatibility for older AgentLoop adapters that returned
                    # the exact conflict code in ``reply`` instead of the
                    # typed ``runtime_error_code`` field.
                    runtime_error_code = response_reply
            if trace_streamer:
                # Display the Runtime outcome; channels do not infer SOP/model
                # success or implement their own recovery policy.
                if runtime_error_code:
                    trace_streamer.abort(str(runtime_error_code))
                else:
                    trace_streamer.finish()
            if runtime_error_code in {
                "HARNESS_TURN_CONFLICT",
                "HARNESS_SESSION_BUSY",
            }:
                # This is a retryable admission failure, not a completed
                # channel turn. Persist an explicit terminal notice for this
                # delivery (which also removes the processing reaction), then
                # release the inbox row for a later retry.
                if _finish_owned_inbound(
                    db,
                    event_id,
                    status="received",
                    error=response_reply[:500],
                ):
                    _stage_notice(
                        db,
                        binding,
                        str(inbound.external_conv_id or ""),
                        dict(event.target_json or {}),
                        response_reply,
                        final_for_event=True,
                        idempotency_key=(
                            f"channel-runtime-conflict:{binding.id}:{event.event_id}"
                        ),
                    )
                    db.commit()
                return False
            if not _finish_owned_inbound(
                db,
                event_id,
                status="done",
                processed=True,
            ):
                return False
            if team is not None:
                # Process task assignments from the leader's reply without blocking delivery on failure.
                from app.teams.wakeup import process_tl_reply

                try:
                    turn_user = db.get(User, user_id)
                    if turn_user is not None:
                        process_tl_reply(
                            db,
                            team=team,
                            session=chat_session,
                            user=turn_user,
                            user_message=user_message,
                            reply=(response.reply if response else "") or "",
                            client_turn_id=inbound.event_id,
                        )
                except Exception:
                    logger.exception("Failed to process the team lead reply binding=%s", binding.id)
            return True


def process_staged_inbound(event_pk: str, *, db_engine=None) -> bool:
    """Claim and process a durable inbox row without re-registering the event."""
    use_engine = db_engine or engine
    with channel_session(use_engine) as db:
        staged = db.get(ChannelInboundEvent, event_pk)
        binding_id = staged.binding_id if staged else None
    if not binding_id or not _enter_binding_intake(binding_id):
        return False
    try:
        if not claim_staged_inbound(event_pk, db_engine=use_engine):
            return False
        return _process_claimed_staged_inbound(event_pk, db_engine=use_engine)
    except Exception:
        with channel_session(use_engine) as db:
            db.exec(
                update(ChannelInboundEvent)
                .where(
                    ChannelInboundEvent.id == event_pk,
                    ChannelInboundEvent.channel.in_({"feishu", "wecom", "dingtalk", "wechat_kf"}),
                    ChannelInboundEvent.status == "processing",
                    ChannelInboundEvent.processor_run_id == current_processor_run_id(),
                )
                .values(
                    status="received",
                    processor_run_id=None,
                    processor_lease_expires_at=None,
                    updated_at=utc_now(),
                )
            )
            db.commit()
        raise
    finally:
        _leave_binding_intake(binding_id)


def _process_claimed_staged_inbound(event_pk: str, *, db_engine=None) -> bool:
    use_engine = db_engine or engine
    with channel_session(use_engine) as db:
        event = db.get(ChannelInboundEvent, event_pk)
        binding = db.get(ChannelBinding, event.binding_id) if event else None
        if not event or not binding:
            if event:
                event.status = "failed"
                event.error = "binding_not_found"
                event.updated_at = utc_now()
                db.add(event)
                db.commit()
            return False
        try:
            inbound = _decode_and_validate_staged_event(event, binding)
        except ValueError as exc:
            event.status = "failed"
            event.error = str(exc)[:500]
            event.updated_at = utc_now()
            db.add(event)
            db.commit()
            return False
        _stage_received_reaction(db, binding, event)
        db.commit()
        db.refresh(binding)
        db.expunge(binding)
    try:
        return process_inbound(
            binding,
            inbound,
            db_engine=use_engine,
            staged_event_pk=event_pk,
        )
    except Exception:
        with channel_session(use_engine) as db:
            event = db.get(ChannelInboundEvent, event_pk)
            if event and event.status == "processing":
                turn_message = _find_turn_user_message_in_conv(
                    db, binding, inbound.external_conv_id, inbound.event_id
                )
                if not turn_message:
                    event.status = "received"
                    event.processor_run_id = None
                elif _turn_reply_exists(db, binding, turn_message):
                    event.status = "done"
                    event.error = None
                    event.processed_at = utc_now()
                else:
                    event.status = "failed"
                    event.error = "process_exit_incomplete_turn"
                    _stage_interrupted_notice(
                        db,
                        binding,
                        turn_message.session_id,
                        dict(event.target_json or {}),
                        inbound.event_id,
                    )
                event.updated_at = utc_now()
                db.add(event)
                db.commit()
        raise


def wake_staged_inbound_worker() -> None:
    _staged_inbound_wake.set()


def run_staged_inbound_daemon(
    *,
    once: bool = False,
    poll_seconds: float = 1.0,
    db_engine=None,
) -> None:
    use_engine = db_engine or engine
    while True:
        try:
            with channel_session(use_engine) as db:
                event_ids = db.exec(
                    select(ChannelInboundEvent.id)
                    .where(
                        ChannelInboundEvent.channel.in_(
                            {"feishu", "wecom", "dingtalk", "wechat_kf"}
                        ),
                        ChannelInboundEvent.status == "received",
                    )
                    .order_by(ChannelInboundEvent.created_at)
                    .limit(20)
                ).all()
            for event_id in event_ids:
                process_staged_inbound(event_id, db_engine=use_engine)
        except Exception:
            logger.exception("Durable inbox turn failed")
        if once or _staged_inbound_stop.is_set():
            return
        _staged_inbound_wake.wait(max(0.2, poll_seconds))
        _staged_inbound_wake.clear()


def start_staged_inbound_daemon(*, db_engine=None) -> None:
    global _staged_inbound_thread
    if _staged_inbound_thread and _staged_inbound_thread.is_alive():
        return
    _staged_inbound_stop.clear()
    _staged_inbound_wake.clear()
    _staged_inbound_thread = threading.Thread(
        target=run_staged_inbound_daemon,
        kwargs={"db_engine": db_engine},
        name="staffdeck-channel-durable-intake",
        daemon=True,
    )
    _staged_inbound_thread.start()


def stop_staged_inbound_daemon(timeout_seconds: float = 5.0) -> bool:
    global _staged_inbound_thread
    _staged_inbound_stop.set()
    _staged_inbound_wake.set()
    thread = _staged_inbound_thread
    if thread and thread.is_alive():
        thread.join(timeout=max(0.0, timeout_seconds))
    stopped = not (thread and thread.is_alive())
    if stopped:
        _staged_inbound_thread = None
    return stopped


def _decode_and_validate_staged_event(
    event: ChannelInboundEvent,
    binding: ChannelBinding,
) -> ChannelInbound:
    payload = event.payload_json or {}
    account = payload.get("account") if isinstance(payload, dict) else None
    if event.tenant_id != binding.tenant_id or event.channel != binding.channel:
        raise ValueError("replay_account_mismatch")
    if event.channel == "feishu":
        from app.channels.service_feishu_inbox import (
            decode_replay_envelope,
            feishu_account_key,
            feishu_identity_scope,
        )

        inbound = decode_replay_envelope(payload)
        app_id = str((account or {}).get("app_id") or "").strip()
        tenant_key = str((account or {}).get("tenant_key") or "").strip()
        if (
            not app_id
            or not tenant_key
            or binding.external_account_key != feishu_account_key(app_id)
            or binding.provider_tenant_key != tenant_key
            or binding.identity_scope_key != feishu_identity_scope(app_id, tenant_key)
        ):
            raise ValueError("replay_account_mismatch")
        return inbound
    if event.channel == "wecom":
        from app.channels.service_wecom_inbox import decode_wecom_replay_envelope

        inbound = decode_wecom_replay_envelope(payload)
        scope = str((account or {}).get("scope") or "").strip()
        if not scope or external_account_scope(None, binding) != scope:
            raise ValueError("replay_account_mismatch")
        return inbound
    if event.channel == "dingtalk":
        from app.channels.service_dingtalk_inbox import (
            decode_replay_envelope,
            dingtalk_account_key,
            dingtalk_identity_scope,
        )

        inbound = decode_replay_envelope(payload)
        client_id = str((account or {}).get("client_id") or "").strip()
        tenant_key = str((account or {}).get("tenant_key") or "").strip()
        if (
            not client_id
            or not tenant_key
            or binding.external_account_key != dingtalk_account_key(client_id)
            or binding.provider_tenant_key != tenant_key
            or binding.identity_scope_key != dingtalk_identity_scope(client_id, tenant_key)
        ):
            raise ValueError("replay_account_mismatch")
        return inbound
    if event.channel == "wechat_kf":
        from app.channels.service_wechat_kf_inbox import decode_replay_envelope

        inbound = decode_replay_envelope(payload)
        scope = str((account or {}).get("scope") or "").strip()
        expected_scope = external_account_scope(None, binding)
        if binding.channel == "wechat_kf":
            corp_id = str((binding.config_json or {}).get("corp_id") or "").strip()
            open_kfid = str(inbound.to_user_id or "").strip()
            expected_scope = f"{corp_id}:{open_kfid}" if corp_id and open_kfid else expected_scope
        if not scope or expected_scope != scope:
            raise ValueError("replay_account_mismatch")
        return inbound
    raise ValueError("unsupported_envelope_channel")


def _recover_stale_durable_event(event_pk: str, *, db_engine=None) -> bool:
    use_engine = db_engine or engine
    with channel_session(use_engine) as db:
        event = db.get(ChannelInboundEvent, event_pk)
        binding = db.get(ChannelBinding, event.binding_id) if event else None
        if not event or not binding or event.status != "processing":
            return False
        if not _claim_stale_event(db, event_pk):
            return False
        event = db.get(ChannelInboundEvent, event_pk)
        try:
            inbound = _decode_and_validate_staged_event(event, binding)
        except ValueError as exc:
            _finish_owned_inbound(
                db,
                event_pk,
                status="failed",
                error=str(exc)[:500],
            )
            return False
        turn_message = _find_turn_user_message_in_conv(
            db, binding, inbound.external_conv_id, inbound.event_id
        )
        if turn_message:
            if _turn_reply_exists(db, binding, turn_message):
                _finish_owned_inbound(
                    db,
                    event_pk,
                    status="done",
                    processed=True,
                )
            else:
                if _finish_owned_inbound(
                    db,
                    event_pk,
                    status="failed",
                    error="process_exit_incomplete_turn",
                ):
                    _stage_interrupted_notice(
                        db,
                        binding,
                        turn_message.session_id,
                        dict(event.target_json or {}),
                        inbound.event_id,
                    )
                    db.commit()
            return False
        if not _finish_owned_inbound(db, event_pk, status="received"):
            return False
    return process_staged_inbound(event_pk, db_engine=use_engine)


def sweep_stale_inbound_events(*, db_engine=None) -> int:
    """Recover abandoned inbound events from earlier processor generations."""
    use_engine = db_engine or engine
    run_id = current_processor_run_id()
    taken = 0
    with channel_session(use_engine) as db:
        stale_rows = db.exec(
            select(ChannelInboundEvent).where(
                ChannelInboundEvent.status == "processing",
                or_(
                    ChannelInboundEvent.processor_run_id.is_(None),
                    ChannelInboundEvent.processor_run_id != run_id,
                ),
                or_(
                    ChannelInboundEvent.processor_run_id.is_(None),
                    ChannelInboundEvent.processor_lease_expires_at.is_(None),
                    ChannelInboundEvent.processor_lease_expires_at <= utc_now(),
                ),
            )
        ).all()
        candidates = [
            (row.id, row.binding_id, row.channel, row.event_id, row.payload_json)
            for row in stale_rows
        ]
    for event_pk, binding_id, channel, event_id, payload in candidates:
        with channel_session(use_engine) as db:
            binding = db.get(ChannelBinding, binding_id)
            if not binding:
                continue
            if (
                channel not in {"feishu", "wecom", "dingtalk", "wechat_kf"}
                and binding.status != "active"
            ):
                continue
            db.expunge(binding)
        try:
            if channel in {"feishu", "wecom", "dingtalk", "wechat_kf"}:
                if _recover_stale_durable_event(event_pk, db_engine=use_engine):
                    taken += 1
                continue
            inbound_payload = payload or {}
            if process_inbound(binding, inbound_payload, db_engine=use_engine):
                taken += 1
        except Exception:
            logger.exception("Failed to take over the old entry incident binding=%s event=%s", binding_id, event_id)
            with channel_session(use_engine) as db:
                claimed = db.exec(
                    select(ChannelInboundEvent).where(
                        ChannelInboundEvent.binding_id == binding_id,
                        ChannelInboundEvent.event_id == event_id,
                    )
                ).first()
                claimed_id = claimed.id if claimed else None
            if claimed_id:
                _release_stale_event_claim(use_engine, claimed_id)
    if taken:
        logger.info("Reclaimed %s interrupted events during startup", taken)
    return taken
