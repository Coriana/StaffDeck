from __future__ import annotations

from typing import Optional

from pydantic import BaseModel
from sqlmodel import Session, select

from app.db.models import ChannelBinding, ChannelDelivery, Team, User


class ChannelBindingCreate(BaseModel):
    tenant_id: str
    # Bind a team or a set of employees, never both.
    agent_id: Optional[str] = None
    team_id: Optional[str] = None
    channel: str = "wechat"
    # The default name combines the channel name and a timestamp.
    name: Optional[str] = None


class ChannelBindingAgentRead(BaseModel):
    agent_id: str
    name: Optional[str] = None
    is_default: bool = False


class ChannelBindingAgentInput(BaseModel):
    agent_id: str
    is_default: bool = False


class WeChatKfAccountRead(BaseModel):
    open_kfid: str
    name: str = ""
    agent_id: str | None = None
    team_id: str | None = None
    status: str = "active"
    sync_cursor: str = ""
    last_error: str | None = None


class ChannelBindingAgentsUpdate(BaseModel):
    # Omit agents to keep current assignments. An empty list is invalid.
    agents: Optional[list[ChannelBindingAgentInput]] = None
    # Omit to keep the current automatic routing setting.
    auto_route: Optional[bool] = None
    # Use this reviewer when an SOP step does not name one. Explicit null clears the default.
    default_handoff_assignee_user_id: str | None = "unchanged"
    # Update the notification channel together with the reviewer. Omit to preserve it.
    default_handoff_assignee_channel: str | None = "unchanged"
    # Rename the binding by supplying a nonempty name.
    name: Optional[str] = None


class ChannelBindingRead(BaseModel):
    """Return binding metadata without credentials."""

    id: str
    tenant_id: str
    agent_id: str
    channel: str
    # Display the channel type if no name was set.
    name: Optional[str] = None
    # Team assignments and individual employee assignments are mutually exclusive.
    team_id: Optional[str] = None
    team_name: Optional[str] = None
    status: str
    connected: bool
    ilink_bot_id: Optional[str] = None
    baseurl: Optional[str] = None
    bot_id: Optional[str] = None
    corp_id: Optional[str] = None
    open_kfid: Optional[str] = None
    callback_ready: bool = False
    app_id: Optional[str] = None
    client_id: Optional[str] = None
    bot_open_id: Optional[str] = None
    bot_name: Optional[str] = None
    provider_tenant_key: Optional[str] = None
    config_revision: int = 0
    session_expired: bool = False
    bound_at: Optional[str] = None
    created_by_user_id: Optional[str] = None
    created_by_name: Optional[str] = None
    agents: list[ChannelBindingAgentRead] = []
    wechat_kf_accounts: list[WeChatKfAccountRead] = []
    auto_route: bool = True
    # Fallback reviewer for steps without an assignee.
    default_handoff_assignee_user_id: Optional[str] = None
    default_handoff_assignee_name: Optional[str] = None
    # None uses the default delivery route. The web option delivers to the inbox only.
    default_handoff_assignee_channel: Optional[str] = None
    identity_scope_key: Optional[str] = None
    # Management role for the current user, if any.
    my_role: Optional[str] = None
    created_at: str
    updated_at: str


class ChannelQRCodeRead(BaseModel):
    qrcode: str
    qrcode_img_content: Optional[str] = None


class ChannelQRCodeStatusRead(BaseModel):
    status: str
    binding: Optional[ChannelBindingRead] = None


class ChannelBindCodeRead(BaseModel):
    code: str
    expires_at: str


class ChannelIdentityBindCodeCreate(BaseModel):
    user_id: str


class ChannelBindingManagerCreate(BaseModel):
    user_id: str


class ChannelBindingManagerRead(BaseModel):
    user_id: str
    name: Optional[str] = None
    granted_at: str
    granted_by_user_id: Optional[str] = None
    granted_by_name: Optional[str] = None


class MyIdentityBindingRead(BaseModel):
    channel: str
    external_user_id: str
    display_name: Optional[str] = None
    bound_at: str
    # External account scope. WeChat uses an empty string.
    external_account_scope: str = ""


class WeComCredentialsRequest(BaseModel):
    tenant_id: str
    bot_id: str
    secret: str
    # WeCom user IDs are unique only within a corporation. Require the corporate ID at setup.
    corp_id: str


class WeChatKfCredentialsRequest(BaseModel):
    tenant_id: str
    corp_id: str
    secret: str
    callback_token: str = ""
    encoding_aes_key: str = ""


class WeChatKfCallbackConfigRequest(BaseModel):
    tenant_id: str
    corp_id: str


class WeChatKfAccountCreateRequest(BaseModel):
    tenant_id: str
    name: str
    media_id: str


class WeChatKfAccountSelectRequest(BaseModel):
    tenant_id: str
    open_kfid: str


class WeChatKfAccountUpdateRequest(BaseModel):
    tenant_id: str
    open_kfid: str
    name: str
    media_id: str | None = None


class FeishuCredentialsRequest(BaseModel):
    tenant_id: str
    app_id: str
    app_secret: str


class DingTalkCredentialsRequest(BaseModel):
    tenant_id: str
    client_id: str
    client_secret: str


class ChannelCredentialFieldRead(BaseModel):
    key: str
    label: str
    placeholder: Optional[str] = None
    secret: bool = False
    optional: bool = False


class ChannelMetaRead(BaseModel):
    channel: str
    name: str
    setup: str
    credential_fields: list[ChannelCredentialFieldRead] = []
    capabilities: list[str] = []


class ChannelDeliveryRead(BaseModel):
    id: str
    binding_id: str
    session_id: str
    message_id: Optional[str] = None
    kind: str
    text: str
    status: str
    attempts: int
    last_error: Optional[str] = None
    delivered_at: Optional[str] = None
    created_at: str


class ChannelConversationRead(BaseModel):
    session_id: str
    external_conv_id: Optional[str] = None
    display_name: Optional[str] = None
    is_group: bool = False
    agent_id: Optional[str] = None
    agent_name: Optional[str] = None
    message_count: int = 0
    last_message_preview: Optional[str] = None
    updated_at: str


class ChannelConversationAttachmentRead(BaseModel):
    """List public attachment details without inline data, sandbox paths or file contents."""

    id: str
    filename: str
    content_type: str
    size: int
    kind: str


class ChannelConversationMessageRead(BaseModel):
    id: str
    role: str
    content: str
    created_at: str
    attachments: list[ChannelConversationAttachmentRead] | None = None


class ChannelConversationPage(BaseModel):
    items: list[ChannelConversationRead]
    total: int
    offset: int
    limit: int


class ChannelDeliveryPage(BaseModel):
    items: list[ChannelDeliveryRead]
    total: int
    offset: int
    limit: int


class ChannelDeliveryDay(BaseModel):
    date: str
    count: int
    items: list[ChannelDeliveryRead]


class ChannelDeliveryDayPage(BaseModel):
    days: list[ChannelDeliveryDay]
    total_days: int
    offset: int
    limit: int


def channel_binding_agents_read(db: Session, binding: ChannelBinding) -> list[ChannelBindingAgentRead]:
    """List the assigned employees, including the legacy default when necessary."""
    from app.channels.service_routing import agent_names, mounted_agents

    mounts = mounted_agents(db, binding)
    names = agent_names(db, binding.tenant_id, [mount.agent_id for mount in mounts])
    return [
        ChannelBindingAgentRead(
            agent_id=mount.agent_id,
            name=names.get(mount.agent_id),
            is_default=mount.is_default,
        )
        for mount in mounts
    ]


def channel_binding_creator_name(db: Session, binding: ChannelBinding) -> Optional[str]:
    """Return the binding creator's display name when available."""
    if not binding.created_by_user_id:
        return None
    from staffdeck_harness.runtime.identity_directory import user_names
    return user_names(db, binding.tenant_id, [binding.created_by_user_id]).get(binding.created_by_user_id)


def _default_handoff_assignee_name(db: Session, binding: ChannelBinding) -> Optional[str]:
    """Return the display name of the default reviewer when configured."""
    config = binding.config_json if isinstance(binding.config_json, dict) else {}
    user_id = str(config.get("default_handoff_assignee_user_id") or "").strip() or None
    if not user_id:
        return None
    from staffdeck_harness.runtime.identity_directory import user_names
    return user_names(db, binding.tenant_id, [user_id]).get(user_id)


def channel_binding_my_role(
    db: Session, binding: ChannelBinding, current_user: Optional[User]
) -> Optional[str]:
    """Return the current user's management role, or None if they have no grant."""
    if current_user is None:
        return None
    from app.db.models import ChannelBindingManager
    from app.security.permissions import is_admin_user

    if is_admin_user(current_user):
        return "admin"
    if binding.created_by_user_id == current_user.id:
        return "owner"
    row = db.exec(
        select(ChannelBindingManager).where(
            ChannelBindingManager.binding_id == binding.id,
            ChannelBindingManager.user_id == current_user.id,
            ChannelBindingManager.revoked_at.is_(None),
        )
    ).first()
    return "collaborator" if row else None


def channel_binding_read(
    db: Session, binding: ChannelBinding, current_user: Optional[User] = None
) -> ChannelBindingRead:
    config = dict(binding.config_json or {})
    bound_at = config.get("bound_at")
    team_name: Optional[str] = None
    if binding.team_id:
        team = db.get(Team, binding.team_id)
        team_name = team.name if team else None
    wechat_kf_accounts: list[WeChatKfAccountRead] = []
    if binding.channel == "wechat_kf":
        from app.db.models import WeChatKfAccount

        wechat_kf_accounts = [
            WeChatKfAccountRead(
                open_kfid=row.open_kfid,
                name=row.name,
                agent_id=binding.agent_id if not binding.team_id else None,
                team_id=binding.team_id,
                status=row.status,
                sync_cursor=row.sync_cursor,
                last_error=row.last_error,
            )
            for row in db.exec(
                select(WeChatKfAccount).where(WeChatKfAccount.binding_id == binding.id)
            ).all()
        ]
    identity_scope_key = binding.identity_scope_key
    if not identity_scope_key and binding.channel == "feishu":
        app_id = str(config.get("app_id") or "").strip()
        tenant_key = str(binding.provider_tenant_key or "").strip()
        if app_id and tenant_key:
            from app.channels.service_feishu_inbox import feishu_identity_scope

            identity_scope_key = feishu_identity_scope(app_id, tenant_key)
    return ChannelBindingRead(
        id=binding.id,
        tenant_id=binding.tenant_id,
        agent_id=binding.agent_id,
        channel=binding.channel,
        name=binding.name,
        team_id=binding.team_id,
        team_name=team_name,
        status=binding.status,
        connected=binding.connected,
        ilink_bot_id=config.get("ilink_bot_id"),
        baseurl=config.get("baseurl"),
        bot_id=config.get("bot_id"),
        corp_id=config.get("corp_id"),
        open_kfid=config.get("open_kfid"),
        callback_ready=bool(config.get("callback_ready")),
        app_id=config.get("app_id"),
        client_id=config.get("client_id"),
        bot_open_id=config.get("bot_open_id"),
        bot_name=config.get("bot_name"),
        provider_tenant_key=binding.provider_tenant_key,
        config_revision=binding.config_revision,
        session_expired=bool(config.get("session_expired")),
        bound_at=str(bound_at) if bound_at else None,
        created_by_user_id=binding.created_by_user_id,
        created_by_name=channel_binding_creator_name(db, binding),
        agents=channel_binding_agents_read(db, binding),
        wechat_kf_accounts=wechat_kf_accounts,
        auto_route=(binding.config_json or {}).get("auto_route") is not False,
        default_handoff_assignee_user_id=(binding.config_json or {}).get(
            "default_handoff_assignee_user_id"
        ),
        default_handoff_assignee_name=_default_handoff_assignee_name(db, binding),
        default_handoff_assignee_channel=(
            (binding.config_json or {}).get("default_handoff_assignee_channel")
            if (binding.config_json or {}).get("default_handoff_assignee_user_id")
            else None
        ),
        identity_scope_key=identity_scope_key,
        my_role=channel_binding_my_role(db, binding, current_user),
        created_at=binding.created_at.isoformat(),
        updated_at=binding.updated_at.isoformat(),
    )


def channel_delivery_read(delivery: ChannelDelivery) -> ChannelDeliveryRead:
    return ChannelDeliveryRead(
        id=delivery.id,
        binding_id=delivery.binding_id,
        session_id=delivery.session_id,
        message_id=delivery.message_id,
        kind=delivery.kind,
        text=delivery.text,
        status=delivery.status,
        attempts=delivery.attempts,
        last_error=delivery.last_error,
        delivered_at=delivery.delivered_at.isoformat() if delivery.delivered_at else None,
        created_at=delivery.created_at.isoformat(),
    )
