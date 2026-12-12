from __future__ import annotations

import hashlib
import logging
import re
import secrets
from collections.abc import Callable

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.db.models import (
    ChannelBinding,
    ChannelConvState,
    ChannelIdentity,
    ChatSession,
    MemoryRecord,
    User,
    utc_now,
)
from app.security.auth import hash_password
from staffdeck_harness.runtime.identity_directory import is_internal_actor

logger = logging.getLogger(__name__)

_USERNAME_UNSAFE = re.compile(r"[^a-zA-Z0-9_.@-]")

# Use the same channel name in replies and generated profile names.
_CHANNEL_LABELS = {
    "wechat": "WeChat",
    "wechat_kf": "WeChat Customer Service",
    "wecom": "WeCom",
    "feishu": "Feishu",
    "dingtalk": "DingTalk",
}


class IdentityScopeConflict(RuntimeError):
    pass


def channel_label(channel: str) -> str:
    return _CHANNEL_LABELS.get(channel, channel)


def scope_from_config(config: dict, binding: ChannelBinding) -> str:
    """Derive the identity scope from the provider configuration and binding."""
    if binding.channel == "wechat_kf":
        corp_id = str(config.get("corp_id") or "").strip()
        open_kfid = str(config.get("open_kfid") or "").strip()
        if corp_id and open_kfid:
            return f"{corp_id}:{open_kfid}"
        return corp_id or binding.id
    if binding.channel != "wecom":
        if binding.channel == "dingtalk":
            return str(config.get("provider_tenant_key") or "").strip() or binding.id
        return ""
    return str(config.get("corp_id") or config.get("bot_id") or "").strip() or binding.id


def external_account_scope(db: Session, binding: ChannelBinding) -> str:
    """Resolve the current account scope for an active binding."""
    if binding.identity_scope_key is not None:
        return binding.identity_scope_key
    return scope_from_config(dict(binding.config_json or {}), binding)


def external_account_key(channel: str, config: dict) -> str | None:
    """Return a stable account key for the provider bot."""
    if channel == "wecom":
        corp_id = str(config.get("corp_id") or "").strip()
        bot_id = str(config.get("bot_id") or "").strip()
        if corp_id and bot_id:
            return f"wecom:corp:{len(corp_id)}:{corp_id}:bot:{len(bot_id)}:{bot_id}"
        # Only legacy WeCom bindings can lack a corp_id.
        return f"wecom:bot:{bot_id}" if bot_id else None
    if channel == "wechat":
        bot_id = str(config.get("ilink_bot_id") or "").strip()
        return f"wechat:ilink_bot:{bot_id}" if bot_id else None
    if channel == "wechat_kf":
        corp_id = str(config.get("corp_id") or "").strip()
        open_kfid = str(config.get("open_kfid") or "").strip()
        if corp_id and open_kfid:
            return (
                f"wechat_kf:corp:{len(corp_id)}:{corp_id}:"
                f"kf:{len(open_kfid)}:{open_kfid}"
            )
        return f"wechat_kf:corp:{len(corp_id)}:{corp_id}" if corp_id else None
    if channel == "feishu":
        app_id = str(config.get("app_id") or "").strip()
        return f"feishu:app:{len(app_id)}:{app_id}" if app_id else None
    if channel == "dingtalk":
        client_id = str(config.get("client_id") or "").strip()
        return f"dingtalk:app:{len(client_id)}:{client_id}" if client_id else None
    return None


def legacy_external_account_keys(channel: str, config: dict) -> set[str]:
    if channel != "wecom":
        return set()
    bot_id = str(config.get("bot_id") or "").strip()
    return {f"wecom:bot:{bot_id}"} if bot_id else set()


def p2p_external_conv_id(channel: str, account_scope: str, from_user_id: str) -> str:
    if account_scope:
        return f"{channel}_{account_scope}_p2p_{from_user_id}"
    return f"{channel}_p2p_{from_user_id}"


def _id_suffix(external_id: str, length: int) -> str:
    """Take the last characters of an external ID, excluding its domain."""
    body = external_id.split("@", 1)[0]
    return body[-length:] if len(body) > length else body


def external_identity_for_message(
    channel: str,
    *,
    is_group: bool,
    conv_key: str,
    from_user_id: str,
    account_scope: str = "",
) -> tuple[str, str]:
    """Return the group or direct identity and a display name for newly created accounts."""
    label = channel_label(channel)
    if is_group:
        # Account scope is part of the unique key. Keep the provider group ID independent.
        return f"group:{conv_key}", f"{label} group chat {_id_suffix(conv_key, 4)}"
    return from_user_id, f"{label} user {_id_suffix(from_user_id, 8)}"


def channel_username(
    tenant_id: str,
    channel: str,
    external_id: str,
    account_scope: str = "",
) -> str:
    """Build a readable username with a stable hash of the full identity, up to 64 characters."""
    cleaned = _USERNAME_UNSAFE.sub("_", external_id)
    if account_scope:
        scope = _USERNAME_UNSAFE.sub("_", account_scope)[:24]
        readable = f"{channel}_{scope}_{cleaned}"
    else:
        readable = f"{channel}_{cleaned}"
    digest = hashlib.sha256(
        f"{tenant_id}:{channel}:{account_scope}:{external_id}".encode("utf-8")
    ).hexdigest()[:8]
    if len(readable) > 53:
        readable = readable[:53]
    return f"{readable}..{digest}"


def find_channel_identity(
    db: Session,
    tenant_id: str,
    channel: str,
    external_id: str,
    account_scope: str = "",
) -> ChannelIdentity | None:
    return db.exec(
        select(ChannelIdentity).where(
            ChannelIdentity.tenant_id == tenant_id,
            ChannelIdentity.channel == channel,
            ChannelIdentity.external_account_scope == account_scope,
            ChannelIdentity.external_user_id == external_id,
        )
    ).first()


def _is_placeholder_display_name(display_name: str, channel: str) -> bool:
    """Recognize the placeholder display name of an automatically provisioned account."""
    label = channel_label(channel)
    return display_name.startswith(f"{label} user ") or display_name.startswith(f"{label} group chat ")


def resolve_or_provision_user(
    db: Session,
    tenant_id: str,
    channel: str,
    external_id: str,
    display_name: str | None = None,
    account_scope: str = "",
    *,
    name_resolver: Callable[[str], str | None] | None = None,
) -> User:
    """Resolve an identity within the tenant, channel and account scope, provisioning it if absent."""
    identity = find_channel_identity(db, tenant_id, channel, external_id, account_scope)
    if not identity and external_id.startswith("group:"):
        # Accept legacy group IDs that included the account scope.
        conv_key = external_id.removeprefix("group:")
        legacy_id = f"group_{account_scope}_{conv_key}" if account_scope else f"group_{conv_key}"
        legacy = find_channel_identity(db, tenant_id, channel, legacy_id, account_scope)
        if legacy:
            legacy.external_user_id = external_id
            legacy.updated_at = utc_now()
            db.add(legacy)
            db.flush()
            identity = legacy
    if identity:
        user = db.get(User, identity.staffdeck_user_id)
        if user and user.tenant_id == tenant_id:
            # Replace the generated placeholder when the provider supplies a real name.
            if (
                name_resolver
                and not external_id.startswith("group:")
                and _is_placeholder_display_name(user.display_name or "", channel)
            ):
                real_name = name_resolver(external_id)
                if real_name:
                    user.display_name = real_name
                    identity.display_name = real_name
                    db.add(user)
                    db.add(identity)
                    db.flush()
            return user
        # Invalid or cross-tenant mappings must not retain the unique identity key.
        db.delete(identity)
        db.flush()

    resolved_name = None
    if name_resolver and not external_id.startswith("group:"):
        resolved_name = name_resolver(external_id)
    final_display = (resolved_name or display_name or "").strip() or None

    username = channel_username(tenant_id, channel, external_id, account_scope)
    user = User(
        tenant_id=tenant_id,
        username=username,
        display_name=final_display or username,
        role="member",
        source=channel,
        password_hash=hash_password(secrets.token_urlsafe(24)),
    )
    db.add(user)
    db.add(
        ChannelIdentity(
            tenant_id=tenant_id,
            channel=channel,
            external_account_scope=account_scope,
            external_user_id=external_id,
            staffdeck_user_id=user.id,
            display_name=user.display_name,
        )
    )
    try:
        db.flush()
    except IntegrityError:
        # A concurrent registration won the race. Reload the committed mapping.
        db.rollback()
        identity = find_channel_identity(db, tenant_id, channel, external_id, account_scope)
        if identity:
            user = db.get(User, identity.staffdeck_user_id)
            if user and user.tenant_id == tenant_id:
                return user
            db.delete(identity)
            db.flush()
        user = db.exec(
            select(User).where(User.tenant_id == tenant_id, User.username == username)
        ).first()
        if user:
            db.add(
                ChannelIdentity(
                    tenant_id=tenant_id,
                    channel=channel,
                    external_account_scope=account_scope,
                    external_user_id=external_id,
                    staffdeck_user_id=user.id,
                    display_name=user.display_name,
                )
            )
            db.flush()
            return user
        raise
    return user


def unbind_external_identity(
    db: Session,
    tenant_id: str,
    channel: str,
    external_id: str,
    account_scope: str = "",
) -> User | None:
    """Restore the generated account for a direct identity and return the previously linked user."""
    identity = find_channel_identity(db, tenant_id, channel, external_id, account_scope)
    current = db.get(User, identity.staffdeck_user_id) if identity else None
    if not identity or not current or not is_internal_actor(current):
        return None

    lazy_username = channel_username(tenant_id, channel, external_id, account_scope)
    lazy = db.exec(
        select(User).where(User.tenant_id == tenant_id, User.username == lazy_username)
    ).first()
    if not lazy:
        _, lazy_display = external_identity_for_message(
            channel,
            is_group=False,
            conv_key="",
            from_user_id=external_id,
        )
        lazy = User(
            tenant_id=tenant_id,
            username=lazy_username,
            display_name=lazy_display,
            role="member",
            source=channel,
            password_hash=hash_password(secrets.token_urlsafe(24)),
        )
        db.add(lazy)
        db.flush()
    identity.staffdeck_user_id = lazy.id
    # Clear the former account name from the channel profile.
    identity.display_name = lazy.display_name or lazy.username
    identity.updated_at = utc_now()
    db.add(identity)

    external_conv_id = p2p_external_conv_id(channel, account_scope, external_id)
    sessions = db.exec(
        select(ChatSession).where(
            ChatSession.user_id == current.id,
            ChatSession.channel == channel,
            ChatSession.external_conv_id == external_conv_id,
        )
    ).all()
    session_ids: set[str] = set()
    for row in sessions:
        row.user_id = lazy.id
        db.add(row)
        session_ids.add(row.id)
    if session_ids:
        memories = db.exec(
            select(MemoryRecord).where(
                MemoryRecord.user_id == current.id,
                MemoryRecord.session_id.in_(session_ids),
            )
        ).all()
        for row in memories:
            row.user_id = lazy.id
            row.username = lazy.username
            db.add(row)
    return current


def migrate_scope_for_binding(
    db: Session,
    binding: ChannelBinding,
    old_scope: str,
    new_scope: str,
) -> dict[str, int]:
    """Backfill WeCom corp_id for one binding. Reject conflicting identity mappings rather than merging users or memories."""
    stats = {"identities": 0, "identities_conflicted": 0, "sessions": 0, "conv_states": 0}
    if old_scope == new_scope or binding.channel != "wecom":
        return stats
    config = dict(binding.config_json or {})
    derived_scopes = {binding.id, str(config.get("bot_id") or "").strip()} - {""}
    corp_id = str(config.get("corp_id") or "").strip()
    if not (old_scope in derived_scopes and corp_id and new_scope == corp_id):
        logger.warning(
            "Rejected cross-organization scope migration; only initial bot to corp_id migration is allowed: old=%s new=%s binding=%s",
            old_scope,
            new_scope,
            binding.id,
        )
        return stats

    identities = db.exec(
        select(ChannelIdentity).where(
            ChannelIdentity.tenant_id == binding.tenant_id,
            ChannelIdentity.channel == binding.channel,
            ChannelIdentity.external_account_scope == old_scope,
        )
    ).all()
    migration_rows: list[tuple[ChannelIdentity, str, ChannelIdentity | None]] = []
    for row in identities:
        new_external_id = row.external_user_id
        legacy_group_prefix = f"group_{old_scope}_"
        if new_external_id.startswith(legacy_group_prefix):
            new_external_id = f"group:{new_external_id.removeprefix(legacy_group_prefix)}"
        conflict = find_channel_identity(
            db, binding.tenant_id, binding.channel, new_external_id, new_scope
        )
        if conflict and conflict.id != row.id and conflict.staffdeck_user_id != row.staffdeck_user_id:
            raise IdentityScopeConflict(
                "This channel identity is already linked to another StaffDeck user in the target organization: "
                f"external_user_id={new_external_id}"
            )
        migration_rows.append((row, new_external_id, conflict))

    for row, new_external_id, conflict in migration_rows:
        if conflict and conflict.id != row.id:
            stats["identities_conflicted"] += 1
            db.delete(row)
            continue
        row.external_account_scope = new_scope
        row.external_user_id = new_external_id
        row.updated_at = utc_now()
        db.add(row)
        stats["identities"] += 1

    for kind in ("p2p", "group"):
        old_prefix = f"{binding.channel}_{old_scope}_{kind}_"
        new_prefix = f"{binding.channel}_{new_scope}_{kind}_"
        sessions = db.exec(
            select(ChatSession).where(
                ChatSession.tenant_id == binding.tenant_id,
                ChatSession.channel == binding.channel,
                ChatSession.channel_binding_id == binding.id,
                ChatSession.external_conv_id.like(f"{old_prefix}%"),
            )
        ).all()
        for row in sessions:
            row.external_conv_id = new_prefix + row.external_conv_id[len(old_prefix):]
            db.add(row)
            stats["sessions"] += 1
        states = db.exec(
            select(ChannelConvState).where(
                ChannelConvState.tenant_id == binding.tenant_id,
                ChannelConvState.binding_id == binding.id,
                ChannelConvState.external_conv_id.like(f"{old_prefix}%"),
            )
        ).all()
        for row in states:
            row.external_conv_id = new_prefix + row.external_conv_id[len(old_prefix):]
            row.updated_at = utc_now()
            db.add(row)
            stats["conv_states"] += 1

    return stats
