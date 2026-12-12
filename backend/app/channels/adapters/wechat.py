from __future__ import annotations

from app.channels.storage import channel_session

import asyncio
import base64
import json
import logging
import os
import shutil
import ssl
import subprocess
import threading
import time
from datetime import timedelta
from typing import Any
from urllib.parse import urlparse, urlunparse
from uuid import uuid4

import aiohttp
import certifi
import httpx
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from sqlmodel import select

from app.channels.adapters.base import (
    ManagedIngressLifecycle,
    ChannelInbound,
    ChannelInboundAttachment,
    register_channel_adapter,
    split_channel_text,
)
from app.channels.crypto import decrypt_channel_secret
from app.channels.media import (
    MAX_CHANNEL_MEDIA_BYTES,
    MAX_ENCRYPTED_CHANNEL_MEDIA_BYTES,
    ensure_channel_media_size,
)
from app.config import get_settings
from app.db import engine
from app.db.models import ChannelBinding, utc_now

logger = logging.getLogger(__name__)

CHANNEL_VERSION = "1.0.0"
WECHAT_TEXT_LIMIT = 2000
GETUPDATES_TIMEOUT_SECONDS = 40.0
SESSION_EXPIRED_ERRCODE = -14
POLL_BACKOFF_START_SECONDS = 2.0
# Limit the provider's long polling timeout to 60 seconds.
POLL_BACKOFF_MAX_SECONDS = 60.0
# Pause for five minutes after five consecutive failures.
POLL_FAILURE_CIRCUIT_THRESHOLD = 5
POLL_FAILURE_CIRCUIT_SECONDS = 300.0
RECONCILE_SECONDS = 30.0
# On error -14, cool down before retrying with the existing token and cursor.
RECOVERY_COOLDOWN_SECONDS = 3600.0
# Mark the session expired after exhausting the recovery attempts.
RECOVERY_MAX_FAILURES = 5
WECHAT_MEDIA_DOWNLOAD_ATTEMPTS = 4
WECHAT_CURL_DOWNLOAD_ATTEMPTS = 6

# Requests carry the bot token, so restrict redirects and base URLs to trusted domains.
WECHAT_ALLOWED_HOSTS = ("ilinkai.weixin.qq.com",)


async def _download_wechat_cdn_limited(url: str) -> tuple[bytes, str]:
    ssl_context = ssl.create_default_context(cafile=certifi.where())
    for attempt in range(WECHAT_MEDIA_DOWNLOAD_ATTEMPTS):
        try:
            timeout = aiohttp.ClientTimeout(total=15.0)
            connector = aiohttp.TCPConnector(ssl=ssl_context)
            async with (
                aiohttp.ClientSession(timeout=timeout, connector=connector) as client,
                client.get(url) as response,
            ):
                response.raise_for_status()
                content_length = int(response.headers.get("content-length") or 0)
                ensure_channel_media_size(content_length, encrypted=True)
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.content.iter_chunked(64 * 1024):
                    total += len(chunk)
                    if total > MAX_ENCRYPTED_CHANNEL_MEDIA_BYTES:
                        raise ValueError(
                            "Encrypted WeChat media exceeds the size limit: "
                            f"size>{MAX_ENCRYPTED_CHANNEL_MEDIA_BYTES}"
                        )
                    chunks.append(chunk)
                return b"".join(chunks), response.headers.get("content-type", "")
        except (TimeoutError, aiohttp.ClientConnectionError, aiohttp.ClientPayloadError):
            if attempt == WECHAT_MEDIA_DOWNLOAD_ATTEMPTS - 1:
                raise
            # WeChat CDN occasionally rejects a TLS handshake; retry with a new
            # session/connection before dropping the channel attachment.
            await asyncio.sleep(0.5 * (attempt + 1))
    raise RuntimeError("WeChat media download failed")


async def _download_wechat_cdn_httpx(url: str) -> tuple[bytes, str]:
    """Fallback for CDN nodes that reject aiohttp's TLS handshake."""
    async with httpx.AsyncClient(
        verify=certifi.where(),
        http2=False,
        timeout=15.0,
    ) as client, client.stream("GET", url) as response:
        response.raise_for_status()
        content_type = response.headers.get("content-type", "")
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.aiter_bytes(64 * 1024):
            total += len(chunk)
            if total > MAX_ENCRYPTED_CHANNEL_MEDIA_BYTES:
                raise ValueError("Encrypted WeChat media exceeds the size limit")
            chunks.append(chunk)
        return b"".join(chunks), content_type


async def _download_wechat_cdn_curl(url: str) -> tuple[bytes, str]:
    """Use the system TLS stack for CDN nodes incompatible with Python TLS."""
    curl = shutil.which("curl")
    if not curl:
        raise RuntimeError("Cannot download WeChat media: curl is unavailable.")

    def run() -> bytes:
        command = [
            curl,
            "--silent",
            "--show-error",
            "--fail",
            "--location",
            "--http1.1",
            "--user-agent",
            "Mozilla/5.0",
            "--max-time",
            "30",
            "--connect-timeout",
            "10",
            "--ignore-content-length",
            url,
        ]
        last_error = ""
        for attempt in range(WECHAT_CURL_DOWNLOAD_ATTEMPTS):
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            chunks: list[bytes] = []
            total = 0
            assert process.stdout is not None
            while True:
                chunk = process.stdout.read(64 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_ENCRYPTED_CHANNEL_MEDIA_BYTES:
                    process.kill()
                    process.wait()
                    raise ValueError("Encrypted WeChat media exceeds the size limit")
                chunks.append(chunk)
            stderr = process.stderr.read() if process.stderr else b""
            return_code = process.wait()
            # WeChat CDN sometimes advertises a stale Content-Length. curl
            # returns 18 or 28 after receiving the complete encrypted payload;
            # let AES/expected_size validation decide whether it is usable.
            data = b"".join(chunks)
            if return_code == 0 or (return_code in {18, 28} and data):
                return data
            last_error = stderr.decode("utf-8", errors="replace")[:200]
            if attempt < WECHAT_CURL_DOWNLOAD_ATTEMPTS - 1:
                time.sleep(0.5 * (attempt + 1))
        raise RuntimeError(
            f"WeChat media download failed: curl exit={return_code} {last_error}"
        )

    data = await asyncio.to_thread(run)
    ensure_channel_media_size(len(data), encrypted=True)
    return data, ""


def decrypt_wechat_media(data: bytes, aes_key: str, *, expected_size: int = 0) -> bytes:
    """Decrypt iLink CDN media using its fixed AES-ECB/PKCS#7 wire format."""
    if not aes_key:
        return data
    try:
        decoded = base64.b64decode(aes_key, validate=True)
        key = bytes.fromhex(decoded.decode("ascii"))
        if len(key) not in {16, 24, 32} or len(data) % 16:
            raise ValueError
        # AES-ECB is mandated by the third-party iLink CDN payload format. This
        # compatibility path only decrypts provider media; it is not reusable storage crypto.
        ecb_mode = modes.ECB()  # lgtm[py/weak-cryptographic-algorithm]
        decryptor = Cipher(algorithms.AES(key), ecb_mode).decryptor()
        padded = decryptor.update(data) + decryptor.finalize()
        unpadder = padding.PKCS7(algorithms.AES.block_size).unpadder()
        decrypted = unpadder.update(padded) + unpadder.finalize()
    except (ValueError, TypeError) as exc:
        raise WeChatApiError(-1, "Could not decrypt WeChat media.") from exc
    if expected_size > 0 and len(decrypted) != expected_size:
        raise WeChatApiError(
            -1,
            f"Decrypted WeChat media size mismatch: expected={expected_size} actual={len(decrypted)}",
        )
    return decrypted


def _patch_runtime_config(
    db_engine,
    binding_id: str,
    *,
    set_values: dict[str, Any] | None = None,
    remove_keys: tuple[str, ...] = (),
    expected_revision: int | None = None,
    require_active: bool = False,
    expected_values: dict[str, Any] | None = None,
    binding_values: dict[str, Any] | None = None,
) -> bool:
    """Atomically patch connector-owned JSON keys without replacing API configuration."""
    from app.channels.config_store import patch_binding_config
    with channel_session(db_engine) as db:
        changed = patch_binding_config(db, binding_id, set_values=set_values, remove_keys=remove_keys,
            expected_revision=expected_revision, require_active=require_active, expected_values=expected_values,
            binding_values=binding_values)
        db.commit()
        return changed


def validate_wechat_host(host: str) -> bool:
    """Check the official host and allowed weixin.qq.com subdomains."""
    normalized = (host or "").strip().lower().split(":", 1)[0]
    if not normalized:
        return False
    return normalized in WECHAT_ALLOWED_HOSTS or normalized.endswith(".weixin.qq.com")


def sanitize_wechat_baseurl(url: str, *, default: str) -> str:
    """Normalize a trusted redirect to its HTTPS origin or fall back to the default."""
    from urllib.parse import urlparse

    host = ""
    try:
        parsed = urlparse(url)
        if parsed.scheme in {"http", "https"}:
            host = (parsed.hostname or "").lower()
    except ValueError:
        host = ""
    if host and validate_wechat_host(host):
        return f"https://{host}"
    logger.warning("Untrusted WeChat base URL. Using the default endpoint: %s", url)
    return default

# Legacy callers use this alias for a normalized WeChat event.
WeChatInbound = ChannelInbound


class WeChatApiError(Exception):
    def __init__(self, errcode: int, message: str):
        super().__init__(f"WeChat iLink Interface error errcode={errcode}: {message}")
        self.errcode = errcode


def random_wechat_uin() -> str:
    """Encode a fresh random decimal uint32 in base64 for X-WECHAT-UIN."""
    value = int.from_bytes(os.urandom(4), "big")
    return base64.b64encode(str(value).encode("utf-8")).decode("utf-8")


def split_wechat_text(text: str, limit: int = WECHAT_TEXT_LIMIT) -> list[str]:
    """Split at paragraph, line or word boundaries before splitting an oversized word."""
    return split_channel_text(text, limit)


class WeChatClient:
    """iLink client for QR sign-in, message polling and delivery."""

    def __init__(
        self,
        base_url: str,
        bot_token: str = "",
        *,
        transport: httpx.BaseTransport | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.bot_token = bot_token
        self._client = httpx.Client(transport=transport)

    @classmethod
    def for_binding(cls, binding: ChannelBinding) -> WeChatClient:
        config = dict(binding.config_json or {})
        # Reject invalid endpoints from older saved configurations.
        base_url = sanitize_wechat_baseurl(
            str(config.get("baseurl") or "").strip() or get_settings().wechat_ilink_base_url,
            default=get_settings().wechat_ilink_base_url,
        )
        token = ""
        if binding.credentials_enc:
            token = decrypt_channel_secret(binding.credentials_enc)
        return cls(base_url, token)

    def _business_headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "AuthorizationType": "ilink_bot_token",
            "Authorization": f"Bearer {self.bot_token}",
            "X-WECHAT-UIN": random_wechat_uin(),
        }

    @staticmethod
    def _base_info() -> dict[str, Any]:
        return {"channel_version": CHANNEL_VERSION}

    def get_bot_qrcode(self, local_token_list: list[str] | None = None) -> dict[str, Any]:
        # The provider accepts at most ten existing bot tokens.
        resp = self._client.post(
            f"{self.base_url}/ilink/bot/get_bot_qrcode",
            params={"bot_type": 3},
            json={"local_token_list": list(local_token_list or [])[:10]},
            timeout=20.0,
        )
        resp.raise_for_status()
        return dict(resp.json() or {})

    def get_qrcode_status(
        self,
        qrcode: str,
        *,
        verify_code: str | None = None,
        timeout_seconds: float = 35.0,
    ) -> dict[str, Any]:
        params = {"qrcode": qrcode}
        if verify_code:
            params["verify_code"] = verify_code
        resp = self._client.get(
            f"{self.base_url}/ilink/bot/get_qrcode_status",
            params=params,
            headers={"iLink-App-ClientVersion": "1"},
            timeout=timeout_seconds + 5.0,
        )
        resp.raise_for_status()
        return dict(resp.json() or {})

    def get_updates(
        self,
        get_updates_buf: str,
        *,
        timeout_seconds: float = GETUPDATES_TIMEOUT_SECONDS,
    ) -> dict[str, Any]:
        resp = self._client.post(
            f"{self.base_url}/ilink/bot/getupdates",
            headers=self._business_headers(),
            json={"get_updates_buf": get_updates_buf, "base_info": self._base_info()},
            timeout=timeout_seconds + 5.0,
        )
        resp.raise_for_status()
        return dict(resp.json() or {})

    def send_message(self, to_user_id: str, context_token: str, text: str, client_id: str = "") -> None:
        payload = {
            "msg": {
                "from_user_id": "",
                "to_user_id": to_user_id,
                # Reuse client_id when retrying the same delivery.
                "client_id": client_id or f"staffdeck:{int(time.time() * 1000)}:{uuid4().hex[:8]}",
                "message_type": 2,
                "message_state": 2,
                "context_token": context_token,
                "item_list": [{"type": 1, "text_item": {"text": text}}],
            },
            "base_info": self._base_info(),
        }
        resp = self._client.post(
            f"{self.base_url}/ilink/bot/sendmessage",
            headers=self._business_headers(),
            json=payload,
            timeout=20.0,
        )
        resp.raise_for_status()
        data = resp.json() if resp.content else {}
        if isinstance(data, dict):
            errcode = data.get("errcode") or data.get("ret") or 0
            if errcode:
                raise WeChatApiError(int(errcode), str(data.get("errmsg") or ""))

    def get_config(self, ilink_user_id: str, context_token: str = "") -> dict[str, Any]:
        resp = self._client.post(
            f"{self.base_url}/ilink/bot/getconfig",
            headers=self._business_headers(),
            json={
                "ilink_user_id": ilink_user_id,
                "context_token": context_token,
                "base_info": self._base_info(),
            },
            timeout=15.0,
        )
        resp.raise_for_status()
        return dict(resp.json() or {})

    def send_typing(self, ilink_user_id: str, typing_ticket: str, status: int = 1) -> None:
        # A status of 1 starts the typing indicator; 2 stops it.
        resp = self._client.post(
            f"{self.base_url}/ilink/bot/sendtyping",
            headers=self._business_headers(),
            json={
                "ilink_user_id": ilink_user_id,
                "typing_ticket": typing_ticket,
                "status": status,
                "base_info": self._base_info(),
            },
            timeout=15.0,
        )
        resp.raise_for_status()

    def download_media(self, context_token: str, media_id: str) -> bytes:
        request = self._client.build_request(
            "POST",
            f"{self.base_url}/ilink/bot/downloadmedia",
            headers=self._business_headers(),
            json={
                "context_token": context_token,
                "media_id": media_id,
                "base_info": self._base_info(),
            },
        )
        response = self._client.send(request, stream=True)
        try:
            response.raise_for_status()
            content_type = response.headers.get("content-type", "")
            if "application/json" not in content_type.lower():
                chunks: list[bytes] = []
                total = 0
                for chunk in response.iter_bytes(64 * 1024):
                    total += len(chunk)
                    if total > MAX_CHANNEL_MEDIA_BYTES:
                        raise ValueError("WeChat media exceeds the size limit")
                    chunks.append(chunk)
                return b"".join(chunks)
            chunks = []
            total = 0
            for chunk in response.iter_bytes(64 * 1024):
                total += len(chunk)
                if total > MAX_CHANNEL_MEDIA_BYTES:
                    raise ValueError("WeChat media response exceeds the size limit")
                chunks.append(chunk)
            raw = b"".join(chunks)
        finally:
            response.close()
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise WeChatApiError(-1, "Invalid download response format") from exc
        errcode = int(data.get("errcode") or data.get("ret") or 0)
        if errcode:
            raise WeChatApiError(errcode, str(data.get("errmsg") or ""))
        raise WeChatApiError(-1, "Download response missing binary content")

    def download_media_url(
        self,
        full_url: str,
        *,
        aes_key: str = "",
        expected_size: int = 0,
    ) -> bytes:
        """Download the CDN URL supplied by an iLink image item."""
        parsed = urlparse(full_url)
        if parsed.scheme != "https" or not validate_wechat_host(parsed.hostname or ""):
            raise WeChatApiError(-1, "Untrusted WeChat media host")
        download_url = urlunparse(parsed)
        try:
            raw, content_type = asyncio.run(_download_wechat_cdn_limited(download_url))
        except (TimeoutError, aiohttp.ClientError, OSError) as exc:
            logger.warning(
                "WeChat CDN download failed with aiohttp. Retrying with httpx: host=%s error=%s",
                parsed.hostname,
                type(exc).__name__,
            )
            try:
                raw, content_type = asyncio.run(_download_wechat_cdn_httpx(download_url))
            except (TimeoutError, httpx.HTTPError, OSError) as httpx_exc:
                logger.warning(
                    "WeChat CDN download failed with httpx. Retrying with curl: host=%s error=%s",
                    parsed.hostname,
                    type(httpx_exc).__name__,
                )
                raw, content_type = asyncio.run(_download_wechat_cdn_curl(download_url))
        if "application/json" not in content_type.lower():
            return decrypt_wechat_media(
                raw,
                aes_key,
                expected_size=expected_size,
            )
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise WeChatApiError(-1, "Invalid media download response format") from exc
        errcode = int(data.get("errcode") or data.get("ret") or 0)
        raise WeChatApiError(errcode or -1, str(data.get("errmsg") or "Received JSON instead of media"))


class WeChatAdapter(ManagedIngressLifecycle):
    """Normalize iLink messages and manage polling, replies and typing indicators."""

    def __init__(self, client_factory=None):
        self._client_factory = client_factory or WeChatClient.for_binding

    def normalize(self, raw: dict[str, Any]) -> ChannelInbound | None:
        return normalize_wechat_message(raw)

    def download_media(
        self,
        binding: ChannelBinding,
        attachment: ChannelInboundAttachment,
        *,
        max_bytes: int = 0,
    ) -> bytes:
        context_token = str(attachment.download_params.get("context_token") or "").strip()
        if not context_token:
            raise ValueError("WeChat attachment downloads require context_token.")
        client = self._client_factory(binding)
        full_url = str(attachment.download_params.get("full_url") or "").strip()
        if full_url:
            declared_size = int(attachment.download_params.get("declared_size") or 0)
            expected_size = int(attachment.download_params.get("expected_size") or 0)
            ensure_channel_media_size(declared_size or expected_size)
            return client.download_media_url(
                full_url,
                aes_key=str(attachment.download_params.get("aes_key") or ""),
                expected_size=expected_size,
            )
        return client.download_media(context_token, attachment.media_id)

    def send(
        self,
        binding: ChannelBinding,
        target: dict[str, Any],
        text: str,
        *,
        idempotency_key: str | None = None,
    ) -> None:
        to_user_id = str(target.get("to_user_id") or "").strip()
        context_token = str(target.get("context_token") or "").strip()
        if not to_user_id or not context_token:
            raise ValueError("WeChat delivery requires to_user_id and context_token.")
        # Each chunk uses its index with the stable delivery key.
        client = self._client_factory(binding)
        for index, chunk in enumerate(split_wechat_text(text)):
            client_id = f"staffdeck:{idempotency_key}:{index}" if idempotency_key else ""
            client.send_message(to_user_id, context_token, chunk, client_id=client_id)

    def send_typing(
        self,
        binding: ChannelBinding,
        target: dict[str, Any],
        status: int,
        *,
        db_engine=None,
        client_factory=None,
    ) -> None:
        """Update the typing indicator without blocking delivery on failure."""
        try:
            ilink_user_id = str(target.get("to_user_id") or "")
            context_token = str(target.get("context_token") or "")
            factory = client_factory or self._client_factory
            with channel_session(db_engine or engine) as db:
                row = db.get(ChannelBinding, binding.id)
                if not row or row.status != "active":
                    return
                config = dict(row.config_json or {})
                ticket = str(config.get("typing_ticket") or "")
                client = factory(row)
                if status == 1 and not ticket:
                    # Skip the indicator if the configuration request fails.
                    ticket = str(client.get_config(ilink_user_id, context_token).get("typing_ticket") or "")
                    if not ticket:
                        return
                    _patch_runtime_config(
                        db_engine or engine,
                        binding.id,
                        set_values={"typing_ticket": ticket},
                        require_active=True,
                    )
                if not ticket:
                    return
                try:
                    client.send_typing(ilink_user_id, ticket, status)
                except Exception:
                    # Discard a potentially expired ticket so the next request refreshes it.
                    if "typing_ticket" in config:
                        _patch_runtime_config(
                            db_engine or engine,
                            binding.id,
                            remove_keys=("typing_ticket",),
                            require_active=True,
                            expected_values={"typing_ticket": ticket},
                        )
                    raise
        except Exception:
            logger.debug("Ignoring WeChat typing indicator failure binding=%s status=%s", binding.id, status, exc_info=True)

    def ingress_manager(self):
        from app.channels import get_wechat_poll_manager

        return get_wechat_poll_manager()


def is_self_message(msg: dict[str, Any], ilink_bot_id: str = "") -> bool:
    if msg.get("message_type") == 2:
        return True
    from_user_id = str(msg.get("from_user_id") or "").strip()
    return bool(ilink_bot_id) and from_user_id == ilink_bot_id


def extract_message_text(msg: dict[str, Any]) -> str:
    items = msg.get("item_list")
    if isinstance(items, list):
        parts: list[str] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("type") == 1:
                text_item = item.get("text_item")
                if isinstance(text_item, dict):
                    value = str(text_item.get("text") or "").strip()
                    if value:
                        parts.append(value)
            elif item.get("type") == 3:
                # Use the transcription supplied in voice_item.text.
                voice_item = item.get("voice_item")
                if isinstance(voice_item, dict):
                    value = str(voice_item.get("text") or "").strip()
                    if value:
                        parts.append(value)
        if parts:
            return "\n".join(parts)
    return str(msg.get("text") or msg.get("content") or "").strip()


def extract_message_attachments(msg: dict[str, Any]) -> list[ChannelInboundAttachment]:
    """Extract assumed iLink image/file item descriptors."""
    items = msg.get("item_list")
    if not isinstance(items, list):
        return []
    context_token = str(msg.get("context_token") or "").strip()
    attachments: list[ChannelInboundAttachment] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        if item_type == 2:
            info = item.get("image_item") or {}
            media = info.get("media") or {}
            full_url = str(media.get("full_url") or "").strip() if isinstance(media, dict) else ""
            media_id = str(
                info.get("media_id")
                or info.get("file_id")
                or (media.get("media_id") if isinstance(media, dict) else "")
                or full_url
            ).strip()
            if media_id:
                message_id = str(msg.get("message_id") or msg.get("msg_id") or media_id).strip()
                download_params = {"context_token": context_token}
                if full_url:
                    download_params.update(
                        {
                            "full_url": full_url,
                            "encrypt_query_param": str(
                                media.get("encrypt_query_param") or ""
                            ).strip(),
                            "aes_key": str(media.get("aes_key") or info.get("aeskey") or "").strip(),
                            # full_url may return a higher-resolution variant with channel
                            # trailer bytes, so these sizes are only a pre-download limit hint.
                            "declared_size": max(
                                int(info.get("mid_size") or 0),
                                int(info.get("hd_size") or 0),
                            ),
                        }
                    )
                attachments.append(
                    ChannelInboundAttachment(
                        media_id=media_id,
                        kind="image",
                        filename=f"{message_id}.jpg",
                        content_type="image/jpeg",
                        download_params=download_params,
                    )
                )
        elif item_type == 4:
            info = item.get("file_item") or {}
            media = info.get("media") or {}
            full_url = str(media.get("full_url") or "").strip() if isinstance(media, dict) else ""
            media_id = str(
                info.get("media_id")
                or info.get("file_id")
                or (media.get("media_id") if isinstance(media, dict) else "")
                or full_url
            ).strip()
            if media_id:
                download_params = {"context_token": context_token}
                if full_url:
                    download_params.update(
                        {
                            "full_url": full_url,
                            "encrypt_query_param": str(
                                media.get("encrypt_query_param") or ""
                            ).strip(),
                            "aes_key": str(media.get("aes_key") or "").strip(),
                            "expected_size": int(info.get("len") or 0),
                        }
                    )
                attachments.append(
                    ChannelInboundAttachment(
                        media_id=media_id,
                        kind="file",
                        filename=str(info.get("file_name") or info.get("name") or media_id).strip(),
                        download_params=download_params,
                    )
                )
    return attachments


def normalize_wechat_message(msg: dict[str, Any], *, ilink_bot_id: str = "") -> WeChatInbound | None:
    """Discard iLink messages that have no usable content or context token."""
    if not isinstance(msg, dict) or is_self_message(msg, ilink_bot_id):
        return None
    from_user_id = str(msg.get("from_user_id") or "").strip()
    if not from_user_id:
        return None
    context_token = str(msg.get("context_token") or "").strip()
    text = extract_message_text(msg)
    attachments = extract_message_attachments(msg)
    items = msg.get("item_list")
    if isinstance(items, list) and logger.isEnabledFor(logging.DEBUG):
        nested_keys = []
        for item in items:
            if not isinstance(item, dict):
                continue
            for field_name in ("image_item", "file_item", "voice_item"):
                nested = item.get(field_name)
                if isinstance(nested, dict):
                    entry = {
                        "field": field_name,
                        "keys": sorted(nested.keys()),
                        "value_types": {
                            key: type(value).__name__ for key, value in nested.items()
                        },
                    }
                    media = nested.get("media")
                    if isinstance(media, dict):
                        entry["media_keys"] = sorted(media.keys())
                        entry["media_value_types"] = {
                            key: type(value).__name__ for key, value in media.items()
                        }
                    nested_keys.append(entry)
        logger.debug(
            "WeChat inbound attachment details message_id=%s item_types=%s item_keys=%s "
            "nested_keys=%s recognized_attachments=%s has_text=%s",
            str(msg.get("message_id") or msg.get("msg_id") or "").strip(),
            [item.get("type") for item in items if isinstance(item, dict)],
            [sorted(item.keys()) for item in items if isinstance(item, dict)],
            nested_keys,
            len(attachments),
            bool(text),
        )
    if not context_token or (not text and not attachments):
        return None
    event_id = str(msg.get("message_id") or msg.get("msg_id") or msg.get("client_id") or "").strip()
    if not event_id:
        return None
    session_id = str(msg.get("session_id") or "").strip()
    group_id = str(msg.get("group_id") or "").strip()
    # Direct session IDs may contain a hash. Prefer an explicit group ID when available.
    is_group = bool(group_id) or (
        bool(session_id) and "#" not in session_id and session_id != from_user_id
    )
    return ChannelInbound(
        channel="wechat",
        event_id=event_id,
        from_user_id=from_user_id,
        to_user_id=str(msg.get("to_user_id") or "").strip(),
        session_id=session_id,
        group_id=group_id,
        context_token=context_token,
        text=text,
        is_group=is_group,
        raw=msg,
        attachments=attachments,
    )


class WeChatPollManager:
    """Maintain one long-polling thread per active binding."""

    def __init__(
        self,
        *,
        db_engine=None,
        client_factory=None,
        reconcile_seconds: float = RECONCILE_SECONDS,
        recovery_cooldown_seconds: float = RECOVERY_COOLDOWN_SECONDS,
    ):
        self._engine = db_engine or engine
        self._client_factory = client_factory or WeChatClient.for_binding
        self._reconcile_seconds = reconcile_seconds
        self._recovery_cooldown_seconds = recovery_cooldown_seconds
        self._threads: dict[str, threading.Thread] = {}
        self._stop_flags: dict[str, threading.Event] = {}
        self._clients: dict[str, WeChatClient] = {}
        self._paused: set[str] = set()
        self._lock = threading.Lock()
        self._stopped = threading.Event()
        self._reconcile_thread: threading.Thread | None = None

    def start(self) -> None:
        if self._reconcile_thread and self._reconcile_thread.is_alive():
            return
        self._stopped.clear()
        self._reconcile_thread = threading.Thread(
            target=self._reconcile_loop,
            name="staffdeck-wechat-reconcile",
            daemon=True,
        )
        self._reconcile_thread.start()

    def stop(self, timeout_seconds: float = 5.0) -> bool:
        self._stopped.set()
        with self._lock:
            binding_ids = list(self._threads)
            reconcile_thread = self._reconcile_thread
        for binding_id in binding_ids:
            self.stop_binding(binding_id)
        deadline = time.monotonic() + max(0.0, timeout_seconds)
        for binding_id in binding_ids:
            with self._lock:
                thread = self._threads.get(binding_id)
            if thread and thread.is_alive():
                thread.join(timeout=max(0.0, deadline - time.monotonic()))
        if reconcile_thread and reconcile_thread.is_alive():
            reconcile_thread.join(timeout=max(0.0, deadline - time.monotonic()))
        with self._lock:
            polls_stopped = all(not thread.is_alive() for thread in self._threads.values())
        return polls_stopped and not (reconcile_thread and reconcile_thread.is_alive())

    def ensure_binding(self, binding_id: str) -> None:
        with self._lock:
            if binding_id in self._paused:
                return
            thread = self._threads.get(binding_id)
            if thread and thread.is_alive():
                return
            flag = threading.Event()
            self._stop_flags[binding_id] = flag
            thread = threading.Thread(
                target=self._poll_loop,
                args=(binding_id, flag),
                name=f"staffdeck-wechat-poll-{binding_id}",
                daemon=True,
            )
            self._threads[binding_id] = thread
            thread.start()

    def stop_binding(self, binding_id: str) -> None:
        with self._lock:
            flag = self._stop_flags.get(binding_id)
            client = self._clients.get(binding_id)
        if flag:
            flag.set()
        # Interrupt the current long poll so shutdown does not wait for the provider timeout.
        if client is not None:
            try:
                client.close()
            except Exception:
                logger.debug("Ignoring WeChat client shutdown failure binding=%s", binding_id, exc_info=True)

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
        """Wait for the previous poll worker to stop before replacing credentials."""
        with self._lock:
            thread = self._threads.get(binding_id)
        if thread and thread.is_alive():
            deadline = time.monotonic() + max(0.0, timeout_seconds)
            thread.join(timeout=max(0.0, deadline - time.monotonic()))
        return not (thread and thread.is_alive())

    def running_binding_ids(self) -> set[str]:
        with self._lock:
            return {binding_id for binding_id, thread in self._threads.items() if thread.is_alive()}

    def reconcile_once(self) -> None:
        """Reconcile active bindings with running poll workers."""
        with channel_session(self._engine) as db:
            rows = db.exec(
                select(ChannelBinding).where(
                    ChannelBinding.channel == "wechat",
                    ChannelBinding.status == "active",
                )
            ).all()
        from app.channels.adapters.base import builtin_channel_enabled

        active_ids = {row.id for row in rows} if builtin_channel_enabled("wechat") else set()
        with self._lock:
            active_ids -= self._paused
        for binding_id in active_ids - self.running_binding_ids():
            self.ensure_binding(binding_id)
        for binding_id in self.running_binding_ids() - active_ids:
            self.stop_binding(binding_id)

    def _reconcile_loop(self) -> None:
        while not self._stopped.is_set():
            try:
                self.reconcile_once()
            except Exception:
                logger.exception("Failed to reconcile WeChat polling workers")
            self._stopped.wait(self._reconcile_seconds)

    def _load_binding(self, binding_id: str) -> ChannelBinding | None:
        with channel_session(self._engine) as db:
            binding = db.get(ChannelBinding, binding_id)
            if not binding or binding.status != "active":
                return None
            db.expunge(binding)
            return binding

    def _poll_loop(self, binding_id: str, stop_flag: threading.Event) -> None:
        backoff = POLL_BACKOFF_START_SECONDS
        failures = 0
        # Use the provider timeout, clamped to the supported range.
        poll_timeout = GETUPDATES_TIMEOUT_SECONDS
        while not stop_flag.is_set() and not self._stopped.is_set():
            try:
                binding = self._load_binding(binding_id)
                if not binding:
                    return
                config = dict(binding.config_json or {})
                cursor = str(config.get("get_updates_buf") or "")
                ilink_bot_id = str(config.get("ilink_bot_id") or "")
                client = self._client_factory(binding)
                with self._lock:
                    self._clients[binding_id] = client
                try:
                    resp = client.get_updates(cursor, timeout_seconds=poll_timeout)
                    errcode = resp.get("errcode") or resp.get("ret") or 0
                    if errcode == SESSION_EXPIRED_ERRCODE:
                        # Preserve the cursor and let the session recover before polling again.
                        if self._enter_session_recovery(binding_id, stop_flag):
                            continue
                        if not stop_flag.is_set() and not self._stopped.is_set():
                            logger.warning("WeChat recovery attempts exhausted (-14). Session expired binding=%s", binding_id)
                            self._mark_session_expired(binding_id)
                        return
                    if errcode:
                        raise WeChatApiError(int(errcode), str(resp.get("errmsg") or ""))
                # Provider and transport implementations can raise heterogeneous errors. Keep
                # the long-poll worker alive and route all failures through the logged backoff.
                except Exception as exc:  # noqa: BLE001
                    failures += 1
                    backoff = self._on_failure(binding_id, stop_flag, failures, backoff, exc)
                    if failures >= POLL_FAILURE_CIRCUIT_THRESHOLD:
                        failures = 0
                    continue
                if stop_flag.is_set() or self._stopped.is_set():
                    return
                failures = 0
                backoff = POLL_BACKOFF_START_SECONDS
                self._clear_session_recovery(binding_id)
                timeout_ms = resp.get("longpolling_timeout_ms")
                if isinstance(timeout_ms, (int, float)) and timeout_ms > 0:
                    poll_timeout = min(max(float(timeout_ms) / 1000.0, 10.0), 60.0)
                new_cursor = str(resp.get("get_updates_buf") or "")
                from app.channels.service_intake import process_inbound

                for msg in resp.get("msgs") or []:
                    if not isinstance(msg, dict) or is_self_message(msg, ilink_bot_id):
                        continue
                    # Leave the cursor unchanged on failure so the next poll can retry the entire batch.
                    process_inbound(binding, msg, db_engine=self._engine)
                if not self._persist_cursor(
                    binding_id,
                    new_cursor,
                    expected_revision=binding.config_revision,
                ):
                    return
            except Exception:
                logger.exception("WeChat polling thread failed binding=%s", binding_id)
                stop_flag.wait(backoff)
                backoff = min(backoff * 2, POLL_BACKOFF_MAX_SECONDS)
        with self._lock:
            self._clients.pop(binding_id, None)

    def _on_failure(
        self,
        binding_id: str,
        stop_flag: threading.Event,
        failures: int,
        backoff: float,
        exc: Exception,
    ) -> float:
        logger.warning("WeChat getupdates failed (%s consecutive failures) binding=%s: %s", failures, binding_id, exc)
        if failures >= POLL_FAILURE_CIRCUIT_THRESHOLD:
            logger.warning("Pausing WeChat getupdates for %ss after repeated failures binding=%s", POLL_FAILURE_CIRCUIT_SECONDS, binding_id)
            stop_flag.wait(POLL_FAILURE_CIRCUIT_SECONDS)
            return POLL_BACKOFF_START_SECONDS
        stop_flag.wait(backoff)
        return min(backoff * 2, POLL_BACKOFF_MAX_SECONDS)

    def _enter_session_recovery(self, binding_id: str, stop_flag: threading.Event) -> bool:
        """Recover from -14 with a bounded cooldown, preserving the token and cursor."""
        with channel_session(self._engine) as db:
            binding = db.get(ChannelBinding, binding_id)
            if not binding:
                return False
            config = dict(binding.config_json or {})
            failures = int(config.get("recovery_failures") or 0) + 1
            if failures >= RECOVERY_MAX_FAILURES:
                return False
            next_recovery_at = (
                utc_now() + timedelta(seconds=self._recovery_cooldown_seconds)
            ).isoformat()
        if not _patch_runtime_config(
            self._engine,
            binding_id,
            set_values={
                "session_expired": True,
                "recovery_failures": failures,
                "next_recovery_at": next_recovery_at,
            },
            binding_values={"connected": False},
        ):
            return False
        logger.warning(
            "WeChat token expired (-14, attempt %s/%s). Retrying the existing token after %.0fs binding=%s",
            failures,
            RECOVERY_MAX_FAILURES,
            self._recovery_cooldown_seconds,
            binding_id,
        )
        stop_flag.wait(self._recovery_cooldown_seconds)
        return not stop_flag.is_set() and not self._stopped.is_set()

    def _clear_session_recovery(self, binding_id: str) -> None:
        """Clear the expired state, retry count and recovery deadline after a successful poll."""
        with channel_session(self._engine) as db:
            binding = db.get(ChannelBinding, binding_id)
            if not binding:
                return
            config = dict(binding.config_json or {})
            if (
                not config.get("session_expired")
                and not config.get("recovery_failures")
                and "next_recovery_at" not in config
            ):
                return
        _patch_runtime_config(
            self._engine,
            binding_id,
            set_values={"session_expired": False, "recovery_failures": 0},
            remove_keys=("next_recovery_at",),
        )

    def _persist_cursor(
        self,
        binding_id: str,
        new_cursor: str,
        *,
        expected_revision: int | None = None,
    ) -> bool:
        return _patch_runtime_config(
            self._engine,
            binding_id,
            set_values={"get_updates_buf": new_cursor} if new_cursor else None,
            expected_revision=expected_revision,
            require_active=True,
            binding_values={"connected": True},
        )

    def _mark_session_expired(self, binding_id: str) -> None:
        marked = _patch_runtime_config(
            self._engine,
            binding_id,
            set_values={"session_expired": True, "get_updates_buf": ""},
            binding_values={"status": "expired", "connected": False},
        )
        if not marked:
            return
        # Notify the binding creator to sign in again after automated recovery fails.
        from app.channels.service_outbox import notify_binding_creator

        with channel_session(self._engine) as db:
            binding = db.get(ChannelBinding, binding_id)
            if binding:
                notify_binding_creator(db, binding, "The WeChat token expired. Scan the QR code on the Channels page to reconnect.")


register_channel_adapter("wechat", WeChatAdapter())
