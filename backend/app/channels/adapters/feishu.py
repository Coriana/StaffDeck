from __future__ import annotations

import hashlib
import json
import threading
import time
from typing import Any, Callable

import httpx

from app.channels.adapters.base import (
    ManagedIngressLifecycle,
    CHANNEL_TEXT_LIMIT,
    ChannelInboundAttachment,
    register_channel_adapter,
    split_channel_text,
    stream_download_with_limit,
)
from app.channels.crypto import decrypt_channel_secret
from app.channels.markdown_render import (
    has_markdown,
    parse_markdown,
    render_feishu_post,
    split_markdown_by_lines,
)
from app.config import get_settings
from app.db.models import ChannelBinding

FEISHU_API_BASE = "https://open.feishu.cn/open-apis"
TOKEN_REFRESH_SKEW_SECONDS = 300
FEISHU_REACTION_TOKEN = "Get"
_TOKEN_INVALID_CODES = {99991663, 99991664, 99991668}
_PERMANENT_MESSAGE_CODES = {
    230001,  # invalid request/target
    230002,  # bot is not in the chat
    230006,  # message cannot be replied to
    230011,  # bot has no permission in the chat
}


class FeishuSendError(RuntimeError):
    retryable = True


class FeishuPermanentError(FeishuSendError):
    retryable = False


class FeishuTransientError(FeishuSendError):
    retryable = True


class FeishuCredentialError(FeishuPermanentError):
    def __init__(self, message: str, *, code: str, stage: str, provider_code: int | None = None):
        # Never include provider message/body: it may echo submitted credentials.
        super().__init__(message + (f" (Feishu Error Code {provider_code})" if provider_code is not None else ""))
        self.code, self.stage, self.provider_code = code, stage, provider_code


def feishu_binding_ready(binding: ChannelBinding) -> bool:
    config = binding.config_json or {}
    return bool(binding.credentials_enc and str(config.get('app_id') or '').strip()
                and str(config.get('bot_open_id') or '').strip())


class FeishuTokenProvider:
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
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(key)
            if cached and not force_refresh and cached[1] > now:
                return cached[0]
            observed_token = cached[0] if cached else None
            key_lock = self._key_locks.setdefault(key, threading.Lock())
        with key_lock:
            with self._lock:
                cached = self._cache.get(key)
                if cached and cached[1] > time.monotonic() and (
                    not force_refresh or cached[0] != observed_token
                ):
                    return cached[0]
            config = dict(binding.config_json or {})
            app_id = str(config.get("app_id") or "").strip()
            if not app_id or not binding.credentials_enc:
                raise FeishuPermanentError("Feishu binding has no application credentials.")
            app_secret = decrypt_channel_secret(binding.credentials_enc)
            try:
                with self._client_factory() as client:
                    response = client.post(
                        f"{FEISHU_API_BASE}/auth/v3/tenant_access_token/internal",
                        json={"app_id": app_id, "app_secret": app_secret},
                    )
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                raise FeishuTransientError("Feishu token request temporarily failed.") from exc
            try:
                data = response.json()
            except ValueError as exc:
                raise FeishuTransientError("Feishu token endpoint returned an invalid response.") from exc
            if response.status_code >= 500 or response.status_code == 429:
                raise FeishuTransientError("Feishu token service is temporarily unavailable.")
            if response.status_code >= 400 or int(data.get("code", -1)) != 0:
                raise FeishuPermanentError("Feishu application credentials are invalid or access was denied.")
            token = str(data.get("tenant_access_token") or "").strip()
            expires_in = int(data.get("expire") or 0)
            if not token or expires_in <= 0:
                raise FeishuTransientError("Feishu token response is missing required fields.")
            valid_for = max(1, expires_in - TOKEN_REFRESH_SKEW_SECONDS)
            with self._lock:
                self._cache[key] = (token, time.monotonic() + valid_for)
            return token


def validate_feishu_credentials(
    app_id: str,
    app_secret: str,
    *,
    client_factory: Callable[[], httpx.Client] | None = None,
) -> dict[str, str]:
    factory = client_factory or (lambda: httpx.Client(timeout=10.0))
    def response_code(data):
        if not isinstance(data, dict):
            raise FeishuTransientError("Invalid Feishu credential verification response")
        try:
            return int(data.get('code', -1))
        except (TypeError, ValueError):
            raise FeishuTransientError("Invalid Feishu credential verification response") from None
    try:
        with factory() as client:
            token_response = client.post(
                f"{FEISHU_API_BASE}/auth/v3/tenant_access_token/internal",
                json={"app_id": app_id, "app_secret": app_secret},
            )
            token_data = token_response.json()
            token_code = response_code(token_data)
            token = str(token_data.get("tenant_access_token") or "").strip()
            if token_response.status_code == 429 or token_response.status_code >= 500:
                raise FeishuTransientError("Feishu token service is temporarily unavailable.")
            if (
                token_response.status_code >= 400
                or token_code != 0
            ):
                raise FeishuCredentialError("Feishu rejected the credentials. Check that the App ID and App Secret belong to the same app.",
                    code="FEISHU_CREDENTIALS_REJECTED", stage="tenant_token", provider_code=token_code)
            if not token:
                raise FeishuTransientError("Feishu token response is missing required fields.")
            bot_response = client.get(
                f"{FEISHU_API_BASE}/bot/v3/info/",
                headers={"Authorization": f"Bearer {token}"},
            )
            bot_data = bot_response.json()
    except FeishuSendError:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        raise FeishuTransientError("Could not verify the Feishu application.") from exc
    if bot_response.status_code == 429 or bot_response.status_code >= 500:
        raise FeishuTransientError("The Feishu bot service is temporarily unavailable.")
    bot_code = response_code(bot_data)
    if bot_response.status_code >= 400 or bot_code != 0:
        raise FeishuCredentialError("Feishu denied access to bot information. Check the bot settings and permissions.",
            code="FEISHU_BOT_INFO_REJECTED", stage="bot_info", provider_code=bot_code)
    bot = bot_data.get("bot") or {}
    open_id = str(bot.get("open_id") or "").strip()
    if not open_id:
        raise FeishuCredentialError("Feishu did not return the bot open_id. Check the bot settings.",
            code="FEISHU_BOT_ID_MISSING", stage="bot_info")
    return {"bot_open_id": open_id, "bot_name": str(bot.get("app_name") or "").strip()}


class FeishuAdapter(ManagedIngressLifecycle):
    handoff_reply_hint = "Reply directly to this message or send /handoff_reply <message>."

    @staticmethod
    def handoff_target(external_user_id: str, handoff_id: str) -> dict[str, Any]:
        return {"receive_id_type": "open_id", "receive_id": external_user_id, "handoff_id": handoff_id}

    # Check for an existing reaction before retrying. Feishu gives each one a unique ID.
    reaction_attach_idempotent = False
    reaction_token = FEISHU_REACTION_TOKEN

    def __init__(
        self,
        *,
        token_provider: FeishuTokenProvider | None = None,
        client_factory: Callable[[], httpx.Client] | None = None,
    ):
        self._client_factory = client_factory or (lambda: httpx.Client(timeout=15.0))
        self._tokens = token_provider or FeishuTokenProvider(client_factory=self._client_factory)

    def normalize(self, raw: dict[str, Any]):
        return None

    @staticmethod
    def _uuid(idempotency_key: str, chunk_index: int) -> str:
        return hashlib.sha256(
            f"{idempotency_key}:{chunk_index}".encode("utf-8")
        ).hexdigest()[:40]

    def _request(
        self,
        binding: ChannelBinding,
        method: str,
        url: str,
        *,
        params: dict[str, str] | None,
        body: dict[str, Any] | None,
    ) -> dict[str, Any]:
        force_refresh = False
        for attempt in range(2):
            token = self._tokens.get(binding, force_refresh=force_refresh)
            force_refresh = False
            try:
                with self._client_factory() as client:
                    request_kwargs = {
                        "params": params,
                        "headers": {"Authorization": f"Bearer {token}"},
                    }
                    if method == "POST":
                        response = client.post(url, json=body, **request_kwargs)
                    elif method == "GET":
                        response = client.get(url, **request_kwargs)
                    elif method == "PATCH":
                        response = client.patch(url, json=body, **request_kwargs)
                    else:
                        response = client.delete(url, **request_kwargs)
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                raise FeishuTransientError("Feishu message delivery temporarily failed.") from exc
            if response.status_code == 401 and attempt == 0:
                force_refresh = self._tokens.invalidate(binding, expected_token=token)
                continue
            if response.status_code == 429 or response.status_code >= 500:
                raise FeishuTransientError("The Feishu messaging service is temporarily unavailable.")
            if method == "DELETE" and response.status_code == 404:
                return {}
            try:
                data = response.json()
            except ValueError as exc:
                raise FeishuTransientError("Invalid Feishu message response") from exc
            if response.status_code >= 400:
                raise FeishuPermanentError(f"Feishu rejected the request. HTTP {response.status_code}")
            code = int(data.get("code", -1))
            if code in _TOKEN_INVALID_CODES and attempt == 0:
                force_refresh = self._tokens.invalidate(binding, expected_token=token)
                continue
            if code in _TOKEN_INVALID_CODES:
                raise FeishuPermanentError("Feishu token is still invalid after refresh.")
            if code in _PERMANENT_MESSAGE_CODES:
                raise FeishuPermanentError(
                    f"Feishu rejected the request. Error code: {code}"
                )
            if code != 0:
                raise FeishuTransientError(f"Feishu messaging returned error code {code}.")
            return data
        raise FeishuPermanentError("Feishu token is still invalid after refresh.")

    def _post(
        self,
        binding: ChannelBinding,
        url: str,
        *,
        params: dict[str, str] | None,
        body: dict[str, Any],
    ) -> dict[str, Any]:
        return self._request(binding, "POST", url, params=params, body=body)

    def add_reaction(
        self,
        binding: ChannelBinding,
        target: dict[str, Any],
        emoji_type: str = FEISHU_REACTION_TOKEN,
    ) -> str:
        message_id = str((target or {}).get("message_id") or "").strip()
        emoji_type = str(emoji_type or "").strip()
        if not message_id or not emoji_type:
            raise FeishuPermanentError("Invalid Feishu reaction parameters")
        data = self._post(
            binding,
            f"{FEISHU_API_BASE}/im/v1/messages/{message_id}/reactions",
            params=None,
            body={"reaction_type": {"emoji_type": emoji_type}},
        )
        reaction_id = str((data.get("data") or {}).get("reaction_id") or "").strip()
        if not reaction_id:
            raise FeishuTransientError("Feishu did not return a reaction_id.")
        return reaction_id

    def find_own_reaction(
        self,
        binding: ChannelBinding,
        target: dict[str, Any],
        emoji_type: str = FEISHU_REACTION_TOKEN,
    ) -> str | None:
        message_id = str((target or {}).get("message_id") or "").strip()
        emoji_type = str(emoji_type or "").strip()
        app_id = str((binding.config_json or {}).get("app_id") or "").strip()
        if not message_id or not emoji_type or not app_id:
            raise FeishuPermanentError("Invalid Feishu reaction query")
        page_token = ""
        for _ in range(20):
            params = {"reaction_type": emoji_type, "page_size": "50"}
            if page_token:
                params["page_token"] = page_token
            data = self._request(
                binding,
                "GET",
                f"{FEISHU_API_BASE}/im/v1/messages/{message_id}/reactions",
                params=params,
                body=None,
            )
            payload = data.get("data") or {}
            for item in payload.get("items") or []:
                operator = item.get("operator") or {}
                reaction_type = item.get("reaction_type") or {}
                if (
                    operator.get("operator_type") == "app"
                    and str(operator.get("operator_id") or "") == app_id
                    and str(reaction_type.get("emoji_type") or "") == emoji_type
                ):
                    reaction_id = str(item.get("reaction_id") or "").strip()
                    if reaction_id:
                        return reaction_id
            if not payload.get("has_more"):
                return None
            page_token = str(payload.get("page_token") or "").strip()
            if not page_token:
                raise FeishuTransientError("Invalid pagination response for Feishu reactions")
        raise FeishuTransientError("Feishu reaction lookup exceeded the page limit.")

    def remove_reaction(
        self,
        binding: ChannelBinding,
        target: dict[str, Any],
        reaction_id: str,
    ) -> None:
        message_id = str(target.get("message_id") or "").strip()
        reaction_id = str(reaction_id or "").strip()
        if not message_id or not reaction_id:
            raise FeishuPermanentError("Invalid parameters for removing a Feishu reaction")
        self._request(
            binding,
            "DELETE",
            f"{FEISHU_API_BASE}/im/v1/messages/{message_id}/reactions/{reaction_id}",
            params=None,
            body=None,
        )

    def download_media(
        self,
        binding: ChannelBinding,
        attachment: ChannelInboundAttachment,
        *,
        max_bytes: int = 0,
    ) -> bytes:
        """Download the image or file referenced by the original message ID and resource key."""
        file_key = str(attachment.download_params.get("file_key") or attachment.media_id)
        media_type = str(attachment.download_params.get("type") or "").strip()
        message_id = str(attachment.download_params.get("message_id") or "").strip()
        if not file_key or not media_type or not message_id:
            raise FeishuPermanentError(
                f"Missing Feishu attachment parameters: file_key={file_key} type={media_type} message_id={message_id}"
            )
        url = f"{FEISHU_API_BASE}/im/v1/messages/{message_id}/resources/{file_key}"
        force_refresh = False
        for attempt in range(2):
            token = self._tokens.get(binding, force_refresh=force_refresh)
            force_refresh = False
            try:
                with self._client_factory() as client:
                    if max_bytes > 0:
                        status, data = stream_download_with_limit(
                            client, "GET", url,
                            params={"type": media_type},
                            headers={"Authorization": f"Bearer {token}"},
                            max_bytes=max_bytes,
                        )
                        if status == 401 and attempt == 0:
                            force_refresh = self._tokens.invalidate(binding, expected_token=token)
                            continue
                        if status == 429 or status >= 500:
                            raise FeishuTransientError("Feishu attachment service is temporarily unavailable.")
                        if status >= 400:
                            raise FeishuPermanentError(f"Feishu denied the attachment download. HTTP {status}")
                        return data
                    response = client.get(
                        url,
                        params={"type": media_type},
                        headers={"Authorization": f"Bearer {token}"},
                    )
            except ValueError:
                raise
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                raise FeishuTransientError("Feishu attachment download temporarily failed.") from exc
            if response.status_code == 401 and attempt == 0:
                force_refresh = self._tokens.invalidate(binding, expected_token=token)
                continue
            if response.status_code == 429 or response.status_code >= 500:
                raise FeishuTransientError("Feishu attachment service is temporarily unavailable.")
            if response.status_code >= 400:
                raise FeishuPermanentError(f"Feishu denied the attachment download. HTTP {response.status_code}")
            return response.content
        raise FeishuPermanentError("Feishu attachment download failed after refreshing the token.")

    def create_card(
        self,
        binding: ChannelBinding,
        target: dict[str, Any],
        card_json: dict[str, Any],
        *,
        idempotency_key: str,
    ) -> str:
        """Create an interactive card and return its message_id."""
        key = str(idempotency_key or "").strip()
        if not key:
            raise FeishuPermanentError("An idempotency key is required to create a Feishu card.")
        message_id = str(target.get("message_id") or "").strip()
        receive_id = str(target.get("receive_id") or "").strip()
        receive_id_type = str(target.get("receive_id_type") or "").strip()
        if not message_id and (not receive_id or not receive_id_type):
            raise FeishuPermanentError("Invalid Feishu card recipient")
        body: dict[str, Any] = {
            "msg_type": "interactive",
            "content": json.dumps(card_json, ensure_ascii=False),
            "uuid": self._uuid(key, 0),
        }
        if message_id:
            body["reply_in_thread"] = bool(target.get("reply_in_thread"))
            data = self._post(
                binding,
                f"{FEISHU_API_BASE}/im/v1/messages/{message_id}/reply",
                params=None,
                body=body,
            )
        else:
            body["receive_id"] = receive_id
            data = self._post(
                binding,
                f"{FEISHU_API_BASE}/im/v1/messages",
                params={"receive_id_type": receive_id_type},
                body=body,
            )
        created_id = str((data.get("data") or {}).get("message_id") or "").strip()
        if not created_id:
            raise FeishuTransientError("Feishu did not return a message_id for the new card.")
        return created_id

    def update_card(
        self,
        binding: ChannelBinding,
        message_id: str,
        card_json: dict[str, Any],
    ) -> None:
        """Update the content of an existing card."""
        message_id = str(message_id or "").strip()
        if not message_id:
            raise FeishuPermanentError("A message_id is required to update a Feishu card.")
        self._request(
            binding,
            "PATCH",
            f"{FEISHU_API_BASE}/im/v1/messages/{message_id}",
            params=None,
            body={"content": json.dumps(card_json, ensure_ascii=False)},
        )

    def resolve_open_id_by_mobile_or_email(
        self,
        binding: ChannelBinding,
        *,
        mobile: str | None = None,
        email: str | None = None,
    ) -> str | None:
        """Return the first open_id matching a phone number or email, or None if unavailable."""
        mobiles = [str(mobile).strip()] if mobile and str(mobile).strip() else []
        emails = [str(email).strip()] if email and str(email).strip() else []
        if not mobiles and not emails:
            return None
        body: dict[str, Any] = {}
        if mobiles:
            body["mobiles"] = mobiles
        if emails:
            body["emails"] = emails
        try:
            data = self._request(
                binding,
                "POST",
                f"{FEISHU_API_BASE}/contact/v3/users/batch_get_id",
                params={"user_id_type": "open_id"},
                body=body,
            )
        except Exception:
            return None
        user_list = (data.get("data") or {}).get("user_list") or []
        for item in user_list:
            open_id = str(item.get("user_id") or "").strip()
            if open_id:
                return open_id
        return None

    def get_user_name(
        self,
        binding: ChannelBinding,
        open_id: str,
    ) -> str | None:
        """Look up the display name for an open_id, returning None if access is unavailable."""
        open_id = str(open_id or "").strip()
        if not open_id or open_id.startswith("group:"):
            return None
        try:
            data = self._request(
                binding,
                "GET",
                f"{FEISHU_API_BASE}/contact/v3/users/{open_id}",
                params={"user_id_type": "open_id"},
                body=None,
            )
        except Exception:
            return None
        user = (data.get("data") or {}).get("user") or {}
        name = str(user.get("name") or "").strip()
        return name or None

    def send(
        self,
        binding: ChannelBinding,
        target: dict[str, Any],
        text: str,
        *,
        idempotency_key: str | None = None,
    ) -> str | None:
        key = str(idempotency_key or "").strip()
        if not str(text or "").strip():
            raise FeishuPermanentError("Feishu message text cannot be empty.")
        if not key:
            raise FeishuPermanentError("An idempotency key is required to send a Feishu message.")
        message_id = str(target.get("message_id") or "").strip()
        receive_id = str(target.get("receive_id") or "").strip()
        receive_id_type = str(target.get("receive_id_type") or "").strip()
        if not message_id and (not receive_id or not receive_id_type):
            raise FeishuPermanentError("Feishu delivery target is invalid")
        rich_enabled = bool(get_settings().channel_rich_render_enabled)
        use_rich = rich_enabled and has_markdown(text)
        if use_rich:
            chunks = split_markdown_by_lines(text, CHANNEL_TEXT_LIMIT)
            if not chunks:
                chunks = [text]
        else:
            chunks = split_channel_text(text)
        # The final chunk ID links subsequent replies to the handoff notification.
        created_message_id: str | None = None
        for index, chunk in enumerate(chunks):
            if use_rich:
                post_content = render_feishu_post(parse_markdown(chunk))
                body: dict[str, Any] = {
                    "msg_type": "post",
                    "content": json.dumps(post_content, ensure_ascii=False),
                    "uuid": self._uuid(key, index),
                }
            else:
                body = {
                    "msg_type": "text",
                    "content": json.dumps({"text": chunk}, ensure_ascii=False),
                    "uuid": self._uuid(key, index),
                }
            if message_id:
                body["reply_in_thread"] = bool(target.get("reply_in_thread"))
                data = self._post(
                    binding,
                    f"{FEISHU_API_BASE}/im/v1/messages/{message_id}/reply",
                    params=None,
                    body=body,
                )
            else:
                body["receive_id"] = receive_id
                data = self._post(
                    binding,
                    f"{FEISHU_API_BASE}/im/v1/messages",
                    params={"receive_id_type": receive_id_type},
                    body=body,
                )
            created_message_id = str((data.get("data") or {}).get("message_id") or "").strip() or None
        return created_message_id

    def ingress_manager(self):
        from app.channels import get_feishu_process_manager

        return get_feishu_process_manager()


register_channel_adapter("feishu", FeishuAdapter())
