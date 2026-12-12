"""Identify generated team session titles from installations without a session kind."""
from __future__ import annotations

from hashlib import sha256

# SHA-256 of the old product template, with {} in place of the entire user-supplied
# name. Never send names or titles to a translation service or translate their contents.
_LEADER_TEMPLATE = "570cc6fa7d53e01fd97a09b17ed2e0587d084aee1fe39fc3c318d56b8a90b936"
_WORKER_TEMPLATES = {
    "29d676f50011855a3c4f0a2d17d5073e0819f2ee7e6ac9c89b9dd1600377b43a": ("member_task", "Team task"),
    "86f1660c6806dabcd186b1be839cfbd1fb9db992107bce7df48753b3be0c4c48": ("tl_review", "Team task review"),
    "e45ed993ca74250f8e8b9a058ff040d3eb1d1e31f20415756a5c0301271146ae": ("tl_review", "Team summary"),
    "5ded62aac9a7412f1a0d10df1ab7634d2c8fcef7cc2fe8013f0e7a139be59aff": ("member_bid", "Team bidding"),
    "73516180d89403c24ea027789d3e3fd95ded2ffa1a78536751c3d3922ccf91ac": ("member_bid", "Team bid scores"),
    "98bbb4c20481fbde7cb0add85d9ee0ab2bef88d34136a1e89bdeee0abb9181a2": ("member_bid", "Team bid award"),
}


def legacy_team_title(title: str) -> tuple[str, str] | None:
    """Return (kind, English title) for a generated team title, or None for custom text."""
    prefix, separator, subject = title.partition(":")
    if separator:
        kind_label = _WORKER_TEMPLATES.get(sha256(f"{prefix}:{{}}".encode()).hexdigest())
        if kind_label:
            kind, label = kind_label
            return kind, f"{label}: {subject}"
        for kind, label in _WORKER_TEMPLATES.values():
            if prefix == label:
                return kind, title

    prefix, _, rest = title.partition(" ")
    name, marker, suffix = rest.rpartition(" · TL ")
    if not marker or not name:
        return None
    template = f"{prefix} {{}} · TL {suffix}"
    if template == "Team {} · TL Chat" or sha256(template.encode()).hexdigest() == _LEADER_TEMPLATE:
        return "tl_chat", f"Team {name} · TL Chat"
    return None
