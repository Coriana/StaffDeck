"""Routing policy only: candidate contract, confidence and stay/switch decisions."""
import math
from dataclasses import dataclass
from typing import Any
from sqlmodel import Session
from staffdeck_harness.runtime.inference import RuntimeInference

AUTO_ROUTE_CONFIDENCE_THRESHOLD = 0.75
SOP_ACTIVE_CONFIDENCE_THRESHOLD = 0.9

SYSTEM_PROMPT = (
    "Route this message to the most suitable digital employee from the list of candidates.\n"
    'Return only JSON, for example {"agent_id":"stay","confidence":0.85,"reason":"The current employee handles this request."}. '
    "Use a numeric confidence between 0 and 1 and a brief reason in English.\n"
    "Use stay if the request is unclear or within the current employee's scope. Select another candidate's exact agent_id only when the request clearly belongs to them."
)


@dataclass
class RouteDecision:
    """Record the routing decision and any error that kept the current employee selected."""

    agent_id: str
    switched: bool
    confidence: float
    reason: str
    target_agent_id: str | None = None
    threshold: float = AUTO_ROUTE_CONFIDENCE_THRESHOLD
    error: str = ""


def classify_intent(
    db: Session,
    tenant_id: str,
    candidates: list[dict[str, Any]],
    current_agent_id: str,
    message: str,
    recent_messages: list[dict[str, str]] | None = None,
    *,
    threshold: float = AUTO_ROUTE_CONFIDENCE_THRESHOLD,
) -> RouteDecision:
    """Stay with the current employee on inference failure or insufficient confidence."""
    stay = RouteDecision(
        agent_id=current_agent_id, switched=False, confidence=0.0, reason="", threshold=threshold
    )
    if not candidates:
        return stay
    payload = {"current_agent_id": current_agent_id, "message": message,
        "recent_messages": recent_messages or [], "candidates": candidates}
    def validate(data):
        target, confidence, reason = data.get("agent_id"), data.get("confidence"), data.get("reason", "")
        if not isinstance(target, str) or not target.strip():
            raise ValueError("agent_id must be a nonempty string.")
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not math.isfinite(confidence) or not 0 <= confidence <= 1:
            raise ValueError("confidence must be a finite number between 0 and 1.")
        if not isinstance(reason, str):
            raise ValueError("reason must be a string.")
        return target.strip(), float(confidence), reason[:200]
    try:
        target, confidence, reason = RuntimeInference(db).structured(tenant_id=tenant_id,
            staff_id=current_agent_id, phase="routing", system=SYSTEM_PROMPT,
            payload=payload, validate=validate)
    except Exception as exc:
        # Business fallback belongs to routing, not the model service.
        stay.error = str(exc)[:200]
        return stay
    candidate_ids = {str(item.get("agent_id") or "") for item in candidates}
    if not target or target == "stay" or target == current_agent_id:
        return RouteDecision(
            agent_id=current_agent_id,
            switched=False,
            confidence=confidence,
            reason=reason,
            threshold=threshold,
        )
    if target not in candidate_ids or confidence < threshold:
        return RouteDecision(
            agent_id=current_agent_id,
            switched=False,
            confidence=confidence,
            reason=reason,
            threshold=threshold,
        )
    return RouteDecision(
        agent_id=target,
        switched=True,
        confidence=confidence,
        reason=reason,
        target_agent_id=target,
        threshold=threshold,
    )
