"""Deterministic sensitive-entity detector (系统总体设计 §17.4 step 4/6, #7a).

A PURE, offline supplement to the ReleaseGate policy core: it scans a candidate's
text / structured fields for high-confidence sensitive entities (credentials,
absolute filesystem paths, personal identifiers) and reports which fields must be
masked. It never calls a model and never makes the governance decision alone —
the gate combines its findings with the U1 policy (§17.4: detection supplements,
policy decides; an LLM judge may only add further supplement).

Honesty / security: hits record only the entity KIND and the field they occurred
in — never the raw secret value — so audit rows and reason codes cannot leak the
very material being protected.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

ENTITY_DETECTOR_VERSION = "entity-det-v1"

# High-confidence patterns. Deliberately tight to avoid false positives on prose.
_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"\bBearer\s+[A-Za-z0-9_\-\.]{8,}"),
    re.compile(r"(?i)\b(?:password|passwd|secret|api_key|apikey|token)\s*[:=]\s*\S+"),
)
_PATH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:/Users/|/home/|/root/|/etc/|/var/|/tmp/)[^\s\"'<>]+"),
    re.compile(r"\b[A-Za-z]:\\[^\s\"'<>]+"),
)
_PII_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b1[3-9]\d{9}\b"),  # CN mobile
    re.compile(r"\b\d{17}[\dXx]\b"),  # CN resident id
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),  # email
)

_KIND_PATTERNS: tuple[tuple[str, tuple[re.Pattern[str], ...]], ...] = (
    ("secret", _SECRET_PATTERNS),
    ("path", _PATH_PATTERNS),
    ("pii", _PII_PATTERNS),
)

# reason_code per entity kind (§17.3 vocabulary supplement).
KIND_REASON: dict[str, str] = {
    "secret": "entity_secret",
    "path": "entity_path",
    "pii": "entity_pii",
}


@dataclass(frozen=True)
class EntityHit:
    """One detected entity. ``field`` is None for the plain-text body."""

    kind: str
    field: str | None


@dataclass(frozen=True)
class EntityDetection:
    hits: list[EntityHit] = field(default_factory=list)
    field_mask: list[str] = field(default_factory=list)
    reason_codes: list[str] = field(default_factory=list)
    version: str = ENTITY_DETECTOR_VERSION

    @property
    def detected(self) -> bool:
        return bool(self.hits)


def _kinds_in(text: str) -> list[str]:
    return [kind for kind, pats in _KIND_PATTERNS if any(p.search(text) for p in pats)]


def detect_entities(content: str, fields: dict[str, object] | None = None) -> EntityDetection:
    """Scan ``content`` and string-valued ``fields`` for sensitive entities.

    Returns the masked-field set (``content`` for the plain body) plus one
    reason_code per distinct kind. Pure: no DB, no model, no side effects.
    """
    hits: list[EntityHit] = []
    mask: list[str] = []
    kinds: set[str] = set()

    for kind in _kinds_in(content):
        hits.append(EntityHit(kind=kind, field=None))
        kinds.add(kind)
    if kinds and "content" not in mask:
        mask.append("content")

    for key, value in (fields or {}).items():
        if not isinstance(value, str):
            continue
        fk = _kinds_in(value)
        for kind in fk:
            hits.append(EntityHit(kind=kind, field=key))
            kinds.add(kind)
        if fk and key not in mask:
            mask.append(key)

    return EntityDetection(
        hits=hits,
        field_mask=mask,
        reason_codes=[KIND_REASON[k] for k in sorted(kinds)],
    )
