"""Skill Ed25519 signature gate — provenance ⊥ permission (ErgalicsStudio P0-4).

Borrowed PATTERN from ErgalicsStudio's plugin-signing.ts (MIT): the signing payload
is the canonical manifest MINUS its signature plus the entry bytes (so the CLI and
any verifier agree byte-for-byte); the fingerprint is ``ed25519:<sha256(pub) first
16 bytes hex>`` and is CROSS-CHECKED against an embedded pub (catches "claims a
trusted fingerprint but embeds a different key"); tampered / malformed signatures
are always rejected; unsigned / unknown-key packages need EXPLICIT trust
confirmation; and a public DEMO key is STRUCTURALLY barred from ``trusted``.

Honest boundary (照搬 SECURITY.md): a valid signature proves ORIGIN — who signed
these exact bytes — never behavior safety. The worktree is not an OS sandbox. The
last line of defense stays the approval handshake + host boundary. This module's
``trusted`` flag is a PROVENANCE display signal; it never loosens a permission and
never feeds :func:`polynoia.approval_policy.classify_tool` (signature ⊥ permission).

Pure module: stdlib + the local ed25519 / skill_manifest cores. Key lists are
injected (no settings I/O here) so the gate is directly testable.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass

from polynoia.governance import ed25519
from polynoia.governance.skill_manifest import SkillManifest
from polynoia.runtime.events import canonical_json

SIGNATURE_ALG = "ed25519"

# Public demonstration keys (e.g. the skill-starter template's sample key). A
# signature from one of these is cryptographically valid but STRUCTURALLY never
# trusted — anyone can sign with a published demo key, so it must not confer origin
# trust. Fingerprints, not raw keys, are pinned here.
#
# The starter template (templates/skill-starter/) ships this PUBLISHED demo keypair
# (seed = b"polynoia-skill-starter-demo-key!") so its sample skill.json verifies as
# ``demo_key`` out of the box — a concrete, regression-tested demonstration that a
# valid signature from a public key is barred from trust.
DEMO_KEY_FINGERPRINTS: frozenset[str] = frozenset(
    {"ed25519:61443bcd95545bef046e0fa76db3554e"}
)


def fingerprint(pub: bytes) -> str:
    """``ed25519:<sha256(pub) first 16 bytes hex>`` (Ergalics fingerprint shape)."""
    return f"ed25519:{hashlib.sha256(pub).hexdigest()[:32]}"


def signing_payload(manifest: SkillManifest, entry_bytes: bytes) -> bytes:
    """Canonical manifest (minus signature) + entry bytes. Self-delimiting: the
    canonical JSON ends with '}', so concatenation is unambiguous."""
    return canonical_json(manifest.unsigned_dict()).encode("utf-8") + entry_bytes


def _hex(data: bytes) -> str:
    return data.hex()


def sign_manifest(
    manifest: SkillManifest, secret_key: bytes, entry_bytes: bytes
) -> dict[str, str]:
    """Sign a manifest → the ``signature`` block {alg, pub, fingerprint, sig} (hex).

    The manifest's existing signature (if any) is excluded from the payload, so
    re-signing is idempotent over the same content + entry.
    """
    pub = ed25519.publickey(secret_key)
    payload = signing_payload(manifest, entry_bytes)
    sig = ed25519.sign(payload, secret_key, pub)
    return {
        "alg": SIGNATURE_ALG,
        "pub": _hex(pub),
        "fingerprint": fingerprint(pub),
        "sig": _hex(sig),
    }


@dataclass(frozen=True)
class VerifyResult:
    status: str  # trusted | unknown_key | demo_key | unsigned | invalid
    valid: bool  # cryptography verified (origin proof), independent of trust
    trusted: bool  # provenance display trust — NEVER a permission grant
    needs_trust_confirmation: bool
    fingerprint: str = ""
    reason: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "valid": self.valid,
            "trusted": self.trusted,
            "needs_trust_confirmation": self.needs_trust_confirmation,
            "fingerprint": self.fingerprint,
            "reason": self.reason,
        }


def verify_manifest(
    manifest: SkillManifest,
    entry_bytes: bytes,
    *,
    trusted_keys: Iterable[str] = (),
    demo_keys: Iterable[str] = DEMO_KEY_FINGERPRINTS,
) -> VerifyResult:
    """Verify a manifest's signature over its content + entry bytes.

    Fail-closed: malformed / tampered / fingerprint-mismatch → ``invalid``. A valid
    signature from a demo key → ``demo_key`` (never trusted). A valid signature from
    an unknown key → ``unknown_key`` (needs explicit trust confirmation). Only a
    valid signature from an explicitly trusted, non-demo key → ``trusted``.
    """
    sig = manifest.signature
    if sig is None:
        return VerifyResult(
            status="unsigned",
            valid=False,
            trusted=False,
            needs_trust_confirmation=True,
            reason="no signature; origin unproven",
        )
    try:
        pub = bytes.fromhex(sig.pub)
        sig_bytes = bytes.fromhex(sig.sig)
    except ValueError:
        return VerifyResult(
            status="invalid", valid=False, trusted=False,
            needs_trust_confirmation=False, reason="malformed signature hex",
        )
    if len(pub) != 32 or len(sig_bytes) != 64:
        return VerifyResult(
            status="invalid", valid=False, trusted=False,
            needs_trust_confirmation=False, reason="wrong key/signature length",
        )
    fp = fingerprint(pub)
    # Cross-check: an embedded pub must match the claimed fingerprint (catches a
    # package claiming a trusted fingerprint while embedding a different key).
    if sig.fingerprint and sig.fingerprint != fp:
        return VerifyResult(
            status="invalid", valid=False, trusted=False,
            needs_trust_confirmation=False, fingerprint=fp,
            reason="fingerprint does not match embedded public key",
        )
    payload = signing_payload(manifest, entry_bytes)
    if not ed25519.verify(sig_bytes, payload, pub):
        return VerifyResult(
            status="invalid", valid=False, trusted=False,
            needs_trust_confirmation=False, fingerprint=fp,
            reason="signature does not verify over manifest + entry",
        )
    trusted = {k.strip() for k in trusted_keys if k}
    demo = {k.strip() for k in demo_keys if k}
    if fp in demo:
        return VerifyResult(
            status="demo_key", valid=True, trusted=False,
            needs_trust_confirmation=False, fingerprint=fp,
            reason="public demo key; structurally barred from trust",
        )
    if fp in trusted:
        return VerifyResult(
            status="trusted", valid=True, trusted=True,
            needs_trust_confirmation=False, fingerprint=fp,
            reason="signed by an explicitly trusted key",
        )
    return VerifyResult(
        status="unknown_key", valid=True, trusted=False,
        needs_trust_confirmation=True, fingerprint=fp,
        reason="valid signature from an unknown key; explicit trust required",
    )


def signature_grants_permission(result: VerifyResult) -> bool:
    """Invariant helper: a signature NEVER grants a permission, regardless of trust.

    Authorization stays with the approval handshake (SHA256 param-bound, L3 floor)
    and source-trust policy. This exists so the ⊥ relationship is explicit and
    regression-tested rather than implicit.
    """
    return False