"""Enforce identity, command policy and preview confirmation for lark_cli.

Failures before dispatch use INVALID_ARGUMENTS and a detailed subcode so the
invoker can release the deduplication claim. After dispatch, preserve the
original error code and claim because the operation may have taken effect.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from typing import Any

from cryptography.fernet import InvalidToken
from sqlmodel import select

from app.channels.crypto import decrypt_channel_secret
from app.config import get_settings
from app.db.models import ChannelBinding, ChatSession, HarnessInvocationRecord
from app.lark_cli import background, policy
from app.lark_cli.provision import LarkCliProvisionError, ensure_lark_cli
from app.lark_cli.runner import (
    LarkCliRunError,
    configured_app_ids,
    ensure_configured,
    run_lark_cli,
    user_home_dir,
)

TOOL_NAME = "lark_cli"

LARK_CLI_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "args": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 1,
            "maxItems": 32,
            "description": (
                "lark-cli arguments without the executable name, for example "
                '["approval","approvals","search","--data","{\\"keyword\\":\\"Reimbursement\\"}"].'
            ),
        },
        "confirmed_form_digest": {
            "type": "string",
            "description": (
                "Required only for an explicit --data submission. Copy submission_digest from the "
                "dry run unchanged. Prefer omitting both this field and --data to replay the latest "
                "confirmed preview from this session."
            ),
        },
    },
    "required": ["args"],
    "additionalProperties": False,
}

LARK_CLI_DESCRIPTION = (
    "Use the official lark-cli for Feishu. Read-only commands such as approval approvals get "
    "--approval-code <code> are allowed after a risk check. Writes are limited to authentication, "
    "config init and approval creation. To switch users, run auth logout and sign in again. "
    "Configure an existing app with config init --app-id <id> --app-secret <secret> or create one "
    "with config init --new, share verification_url and repeat the command after confirmation. "
    "Run auth login --scope ... --no-wait --json. Send verification_url and wait for the user "
    "to authorize, then complete login with --device-code. Preview every approval with --dry-run. "
    "Show every field and ask for explicit confirmation. Only in the submission step, call "
    "approval instances create without --data to replay that preview. The system adds --yes and uuid."
)


def invoke_lark_cli(
    db: Any,
    *,
    tenant_id: str,
    session: ChatSession,
    task_frame_id: str,
    agent_id: str | None,
    arguments: dict[str, Any],
    active_skill: Any | None = None,
    active_step_id: str | None = None,
) -> dict[str, Any]:
    if not get_settings().lark_cli_enabled:
        return _precondition_failure(
            "LARK_CLI_DISABLED", "The lark-cli integration is disabled (settings.lark_cli_enabled)."
        )
    raw_args = arguments.get("args")
    if not isinstance(raw_args, list) or not raw_args:
        return _precondition_failure("LARK_CLI_ARGS_REQUIRED", "args must be a nonempty array of strings.")
    try:
        resolved = policy.resolve([str(item) for item in raw_args])
    except policy.LarkCliPolicyError as exc:
        return _precondition_failure(exc.code, exc.message)

    user_key = str(session.user_id or "").strip()
    if not user_key:
        return _precondition_failure(
            "LARK_CLI_USER_UNRESOLVED",
            "No StaffDeck user identity is available for this session. Cannot locate the Feishu login.",
        )
    credential_error, app_id, app_secret = _resolve_app_credentials(db, tenant_id, agent_id)
    if credential_error is not None:
        return credential_error

    argv = list(resolved.argv)
    # Inject the user identity for domain commands rather than relying on CLI defaults.
    if argv[0] == "approval" and not resolved.is_help:
        argv = _ensure_flag_pair(argv, "--as", "user")
    stashed_digest: str | None = None
    stashed_body: dict[str, Any] | None = None
    if resolved.is_help:
        pass  # --help is read-only and requires no further checks.
    elif resolved.rule.action == "gated_write" and not resolved.is_dry_run:
        if not _step_authorizes_submission(active_skill, active_step_id):
            # A step transition is recoverable. Do not report a failed submission before dispatch.
            return _precondition_failure(
                "LARK_CLI_SUBMIT_REQUIRES_SOP",
                "This step cannot submit approvals. This is not a task failure. Only an SOP submission "
                "step with lark_cli in capability_refs.tool_ids may submit. After confirmation, finish "
                "with next_step_id pointing to the submission step. There, first call approval instances "
                "create without --data to replay the confirmed preview. Login, queries and --dry-run "
                "remain available.",
            )
        try:
            gate_error, argv = _apply_submission_gate(
                db,
                session_id=session.id,
                task_frame_id=task_frame_id,
                arguments=arguments,
                resolved=resolved,
            )
        except policy.LarkCliPolicyError as exc:
            return _precondition_failure(exc.code, exc.message)
        if gate_error is not None:
            return gate_error
    elif resolved.rule.action == "gated_write" and resolved.is_dry_run:
        try:
            stashed_digest = policy.submission_digest(resolved.data_json)
            # Save the canonical form with the preview so later submission can reuse exact control IDs.
            body = policy.canonical_submission_body(resolved.data_json)
            stashed_body = body if isinstance(body, dict) else None
            if resolved.data_json is not None:
                # Serialize form data identically for preview and submission.
                argv = _replace_flag_value(
                    argv,
                    "--data",
                    json.dumps(
                        policy.wire_submission_data(resolved.data_json),
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                )
        except policy.LarkCliPolicyError as exc:
            return _precondition_failure(exc.code, exc.message)
        argv = _ensure_flag_pair(argv, "--as", "user")

    if argv[0] == "auth" and "--json" not in argv:
        argv.append("--json")

    try:
        binary = ensure_lark_cli()
    except LarkCliProvisionError as exc:
        return _precondition_failure("LARK_CLI_NOT_INSTALLED", str(exc))
    home = user_home_dir(tenant_id, user_key)
    if resolved.rule.prefix == ("config", "init") and not resolved.is_help:
        return _handle_config_init(binary, home, argv)
    if resolved.needs_risk_probe and not resolved.is_help:
        risk, help_text = _probe_command_risk(binary, home, resolved.rule.prefix)
        if risk != "read":
            detail = (
                f"the CLI classifies it as {risk}, which requires an explicit write policy"
                if risk
                else "Could not confirm this as a read-only command"
            )
            return _precondition_failure(
                "LARK_CLI_COMMAND_BLOCKED",
                f"Command {' '.join(resolved.rule.prefix)} is not in the command policy and {detail}. "
                "Only verified read-only commands (Risk: read) can run without a registered policy. "
                "Tell the user to contact an administrator. Do not suggest running this in a local "
                "terminal: it cannot access the managed Feishu login.",
            )
        if "--as" in help_text and "--as" not in argv:
            argv = [*argv, "--as", "user"]
    try:
        if app_id and app_secret:
            ensure_configured(binary, home, app_id=app_id, app_secret=app_secret)
        elif not configured_app_ids(home):
            # No app was found in the settings, an existing binding or the managed CLI profile.
            return _precondition_failure(
                "LARK_CLI_APP_NOT_CONFIGURED",
                "No Feishu application credentials are configured. For an existing app, request the "
                "App ID and App Secret from its details page and run config init --app-id <id> "
                "--app-secret <secret>. Otherwise run config init --new, send verification_url to "
                "the user, then run the same command again to check progress.",
            )
        if resolved.is_dry_run and isinstance(stashed_body, dict):
            # A local dry run does not contact the server. Validate controls against the definition before asking for confirmation.
            mismatch = _validate_form_structure(binary, home, stashed_body)
            if mismatch is not None:
                return mismatch
        result = run_lark_cli(
            binary,
            home,
            argv,
            timeout_seconds=resolved.rule.timeout_seconds,
            redact=(app_secret,),
        )
    except LarkCliRunError as exc:
        return {
            "success": False,
            "error": {"code": exc.code, "message": exc.message, "retryable": True},
        }
    finally:
        app_secret = ""

    return _translate(result, resolved, stashed_digest, stashed_body)


def _resolve_app_credentials(
    db: Any, tenant_id: str, agent_id: str | None
) -> tuple[dict[str, Any] | None, str, str]:
    """Reuse application credentials from an active Feishu binding when available."""

    binding = _feishu_binding(db, tenant_id, agent_id)
    if binding is None or not binding.credentials_enc:
        return None, "", ""
    app_id = str((binding.config_json or {}).get("app_id") or "").strip()
    if not app_id:
        return None, "", ""
    try:
        app_secret = decrypt_channel_secret(binding.credentials_enc)
    except (InvalidToken, ValueError, TypeError):
        return (
            _precondition_failure(
                "LARK_CLI_CREDENTIALS_UNREADABLE",
                "Cannot decrypt the Feishu app credentials. Check CHANNEL_SECRET and APP_SECRET.",
            ),
            "",
            "",
        )
    return None, app_id, app_secret


_RISK_CACHE: dict[tuple[str, tuple[str, ...]], tuple[str | None, str]] = {}
_RISK_CACHE_LOCK = threading.Lock()
_RISK_PATTERN = re.compile(r"(?im)^\s*Risk:\s*(read|write|high-risk-write)\b")


def _probe_command_risk(
    binary: Any, home: Any, prefix: tuple[str, ...]
) -> tuple[str | None, str]:
    """Read the risk classification from --help for an unregistered command."""

    key = (str(binary), tuple(prefix))
    with _RISK_CACHE_LOCK:
        if key in _RISK_CACHE:
            return _RISK_CACHE[key]
    try:
        result = run_lark_cli(
            binary, home, [*prefix, "--help"], timeout_seconds=20.0
        )
    except LarkCliRunError:
        return None, ""
    text = f"{result.stdout}\n{result.stderr}"
    match = _RISK_PATTERN.search(text)
    risk = match.group(1).lower() if match else None
    with _RISK_CACHE_LOCK:
        _RISK_CACHE[key] = (risk, text)
    return risk, text


_DEFINITION_CACHE: dict[tuple[str, str], tuple[float, list[Any]]] = {}
_DEFINITION_CACHE_LOCK = threading.Lock()
_DEFINITION_TTL_SECONDS = 600.0


def _validate_form_structure(
    binary: Any, home: Any, body: dict[str, Any]
) -> dict[str, Any] | None:
    """Return a preflight error on a confirmed mismatch with the approval definition."""

    approval_code = str(body.get("approval_code") or "").strip()
    form = body.get("form")
    if not approval_code or not isinstance(form, list):
        return None
    widgets = _approval_definition_widgets(binary, home, approval_code)
    if widgets is None:
        return None
    problems = policy.validate_form_against_definition(form, widgets)
    if not problems:
        return None
    return _precondition_failure(
        "LARK_CLI_FORM_MISMATCH",
        "The form does not match the approval definition. Fix these fields before --dry-run:\n- "
        + "\n- ".join(problems),
    )


def _approval_definition_widgets(
    binary: Any, home: Any, approval_code: str
) -> list[Any] | None:
    """Fetch and cache the approval control tree. Return None if retrieval fails."""

    key = (str(home), approval_code)
    now = time.monotonic()
    with _DEFINITION_CACHE_LOCK:
        cached = _DEFINITION_CACHE.get(key)
        if cached is not None and now - cached[0] < _DEFINITION_TTL_SECONDS:
            return cached[1]
    try:
        result = run_lark_cli(
            binary,
            home,
            [
                "approval",
                "approvals",
                "get",
                "--approval-code",
                approval_code,
                "--as",
                "user",
                "--json",
            ],
            timeout_seconds=30.0,
        )
    except LarkCliRunError:
        return None
    envelope = result.envelope if isinstance(result.envelope, dict) else {}
    data = envelope.get("data") if isinstance(envelope.get("data"), dict) else envelope
    form = data.get("form") if isinstance(data, dict) else None
    if isinstance(form, str):
        try:
            widgets = json.loads(form)
        except json.JSONDecodeError:
            return None
    else:
        widgets = form
    if not isinstance(widgets, list) or not widgets:
        return None
    with _DEFINITION_CACHE_LOCK:
        _DEFINITION_CACHE[key] = (now, widgets)
    return widgets


def _handle_config_init(binary: Any, home: Any, argv: list[str]) -> dict[str, Any]:
    """Route setup through the trusted configuration helpers.

    ``--new`` starts the browser flow in the background and returns a URL.
    For an existing app, ensure_configured passes the secret over stdin and
    redacts output. This cannot remove a secret already entered in chat.
    """

    if "--new" in argv:
        status = background.config_init_new_status(binary, home)
        if status.get("status") == "failed":
            return {
                "success": False,
                "error": {
                    "code": "LARK_CLI_CONFIG_INIT_FAILED",
                    "message": str(status.get("detail") or "Application creation failed."),
                    "retryable": True,
                },
            }
        return {"success": True, "data": status}
    app_id = str(_flag_value(argv, "--app-id") or "").strip()
    app_secret = str(_flag_value(argv, "--app-secret") or "").strip()
    if not app_id or not app_secret:
        return _precondition_failure(
            "LARK_CLI_CONFIG_ARGS_REQUIRED",
            "config init requires --app-id and --app-secret or --new to create an app.",
        )
    brand = str(_flag_value(argv, "--brand") or "feishu").strip() or "feishu"
    try:
        ensure_configured(binary, home, app_id=app_id, app_secret=app_secret, brand=brand)
    except LarkCliRunError as exc:
        return {
            "success": False,
            "error": {"code": exc.code, "message": exc.message, "retryable": True},
        }
    finally:
        app_secret = ""
    return {
        "success": True,
        "data": {
            "configured_app_ids": sorted(configured_app_ids(home)),
            "next_step": (
                "App credentials configured. Run auth status and start device-code login if needed."
            ),
        },
    }


def _flag_value(argv: list[str], flag: str) -> str | None:
    for index, token in enumerate(argv[:-1]):
        if token == flag:
            return argv[index + 1]
    return None


def _step_authorizes_submission(active_skill: Any | None, active_step_id: str | None) -> bool:
    """Only the active SOP submission step can authorize a write after preview."""

    if active_skill is None:
        return False
    from app.core.task_request_compiler import current_step_capability_refs

    refs = current_step_capability_refs(active_skill, active_step_id)
    tool_ids = {str(item).strip() for item in refs.get("tool_ids") or []}
    return TOOL_NAME in tool_ids or "builtin.lark_cli" in tool_ids


def _apply_submission_gate(
    db: Any,
    *,
    session_id: str,
    task_frame_id: str,
    arguments: dict[str, Any],
    resolved: policy.ResolvedCommand,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Replay the latest preview or match explicit data against a stored session digest."""

    argv = list(resolved.argv)
    confirmed = str(arguments.get("confirmed_form_digest") or "").strip()
    digest = policy.submission_digest(resolved.data_json)
    if digest:
        if not confirmed:
            return (
                _precondition_failure(
                    "LARK_CLI_CONFIRMATION_REQUIRED",
                    "Explicit --data requires confirmed_form_digest. Omit both to submit the latest "
                    "confirmed preview from this session.",
                ),
                argv,
            )
        if confirmed != digest:
            return (
                _precondition_failure(
                    "LARK_CLI_PREVIEW_DIGEST_MISMATCH",
                    "The form differs from confirmed_form_digest. Run --dry-run and confirm the changes.",
                ),
                argv,
            )
        if _find_preview_data(db, session_id, digest=digest) is None:
            return (
                _precondition_failure(
                    "LARK_CLI_PREVIEW_NOT_FOUND",
                    "No matching dry-run preview exists in this session. Preview and confirm the form first.",
                ),
                argv,
            )
        data_json = policy.wire_submission_data(dict(resolved.data_json or {}))
    else:
        cached = _find_preview_data(db, session_id, digest=confirmed or None)
        canonical = (cached or {}).get("canonical_data") if cached else None
        if not isinstance(canonical, dict):
            return (
                _precondition_failure(
                    "LARK_CLI_PREVIEW_NOT_FOUND",
                    "No preview to replay. Use --data with --dry-run, show all fields and obtain "
                    "explicit confirmation before submitting.",
                ),
                argv,
            )
        digest = str(cached.get("submission_digest") or "")
        data_json = policy.wire_submission_data(dict(canonical))
    data_json["uuid"] = _submission_uuid(task_frame_id, digest)
    argv = _replace_flag_value(
        argv, "--data", json.dumps(data_json, ensure_ascii=False, separators=(",", ":"))
    )
    argv = _ensure_flag_pair(argv, "--as", "user")
    argv.append("--yes")
    return None, argv


def _find_preview_data(
    db: Any, session_id: str, digest: str | None = None
) -> dict[str, Any] | None:
    """Return the most recent approval preview in this session, even across task frames."""

    rows = db.exec(
        select(HarnessInvocationRecord)
        .where(
            HarnessInvocationRecord.session_id == session_id,
            HarnessInvocationRecord.tool_name == TOOL_NAME,
            HarnessInvocationRecord.status == "completed",
        )
        .order_by(HarnessInvocationRecord.started_at.desc())  # type: ignore[attr-defined]
    ).all()
    for row in rows:
        cached = row.response_cache_json or {}
        data = cached.get("data")
        if not isinstance(data, dict) or not data.get("submission_digest"):
            continue
        if digest is not None and data.get("submission_digest") != digest:
            continue
        return data
    return None


def _translate(
    result: Any,
    resolved: policy.ResolvedCommand,
    stashed_digest: str | None,
    stashed_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    envelope = result.envelope
    if result.exit_code == 10:
        # Only this service may add --yes after explicit confirmation.
        return {
            "success": False,
            "error": {
                "code": "LARK_CLI_UNEXPECTED_CONFIRMATION",
                "message": "The CLI requires a confirmation flag that the system could not supply. Ask an administrator to check the command policy.",
                "retryable": False,
            },
        }
    # Prefer the explicit ok flag. Otherwise require exit code zero and no error field.
    if isinstance(envelope, dict):
        if "ok" in envelope:
            ok = bool(envelope.get("ok"))
        else:
            ok = result.exit_code == 0 and "error" not in envelope
    else:
        ok = result.exit_code == 0
    if ok:
        data: dict[str, Any] = {"envelope": envelope if envelope is not None else {}}
        if envelope is None and result.stdout.strip():
            data["stdout"] = result.stdout.strip()[:4_000]
        if stashed_digest:
            data["submission_digest"] = stashed_digest
            if stashed_body is not None:
                # Store the canonical form in the response cache for replay in the submission step.
                data["canonical_data"] = stashed_body
            data["next_step"] = (
                "Show all form fields and ask for explicit confirmation. Once confirmed, call "
                "approval instances create without --data in the submission step to replay this preview."
            )
        return {"success": True, "data": data}
    error = envelope.get("error") if isinstance(envelope, dict) else None
    if isinstance(error, dict):
        message = str(error.get("message") or "lark-cli returned an error.")
        hint = str(error.get("hint") or "").strip()
        if hint:
            message = f"{message} (Note: {hint})"
        subtype = str(error.get("subtype") or error.get("type") or "error")
        code = "LARK_CLI_" + subtype.upper()
        message += _form_error_guidance(message, subtype)
    else:
        tail = (result.stderr or result.stdout).strip()[-800:]
        message = f"lark-cli failed (exit {result.exit_code}): {tail}"
        code = "LARK_CLI_EXEC_FAILED"
    message += _auth_scopes_error_guidance(resolved.rule.prefix)
    retryable = resolved.rule.action != "gated_write" or resolved.is_dry_run
    return {
        "success": False,
        "error": {"code": code, "message": message, "retryable": retryable},
    }


def _auth_scopes_error_guidance(prefix: tuple[str, ...]) -> str:
    """A diagnostic permission failure does not imply missing approval permissions."""

    if prefix != ("auth", "scopes"):
        return ""
    return (
        " (auth scopes requires separate app management permissions. A diagnostic failure "
        "does not mean the task failed. If signed out, run auth login --scope <required scopes> "
        "--no-wait to start device authorization.)"
    )


def _form_error_guidance(message: str, subtype: str) -> str:
    """Explain how to correct rejected forms before requesting fresh confirmation."""

    if "Form control not found" in message or "widget" in message.lower():
        return (
            " (Use the IDs, types and structure returned by approvals get. Nest child controls "
            "in the value array of composite controls such as leaveGroupV2. Do not flatten them. "
            "Correct the form, repeat --dry-run and obtain confirmation.)"
        )
    if "RFC3339" in message:
        return (
            " (Check the date field. Use an RFC3339 timestamp with a time zone. Repeat --dry-run "
            "and confirm the corrected preview before submitting.)"
        )
    if "form" in message and ("invalid" in subtype.lower() or "Invalid parameter" in message):
        return (
            " (Use the option key from approvals get for radioV2/select, not the label. "
            "Preserve nested controls such as leaveGroupV2. Repeat --dry-run and request "
            "confirmation of the corrected form.)"
        )
    return ""


def _submission_uuid(task_frame_id: str, digest: str) -> str:
    seed = f"{task_frame_id}:{digest}".encode()
    return hashlib.sha256(seed).hexdigest()[:32]


def _feishu_binding(db: Any, tenant_id: str, agent_id: str | None) -> ChannelBinding | None:
    rows = db.exec(
        select(ChannelBinding).where(
            ChannelBinding.tenant_id == tenant_id,
            ChannelBinding.channel == "feishu",
            ChannelBinding.status == "active",
        )
    ).all()
    if not rows:
        return None
    if agent_id:
        for row in rows:
            if row.agent_id == agent_id:
                return row
    return rows[0]


def _ensure_flag_pair(argv: list[str], flag: str, value: str) -> list[str]:
    if flag in argv:
        return argv
    return [*argv, flag, value]


def _replace_flag_value(argv: list[str], flag: str, value: str) -> list[str]:
    result = list(argv)
    for index, token in enumerate(result[:-1]):
        if token == flag:
            result[index + 1] = value
            return result
    return [*result, flag, value]


def _precondition_failure(subcode: str, message: str) -> dict[str, Any]:
    # Keep the public error code stable for invalid-argument recovery.
    return {
        "success": False,
        "error": {
            "code": "INVALID_ARGUMENTS",
            "subcode": subcode,
            "message": message,
            "retryable": True,
        },
    }
