from __future__ import annotations

from app.channels.storage import channel_session

import logging
import threading
import asyncio
import json
import re
import time
from urllib.parse import quote_plus
from urllib.parse import urlparse
from datetime import UTC, datetime
from collections.abc import Callable
from typing import Any

import httpx
from sqlmodel import Session, select
from sqlalchemy import update

from app.channels.adapters.base import (
    ManagedIngressLifecycle,
    ChannelInbound,
    ChannelInboundAttachment,
    register_channel_adapter,
    split_channel_text,
    stream_download_with_limit,
)
from app.channels.crypto import decrypt_channel_secret
from app.channels.markdown_render import (
    ensure_code_fences,
    extract_dingtalk_title,
    has_markdown,
    split_markdown_by_lines,
)
from app.config import get_settings
from app.db import engine
from app.db.models import ChannelBinding

logger = logging.getLogger(__name__)

DINGTALK_API_BASE = "https://api.dingtalk.com/v1.0"
DINGTALK_OPEN_CONNECTION_API = f"{DINGTALK_API_BASE}/gateway/connections/open"
DINGTALK_ACCESS_TOKEN_API = f"{DINGTALK_API_BASE}/oauth2/accessToken"
DINGTALK_EMOTION_API = f"{DINGTALK_API_BASE}/robot/emotion"
DINGTALK_TEXT_LIMIT = 2000
DINGTALK_WEBHOOK_HOSTS = {"oapi.dingtalk.com", "api.dingtalk.com"}
TOKEN_REFRESH_SKEW_SECONDS = 300

# DingTalk uses a fixed thinking reaction. The identifiers come from observed bot behavior.
DINGTALK_ACK_EMOTION_NAME = "🤔 Thinking…"
DINGTALK_ACK_EMOTION_ID = "2659900"
DINGTALK_ACK_EMOTION_BACKGROUND_ID = "im_bg_1"
DINGTALK_ACK_EMOTION_TYPE = 2
# Reply and recall use the same parameters. A local sentinel replaces a remote reaction ID.
DINGTALK_REACTION_HANDLE = f"emotion:{DINGTALK_ACK_EMOTION_ID}"
_TRANSIENT_EMOTION_CODES = {"system.err", "system.error"}


class DingTalkSendError(RuntimeError):
    retryable = True


class DingTalkPermanentError(DingTalkSendError):
    retryable = False


class DingTalkTransientError(DingTalkSendError):
    retryable = True


class DingTalkTokenProvider:
    """Cache access tokens by binding. Session webhooks use their own authentication."""

    def __init__(self, *, client_factory: Callable[[], httpx.Client] | None = None):
        self._client_factory = client_factory or (lambda: httpx.Client(timeout=10.0))
        self._cache: dict[tuple[str, str, int], tuple[str, float]] = {}
        self._lock = threading.Lock()
        self._key_locks: dict[tuple[str, str, int], threading.Lock] = {}

    @staticmethod
    def _key(binding: ChannelBinding) -> tuple[str, str, int]:
        return (
            str(binding.external_account_key or ""),
            str(binding.provider_tenant_key or ""),
            binding.config_revision,
        )

    def invalidate(self, binding: ChannelBinding, *, expected_token: str | None = None) -> bool:
        with self._lock:
            key = self._key(binding)
            cached = self._cache.get(key)
            if expected_token is not None and cached and cached[0] != expected_token:
                return False
            self._cache.pop(key, None)
            return True

    def get(self, binding: ChannelBinding, *, force_refresh: bool = False) -> str:
        key = self._key(binding)
        with self._lock:
            cached = self._cache.get(key)
            if cached and not force_refresh and cached[1] > time.monotonic():
                return cached[0]
            observed_token = cached[0] if cached else None
            key_lock = self._key_locks.setdefault(key, threading.Lock())
        with key_lock:
            with self._lock:
                cached = self._cache.get(key)
                # Coalesce concurrent refresh requests for this binding.
                if cached and cached[1] > time.monotonic() and (
                    not force_refresh or cached[0] != observed_token
                ):
                    return cached[0]
            client_id, client_secret = _credential(binding)
            try:
                with self._client_factory() as client:
                    response = client.post(
                        DINGTALK_ACCESS_TOKEN_API,
                        json={"appKey": client_id, "appSecret": client_secret},
                    )
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                raise DingTalkTransientError("DingTalk token request temporarily failed.") from exc
            try:
                data = response.json()
            except ValueError as exc:
                raise DingTalkTransientError("DingTalk token endpoint returned an invalid response.") from exc
            if response.status_code == 429 or response.status_code >= 500:
                raise DingTalkTransientError("DingTalk token service is temporarily unavailable.")
            if response.status_code >= 400:
                raise DingTalkPermanentError("DingTalk application credentials are invalid or access was denied.")
            token = str(data.get("accessToken") or "").strip()
            expires_in = int(data.get("expireIn") or 0)
            if not token or expires_in <= 0:
                raise DingTalkTransientError("DingTalk token response is missing required fields.")
            valid_for = max(1, expires_in - TOKEN_REFRESH_SKEW_SECONDS)
            with self._lock:
                self._cache[key] = (token, time.monotonic() + valid_for)
            return token


def _text_value(raw: dict[str, Any]) -> str:
    value = raw.get("text")
    if isinstance(value, dict):
        value = value.get("content")
    return str(value or "").strip()


def _richtext_text(raw: dict[str, Any]) -> str:
    """Collect text spans in content.richText."""
    content = raw.get("content") or {}
    if not isinstance(content, dict):
        return ""
    rich_text = content.get("richText") or content.get("rich_text") or []
    if not isinstance(rich_text, list):
        return ""
    parts: list[str] = []
    for item in rich_text:
        if not isinstance(item, dict):
            continue
        if str(item.get("type") or "").strip().lower() == "text":
            parts.append(str(item.get("text") or ""))
    return "".join(parts).strip()


def _strip_bot_mention(text: str, raw: dict[str, Any], *, is_group: bool) -> str:
    """DingTalk may include the @ token in text.content as well as atUsers."""
    if not is_group or raw.get("isInAtList") is not True:
        return text
    # Stream payloads do not consistently include the display name in atUsers;
    # the first @ token is the bot mention for a message accepted by isInAtList.
    return re.sub(r"^\s*@[^\s]+\s*", "", text, count=1).strip()


def _extract_dingtalk_attachments(
    raw: dict[str, Any],
    msgtype: str,
) -> list[ChannelInboundAttachment]:
    """Extract image and file download codes, including those embedded in rich messages."""
    attachments: list[ChannelInboundAttachment] = []
    content = raw.get("content") or {}
    if not isinstance(content, dict):
        content = {}
    if msgtype == "picture":
        download_code = str(content.get("downloadCode") or "").strip()
        if download_code:
            attachments.append(
                ChannelInboundAttachment(
                    media_id=download_code,
                    kind="image",
                    filename=download_code[:12],
                    content_type="",
                    download_params={"download_code": download_code, "type": "picture"},
                )
            )
    elif msgtype == "file":
        download_code = str(content.get("downloadCode") or "").strip()
        file_name = str(content.get("fileName") or "").strip()
        if download_code:
            attachments.append(
                ChannelInboundAttachment(
                    media_id=download_code,
                    kind="file",
                    filename=file_name or download_code[:12],
                    content_type="",
                    download_params={"download_code": download_code, "type": "file"},
                )
            )
    elif msgtype in {"richtext", "rich_text"}:
        rich_text = content.get("richText") or content.get("rich_text") or []
        if isinstance(rich_text, list):
            for item in rich_text:
                if not isinstance(item, dict):
                    continue
                if str(item.get("type") or "").strip().lower() != "picture":
                    continue
                download_code = str(item.get("downloadCode") or "").strip()
                if download_code:
                    attachments.append(
                        ChannelInboundAttachment(
                            media_id=download_code,
                            kind="image",
                            filename=download_code[:12],
                            content_type="",
                            download_params={"download_code": download_code, "type": "picture"},
                        )
                    )
    return attachments


def normalize_dingtalk_message(raw: dict[str, Any], *, account_scope: str = "") -> ChannelInbound | None:
    """Normalize a DingTalk Stream chatbot callback payload."""
    if not isinstance(raw, dict):
        return None
    msgtype = str(raw.get("msgtype") or "").strip().lower()
    if msgtype not in {"text", "picture", "file", "richtext", "rich_text"}:
        return None
    sender_id = str(raw.get("senderStaffId") or "").strip()
    if not sender_id:
        return None
    if sender_id == str(raw.get("chatbotUserId") or "").strip():
        return None
    message_id = str(raw.get("msgId") or "").strip()
    conversation_id = str(raw.get("conversationId") or "").strip()
    if not message_id or not conversation_id:
        return None

    attachments = _extract_dingtalk_attachments(raw, msgtype)

    text = ""
    if msgtype == "text":
        text = _text_value(raw)
    elif msgtype in {"richtext", "rich_text"}:
        text = _richtext_text(raw)
    if not text and not attachments:
        return None

    is_group = str(raw.get("conversationType") or "") == "2"
    if is_group and raw.get("isInAtList") is not True:
        return None
    if text:
        text = _strip_bot_mention(text, raw, is_group=is_group)
        if not text and not attachments:
            return None
    context_token = str(raw.get("sessionWebhook") or "").strip()
    if not context_token:
        return None
    return ChannelInbound(
        channel="dingtalk",
        event_id=message_id,
        from_user_id=sender_id,
        to_user_id=str(raw.get("chatbotUserId") or "").strip(),
        session_id=conversation_id,
        group_id=conversation_id if is_group else "",
        context_token=context_token,
        text=text,
        is_group=is_group,
        raw=raw,
        sender_name=str(raw.get("senderNick") or "").strip(),
        account_scope=account_scope.strip(),
        attachments=attachments,
    )


def validate_dingtalk_credentials(
    client_id: str,
    client_secret: str,
    *,
    client_factory: Callable[[], httpx.Client] | None = None,
) -> dict[str, str]:
    """Validate credentials by opening a Stream connection subscription."""
    client_id = client_id.strip()
    client_secret = client_secret.strip()
    if not client_id or not client_secret:
        raise DingTalkPermanentError("DingTalk requires a client ID and secret.")
    factory = client_factory or (lambda: httpx.Client(timeout=10.0))
    body = {
        "clientId": client_id,
        "clientSecret": client_secret,
        "subscriptions": [{"type": "CALLBACK", "topic": "/v1.0/im/bot/messages/get"}],
        "ua": "staffdeck",
    }
    try:
        with factory() as client:
            response = client.post(DINGTALK_OPEN_CONNECTION_API, json=body)
            data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise DingTalkTransientError("Could not verify DingTalk application credentials.") from exc
    if response.status_code == 429 or response.status_code >= 500:
        raise DingTalkTransientError("DingTalk is temporarily unavailable.")
    if response.status_code >= 400:
        raise DingTalkPermanentError("DingTalk application credentials are invalid or access was denied.")
    if not data.get("endpoint") or not data.get("ticket"):
        raise DingTalkPermanentError("DingTalk bot streaming is not enabled for these credentials.")
    return {"bot_name": "DingTalk bot"}


def _credential(binding: ChannelBinding) -> tuple[str, str]:
    config = dict(binding.config_json or {})
    client_id = str(config.get("client_id") or "").strip()
    secret = decrypt_channel_secret(binding.credentials_enc or "") if binding.credentials_enc else ""
    if not client_id or not secret:
        raise DingTalkPermanentError("DingTalk binding has no application credentials.")
    return client_id, secret


def validate_dingtalk_webhook(url: str) -> bool:
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    return parsed.scheme == "https" and parsed.hostname in DINGTALK_WEBHOOK_HOSTS


def _emotion_body(
    robot_code: str,
    message_id: str,
    conversation_id: str,
    emotion_name: str,
) -> dict[str, Any]:
    return {
        "robotCode": robot_code,
        "openMsgId": message_id,
        "openConversationId": conversation_id,
        "emotionType": DINGTALK_ACK_EMOTION_TYPE,
        "emotionName": emotion_name,
        "textEmotion": {
            "emotionId": DINGTALK_ACK_EMOTION_ID,
            "emotionName": emotion_name,
            "text": emotion_name,
            "backgroundId": DINGTALK_ACK_EMOTION_BACKGROUND_ID,
        },
    }


class DingTalkAdapter(ManagedIngressLifecycle):
    # DingTalk has no reaction lookup. Replay the same idempotent parameters after a crash.
    reaction_attach_idempotent = True
    reaction_token = DINGTALK_ACK_EMOTION_NAME

    def __init__(
        self,
        *,
        client_factory: Callable[[], httpx.Client] | None = None,
        token_provider: DingTalkTokenProvider | None = None,
    ):
        self._client_factory = client_factory or (lambda: httpx.Client(timeout=15.0))
        self._tokens = token_provider or DingTalkTokenProvider(client_factory=self._client_factory)

    def normalize(self, raw: dict[str, Any]) -> ChannelInbound | None:
        return normalize_dingtalk_message(raw)

    def _emotion_request(
        self,
        binding: ChannelBinding,
        endpoint: str,
        target: dict[str, Any],
        emotion_name: str,
    ) -> None:
        # Use the configured client ID as robotCode, never a value from the message.
        robot_code, _ = _credential(binding)
        message_id = str(target.get("message_id") or "").strip()
        conversation_id = str(target.get("conversation_id") or "").strip()
        emotion_name = str(emotion_name or "").strip() or DINGTALK_ACK_EMOTION_NAME
        if not message_id or not conversation_id:
            raise DingTalkPermanentError("DingTalk reactions require both message and conversation IDs.")
        body = _emotion_body(robot_code, message_id, conversation_id, emotion_name)
        url = f"{DINGTALK_EMOTION_API}/{endpoint}"
        force_refresh = False
        for attempt in range(2):
            token = self._tokens.get(binding, force_refresh=force_refresh)
            force_refresh = False
            try:
                with self._client_factory() as client:
                    response = client.post(
                        url,
                        json=body,
                        headers={
                            "x-acs-dingtalk-access-token": token,
                            "Content-Type": "application/json",
                        },
                    )
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                raise DingTalkTransientError("DingTalk reaction failed temporarily.") from exc
            if response.status_code == 401 and attempt == 0:
                force_refresh = self._tokens.invalidate(binding, expected_token=token)
                continue
            if response.status_code == 429 or response.status_code >= 500:
                raise DingTalkTransientError("DingTalk reactions are temporarily unavailable.")
            if response.status_code == 403:
                raise DingTalkPermanentError("This DingTalk application lacks permission to send bot reactions.")
            if response.status_code >= 400:
                try:
                    code = str((response.json() or {}).get("code") or "").strip().lower()
                except ValueError:
                    code = ""
                if code in _TRANSIENT_EMOTION_CODES:
                    raise DingTalkTransientError("DingTalk reactions are temporarily unavailable.")
                raise DingTalkPermanentError(
                    f"DingTalk rejected the reaction. HTTP {response.status_code} code={code or '-'}"
                )
            return
        raise DingTalkPermanentError("DingTalk reaction failed after refreshing the token.")

    def add_reaction(
        self,
        binding: ChannelBinding,
        target: dict[str, Any],
        emotion_name: str = DINGTALK_ACK_EMOTION_NAME,
    ) -> str:
        self._emotion_request(binding, "reply", target, emotion_name)
        return DINGTALK_REACTION_HANDLE

    def remove_reaction(
        self,
        binding: ChannelBinding,
        target: dict[str, Any],
        handle: str = "",
    ) -> None:
        # The handle is local. Recall uses the same parameters as the original reaction.
        self._emotion_request(
            binding,
            "recall",
            target,
            str(target.get("reaction_token") or "") or DINGTALK_ACK_EMOTION_NAME,
        )

    def download_media(
        self,
        binding: ChannelBinding,
        attachment: ChannelInboundAttachment,
        *,
        max_bytes: int = 0,
    ) -> bytes:
        """Exchange the download code for a URL, then download the attachment from that URL."""
        download_code = str(
            attachment.download_params.get("download_code") or attachment.media_id
        )
        if not download_code:
            raise DingTalkPermanentError("DingTalk attachment is missing downloadCode.")
        robot_code, _ = _credential(binding)  # robotCode = client_id

        url = f"{DINGTALK_API_BASE}/robot/messageFiles/download"
        force_refresh = False
        download_url: str = ""
        for attempt in range(2):
            token = self._tokens.get(binding, force_refresh=force_refresh)
            force_refresh = False
            try:
                with self._client_factory() as client:
                    response = client.post(
                        url,
                        json={"downloadCode": download_code, "robotCode": robot_code},
                        headers={
                            "x-acs-dingtalk-access-token": token,
                            "Content-Type": "application/json",
                        },
                    )
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                raise DingTalkTransientError("DingTalk attachment download temporarily failed.") from exc
            if response.status_code == 401 and attempt == 0:
                force_refresh = self._tokens.invalidate(binding, expected_token=token)
                continue
            if response.status_code == 429 or response.status_code >= 500:
                raise DingTalkTransientError("DingTalk attachment service is temporarily unavailable.")
            if response.status_code >= 400:
                raise DingTalkPermanentError(f"DingTalk denied the attachment download. HTTP {response.status_code}")
            try:
                data = response.json()
            except ValueError as exc:
                raise DingTalkTransientError("Invalid DingTalk attachment download response.") from exc
            download_url = str(data.get("downloadUrl") or "").strip()
            if not download_url:
                raise DingTalkPermanentError("DingTalk did not return a downloadUrl.")
            break
        else:
            raise DingTalkPermanentError("DingTalk attachment download failed after refreshing the token.")

        # Keep the signed download URL intact. Passing params could re-encode the query string.
        try:
            with self._client_factory() as client:
                if max_bytes > 0:
                    status, data = stream_download_with_limit(
                        client, "GET", download_url,
                        max_bytes=max_bytes,
                    )
                    if status != 200:
                        raise DingTalkTransientError(f"DingTalk attachment download failed. HTTP {status}")
                    return data
                response = client.get(download_url, timeout=15.0)
        except ValueError:
            raise
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise DingTalkTransientError("DingTalk attachment download temporarily failed.") from exc
        if response.status_code != 200:
            raise DingTalkTransientError(f"DingTalk attachment download failed. HTTP {response.status_code}")
        return response.content

    def send(
        self,
        binding: ChannelBinding,
        target: dict[str, Any],
        text: str,
        *,
        idempotency_key: str | None = None,
    ) -> None:
        webhook = str(target.get("session_webhook") or target.get("context_token") or "").strip()
        if not webhook or not validate_dingtalk_webhook(webhook) or not text.strip():
            raise DingTalkPermanentError("Invalid DingTalk recipient or message text.")
        expires_ms = int(target.get("session_webhook_expired_time") or 0)
        if expires_ms and expires_ms <= int(datetime.now(tz=UTC).timestamp() * 1000):
            raise DingTalkPermanentError("The DingTalk session webhook has expired.")
        rich_enabled = bool(get_settings().channel_rich_render_enabled)
        use_rich = rich_enabled and has_markdown(text)
        if use_rich:
            chunks = split_markdown_by_lines(text, DINGTALK_TEXT_LIMIT)
            if not chunks:
                chunks = [text]
        else:
            chunks = split_channel_text(text, DINGTALK_TEXT_LIMIT)
        try:
            with self._client_factory() as client:
                for chunk in chunks:
                    if use_rich:
                        fenced = ensure_code_fences(chunk)
                        body = {
                            "msgtype": "markdown",
                            "markdown": {
                                "title": extract_dingtalk_title(fenced),
                                "text": fenced,
                            },
                        }
                    else:
                        body = {"msgtype": "text", "text": {"content": chunk}}
                    response = client.post(
                        webhook,
                        json=body,
                        headers={"Content-Type": "application/json"},
                    )
                    data = response.json()
                    if response.status_code == 429 or response.status_code >= 500:
                        raise DingTalkTransientError("DingTalk could not send the message. Try again later.")
                    if response.status_code >= 400 or int(data.get("errcode", 0) or 0) != 0:
                        raise DingTalkPermanentError("Failed to send the DingTalk message.")
        except DingTalkSendError:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            raise DingTalkTransientError("DingTalk could not send the message. Try again later.") from exc

    def ingress_manager(self):
        from app.channels import get_dingtalk_stream_manager

        return get_dingtalk_stream_manager()


class DingTalkStreamManager:
    """One SDK client per active binding, with durable staging in the callback."""

    def __init__(self, *, db_engine=None, client_factory=None):
        self._engine = db_engine or engine
        self._client_factory = client_factory or self._default_client_factory
        self._threads: dict[str, threading.Thread] = {}
        self._stops: dict[str, threading.Event] = {}
        self._paused: set[str] = set()
        self._lock = threading.Lock()
        self._reconcile_stop = threading.Event()
        self._reconcile_thread: threading.Thread | None = None

    @staticmethod
    def _default_client_factory(client_id: str, secret: str, handler):
        from dingtalk_stream import Credential, DingTalkStreamClient

        client = DingTalkStreamClient(Credential(client_id, secret))
        client.register_callback_handler("/v1.0/im/bot/messages/get", handler)
        return client

    def ensure_binding(self, binding_id: str) -> None:
        with self._lock:
            if binding_id in self._paused:
                return
            if binding_id in self._threads and self._threads[binding_id].is_alive():
                return
            stop = threading.Event()
            thread = threading.Thread(
                target=self._run_binding,
                args=(binding_id, stop),
                name=f"staffdeck-dingtalk-{binding_id}",
                daemon=True,
            )
            self._stops[binding_id] = stop
            self._threads[binding_id] = thread
            thread.start()

    def _run_binding(self, binding_id: str, stop: threading.Event) -> None:
        from app.channels.dingtalk_runtime import DingTalkCallbackHandler

        try:
            with channel_session(self._engine) as db:
                binding = db.get(ChannelBinding, binding_id)
                if not binding or binding.status != "active" or binding.channel != "dingtalk":
                    return
                client_id, secret = _credential(binding)
                revision = binding.config_revision
            handler = DingTalkCallbackHandler(
                db_engine=self._engine,
                binding_id=binding_id,
                expected_revision=revision,
                client_id=client_id,
            )
            client = self._client_factory(client_id, secret, handler)
            asyncio.run(self._run_client(client, stop, lambda value: self._set_connected(binding_id, revision, value)))
        except Exception:
            logger.exception("DingTalk connection closed unexpectedly binding=%s", binding_id)
        finally:
            with self._lock:
                self._threads.pop(binding_id, None)
                self._stops.pop(binding_id, None)

    @staticmethod
    async def _run_client(client, stop: threading.Event, on_connected: Callable[[bool], None]) -> None:
        """Run the SDK protocol with a manager-owned, stop-aware receive loop."""
        import websockets

        client.pre_start()
        while not stop.is_set():
            connection = await asyncio.to_thread(client.open_connection)
            if not connection:
                await asyncio.sleep(1)
                continue
            uri = f"{connection['endpoint']}?ticket={quote_plus(connection['ticket'])}"
            try:
                async with websockets.connect(uri) as websocket:
                    client.websocket = websocket
                    keepalive_task = asyncio.create_task(client.keepalive(websocket))
                    await asyncio.to_thread(on_connected, True)
                    try:
                        while not stop.is_set():
                            try:
                                raw_message = await asyncio.wait_for(websocket.recv(), timeout=0.5)
                            except asyncio.TimeoutError:
                                continue
                            result = await client.route_message(json.loads(raw_message))
                            if result == "disconnect":
                                return
                    finally:
                        keepalive_task.cancel()
                        await asyncio.gather(keepalive_task, return_exceptions=True)
            except Exception:
                if not stop.is_set():
                    logger.exception("DingTalk stream disconnected. Reconnecting…")
                    await asyncio.sleep(1)
            finally:
                await asyncio.to_thread(on_connected, False)

    def _set_connected(self, binding_id: str, revision: int, connected: bool) -> None:
        with channel_session(self._engine) as db:
            db.exec(
                update(ChannelBinding)
                .where(
                    ChannelBinding.id == binding_id,
                    ChannelBinding.channel == "dingtalk",
                    ChannelBinding.config_revision == revision,
                )
                .values(connected=connected)
            )
            db.commit()

    def stop_binding(self, binding_id: str) -> None:
        with self._lock:
            stop = self._stops.get(binding_id)
        if stop:
            stop.set()

    def pause_binding(self, binding_id: str) -> None:
        with self._lock:
            self._paused.add(binding_id)
        self.stop_binding(binding_id)

    def resume_binding(self, binding_id: str, *, start: bool = True) -> None:
        with self._lock:
            self._paused.discard(binding_id)
        if start:
            self.ensure_binding(binding_id)

    def wait_binding_stopped(self, binding_id: str, timeout_seconds: float = 5.0) -> bool:
        with self._lock:
            thread = self._threads.get(binding_id)
        if not thread:
            return True
        thread.join(timeout=max(0.0, timeout_seconds))
        return not thread.is_alive()

    def start(self) -> None:
        with self._lock:
            if self._reconcile_thread and self._reconcile_thread.is_alive():
                return
            self._reconcile_stop.clear()
            self._reconcile_thread = threading.Thread(
                target=self._reconcile_loop,
                name="staffdeck-dingtalk-reconcile",
                daemon=True,
            )
            self._reconcile_thread.start()

    def _reconcile_loop(self) -> None:
        while not self._reconcile_stop.wait(5.0):
            try:
                with channel_session(self._engine) as db:
                    active = {
                        row.id
                        for row in db.exec(
                            select(ChannelBinding).where(
                                ChannelBinding.channel == "dingtalk",
                                ChannelBinding.status == "active",
                            )
                        ).all()
                    }
                from app.channels.adapters.base import builtin_channel_enabled

                if not builtin_channel_enabled("dingtalk"):
                    active = set()
                for binding_id in active:
                    self.ensure_binding(binding_id)
                with self._lock:
                    stale = set(self._threads) - active
                for binding_id in stale:
                    self.stop_binding(binding_id)
            except Exception:
                logger.exception("Failed to reconcile DingTalk bindings")

    def stop(self, timeout_seconds: float = 5.0) -> bool:
        self._reconcile_stop.set()
        reconcile_thread = self._reconcile_thread
        if reconcile_thread and reconcile_thread.is_alive():
            reconcile_thread.join(timeout=max(0.0, timeout_seconds))
        with self._lock:
            ids = list(self._threads)
        for binding_id in ids:
            self.stop_binding(binding_id)
        return all(self.wait_binding_stopped(binding_id, timeout_seconds) for binding_id in ids) and not (
            reconcile_thread and reconcile_thread.is_alive()
        )


register_channel_adapter("dingtalk", DingTalkAdapter())
