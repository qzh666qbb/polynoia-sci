"""Skill SDK v1 manifest contract — the SINGLE SOURCE OF TRUTH (ErgalicsStudio P0-4).

Borrowed PATTERN from ErgalicsStudio's frozen plugin SDK (``src/types/plugin.ts``
+ ``docs/sdk/v1-contract.md``, MIT): one types file is authoritative, the doc is a
normative restatement, the version is frozen with a compatibility promise, and
capability is a MACHINE-DECIDABLE four-level badge rather than free-text marketing.

A Polynoia skill stays a SKILL.md folder (agent-facing instructions). Governance
metadata lives in an OPTIONAL ``skill.json`` beside it. A package with no manifest
is UNRATED (no badge) — exactly Ergalics' "unrated = no badge (third-party pkg)". This keeps
every existing skill working unchanged (additive contract, no breaking change).

Honest boundaries (never overclaim):
* The four-level badge is decided from the DECLARED structure (does a ``research``
  claim carry verification benchmarks + a reproducibility flag?), NOT from running
  the skill's science. A research claim without substantiation is downgraded with a
  recorded reason — the badge is programmable, but it certifies declaration shape,
  not behavior safety.
* ``permissions`` are DECLARED INTENT for transparency, never a grant. Real
  authorization stays with the approval handshake (signature ⊥ permission).
* Dangerous keys (``__proto__`` / ``constructor`` / ``prototype``) are rejected so a
  manifest can never prototype-pollute a JS consumer (the null-prototype equivalent
  defense; Python dicts are immune, the web consumer is not).

Pure module: stdlib + the shared ``canonical_json`` only. No SQLAlchemy, no I/O
(``load_skill_manifest`` is the one thin filesystem boundary, kept at the bottom).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from polynoia.runtime.events import canonical_json

# Frozen contract identifier. A manifest declaring any other schema is rejected
# (version freeze + compatibility promise: v1 never silently accepts v2 shapes).
MANIFEST_SCHEMA = "polynoia.skill/v1"
MANIFEST_FILENAME = "skill.json"
SKILL_CONTRACT_VERSION = 1

RESEARCH_TIERS = ("research", "quasi-research", "demonstration", "educational")
UNRATED = "unrated"

SKILL_MANIFEST_LABEL = (
    "技能 manifest 是声明式能力契约;四级徽章按声明结构机器判定,非科学验证;"
    "permissions 是意图声明非授权;签名只证来源不证行为安全"
)

_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
_DANGEROUS_KEYS = frozenset({"__proto__", "constructor", "prototype"})
_MAX_ID_LEN = 64


def is_dangerous_key(key: str) -> bool:
    return key in _DANGEROUS_KEYS


def _has_dangerous_key(obj: Any) -> bool:
    if isinstance(obj, dict):
        return any(
            is_dangerous_key(str(k)) or _has_dangerous_key(v) for k, v in obj.items()
        )
    if isinstance(obj, list):
        return any(_has_dangerous_key(v) for v in obj)
    return False


def safe_relative_path(value: Any) -> bool:
    """An entry path must be relative, inside the package, no traversal / drive /
    backslash escape (the cspkg entry rule: reject absolute / ``..`` / drive)."""
    if not isinstance(value, str) or not value or "\\" in value:
        return False
    p = PurePosixPath(value)
    if p.is_absolute() or value.startswith("/"):
        return False
    parts = p.parts
    return bool(parts) and ".." not in parts and not any(
        re.match(r"^[A-Za-z]:", part) for part in parts
    )


@dataclass(frozen=True)
class ResearchMeta:
    tier: str
    units: dict[str, str] = field(default_factory=dict)
    benchmarks: tuple[str, ...] = ()
    reproducible: bool = False
    validation: str = ""
    scope: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier,
            "units": dict(self.units),
            "benchmarks": list(self.benchmarks),
            "reproducible": self.reproducible,
            "validation": self.validation,
            "scope": dict(self.scope),
        }


@dataclass(frozen=True)
class Signature:
    alg: str
    pub: str
    fingerprint: str
    sig: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "alg": self.alg,
            "pub": self.pub,
            "fingerprint": self.fingerprint,
            "sig": self.sig,
        }


@dataclass(frozen=True)
class SkillManifest:
    id: str
    name: str
    version: str
    entry: str
    description: str = ""
    permissions: tuple[str, ...] = ()
    kinds: tuple[str, ...] = ()
    research: ResearchMeta | None = None
    signature: Signature | None = None
    schema: str = MANIFEST_SCHEMA

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "schema": self.schema,
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "entry": self.entry,
            "description": self.description,
            "permissions": list(self.permissions),
        }
        # Additive optional field — omitted when empty so every existing manifest's
        # canonical hash (and thus its signature) is unchanged (LingFrame P0-2).
        if self.kinds:
            out["kinds"] = list(self.kinds)
        if self.research is not None:
            out["research"] = self.research.as_dict()
        if self.signature is not None:
            out["signature"] = self.signature.as_dict()
        return out

    def unsigned_dict(self) -> dict[str, Any]:
        """The manifest WITHOUT its signature — the canonical signing payload base
        (a signature never signs itself)."""
        out = self.as_dict()
        out.pop("signature", None)
        return out

    def content_hash(self) -> str:
        digest = hashlib.sha256(canonical_json(self.unsigned_dict()).encode("utf-8")).hexdigest()
        return f"sha256:{digest}"


def _parse_research(obj: Any) -> ResearchMeta | None:
    if not isinstance(obj, dict):
        return None
    tier = str(obj.get("tier") or "").strip()
    units = obj.get("units")
    benchmarks = obj.get("benchmarks")
    scope = obj.get("scope")
    return ResearchMeta(
        tier=tier,
        units={str(k): str(v) for k, v in units.items()} if isinstance(units, dict) else {},
        benchmarks=tuple(str(b) for b in benchmarks) if isinstance(benchmarks, list) else (),
        reproducible=bool(obj.get("reproducible", False)),
        validation=str(obj.get("validation") or ""),
        scope={str(k): str(v) for k, v in scope.items()} if isinstance(scope, dict) else {},
    )


def _parse_signature(obj: Any) -> Signature | None:
    if not isinstance(obj, dict):
        return None
    return Signature(
        alg=str(obj.get("alg") or ""),
        pub=str(obj.get("pub") or ""),
        fingerprint=str(obj.get("fingerprint") or ""),
        sig=str(obj.get("sig") or ""),
    )


def validate_manifest(obj: Any) -> list[str]:
    """Structural validation issues (empty == valid). The anti-garbage boundary:
    an invalid manifest is rejected, never coerced into a half-trusted package."""
    if not isinstance(obj, dict):
        return ["manifest must be a JSON object"]
    issues: list[str] = []
    if _has_dangerous_key(obj):
        issues.append("manifest contains a dangerous key (__proto__/constructor/prototype)")
    if obj.get("schema") != MANIFEST_SCHEMA:
        issues.append(f"schema must be {MANIFEST_SCHEMA!r} (frozen v1 contract)")
    mid = obj.get("id")
    if not isinstance(mid, str) or not _ID_RE.fullmatch(mid) or len(mid) > _MAX_ID_LEN:
        issues.append("id must match ^[a-z0-9]+(-[a-z0-9]+)*$ and be <= 64 chars")
    name = obj.get("name")
    if not isinstance(name, str) or not name.strip():
        issues.append("name is required")
    version = obj.get("version")
    if not isinstance(version, str) or not _VERSION_RE.fullmatch(version):
        issues.append("version must be semver (MAJOR.MINOR.PATCH)")
    entry = obj.get("entry")
    if not safe_relative_path(entry):
        issues.append("entry must be a safe relative path (no absolute / .. / drive)")
    perms = obj.get("permissions")
    if perms is not None and (
        not isinstance(perms, list) or not all(isinstance(p, str) for p in perms)
    ):
        issues.append("permissions must be a list of tool-name strings")
    kinds = obj.get("kinds")
    if kinds is not None and (
        not isinstance(kinds, list) or not all(isinstance(k, str) for k in kinds)
    ):
        issues.append("kinds must be a list of payload-kind strings")
    research = obj.get("research")
    if research is not None:
        if not isinstance(research, dict):
            issues.append("research must be an object")
        elif str(research.get("tier") or "") not in RESEARCH_TIERS:
            issues.append(f"research.tier must be one of {RESEARCH_TIERS}")
    sig = obj.get("signature")
    if sig is not None:
        if not isinstance(sig, dict):
            issues.append("signature must be an object")
        else:
            if sig.get("alg") != "ed25519":
                issues.append("signature.alg must be 'ed25519'")
            for k in ("pub", "fingerprint", "sig"):
                if not isinstance(sig.get(k), str) or not sig.get(k):
                    issues.append(f"signature.{k} is required when a signature is present")
    return issues


def parse_manifest(obj: Any) -> SkillManifest | None:
    """Parse + validate → SkillManifest, or None when invalid (fail closed)."""
    if validate_manifest(obj):
        return None
    perms = obj.get("permissions") or []
    return SkillManifest(
        id=str(obj["id"]),
        name=str(obj["name"]).strip(),
        version=str(obj["version"]),
        entry=str(obj["entry"]),
        description=str(obj.get("description") or ""),
        permissions=tuple(str(p) for p in perms),
        kinds=tuple(str(k) for k in (obj.get("kinds") or [])),
        research=_parse_research(obj.get("research")),
        signature=_parse_signature(obj.get("signature")),
    )


def effective_tier(manifest: SkillManifest | None) -> tuple[str, str]:
    """Machine-decidable capability grade → (tier, downgrade_reason).

    A ``research`` claim must carry verification benchmarks AND a reproducibility
    flag AND a validation reference; an unsubstantiated claim is downgraded to
    ``quasi-research`` with a recorded reason (honest: never show a research badge
    the declaration cannot support). No manifest / no research block → UNRATED.
    This grades DECLARATION SHAPE, not verified science.
    """
    if manifest is None or manifest.research is None:
        return UNRATED, "no research metadata declared"
    r = manifest.research
    if r.tier not in RESEARCH_TIERS:
        return UNRATED, f"unknown tier {r.tier!r}"
    if r.tier == "research":
        missing = []
        if not r.benchmarks:
            missing.append("verification benchmarks")
        if not r.reproducible:
            missing.append("reproducibility flag")
        if not r.validation:
            missing.append("validation reference")
        if missing:
            return "quasi-research", "claimed research but missing " + ", ".join(missing)
    return r.tier, ""


# Semantic badge colors per tier (capability level, NOT pass/fail). Mirrors the
# P0-3 science-output token vocabulary so badges and metric strips read as one
# honest visual language.
_TIER_STYLE = {
    "research": ("green", "scienceSeverityOk"),
    "quasi-research": ("blue", "reproSeverityInfo"),
    "demonstration": ("amber", "reproSeverityWarning"),
    "educational": ("purple", "reproSeverityInfo"),
}
_TIER_LABEL = {
    "research": {"zh": "科研级", "en": "research"},
    "quasi-research": {"zh": "准科研级", "en": "quasi-research"},
    "demonstration": {"zh": "演示级", "en": "demonstration"},
    "educational": {"zh": "教学级", "en": "educational"},
}


def badge(manifest: SkillManifest | None, *, lang: str = "zh") -> dict[str, Any] | None:
    """The honest four-level badge for a skill, or None when unrated (no badge).

    ``hint`` always states the caliber: the grade reflects declared structure, not
    verified behavior, and a downgrade carries its reason. Connects to the P0-3
    output strip via the shared severity/token vocabulary.
    """
    tier, reason = effective_tier(manifest)
    if tier == UNRATED:
        return None
    color, sev_key = _TIER_STYLE[tier]
    label = _TIER_LABEL[tier].get(lang, _TIER_LABEL[tier]["en"])
    hint = "按声明结构判定,非科学验证" if lang == "zh" else "graded from declaration, not verified science"
    if reason:
        hint = f"{hint};{reason}" if lang == "zh" else f"{hint}; {reason}"
    return {
        "tier": tier,
        "label": label,
        "color": color,
        "severity_key": sev_key,
        "hint": hint,
        "downgraded": bool(reason),
    }


def load_skill_manifest(folder: Path) -> SkillManifest | None:
    """Thin filesystem boundary: read an optional ``skill.json`` from a skill
    folder. Missing / unreadable / invalid → None (the skill stays usable, unrated).
    """
    path = Path(folder) / MANIFEST_FILENAME
    if not path.is_file():
        return None
    try:
        obj = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return parse_manifest(obj)