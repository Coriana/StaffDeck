"""Read a Feishu document in the requesting StaffDeck user's managed CLI profile."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html import unescape
from pathlib import Path
from urllib.parse import urlsplit

from sqlmodel import Session

from app.config import get_settings
from app.lark_cli.provision import LarkCliProvisionError, ensure_lark_cli
from app.lark_cli.runner import LarkCliRunError, configured_app_ids, ensure_configured
from app.lark_cli.runner import run_lark_cli, user_home_dir
from app.lark_cli.service import _resolve_app_credentials

FEISHU_DISCOVERY_SCOPE = "search:docs:read"
FEISHU_RECENT_DAYS = 30


@dataclass(frozen=True)
class FeishuDocument:
    title: str
    markdown: str
    source_url: str
    token: str
    revision: str | None = None


def _document_url(url: str) -> tuple[str, str]:
    try:
        parsed = urlsplit(url.strip())
        host = parsed.hostname or ""
        valid_origin = parsed.scheme == "https" and parsed.netloc.lower() == host
    except ValueError:
        valid_origin = False
        host = ""
    if not valid_origin or not any(
        host == domain or host.endswith(f".{domain}")
        for domain in ("feishu.cn", "larksuite.com")
    ):
        raise ValueError("Use an HTTPS link to a Feishu document or knowledge base.")
    match = re.fullmatch(r"/(docx|wiki)/([A-Za-z0-9]{8,128})/?", parsed.path)
    if not match:
        raise ValueError("Use a Feishu document link or a knowledge base link that points to a document.")
    kind, token = match.groups()
    return f"https://{host}/{kind}/{token}", token


def personal_cli(
    db: Session, *, tenant_id: str, user_id: str, agent_id: str | None = None,
) -> tuple[Path, Path, str]:
    if not get_settings().lark_cli_enabled:
        raise LarkCliRunError("LARK_CLI_DISABLED", "This deployment does not support reading Feishu documents.")
    home = user_home_dir(tenant_id, user_id)
    app_id = ""
    app_secret = ""
    if not configured_app_ids(home):
        error, app_id, app_secret = _resolve_app_credentials(db, tenant_id, agent_id)
        if error or not app_id or not app_secret:
            raise LarkCliRunError(
                "FEISHU_AUTH_REQUIRED", "Connect your Feishu account and grant access to cloud documents."
            )
    try:
        binary = ensure_lark_cli()
    except LarkCliProvisionError as exc:
        raise LarkCliRunError("LARK_CLI_NOT_INSTALLED", str(exc)) from exc
    if app_id:
        ensure_configured(binary, home, app_id=app_id, app_secret=app_secret)
    return binary, home, app_secret


def _fetch_document(
    binary: Path, home: Path, source_url: str, secret: str, *, outline: bool = False,
) -> dict:
    argv = ["docs", "+fetch", "--doc", source_url, "--doc-format", "markdown", "--as", "user"]
    if outline:
        argv.extend(["--scope", "outline"])

    result = run_lark_cli(
        binary,
        home,
        argv,
        timeout_seconds=45,
        redact=(secret,),
    )
    envelope = result.envelope or {}
    if result.exit_code or envelope.get("ok") is not True:
        raise LarkCliRunError(
            "FEISHU_DOCUMENT_UNREADABLE",
            "Could not read this Feishu document. Authorize StaffDeck with an account that has access to it.",
        )
    data = envelope.get("data")
    document = data.get("document") if isinstance(data, dict) else None
    if not isinstance(document, dict):
        raise LarkCliRunError("FEISHU_INVALID_DOCUMENT", "Feishu did not return a readable document.")
    return document


def read_feishu_document(
    db: Session, *, tenant_id: str, user_id: str, agent_id: str | None, url: str,
) -> FeishuDocument:
    source_url, token = _document_url(url)
    binary, home, secret = personal_cli(db, tenant_id=tenant_id, user_id=user_id, agent_id=agent_id)
    document = _fetch_document(binary, home, source_url, secret)
    content = document.get("content")
    if not isinstance(content, str):
        raise LarkCliRunError("FEISHU_INVALID_DOCUMENT", "Feishu did not return readable document content.")
    markdown = content.strip()
    title_match = re.match(r"<title>([^<]*)</title>\s*", markdown)
    title = "Feishu Document"
    if title_match:
        title = unescape(title_match.group(1)).strip() or title
        markdown = markdown[title_match.end():].strip()
    if not markdown:
        raise LarkCliRunError("FEISHU_EMPTY_DOCUMENT", "This Feishu document has no content to import.")
    return FeishuDocument(title[:200], markdown, source_url, token, _revision(document))


def read_feishu_revision(binary: Path, home: Path, secret: str, url: str) -> str | None:
    source_url, _ = _document_url(url)
    return _revision(_fetch_document(binary, home, source_url, secret, outline=True))


def discover_recent_feishu_documents(binary: Path, home: Path, secret: str) -> list[str]:
    """Find recent work by the authenticated original creator."""
    end = datetime.now(UTC).replace(microsecond=0)
    start = end - timedelta(days=FEISHU_RECENT_DAYS)
    args = [
        "drive", "+search", "--as", "user", "--created-by-me",
        "--doc-types", "docx,wiki", "--sort", "edit_time", "--page-size", "20",
        "--edited-since", start.isoformat(), "--edited-until", end.isoformat(),
    ]
    urls: dict[str, None] = {}
    page_tokens: set[str] = set()
    next_page: list[str] = []
    for _ in range(5):
        result = run_lark_cli(
            binary, home, [*args, *next_page], timeout_seconds=25, redact=(secret,),
        )
        envelope = result.envelope or {}
        data = envelope.get("data", envelope)
        results = data.get("results") if isinstance(data, dict) else None
        if result.exit_code or envelope.get("ok") is False or not isinstance(results, list):
            error = envelope.get("error")
            if isinstance(error, dict) and error.get("subtype") == "missing_scope":
                raise LarkCliRunError("TWIN_FEISHU_DISCOVERY_REQUIRED", "Grant permission to search Feishu documents.")
            raise LarkCliRunError("TWIN_FEISHU_DISCOVERY_FAILED", "Could not retrieve recent Feishu documents.")
        for item in results:
            if not isinstance(item, dict):
                continue
            meta = item.get("result_meta")
            url = (meta.get("url") if isinstance(meta, dict) else None) or item.get("url")
            if isinstance(url, str):
                try:
                    canonical, _ = _document_url(url)
                except ValueError:
                    continue
                urls[canonical] = None
        token = data.get("page_token")
        if not data.get("has_more") or not isinstance(token, str) or not token or token in page_tokens:
            break
        page_tokens.add(token)
        next_page = ["--page-token", token]
    return list(urls)


def _revision(document: dict) -> str | None:
    value = document.get("revision_id")
    return str(value) if isinstance(value, (int, str)) else None
