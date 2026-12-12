from __future__ import annotations

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.db.models import ChannelBinding, ChatSession, User, new_id, utc_now

_CHANNEL_TITLE_LIMIT = 20


def migrate_binding_session_account_key(
    db: Session,
    binding_id: str,
    old_account_key: str | None,
    new_account_key: str,
) -> int:
    """Upgrade the same bot's legacy session anchor when its corporate ID first becomes available."""
    if old_account_key == new_account_key:
        return 0
    rows = db.exec(
        select(ChatSession).where(ChatSession.channel_binding_id == binding_id)
    ).all()
    migrated = 0
    for row in rows:
        if row.channel_account_key not in {None, old_account_key}:
            continue
        row.channel_account_key = new_account_key
        db.add(row)
        migrated += 1
    return migrated


def adopt_orphan_channel_sessions(db: Session, binding: ChannelBinding) -> int:
    """Require a stable matching account key before reclaiming an orphan session."""
    from app.db.models import ChannelBindingAgent

    if not binding.external_account_key:
        return 0
    # Preserve historical employee IDs for attribution, even for deleted employees. Routing checks current availability separately.
    agent_ids = [
        row.agent_id
        for row in db.exec(
            select(ChannelBindingAgent).where(
                ChannelBindingAgent.binding_id == binding.id
            )
        ).all()
    ] or [binding.agent_id]
    alive_binding_ids = set(
        db.exec(
            select(ChannelBinding.id).where(ChannelBinding.tenant_id == binding.tenant_id)
        ).all()
    )
    candidates = db.exec(
        select(ChatSession).where(
            ChatSession.tenant_id == binding.tenant_id,
            ChatSession.channel == binding.channel,
            ChatSession.channel_account_key == binding.external_account_key,
            ChatSession.agent_id.in_(agent_ids),
        )
    ).all()
    adopted = 0
    for row in candidates:
        if row.channel_binding_id and row.channel_binding_id in alive_binding_ids:
            continue
        row.channel_binding_id = binding.id
        db.add(row)
        adopted += 1
    return adopted


def find_channel_session(
    db: Session,
    binding: ChannelBinding,
    agent_id: str,
    external_conv_id: str,
) -> ChatSession | None:
    return db.exec(
        select(ChatSession).where(
            ChatSession.agent_id == agent_id,
            ChatSession.channel == binding.channel,
            ChatSession.channel_binding_id == binding.id,
            ChatSession.external_conv_id == external_conv_id,
        )
    ).first()


def find_or_create_channel_session(
    db: Session,
    binding: ChannelBinding,
    user: User,
    agent_id: str,
    external_conv_id: str,
    first_text: str,
    *,
    team_id: str | None = None,
    team_title: str | None = None,
) -> ChatSession:
    """Find or create an employee session scoped to the channel and external conversation."""
    chat_session = find_channel_session(db, binding, agent_id, external_conv_id)
    if chat_session:
        if chat_session.user_id != user.id:
            # Isolate stale and cross-tenant anchors before creating a new conversation.
            chat_session.external_conv_id = (
                f"legacy_identity_mismatch:{chat_session.id}:{external_conv_id}"
            )
            chat_session.status = "archived"
            chat_session.channel_target_json = None
            chat_session.updated_at = utc_now()
            db.add(chat_session)
            db.flush()
            chat_session = None
        else:
            if not chat_session.channel_account_key and binding.external_account_key:
                chat_session.channel_account_key = binding.external_account_key
                db.add(chat_session)
            return chat_session

    title = team_title or (first_text or "").strip()[:_CHANNEL_TITLE_LIMIT] or None
    chat_session = ChatSession(
        id=new_id("session"),
        tenant_id=binding.tenant_id,
        user_id=user.id,
        agent_id=agent_id,
        title=title,
        channel=binding.channel,
        external_conv_id=external_conv_id,
        channel_binding_id=binding.id,
        channel_account_key=binding.external_account_key,
        team_id=team_id,
        team_conversation_kind="tl_chat" if team_id else None,
    )
    db.add(chat_session)
    try:
        db.flush()
    except IntegrityError:
        # A concurrent insert won the race. Reload the saved session.
        db.rollback()
        chat_session = find_channel_session(db, binding, agent_id, external_conv_id)
        if chat_session:
            return chat_session
        raise
    return chat_session
