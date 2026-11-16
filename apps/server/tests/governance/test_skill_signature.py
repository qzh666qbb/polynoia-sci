"""Skill Ed25519 signature gate tests (ErgalicsStudio P0-4).

Provenance ⊥ permission: a valid signature proves ORIGIN, never behavior safety.
The gate fails closed on tamper / malformed / fingerprint-mismatch, structurally
bars a public demo key from ``trusted``, requires explicit trust for an unknown
key, and ``signature_grants_permission`` is False for EVERY status.
"""

from __future__ import annotations

from polynoia.governance import ed25519
from polynoia.governance import skill_signature as ss
from polynoia.governance.skill_manifest import Signature, SkillManifest, parse_manifest

SK = bytes(range(32))
ENTRY = b"# Chem Informatics\n\nUse RDKit descriptors.\n"


def _manifest() -> SkillManifest:
    m = parse_manifest(
        {
            "schema": "polynoia.skill/v1",
            "id": "chem-informatics",
            "name": "Chem Informatics",
            "version": "1.0.0",
            "entry": "SKILL.md",
            "permissions": ["Bash"],
        }
    )
    assert m is not None
    return m


def _signed(sk: bytes = SK) -> SkillManifest:
    m = _manifest()
    block = ss.sign_manifest(m, sk, ENTRY)

    return SkillManifest(
        id=m.id,
        name=m.name,
        version=m.version,
        entry=m.entry,
        description=m.description,
        permissions=m.permissions,
        research=m.research,
        signature=Signature(**block),
    )


def test_unsigned_needs_trust_confirmation() -> None:
    r = ss.verify_manifest(_manifest(), ENTRY)
    assert r.status == "unsigned"
    assert r.valid is False and r.trusted is False
    assert r.needs_trust_confirmation is True


def test_valid_unknown_key_needs_trust() -> None:
    r = ss.verify_manifest(_signed(), ENTRY)
    assert r.status == "unknown_key"
    assert r.valid is True and r.trusted is False
    assert r.needs_trust_confirmation is True
    assert r.fingerprint == ss.fingerprint(ed25519.publickey(SK))


def test_trusted_key_is_trusted() -> None:
    fp = ss.fingerprint(ed25519.publickey(SK))
    r = ss.verify_manifest(_signed(), ENTRY, trusted_keys=[fp])
    assert r.status == "trusted"
    assert r.valid is True and r.trusted is True
    assert r.needs_trust_confirmation is False


def test_demo_key_structurally_barred_even_if_trusted_listed() -> None:
    fp = ss.fingerprint(ed25519.publickey(SK))
    # A demo key listed in BOTH trusted and demo must still never be trusted.
    r = ss.verify_manifest(_signed(), ENTRY, trusted_keys=[fp], demo_keys=[fp])
    assert r.status == "demo_key"
    assert r.valid is True and r.trusted is False


def test_fingerprint_mismatch_invalid() -> None:
    m = _signed()

    forged = SkillManifest(
        id=m.id, name=m.name, version=m.version, entry=m.entry,
        permissions=m.permissions,
        signature=Signature(
            alg=m.signature.alg, pub=m.signature.pub,
            fingerprint="ed25519:00000000000000000000000000000000",
            sig=m.signature.sig,
        ),
    )
    r = ss.verify_manifest(forged, ENTRY, trusted_keys=[ss.fingerprint(ed25519.publickey(SK))])
    assert r.status == "invalid"
    assert "fingerprint" in r.reason


def test_tampered_entry_invalid() -> None:
    r = ss.verify_manifest(_signed(), ENTRY + b"\n# injected\n")
    assert r.status == "invalid"
    assert r.valid is False and r.trusted is False


def test_tampered_manifest_content_invalid() -> None:
    m = _signed()
    bumped = SkillManifest(
        id=m.id, name=m.name, version="9.9.9", entry=m.entry,
        permissions=m.permissions, signature=m.signature,
    )
    r = ss.verify_manifest(bumped, ENTRY)
    assert r.status == "invalid"


def test_malformed_hex_invalid() -> None:
    m = _signed()

    bad = SkillManifest(
        id=m.id, name=m.name, version=m.version, entry=m.entry,
        signature=Signature(alg="ed25519", pub="zznothex", fingerprint="", sig="cd" * 64),
    )
    r = ss.verify_manifest(bad, ENTRY)
    assert r.status == "invalid"
    assert "hex" in r.reason


def test_wrong_length_invalid() -> None:
    m = _signed()

    bad = SkillManifest(
        id=m.id, name=m.name, version=m.version, entry=m.entry,
        signature=Signature(alg="ed25519", pub="ab" * 16, fingerprint="", sig="cd" * 64),
    )
    r = ss.verify_manifest(bad, ENTRY)
    assert r.status == "invalid"
    assert "length" in r.reason


def test_resign_idempotent_over_same_content() -> None:
    m = _manifest()
    a = ss.sign_manifest(m, SK, ENTRY)
    b = ss.sign_manifest(_signed(), SK, ENTRY)  # already-signed manifest
    assert a == b  # signature excluded from payload → same bytes


def test_signing_payload_excludes_signature() -> None:
    m = _manifest()
    assert ss.signing_payload(m, ENTRY) == ss.signing_payload(_signed(), ENTRY)


def test_signature_never_grants_permission_for_any_status() -> None:
    fp = ss.fingerprint(ed25519.publickey(SK))
    results = [
        ss.verify_manifest(_manifest(), ENTRY),  # unsigned
        ss.verify_manifest(_signed(), ENTRY),  # unknown_key
        ss.verify_manifest(_signed(), ENTRY, trusted_keys=[fp]),  # trusted
        ss.verify_manifest(_signed(), ENTRY, demo_keys=[fp]),  # demo_key
        ss.verify_manifest(_signed(), ENTRY + b"x"),  # invalid
    ]
    assert {r.status for r in results} == {
        "unsigned", "unknown_key", "trusted", "demo_key", "invalid",
    }
    for r in results:
        assert ss.signature_grants_permission(r) is False


def test_fingerprint_shape() -> None:
    fp = ss.fingerprint(ed25519.publickey(SK))
    assert fp.startswith("ed25519:")
    assert len(fp) == len("ed25519:") + 32


def test_published_starter_template_is_demo_key() -> None:
    """The shipped skill-starter is pre-signed with a PUBLISHED demo key: it must
    verify as demo_key (valid, structurally barred from trust), and its fingerprint
    must stay pinned in DEMO_KEY_FINGERPRINTS. Regression guard for the template."""
    from pathlib import Path

    from polynoia.governance.skill_manifest import load_skill_manifest

    root = Path(__file__).resolve().parents[4]
    folder = root / "templates" / "skill-starter"
    manifest = load_skill_manifest(folder)
    assert manifest is not None, "starter skill.json must parse"
    entry = (folder / manifest.entry).read_bytes()
    result = ss.verify_manifest(manifest, entry)
    assert result.status == "demo_key"
    assert result.valid is True and result.trusted is False
    assert result.fingerprint in ss.DEMO_KEY_FINGERPRINTS
    # Even if an operator mistakenly trusts the demo fingerprint, it stays barred.
    forced = ss.verify_manifest(manifest, entry, trusted_keys=[result.fingerprint])
    assert forced.status == "demo_key" and forced.trusted is False