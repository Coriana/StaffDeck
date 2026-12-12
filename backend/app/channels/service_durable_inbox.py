from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.db.models import ChannelInboundEvent

# DingTalk reactions require openConversationId. Feishu uses only the message ID.
REACTION_TARGET_INHERITED_KEYS = ("conversation_id",)


class StageDisposition(StrEnum):
    STAGED = "staged"
    DUPLICATE = "duplicate"
    SECURITY_DROP = "security_drop"
    NACK = "nack"


@dataclass(frozen=True)
class StageResult:
    disposition: StageDisposition
    event_pk: str | None = None
    error_code: str | None = None

    @property
    def should_ack(self) -> bool:
        return self.disposition is not StageDisposition.NACK


def reaction_target(event: ChannelInboundEvent) -> dict[str, Any]:
    """Build the reaction target from the saved inbound event, independent of later session changes."""
    target: dict[str, Any] = {"message_id": event.event_id, "event_pk": event.id}
    source = event.target_json or {}
    for key in REACTION_TARGET_INHERITED_KEYS:
        value = str(source.get(key) or "").strip()
        if value:
            target[key] = value
    return target
