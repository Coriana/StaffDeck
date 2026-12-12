from __future__ import annotations

from app.channels.storage import channel_session

import base64
import hashlib
import hmac
import logging
import struct
import time

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from defusedxml import ElementTree as ET
from defusedxml.common import DefusedXmlException
from fastapi import APIRouter, HTTPException, Query, Request, Response
from sqlmodel import Session, select

from app.channels import binding_lifecycle_lock
from app.channels.adapters.base import get_channel_adapter
from app.channels.adapters.wechat_kf import (
    WeChatKfAdapter,
    normalize_wechat_kf_message,
    wechat_kf_credentials,
)
from app.channels.service_durable_inbox import StageDisposition
from app.channels.service_identity import external_account_scope
from app.channels.service_intake import wake_staged_inbound_worker
from app.channels.service_wechat_kf_inbox import stage_wechat_kf_inbound
from app.db import engine
from app.db.models import ChannelBinding, WeChatKfAccount, utc_now

router = APIRouter(prefix="/api/channels/wechat-kf", tags=["wechat-kf"])

logger = logging.getLogger(__name__)
CALLBACK_TIMESTAMP_MAX_AGE_SECONDS = 5 * 60


def _callback_signature(token: str, timestamp: str, nonce: str, ciphertext: str) -> str:
    values = sorted((token, timestamp, nonce, ciphertext))
    return hashlib.sha1("".join(values).encode("utf-8")).hexdigest()


def _verify_callback(
    token: str,
    msg_signature: str,
    timestamp: str,
    nonce: str,
    ciphertext: str,
) -> None:
    try:
        callback_timestamp = int(timestamp)
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=403,
            detail="The WeChat callback timestamp must be an integer in Unix seconds.",
        ) from exc
    age_seconds = time.time() - callback_timestamp
    if age_seconds > CALLBACK_TIMESTAMP_MAX_AGE_SECONDS:
        raise HTTPException(
            status_code=403,
            detail=(
                "The WeChat callback has expired. The timestamp is behind server time by more than "
                f"{CALLBACK_TIMESTAMP_MAX_AGE_SECONDS} seconds"
            ),
        )
    if age_seconds < -CALLBACK_TIMESTAMP_MAX_AGE_SECONDS:
        raise HTTPException(
            status_code=403,
            detail=(
                "The WeChat callback timestamp is ahead of server time by more than "
                f"{CALLBACK_TIMESTAMP_MAX_AGE_SECONDS} seconds. Check the client clock."
            ),
        )
    expected = _callback_signature(token, timestamp, nonce, ciphertext)
    if not hmac.compare_digest(expected, msg_signature):
        raise HTTPException(status_code=403, detail="Invalid WeChat callback signature")


def _decrypt_callback_message(ciphertext: str, aes_key: str, corp_id: str) -> str:
    try:
        key = base64.urlsafe_b64decode(aes_key + "=")
        if len(key) != 32:
            raise ValueError("invalid AES key")
        encrypted = base64.b64decode(ciphertext, validate=True)
        decryptor = Cipher(algorithms.AES(key), modes.CBC(key[:16])).decryptor()
        padded = decryptor.update(encrypted) + decryptor.finalize()
        padding = padded[-1]
        if not 1 <= padding <= 32 or padded[-padding:] != bytes((padding,)) * padding:
            raise ValueError("invalid PKCS#7 padding")
        payload = padded[:-padding]
        content_length = struct.unpack("!I", payload[16:20])[0]
        content_end = 20 + content_length
        content = payload[20:content_end]
        receive_id = payload[content_end:].decode("utf-8")
        if receive_id != corp_id:
            raise ValueError("unexpected receive id")
        return content.decode("utf-8")
    except (ValueError, IndexError, struct.error, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=403, detail="Could not decrypt the WeChat callback.") from exc


def _callback_binding(
    binding_id: str, *, allow_pending: bool = False
) -> tuple[ChannelBinding, dict[str, str]]:
    with channel_session(engine) as db:
        binding = db.get(ChannelBinding, binding_id)
        allowed_status = {"active"}
        if allow_pending:
            allowed_status.add("pending")
        if not binding or binding.channel != "wechat_kf" or binding.status not in allowed_status:
            raise HTTPException(status_code=404, detail="WeChat Customer Service channel not found or disabled")
        credentials = wechat_kf_credentials(binding)
        db.expunge(binding)
    return binding, credentials


@router.get("/{binding_id}/callback")
def verify_callback_url(
    binding_id: str,
    msg_signature: str = Query(""),
    timestamp: str = Query(""),
    nonce: str = Query(""),
    echostr: str = Query(""),
) -> Response:
    """Verify the WeChat Customer Service callback URL."""
    if not all((msg_signature, timestamp, nonce, echostr)):
        raise HTTPException(status_code=400, detail="Missing WeChat callback verification parameters")
    binding, credentials = _callback_binding(binding_id, allow_pending=True)
    token = credentials.get("callback_token", "")
    aes_key = credentials.get("encoding_aes_key", "")
    corp_id = str((binding.config_json or {}).get("corp_id") or "")
    _verify_callback(token, msg_signature, timestamp, nonce, echostr)
    plaintext = _decrypt_callback_message(echostr, aes_key, corp_id)
    return Response(content=plaintext, media_type="text/plain")


def _xml_text(root: ET.Element, name: str) -> str:
    node = root.find(name)
    return str(node.text or "").strip() if node is not None else ""


def _parse_callback_xml(data: str | bytes) -> ET.Element:
    return ET.fromstring(
        data,
        forbid_dtd=True,
        forbid_entities=True,
        forbid_external=True,
    )


def _save_account_cursor(account_id: str, cursor: str) -> None:
    with channel_session(engine) as db:
        account = db.get(WeChatKfAccount, account_id)
        if not account:
            return
        account.sync_cursor = cursor
        account.last_sync_at = utc_now()
        account.last_error = None
        account.updated_at = utc_now()
        db.add(account)
        binding = db.get(ChannelBinding, account.binding_id)
        if binding:
            binding.connected = True
            binding.last_connected_at = utc_now()
            binding.updated_at = utc_now()
            db.add(binding)
        db.commit()


def _save_account_error(account_id: str, error: str) -> None:
    with channel_session(engine) as db:
        account = db.get(WeChatKfAccount, account_id)
        if not account:
            return
        account.last_error = error[:500]
        account.updated_at = utc_now()
        db.add(account)
        db.commit()


@router.post("/{binding_id}/callback")
async def receive_callback(
    binding_id: str,
    request: Request,
    msg_signature: str = Query(""),
    timestamp: str = Query(""),
    nonce: str = Query(""),
) -> Response:
    """Verify and decrypt the callback. Acknowledge it after durable storage."""
    if not all((msg_signature, timestamp, nonce)):
        raise HTTPException(status_code=400, detail="Missing WeChat callback parameters")
    binding, credentials = _callback_binding(binding_id, allow_pending=True)
    callback_config_revision = binding.config_revision
    logger.info("Received WeChat callback binding=%s", binding_id)
    try:
        envelope = _parse_callback_xml(await request.body())
    except (ET.ParseError, DefusedXmlException, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Invalid WeChat callback XML") from exc
    ciphertext = _xml_text(envelope, "Encrypt")
    if not ciphertext:
        raise HTTPException(status_code=400, detail="Missing Encrypt field in WeChat callback")
    _verify_callback(
        credentials.get("callback_token", ""),
        msg_signature,
        timestamp,
        nonce,
        ciphertext,
    )
    corp_id = str((binding.config_json or {}).get("corp_id") or "")
    plaintext = _decrypt_callback_message(
        ciphertext,
        credentials.get("encoding_aes_key", ""),
        corp_id,
    )
    try:
        event = _parse_callback_xml(plaintext)
    except (ET.ParseError, DefusedXmlException, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Invalid XML in decrypted WeChat response") from exc
    if _xml_text(event, "Event") != "kf_msg_or_event":
        return Response(content="success", media_type="text/plain")
    callback_token = _xml_text(event, "Token")
    open_kfid = _xml_text(event, "OpenKfId")
    if not callback_token or not open_kfid:
        raise HTTPException(status_code=403, detail="The WeChat callback does not match this binding.")

    with binding_lifecycle_lock(binding_id):
        # Re-read the cursor under the lock so concurrent callbacks cannot fetch the same page.
        binding, _credentials = _callback_binding(binding_id, allow_pending=True)
        if binding.config_revision != callback_config_revision:
            raise HTTPException(
                status_code=409,
                detail="The WeChat Customer Service channel changed. Retry the callback.",
            )
        with channel_session(engine) as db:
            account = db.exec(
                select(WeChatKfAccount).where(
                    WeChatKfAccount.binding_id == binding.id,
                    WeChatKfAccount.open_kfid == open_kfid,
                    WeChatKfAccount.status == "active",
                )
            ).first()
        if not account:
            logger.warning(
                "WeChat customer service account is unlinked binding=%s open_kfid=%s",
                binding.id,
                open_kfid,
            )
            raise HTTPException(status_code=403, detail="This customer service account is not linked to a StaffDeck channel.")
        adapter = get_channel_adapter("wechat_kf")
        if not isinstance(adapter, WeChatKfAdapter):
            raise HTTPException(status_code=503, detail="The WeChat Customer Service adapter is unavailable.")
        cursor = str(account.sync_cursor or "")
        corp_id = str((binding.config_json or {}).get("corp_id") or "").strip()
        scope = f"{corp_id}:{open_kfid}" if corp_id else external_account_scope(None, binding)
        staged = False
        for _ in range(20):
            try:
                data = adapter.sync_messages(
                    binding,
                    callback_token=callback_token,
                    cursor=cursor,
                    open_kfid=open_kfid,
                )
            except Exception as exc:
                _save_account_error(account.id, str(exc))
                logger.exception(
                    "WeChat Customer Service sync_msg failed binding=%s open_kfid=%s",
                    binding.id,
                    open_kfid,
                )
                raise
            if not isinstance(data, dict):
                error = "Invalid WeChat Customer Service sync_msg response"
                _save_account_error(account.id, error)
                raise HTTPException(status_code=503, detail=error)
            raw_messages = data.get("msg_list")
            if not isinstance(raw_messages, list):
                raise HTTPException(status_code=503, detail="Invalid WeChat Customer Service message list")
            logger.info(
                "WeChat Customer Service sync_msg succeeded binding=%s open_kfid=%s messages=%s has_more=%s",
                binding.id,
                open_kfid,
                len(raw_messages),
                data.get("has_more"),
            )
            for raw in raw_messages:
                if not isinstance(raw, dict):
                    logger.warning(
                        "Invalid WeChat message frame binding=%s open_kfid=%s",
                        binding.id,
                        open_kfid,
                    )
                    continue
                inbound = normalize_wechat_kf_message(raw, account_scope=scope)
                if inbound is None:
                    logger.info(
                        "Received WeChat message binding=%s open_kfid=%s msgid=%s msgtype=%s origin=%s",
                        binding.id,
                        open_kfid,
                        raw.get("msgid"),
                        raw.get("msgtype"),
                        raw.get("origin"),
                    )
                    continue
                result = stage_wechat_kf_inbound(
                    db_engine=engine,
                    binding_id=binding.id,
                    expected_revision=binding.config_revision,
                    account_scope=scope,
                    inbound=inbound,
                )
                if result.disposition not in {
                    StageDisposition.STAGED,
                    StageDisposition.DUPLICATE,
                }:
                    logger.error(
                        "Failed to stage WeChat message binding=%s open_kfid=%s event=%s error=%s",
                        binding.id,
                        open_kfid,
                        inbound.event_id,
                        result.error_code,
                    )
                    raise HTTPException(status_code=503, detail="Could not stage the WeChat Customer Service message.")
                logger.info(
                    "Staged WeChat message binding=%s open_kfid=%s event=%s disposition=%s",
                    binding.id,
                    open_kfid,
                    inbound.event_id,
                    result.disposition,
                )
                staged = staged or result.disposition == StageDisposition.STAGED
            try:
                has_more = int(data.get("has_more") or 0)
            except (TypeError, ValueError) as exc:
                _save_account_error(account.id, "Invalid has_more value in WeChat Customer Service sync_msg")
                raise HTTPException(
                    status_code=503,
                    detail="Invalid WeChat message pagination fields",
                ) from exc
            # Validate pagination metadata before advancing the per-account cursor.
            # A malformed provider response must be retried from the previous cursor.
            next_cursor = str(data.get("next_cursor") or cursor)
            if next_cursor:
                cursor = next_cursor
                _save_account_cursor(account.id, cursor)
            if has_more != 1:
                break
        else:
            raise HTTPException(status_code=503, detail="WeChat sync exceeded the maximum number of pages.")
    if staged:
        wake_staged_inbound_worker()
    return Response(content="success", media_type="text/plain")
