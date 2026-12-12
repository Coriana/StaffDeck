"""Trusted publication facade. Teams reuse the selected Knowledge module's upload path."""
from dataclasses import dataclass, field
from typing import Any

from fastapi import HTTPException


@dataclass(frozen=True)
class KnowledgePublicationContext:
    db: Any = field(repr=False)
    user: Any = field(repr=False)
    authorization: str = field(default="", repr=False)
    module_id: str | None = None


def _provider(context):
    from staffdeck_harness.modules.registry import peek_registry
    registry = context.db.info.get("staffdeck_registry") or peek_registry()
    if registry is None:
        from staffdeck_harness.modules.builtin import KnowledgeProvider
        provider = KnowledgeProvider()
    else:
        candidates = registry.providers_for_operation("knowledge.search/v1")
        if context.module_id:
            candidates = tuple(item for item in candidates if item.manifest.module_id == context.module_id)
        if len(candidates) > 1:
            raise HTTPException(409, "Multiple knowledge modules are available. Specify knowledge_module_id in the team settings.")
        item = candidates[0] if candidates else None
        provider = item.provider if item else None
    return provider


def publication_targets(context):
    list_targets = getattr(_provider(context), "publication_targets", None)
    if not callable(list_targets):
        raise HTTPException(409, "The current knowledge module does not provide a list of publication targets.")
    return list_targets(context)


def publish_document(context, payload):
    publish = getattr(_provider(context), "publish_document", None)
    if not callable(publish):
        raise HTTPException(409, "The current knowledge module does not support writing documents.")
    if payload.get("tenant_id") != context.user.tenant_id:
        raise HTTPException(403, "The knowledge base belongs to a different tenant.")
    result = publish(context, payload)
    if not isinstance(result, dict) or not result.get("knowledge_base_id") or not result.get("id"):
        raise HTTPException(502, "The knowledge module returned an invalid upload receipt.")
    return result
