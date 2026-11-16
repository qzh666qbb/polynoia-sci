"""Skill source-trust policy (CogitoAgent R5.4 借鉴, U0/U1 来源治理).

Fail-closed source governance, ORTHOGONAL to per-call approval. Polynoia's
approval handshake (SHA256 param-bound, one-shot, L3 high-risk floor) is the
behavior-level defense; this module adds the missing SOURCE-level dimension:
a skill cloned from an arbitrary git URL is a prompt-injection vector, so an
untrusted source tightens the session that binds it.

Trust rules (pure, no I/O):
* ``builtin`` / ``local`` origin → trusted (official + user-controlled, zero
  disturbance).
* ``git`` origin → trusted only when its source matches the explicit whitelist.
* ``unknown`` origin (an installed package with no provenance record) →
  untrusted (fail-closed).

Honest boundary: a trust mark proves ORIGIN, not content safety. The last line
of defense remains the approval handshake + host boundary. This policy only
TIGHTENS — it never loosens a decision, never touches the SHA256 binding or the
L3 floor (see :mod:`polynoia.approval_policy`).
"""

from __future__ import annotations

from collections.abc import Iterable

SkillOrigin = str  # "builtin" | "local" | "git" | "unknown"

TRUSTED_ORIGINS = frozenset({"builtin", "local"})


def _norm_source(value: str | None) -> str:
    s = (value or "").strip().rstrip("/")
    return s[:-4] if s.endswith(".git") else s


def source_trusted(origin: str, source: str | None, whitelist: Iterable[str]) -> bool:
    """Whether a skill source is trusted under the explicit whitelist.

    Whitelist entries match a normalized repo URL exactly, or as a URL prefix
    with a path boundary (so ``…/foo`` never trusts ``…/foobar``).
    """
    if origin in TRUSTED_ORIGINS:
        return True
    if origin != "git":
        return False
    target = _norm_source(source)
    if not target:
        return False
    for entry in whitelist:
        w = _norm_source(entry)
        if w and (target == w or target.startswith(w + "/")):
            return True
    return False


def skill_untrusted(
    name: str,
    *,
    builtin_names: Iterable[str],
    provenance: dict[str, dict],
    whitelist: Iterable[str],
) -> bool:
    """Resolve one bound skill name. Builtins are always trusted; an installed
    package with no provenance record is conservatively untrusted."""
    if name in builtin_names:
        return False
    rec = provenance.get(name) or {}
    return not source_trusted(rec.get("origin", "unknown"), rec.get("source"), whitelist)


def session_has_untrusted_skill(
    bound_names: Iterable[str],
    *,
    builtin_names: Iterable[str],
    provenance: dict[str, dict],
    whitelist: Iterable[str],
) -> bool:
    """Conservative session-level attribution: ANY untrusted skill bound in the
    session tightens the whole session (avoids fragile per-call attribution)."""
    builtins = set(builtin_names)
    wl = list(whitelist)
    return any(
        skill_untrusted(n, builtin_names=builtins, provenance=provenance, whitelist=wl)
        for n in bound_names
        if n
    )