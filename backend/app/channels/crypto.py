from __future__ import annotations

import base64
import hashlib
import logging

from cryptography.fernet import Fernet

from app.config import get_settings

logger = logging.getLogger(__name__)

_warned_fallback_key = False


def _fernet_key() -> bytes:
    """Channel certificate encryption key: CHANNEL_SECRET By default APP_SECRET Pumpkin (Only develop the bottom)."""
    global _warned_fallback_key
    settings = get_settings()
    secret = settings.channel_secret
    if not secret:
        if not _warned_fallback_key:
            _warned_fallback_key = True
            logger.warning("CHANNEL_SECRET is unset. Encrypting channel credentials with a key derived from APP_SECRET. Set CHANNEL_SECRET in production.")
        secret = f"{settings.app_secret}:channel"
    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def encrypt_channel_secret(plaintext: str) -> str:
    return Fernet(_fernet_key()).encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_channel_secret(token: str) -> str:
    return Fernet(_fernet_key()).decrypt(token.encode("utf-8")).decode("utf-8")
