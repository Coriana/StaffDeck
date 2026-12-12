from __future__ import annotations

import re
from collections.abc import Callable

from app.db.models import AgentProfile

AGENT_PERSONA_METADATA_FIELDS: tuple[tuple[str, str], ...] = (
    ("role_name", "Role"),
    ("position", "Role"),
    ("job_title", "Role"),
    ("role", "Role"),
    ("title", "Title"),
    ("department", "Department"),
    ("team", "Team"),
    ("work_styles", "Work style"),
    ("expertise_tags", "Expertise"),
    ("work_modes", "Working methods"),
)


class AgentIdentityPrompt:
    @classmethod
    def render(
        cls,
        agent: AgentProfile,
        *,
        single_line: Callable[[object], str] | None = None,
        metadata_formatter: Callable[[object], str] | None = None,
    ) -> str:
        normalize = single_line or cls.single_line
        format_metadata = metadata_formatter or cls.metadata_text
        metadata = agent.metadata_json if isinstance(agent.metadata_json, dict) else {}
        lines = [
            "Respond in English as the digital employee described below. Stay within your role "
            "and responsibilities. Do not claim to be another employee.",
            f"Employee name: {normalize(agent.name)}",
        ]
        description = normalize(agent.description)
        if description:
            lines.append(f"Responsibilities: {description}")
        seen_labels: set[str] = set()
        for key, label in AGENT_PERSONA_METADATA_FIELDS:
            value = format_metadata(metadata.get(key))
            if not value:
                continue
            if label in seen_labels and label == "Role":
                continue
            seen_labels.add(label)
            lines.append(f"{label}: {value}")
        persona = str(agent.persona_prompt or "").strip()
        if persona:
            lines.extend(["", "Supplementary employee role requirements:", persona])
        return "\n".join(lines)

    @classmethod
    def metadata_text(cls, value: object) -> str:
        if isinstance(value, str):
            return cls.single_line(value)
        if isinstance(value, (int, float, bool)):
            return str(value)
        if isinstance(value, list):
            items = [cls.single_line(item) for item in value]
            return ", ".join(item for item in items if item)
        return ""

    @staticmethod
    def single_line(value: object) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip()
