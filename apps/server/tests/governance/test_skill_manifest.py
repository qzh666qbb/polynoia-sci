"""Skill SDK v1 manifest contract tests (ErgalicsStudio P0-4).

The badge is MACHINE-DECIDABLE from declared structure, not verified science: a
``research`` claim without substantiation is downgraded with a recorded reason, an
unrated package shows no badge, dangerous keys / path traversal are rejected, and
an invalid manifest fails closed (None) rather than becoming half-trusted.
"""

from __future__ import annotations

import json

import pytest

from polynoia.governance import skill_manifest as sm


def _valid_obj() -> dict:
    return {
        "schema": sm.MANIFEST_SCHEMA,
        "id": "chem-informatics",
        "name": "Chem Informatics",
        "version": "1.0.0",
        "entry": "SKILL.md",
        "description": "RDKit descriptors",
        "permissions": ["Bash", "Read"],
        "research": {
            "tier": "research",
            "benchmarks": ["scipy-table-2024"],
            "reproducible": True,
            "validation": "tests/test_descriptors.py",
        },
    }


def test_valid_manifest_has_no_issues() -> None:
    assert sm.validate_manifest(_valid_obj()) == []


def test_parse_manifest_roundtrip() -> None:
    m = sm.parse_manifest(_valid_obj())
    assert m is not None
    assert m.id == "chem-informatics"
    assert m.permissions == ("Bash", "Read")
    assert m.research is not None and m.research.tier == "research"


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("schema", "polynoia.skill/v2"),
        ("id", "Bad_ID"),
        ("id", "a" * 65),
        ("name", "   "),
        ("version", "1.0"),
        ("entry", "/etc/passwd"),
        ("entry", "../escape/SKILL.md"),
        ("entry", "C:\\win\\SKILL.md"),
    ],
)
def test_invalid_fields_rejected(field, bad) -> None:
    obj = _valid_obj()
    obj[field] = bad
    assert sm.validate_manifest(obj)
    assert sm.parse_manifest(obj) is None


def test_non_object_rejected() -> None:
    assert sm.validate_manifest(["not", "a", "dict"])
    assert sm.parse_manifest(None) is None


def test_dangerous_key_rejected_top_and_nested() -> None:
    obj = _valid_obj()
    obj["__proto__"] = {"polluted": True}
    assert sm.validate_manifest(obj)
    obj2 = _valid_obj()
    obj2["research"] = {"tier": "research", "scope": {"constructor": "x"}}
    assert any("dangerous key" in i for i in sm.validate_manifest(obj2))


def test_permissions_must_be_string_list() -> None:
    obj = _valid_obj()
    obj["permissions"] = ["Bash", 3]
    assert sm.validate_manifest(obj)


def test_unknown_research_tier_rejected() -> None:
    obj = _valid_obj()
    obj["research"]["tier"] = "magic"
    assert sm.validate_manifest(obj)


@pytest.mark.parametrize(
    ("path", "ok"),
    [
        ("SKILL.md", True),
        ("scripts/run.py", True),
        ("", False),
        ("/abs", False),
        ("../up", False),
        ("a/../../b", False),
        ("C:\\x", False),
        ("a\\b", False),
    ],
)
def test_safe_relative_path(path, ok) -> None:
    assert sm.safe_relative_path(path) is ok


def test_research_full_claim_keeps_tier() -> None:
    m = sm.parse_manifest(_valid_obj())
    tier, reason = sm.effective_tier(m)
    assert tier == "research"
    assert reason == ""


@pytest.mark.parametrize(
    ("drop", "needle"),
    [
        ("benchmarks", "benchmarks"),
        ("reproducible", "reproducibility"),
        ("validation", "validation"),
    ],
)
def test_research_claim_downgraded_when_unsubstantiated(drop, needle) -> None:
    obj = _valid_obj()
    if drop == "reproducible":
        obj["research"]["reproducible"] = False
    else:
        obj["research"][drop] = [] if drop == "benchmarks" else ""
    m = sm.parse_manifest(obj)
    tier, reason = sm.effective_tier(m)
    assert tier == "quasi-research"
    assert needle in reason


def test_unrated_when_no_manifest_or_research() -> None:
    assert sm.effective_tier(None) == (sm.UNRATED, "no research metadata declared")
    obj = _valid_obj()
    del obj["research"]
    m = sm.parse_manifest(obj)
    assert sm.effective_tier(m)[0] == sm.UNRATED


def test_badge_none_when_unrated() -> None:
    assert sm.badge(None) is None
    obj = _valid_obj()
    del obj["research"]
    assert sm.badge(sm.parse_manifest(obj)) is None


def test_badge_research_is_green_not_downgraded() -> None:
    b = sm.badge(sm.parse_manifest(_valid_obj()))
    assert b is not None
    assert b["tier"] == "research"
    assert b["color"] == "green"
    assert b["downgraded"] is False


def test_badge_downgrade_carries_reason() -> None:
    obj = _valid_obj()
    obj["research"]["reproducible"] = False
    b = sm.badge(sm.parse_manifest(obj))
    assert b is not None
    assert b["tier"] == "quasi-research"
    assert b["downgraded"] is True
    assert "reproducibility" in b["hint"]


def test_badge_lang_en() -> None:
    b = sm.badge(sm.parse_manifest(_valid_obj()), lang="en")
    assert b is not None and b["label"] == "research"


def test_content_hash_order_independent() -> None:
    a = sm.parse_manifest(_valid_obj())
    # canonical_json sorts keys, so dict key order must not change the hash.
    reordered_keys = dict(reversed(list(_valid_obj().items())))
    c = sm.parse_manifest(reordered_keys)
    assert a is not None and c is not None
    assert a.content_hash() == c.content_hash()
    assert a.content_hash().startswith("sha256:")
    # permissions order IS semantic (a list), so reordering it changes the hash.
    obj = _valid_obj()
    obj["permissions"] = ["Read", "Bash"]
    b = sm.parse_manifest(obj)
    assert b is not None and b.content_hash() != a.content_hash()


def test_unsigned_dict_excludes_signature() -> None:
    obj = _valid_obj()
    obj["signature"] = {
        "alg": "ed25519",
        "pub": "ab" * 32,
        "fingerprint": "ed25519:deadbeef",
        "sig": "cd" * 64,
    }
    m = sm.parse_manifest(obj)
    assert m is not None and m.signature is not None
    assert "signature" not in m.unsigned_dict()
    assert "signature" in m.as_dict()


def test_load_skill_manifest_missing_returns_none(tmp_path) -> None:
    assert sm.load_skill_manifest(tmp_path) is None


def test_load_skill_manifest_reads_valid(tmp_path) -> None:
    (tmp_path / sm.MANIFEST_FILENAME).write_text(json.dumps(_valid_obj()), "utf-8")
    m = sm.load_skill_manifest(tmp_path)
    assert m is not None and m.id == "chem-informatics"


def test_load_skill_manifest_invalid_returns_none(tmp_path) -> None:
    (tmp_path / sm.MANIFEST_FILENAME).write_text("{not json", "utf-8")
    assert sm.load_skill_manifest(tmp_path) is None
    (tmp_path / sm.MANIFEST_FILENAME).write_text(json.dumps({"schema": "x"}), "utf-8")
    assert sm.load_skill_manifest(tmp_path) is None