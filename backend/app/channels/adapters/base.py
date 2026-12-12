from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from app.db.models import ChannelBinding

CHANNEL_TEXT_LIMIT = 2000


def stream_download_with_limit(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    max_bytes: int = 0,
) -> tuple[int, bytes]:
    """Enforce the download size limit on the advertised length and actual streamed bytes."""
    kwargs: dict[str, Any] = {}
    if headers:
        kwargs["headers"] = headers
    if params:
        kwargs["params"] = params
    if json_body is not None:
        kwargs["json"] = json_body
    with client.stream(method, url, **kwargs) as response:
        if response.status_code >= 400:
            return response.status_code, response.read()
        if max_bytes > 0:
            content_length = response.headers.get("content-length")
            if content_length and int(content_length) > max_bytes:
                raise ValueError(f"Download exceeds the limit of {max_bytes} bytes (Content-Length={content_length})")
        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_bytes():
            total += len(chunk)
            if max_bytes > 0 and total > max_bytes:
                raise ValueError(f"Download exceeds the limit of {max_bytes} bytes (Read {total})")
            chunks.append(chunk)
        return response.status_code, b"".join(chunks)


@dataclass
class ChannelInboundAttachment:
    """Keep provider attachment references in memory for the lifetime of the inbound message."""

    media_id: str
    kind: str  # "image" | "file"
    filename: str = ""
    content_type: str = ""
    size: int = 0
    download_params: dict[str, Any] = field(default_factory=dict)


@dataclass
class ChannelInbound:
    """Normalize an incoming message from a channel-specific event."""

    channel: str
    event_id: str
    from_user_id: str
    to_user_id: str
    session_id: str
    group_id: str
    # WeChat uses a context token. Other channels can use a conversation or user ID.
    context_token: str
    text: str
    is_group: bool
    raw: dict[str, Any]
    # The intake worker falls back to the end of the sender ID if no name is available.
    sender_name: str = ""
    # Intake recalculates the account scope from current settings.
    account_scope: str = ""
    # Feishu replies use the source message ID to identify the handoff notification.
    parent_id: str = ""
    # The attachment bridge downloads referenced images and files during intake.
    attachments: list[ChannelInboundAttachment] = field(default_factory=list)

    @property
    def conv_key(self) -> str:
        return self.group_id or self.session_id

    @property
    def external_conv_id(self) -> str:
        if self.is_group:
            if self.account_scope:
                return f"{self.channel}_{self.account_scope}_group_{self.conv_key}"
            return f"{self.channel}_group_{self.conv_key}"
        if self.account_scope:
            return f"{self.channel}_{self.account_scope}_p2p_{self.from_user_id}"
        return f"{self.channel}_p2p_{self.from_user_id}"


class ChannelAdapter(Protocol):
    """Normalize and send messages, manage ingress and optionally support typing indicators."""

    def normalize(self, raw: dict[str, Any]) -> ChannelInbound | None: ...

    def send(
        self,
        binding: ChannelBinding,
        target: dict[str, Any],
        text: str,
        *,
        idempotency_key: str | None = None,
    ) -> str | None: ...
    # Return the provider message ID when available.

    def start_ingress(self, binding_id: str) -> None: ...

    def stop_ingress(self, binding_id: str) -> None: ...

    def pause_binding(self, binding_id: str) -> None: ...

    def resume_binding(self, binding_id: str, *, start: bool = True) -> None: ...

    def wait_binding_stopped(self, binding_id: str, timeout_seconds: float = 5.0) -> bool: ...


class ManagedIngressLifecycle:
    """Reuse native managers behind the same lifecycle contract as third-party adapters."""

    def ingress_manager(self) -> Any:
        raise NotImplementedError

    def start_ingress(self, binding_id: str) -> None:
        self.ingress_manager().ensure_binding(binding_id)

    def stop_ingress(self, binding_id: str) -> None:
        self.ingress_manager().stop_binding(binding_id)

    def pause_binding(self, binding_id: str) -> None:
        self.ingress_manager().pause_binding(binding_id)

    def resume_binding(self, binding_id: str, *, start: bool = True) -> None:
        self.ingress_manager().resume_binding(binding_id, start=start)

    def wait_binding_stopped(self, binding_id: str, timeout_seconds: float = 5.0) -> bool:
        return self.ingress_manager().wait_binding_stopped(binding_id, timeout_seconds)


class ChannelReactionAdapter(Protocol):
    """Attach and remove progress reactions. Non-idempotent adapters must check for an existing reaction before retrying."""

    reaction_token: str
    reaction_attach_idempotent: bool

    def add_reaction(
        self,
        binding: ChannelBinding,
        target: dict[str, Any],
        token: str,
    ) -> str | None: ...

    def remove_reaction(
        self,
        binding: ChannelBinding,
        target: dict[str, Any],
        handle: str,
    ) -> None: ...


_adapters: dict[str, ChannelAdapter] = {}


def register_channel_adapter(channel: str, adapter: ChannelAdapter) -> None:
    _adapters[channel] = adapter


def get_builtin_channel_adapter(channel: str) -> ChannelAdapter:
    adapter = _adapters.get(channel)
    if adapter is None:
        raise ValueError(f"Unregistered channel adapter: {channel}")
    return adapter


def get_channel_adapter(channel: str) -> ChannelAdapter:
    from staffdeck_harness.contracts.manifest import SlotName
    from staffdeck_harness.modules.registry import peek_registry

    registry = peek_registry()
    if registry is None:
        return get_builtin_channel_adapter(channel)
    candidates = [item for item in registry.providers(SlotName.STAFF_CHANNEL)
                  if item.manifest.metadata.get("channel", item.manifest.module_id.removeprefix("channel.")) == channel
                  and callable(getattr(item.provider, "send", None))]
    if len(candidates) != 1:
        raise ValueError(f"Expected one active adapter for {channel}, found {len(candidates)}.")
    return candidates[0].provider


def channel_reaction_token(channel: str) -> str | None:
    """Return the adapter's progress reaction token, or None if reactions are unsupported."""
    try:
        adapter = get_channel_adapter(channel)
    except ValueError:
        return None
    if not callable(getattr(adapter, "add_reaction", None)) or not callable(
        getattr(adapter, "remove_reaction", None)
    ):
        return None
    token = str(getattr(adapter, "reaction_token", "") or "").strip()
    return token or None


def builtin_channel_enabled(channel: str) -> bool:
    """Builtin pollers must not reconnect a channel whose adapter was disabled/replaced."""
    try:
        return get_channel_adapter(channel) is get_builtin_channel_adapter(channel)
    except ValueError:
        return False


def split_channel_text(text: str, limit: int = CHANNEL_TEXT_LIMIT) -> list[str]:
    """Split text at paragraphs, lines or spaces where possible, enforcing the channel length limit."""
    if not text:
        return []
    chunks: list[str] = []
    remaining = text
    while len(remaining) > limit:
        window = remaining[:limit]
        cut = -1
        for sep in ("\n\n", "\n", " "):
            cut = window.rfind(sep)
            if cut > 0:
                break
        if cut <= 0:
            chunks.append(remaining[:limit])
            remaining = remaining[limit:]
            continue
        chunk = remaining[:cut].rstrip()
        if chunk:
            chunks.append(chunk)
        remaining = remaining[cut:].lstrip("\n ")
    if remaining:
        chunks.append(remaining)
    return chunks
