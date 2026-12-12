"""Validate lark-cli commands and normalize approval payloads before confirmation and replay."""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime


class LarkCliPolicyError(Exception):
    """Report a policy rejection with a stable error code for model recovery."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class CommandRule:
    prefix: tuple[str, ...]
    action: str  # "read" | "write" | "gated_write"
    allowed_flags: frozenset[str] = field(default_factory=frozenset)
    timeout_seconds: float = 60.0


_OUTPUT_FLAGS = frozenset({"--format", "--json", "--jq", "-q"})
_DATA_FLAGS = frozenset({"--data", "--params"})

_RULES: tuple[CommandRule, ...] = (
    CommandRule(("auth", "status"), "read", _OUTPUT_FLAGS),
    CommandRule(("auth", "check"), "read", _OUTPUT_FLAGS | {"--scope"}),
    # Only local credential operations are exempt. Remote writes require explicit confirmation.
    CommandRule(
        ("auth", "login"),
        "write",
        _OUTPUT_FLAGS
        | {"--scope", "--domain", "--recommend", "--exclude", "--no-wait", "--device-code"},
        timeout_seconds=120.0,
    ),
    CommandRule(("auth", "logout"), "write", _OUTPUT_FLAGS),
    CommandRule(("auth", "scopes"), "read", _OUTPUT_FLAGS),
    # The service passes the secret to the CLI on stdin and redacts it from output.
    CommandRule(
        ("config", "init"),
        "write",
        _OUTPUT_FLAGS | {"--new", "--app-id", "--app-secret", "--brand", "--lang"},
        timeout_seconds=90.0,
    ),
    CommandRule(
        ("approval", "approvals", "search"), "read", _OUTPUT_FLAGS | _DATA_FLAGS | {"--as"}
    ),
    CommandRule(
        ("approval", "approvals", "get"), "read", _OUTPUT_FLAGS | _DATA_FLAGS | {"--as"}
    ),
    CommandRule(
        ("approval", "instances", "create"),
        "gated_write",
        _OUTPUT_FLAGS | _DATA_FLAGS | {"--as", "--dry-run"},
    ),
    CommandRule(("approval", "instances", "get"), "read", _OUTPUT_FLAGS | _DATA_FLAGS | {"--as"}),
    CommandRule(
        ("approval", "instances", "initiated"),
        "read",
        _OUTPUT_FLAGS | _DATA_FLAGS | {"--as"},
    ),
    CommandRule(("approval", "tasks", "query"), "read", _OUTPUT_FLAGS | _DATA_FLAGS | {"--as"}),
    CommandRule(("schema",), "read", _OUTPUT_FLAGS),
    CommandRule(("skills", "list"), "read", _OUTPUT_FLAGS),
    CommandRule(("skills", "read"), "read", _OUTPUT_FLAGS),
)

_MAX_ARGS = 32
_MAX_ARG_CHARS = 8_000
_HELP_ALLOWED_DOMAINS = {"auth", "approval", "schema", "skills", "config"}


@dataclass(frozen=True)
class ResolvedCommand:
    rule: CommandRule
    argv: tuple[str, ...]
    is_dry_run: bool
    is_help: bool
    data_json: dict[str, object] | None
    # The service checks the CLI risk classification for unregistered commands.
    needs_risk_probe: bool = False

    @property
    def is_side_effect_write(self) -> bool:
        if self.rule.action == "read" or self.is_help:
            return False
        return not self.is_dry_run


def resolve(args: list[str]) -> ResolvedCommand:
    """Validate the proposed arguments and return the applicable policy."""

    if not args:
        raise LarkCliPolicyError("LARK_CLI_EMPTY_COMMAND", "args cannot be empty.")
    if len(args) > _MAX_ARGS:
        raise LarkCliPolicyError("LARK_CLI_TOO_MANY_ARGS", f"Too many arguments. Maximum: {_MAX_ARGS}.")
    normalized: list[str] = []
    for item in args:
        text = str(item or "")
        if not text.strip():
            raise LarkCliPolicyError("LARK_CLI_BLANK_ARG", "args cannot include blank entries.")
        if len(text) > _MAX_ARG_CHARS:
            raise LarkCliPolicyError(
                "LARK_CLI_ARG_TOO_LONG", f"Individual parameters exceeded {_MAX_ARG_CHARS} characters."
            )
        if "\x00" in text or "\n" in text or "\r" in text:
            raise LarkCliPolicyError("LARK_CLI_ILLEGAL_CHARS", "Parameters contain illegal control characters.")
        normalized.append(text)

    rule = _match_rule(normalized)
    if rule is None:
        # Allow read-only help under an approved command so the model can inspect its options.
        if (
            normalized[0] in _HELP_ALLOWED_DOMAINS
            and normalized[-1] in {"--help", "-h"}
            and all(not item.startswith("-") for item in normalized[:-1])
        ):
            help_rule = CommandRule(tuple(normalized[:-1]), "read", frozenset({"--help"}))
            return ResolvedCommand(
                rule=help_rule,
                argv=tuple(normalized),
                is_dry_run=False,
                is_help=True,
                data_json=None,
            )
        return _resolve_dynamic_candidate(normalized)
    if rule.action == "read":
        flag_values = _validate_relaxed(normalized[len(rule.prefix):])
    else:
        flag_values = _validate_flags(normalized[len(rule.prefix):], rule)
    data_json = (
        _parse_data_json(flag_values.get("--data"))
        if rule.action == "gated_write"
        else None
    )
    return ResolvedCommand(
        rule=rule,
        argv=tuple(normalized),
        is_dry_run="--dry-run" in flag_values,
        is_help="--help" in flag_values,
        data_json=data_json,
    )


def _resolve_dynamic_candidate(normalized: list[str]) -> ResolvedCommand:
    """Delegate unregistered commands to the service for a CLI risk check."""

    domain = normalized[0]
    if domain in {"api", "config"}:
        raise LarkCliPolicyError(
            "LARK_CLI_COMMAND_BLOCKED",
            "This command is blocked. Raw API calls and config commands other than config init are unavailable.",
        )
    prefix: list[str] = []
    for token in normalized:
        if token.startswith("-"):
            break
        prefix.append(token)
    if not prefix:
        raise LarkCliPolicyError(
            "LARK_CLI_COMMAND_BLOCKED", "Unrecognized lark-cli command."
        )
    if tuple(prefix[:2]) == ("auth", "qrcode"):
        # Guide callers to the supported device login flow instead of rendering a QR code.
        raise LarkCliPolicyError(
            "LARK_CLI_COMMAND_BLOCKED",
            "auth qrcode cannot display a terminal QR code in this console. "
            "Send the verification_url from auth login directly to the user.",
        )
    flag_values = _validate_relaxed(normalized[len(prefix):])
    return ResolvedCommand(
        rule=CommandRule(tuple(prefix), "read", frozenset()),
        argv=tuple(normalized),
        is_dry_run="--dry-run" in flag_values,
        is_help="--help" in flag_values,
        data_json=None,
        needs_risk_probe=True,
    )


def _validate_relaxed(rest: list[str]) -> dict[str, str | None]:
    """Permit read-only command flags subject to the global restrictions."""

    values: dict[str, str | None] = {}
    previous_flag: str | None = None
    for token in rest:
        if token in {"--help", "-h"}:
            values["--help"] = None
            previous_flag = None
            continue
        if token in {"--yes", "-y"}:
            raise LarkCliPolicyError(
                "LARK_CLI_YES_NOT_ALLOWED",
                "Do not pass --yes. StaffDeck adds it after confirmation.",
            )
        if token.startswith("-") and len(token) > 1:
            values[token] = None
            previous_flag = token
            continue
        if token == "-" or token.startswith("@"):
            raise LarkCliPolicyError(
                "LARK_CLI_FILE_REF_BLOCKED",
                "Pass inline values instead of @file or - (stdin).",
            )
        if previous_flag is not None:
            values[previous_flag] = token
            previous_flag = None
        # Leave positional arguments to the CLI when the rule allows them.
    as_value = values.get("--as")
    if "--as" in values and as_value not in (None, "user"):
        raise LarkCliPolicyError(
            "LARK_CLI_IDENTITY_BLOCKED", "This command only supports --as user."
        )
    return values


def canonical_submission_body(data_json: dict[str, object] | None) -> dict[str, object] | None:
    """Normalize form arrays and JSON strings into the same logical submission."""

    if not isinstance(data_json, dict) or not data_json:
        return None
    body: dict[str, object] = {
        key: value for key, value in data_json.items() if key != "uuid"
    }
    structure = _parsed_form_structure(body.get("form"))
    if structure is not None:
        body["form"] = structure
    return body


def wire_submission_data(data_json: dict[str, object]) -> dict[str, object]:
    """Serialize the normalized form as the JSON string required by the approval API."""

    wire = dict(data_json)
    structure = _parsed_form_structure(wire.get("form"))
    if structure is not None:
        wire["form"] = json.dumps(structure, ensure_ascii=False, separators=(",", ":"))
    return wire


def _parsed_form_structure(form: object) -> object | None:
    """Parse and normalize dates in the structure of a submitted form."""

    if isinstance(form, str):
        try:
            structure = json.loads(form)
        except json.JSONDecodeError as exc:
            raise LarkCliPolicyError(
                "LARK_CLI_FORM_INVALID_JSON", f"Invalid form JSON: {exc}"
            )
    elif isinstance(form, (list, dict)):
        structure = copy.deepcopy(form)
    else:
        return None
    _normalize_form_dates(structure)
    return structure


def _normalize_form_dates(structure: object) -> None:
    """Normalize date and dateInterval values recursively within composite controls."""

    controls = structure if isinstance(structure, list) else [structure]
    for control in controls:
        if not isinstance(control, dict):
            continue
        control_type = str(control.get("type") or "")
        value = control.get("value")
        if control_type == "date" and isinstance(value, str):
            control["value"] = _rfc3339(value)
        elif control_type == "dateInterval" and isinstance(value, dict):
            for key in ("start", "end"):
                if isinstance(value.get(key), str):
                    value[key] = _rfc3339(value[key])
        elif isinstance(value, list):
            _normalize_form_dates(value)


def _rfc3339(text: str) -> str:
    """Convert an ISO date to RFC3339, assuming local time when no offset is supplied."""

    try:
        parsed = datetime.fromisoformat(text.strip())
    except ValueError:
        return text
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed.isoformat(timespec="seconds")


def validate_form_against_definition(
    form: object, definition_widgets: object
) -> list[str]:
    """Check control IDs, types, nesting and option keys against the form definition before dry-run."""

    if not isinstance(form, list) or not isinstance(definition_widgets, list):
        return []
    # Map each control ID to its definition and enclosing composite control.
    index: dict[str, tuple[dict[str, object], str | None]] = {}

    def _walk(widgets: list[object], parent: str | None) -> None:
        for widget in widgets:
            if not isinstance(widget, dict) or not widget.get("id"):
                continue
            widget_id = str(widget["id"])
            index.setdefault(widget_id, (widget, parent))
            value = widget.get("value")
            if isinstance(value, list) and any(
                isinstance(child, dict) and child.get("id") for child in value
            ):
                _walk(value, widget_id)

    _walk(definition_widgets, None)
    errors: list[str] = []

    def _check(controls: list[object], parent: str | None) -> None:
        for control in controls:
            if not isinstance(control, dict):
                continue
            control_id = str(control.get("id") or "")
            if not control_id:
                errors.append("A form control is missing its ID.")
                continue
            entry = index.get(control_id)
            if entry is None:
                errors.append(
                    f"Unknown control ID {control_id!r}. Use the IDs returned by approvals get."
                )
                continue
            spec, expected_parent = entry
            if expected_parent != parent:
                if expected_parent and not parent:
                    errors.append(
                        f"Embed control {control_id!r} in the value array of {expected_parent!r}, "
                        "not at the top level of form."
                    )
                else:
                    errors.append(
                        f"Control {control_id!r} has the wrong parent. Expected {expected_parent or 'the form root'}."
                    )
            spec_type = str(spec.get("type") or "")
            control_type = str(control.get("type") or "")
            if spec_type and control_type and control_type != spec_type:
                errors.append(
                    f"Control {control_id!r} requires type {spec_type!r}, received {control_type!r}."
                )
            value = control.get("value")
            option = spec.get("option")
            if isinstance(option, list) and option:
                keys = {
                    str(item.get("value"))
                    for item in option
                    if isinstance(item, dict)
                }
                by_text = {
                    str(item.get("text")): str(item.get("value"))
                    for item in option
                    if isinstance(item, dict)
                }
                candidates = (
                    [value]
                    if isinstance(value, str)
                    else [v for v in value if isinstance(v, str)]
                    if isinstance(value, list)
                    else []
                )
                for candidate in candidates:
                    if candidate not in keys:
                        hint = (
                            f"; for {candidate!r}, use key "
                            f"{by_text[candidate]!r}"
                            if candidate in by_text
                            else ""
                        )
                        errors.append(
                            f"Control {control_id!r} requires an option key from {sorted(keys)}, not a label{hint}."
                        )
            spec_children = spec.get("value")
            if isinstance(spec_children, list) and any(
                isinstance(child, dict) and child.get("id")
                for child in spec_children
            ):
                if isinstance(value, list):
                    _check(value, control_id)
                else:
                    errors.append(
                        f"The value of composite control {control_id!r} must be an array of child controls."
                    )

    _check(form, None)
    return errors


def submission_digest(data_json: dict[str, object] | None) -> str | None:
    """Digest the canonical form so equivalent payload encodings share a signature."""

    body = canonical_submission_body(data_json)
    if body is None:
        return None
    canonical = json.dumps(body, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def logical_write_signature(arguments: dict[str, object]) -> str | None:
    """Sign actual gated writes only. Device login polling and dry runs have no business side effects."""

    raw_args = arguments.get("args")
    if not isinstance(raw_args, list):
        return None
    try:
        resolved = resolve([str(item) for item in raw_args])
    except LarkCliPolicyError:
        return None
    if resolved.rule.action != "gated_write" or not resolved.is_side_effect_write:
        return None
    try:
        digest = submission_digest(resolved.data_json) or ""
    except LarkCliPolicyError:
        return None
    canonical = json.dumps(
        {
            "prefix": list(resolved.rule.prefix),
            "digest": digest,
            # Equivalent writes have the same signature regardless of command-line encoding.
        },
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _match_rule(argv: list[str]) -> CommandRule | None:
    for rule in _RULES:
        if tuple(argv[: len(rule.prefix)]) == rule.prefix:
            return rule
    return None


def _validate_flags(rest: list[str], rule: CommandRule) -> dict[str, str | None]:
    """Accept only declared flags and their values after the command prefix."""

    values: dict[str, str | None] = {}
    index = 0
    # Help is read-only for approved commands.
    boolean_flags = {"--json", "--dry-run", "--no-wait", "--recommend", "--new", "--help", "-h"}
    while index < len(rest):
        token = rest[index]
        if token in {"--help", "-h"}:
            values["--help"] = None
            index += 1
            continue
        if token in {"--yes", "-y"}:
            raise LarkCliPolicyError(
                "LARK_CLI_YES_NOT_ALLOWED",
                "Do not pass --yes. StaffDeck adds it after confirmation.",
            )
        if not token.startswith("-"):
            # Schema and skill commands accept a positional name.
            if rule.prefix[0] in {"schema", "skills"} and "positional" not in values:
                values["positional"] = token
                index += 1
                continue
            raise LarkCliPolicyError(
                "LARK_CLI_UNEXPECTED_ARG", f"Command does not accept positional arguments: {token!r}."
            )
        if token not in rule.allowed_flags:
            raise LarkCliPolicyError(
                "LARK_CLI_FLAG_BLOCKED", f"Flag {token!r} is not allowed for this command."
            )
        if token in boolean_flags:
            values[token] = None
            index += 1
            continue
        if index + 1 >= len(rest):
            raise LarkCliPolicyError("LARK_CLI_FLAG_VALUE_MISSING", f"Missing value for {token}.")
        value = rest[index + 1]
        if token in _DATA_FLAGS and (value.startswith("@") or value == "-"):
            raise LarkCliPolicyError(
                "LARK_CLI_FILE_REF_BLOCKED",
                "--data and --params require inline JSON. File references and stdin are not supported.",
            )
        if token == "--as" and value != "user":
            raise LarkCliPolicyError(
                "LARK_CLI_IDENTITY_BLOCKED", "This command only supports --as user."
            )
        values[token] = value
        index += 2
    return values


def _parse_data_json(raw: str | None) -> dict[str, object] | None:
    if raw is None:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LarkCliPolicyError("LARK_CLI_DATA_INVALID_JSON", f"Invalid JSON in --data: {exc}")
    if not isinstance(parsed, dict):
        raise LarkCliPolicyError("LARK_CLI_DATA_NOT_OBJECT", "--data must be a JSON object.")
    if "uuid" in parsed:
        raise LarkCliPolicyError(
            "LARK_CLI_UUID_NOT_ALLOWED",
            "Omit uuid. StaffDeck generates the idempotency key.",
        )
    return parsed
