"""Side-effect-free connection test for the enterprise permission centre (Base).

Used by the admin "Test connection" button and by the restart preflight, so an operator
never restarts into BUSINESS_BASE with a URL or token that cannot work. Every
call here is a read on Base:

- ``GET /health`` / ``GET /ready``            (unauthenticated liveness)
- ``POST /internal/v1/authz/agents/public/list``  (decision-scope read; proves the decision token)
- ``POST /internal/v1/identity/oauth/token``  (client credentials; only if identity is configured)
- ``POST /internal/v1/authz/check``           (optional: is *this* admin known to Base at all)
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from time import perf_counter
from typing import Any

import httpx

from staffdeck_harness.modules.config import BaseConnection
from staffdeck_harness.security.business_base import canonical_id


@dataclass
class PreflightCheck:
    name: str
    ok: bool | None           # None = skipped / informational
    message: str
    status: int | None = None
    latency_ms: float | None = None
    fatal: bool = True
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class PreflightReport:
    ok: bool
    checks: list[PreflightCheck]
    authz_revision: str | None = None
    tested_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "checks": [asdict(c) for c in self.checks], "authz_revision": self.authz_revision, "tested_at": self.tested_at}

    def first_failure(self) -> str | None:
        for c in self.checks:
            if c.fatal and c.ok is False:
                return c.message
        return None


def _new_client(timeout: float) -> httpx.Client:
    """Factory (patched in tests)."""

    return httpx.Client(timeout=timeout, follow_redirects=False)


def _timed(fn):
    started = perf_counter()
    try:
        return fn(), round((perf_counter() - started) * 1000, 1), None
    except httpx.TimeoutException as exc:
        return None, round((perf_counter() - started) * 1000, 1), f"Connection timed out ({exc.__class__.__name__})"
    except httpx.HTTPError as exc:
        return None, round((perf_counter() - started) * 1000, 1), f"Cannot connect ({exc.__class__.__name__}: {exc})"


def preflight_base(conn: BaseConnection, *, tenant_id: str | None = None, principal_id: str | None = None, client: httpx.Client | None = None) -> PreflightReport:
    checks: list[PreflightCheck] = []
    url = (conn.authz_url or "").rstrip("/")
    timeout = float(conn.timeout_seconds or 3.0)
    http = client or _new_client(timeout)
    revision: str | None = None

    if not url or not url.startswith(("http://", "https://")):
        checks.append(PreflightCheck("Authorization service URL", False, "Enter an HTTP or HTTPS URL for the authorization service."))
        return PreflightReport(ok=False, checks=checks, tested_at=_now())
    checks.append(PreflightCheck("Authorization service URL", True, url))
    if not conn.decision_token:
        checks.append(PreflightCheck("Decision token", False, "Enter a decision token."))
        return PreflightReport(ok=False, checks=checks, tested_at=_now())

    # 1. liveness
    resp, ms, err = _timed(lambda: http.get(f"{url}/health"))
    if err or resp is None:
        checks.append(PreflightCheck("Authorization service health", False, f"Authorization service at {url}: {err}", latency_ms=ms))
        return PreflightReport(ok=False, checks=checks, tested_at=_now())
    body = _json(resp)
    if resp.status_code == 200 and (not isinstance(body, dict) or body.get("status") in (None, "ok")):
        name = body.get("service") if isinstance(body, dict) else None
        checks.append(PreflightCheck("Authorization service health", True, f"{name or 'Authorization service'} is healthy.", status=200, latency_ms=ms))
    else:
        checks.append(PreflightCheck("Authorization service health", False, f"Health check returned {resp.status_code}", status=resp.status_code, latency_ms=ms))
        return PreflightReport(ok=False, checks=checks, tested_at=_now())

    # 2. readiness (non-fatal — some gateways do not expose it)
    resp, ms, err = _timed(lambda: http.get(f"{url}/ready"))
    if err or resp is None:
        checks.append(PreflightCheck("Authorization service readiness", None, f"Unable to check ({err})", latency_ms=ms, fatal=False))
    elif resp.status_code == 200:
        checks.append(PreflightCheck("Authorization service readiness", True, "Ready", status=200, latency_ms=ms, fatal=False))
    elif resp.status_code == 404:
        checks.append(PreflightCheck("Authorization service readiness", None, "This deployment does not expose /ready. Check skipped.", status=404, latency_ms=ms, fatal=False))
    else:
        checks.append(PreflightCheck("Authorization service readiness", False, f"Not ready ({resp.status_code})", status=resp.status_code, latency_ms=ms, fatal=False))

    # 3. decision token — a read-only decision-scope endpoint
    probe_tenant = canonical_id(tenant_id or "preflight")
    resp, ms, err = _timed(lambda: http.post(
        f"{url}/internal/v1/authz/agents/public/list",
        json={"tenant_id": probe_tenant, "request_id": f"preflight-{uuid.uuid4().hex}"},
        headers={"X-Base-Service-Token": conn.decision_token, "X-Request-ID": uuid.uuid4().hex},
    ))
    if err or resp is None:
        checks.append(PreflightCheck("Decision token", False, f"Authorization service: {err}", latency_ms=ms))
        return PreflightReport(ok=False, checks=checks, tested_at=_now())
    body = _json(resp)
    if resp.status_code == 200:
        revision = str(body.get("revision")) if isinstance(body, dict) and body.get("revision") is not None else None
        checks.append(PreflightCheck("Decision token", True, f"The token is valid (policy version: {revision or 'unknown'}).", status=200, latency_ms=ms, detail={"revision": revision}))
    elif resp.status_code == 401:
        checks.append(PreflightCheck("Decision token", False, "The authorization service rejected this decision token (401).", status=401, latency_ms=ms))
    elif resp.status_code == 403:
        checks.append(PreflightCheck("Decision token", False, "A control token was supplied instead of a decision token (403).", status=403, latency_ms=ms))
    elif resp.status_code in (502, 503, 504):
        checks.append(PreflightCheck("Decision token", False, f"Authorization service temporarily unavailable ({resp.status_code})", status=resp.status_code, latency_ms=ms))
    else:
        checks.append(PreflightCheck("Decision token", False, f"The authorization service returned an unexpected HTTP status: {resp.status_code}.", status=resp.status_code, latency_ms=ms))
    if checks[-1].ok is False:
        return PreflightReport(ok=False, checks=checks, tested_at=_now())

    # 4. identity (optional)
    if conn.identity_internal_url and conn.runtime_client_id and conn.runtime_client_secret:
        iurl = conn.identity_internal_url.rstrip("/")
        resp, ms, err = _timed(lambda: http.post(
            f"{iurl}/internal/v1/identity/oauth/token",
            data={"grant_type": "client_credentials", "client_id": conn.runtime_client_id, "client_secret": conn.runtime_client_secret},
            headers={"X-Request-ID": uuid.uuid4().hex},
        ))
        if err or resp is None:
            checks.append(PreflightCheck("Runtime client credentials", False, f"Identity service: {err}", latency_ms=ms, fatal=False))
        elif resp.status_code == 200 and isinstance(_json(resp), dict) and _json(resp).get("access_token"):
            checks.append(PreflightCheck("Runtime client credentials", True, "Runtime client credentials accepted", status=200, latency_ms=ms, fatal=False))
        elif resp.status_code == 401:
            checks.append(PreflightCheck("Runtime client credentials", False, "Invalid runtime client ID or secret (401)", status=401, latency_ms=ms, fatal=False))
        else:
            checks.append(PreflightCheck("Runtime client credentials", False, f"Identity service returned HTTP {resp.status_code}", status=resp.status_code, latency_ms=ms, fatal=False))
    else:
        checks.append(PreflightCheck("Runtime client credentials", None, "Not configured. Runtime client credentials are optional for authorization.", fatal=False))

    # 5. is this admin known to Base at all (informational)
    if tenant_id and principal_id:
        resp, ms, err = _timed(lambda: http.post(
            f"{url}/internal/v1/authz/check",
            json={
                "principal": {"type": "user", "id": canonical_id(principal_id), "tenant_id": canonical_id(tenant_id)},
                "action": "view",
                "resource": {"type": "tenant", "id": canonical_id(tenant_id), "tenant_id": canonical_id(tenant_id)},
                "request_id": uuid.uuid4().hex, "consistency": "minimize_latency",
            },
            headers={"X-Base-Service-Token": conn.decision_token, "X-Request-ID": uuid.uuid4().hex},
        ))
        body = _json(resp) if resp is not None else None
        if err or resp is None:
            checks.append(PreflightCheck("Tenant synchronization", None, f"Unable to check ({err})", latency_ms=ms, fatal=False))
        elif resp.status_code == 200 and isinstance(body, dict) and body.get("allowed") is True:
            checks.append(PreflightCheck("Tenant synchronization", True, "This administrator is synchronized with the authorization service.", status=200, latency_ms=ms, fatal=False))
        elif resp.status_code == 200 and isinstance(body, dict):
            reason = str(body.get("reason") or "denied")
            hint = {"unknown_principal": "The tenant or user has not synchronized yet", "inactive_principal": "The authorization service has disabled this user", "unknown_resource": "The tenant has not synchronized yet", "authorization_pending": "Synchronization in progress. Try again later"}.get(reason, f"Access denied ({reason})")
            checks.append(PreflightCheck("Tenant synchronization", False, f"{hint}. Access to tenant employees and resources will be denied until synchronization finishes.", status=200, latency_ms=ms, fatal=False, detail={"reason": reason}))
        else:
            checks.append(PreflightCheck("Tenant synchronization", None, f"Authorization service returned {resp.status_code}", status=resp.status_code, latency_ms=ms, fatal=False))

    ok = all(c.ok is not False for c in checks if c.fatal)
    return PreflightReport(ok=ok, checks=checks, authz_revision=revision, tested_at=_now())


def _json(resp: httpx.Response) -> Any:
    try:
        return resp.json()
    except ValueError:
        return None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()
