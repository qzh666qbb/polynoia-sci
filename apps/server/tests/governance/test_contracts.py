"""Platform shared-contract freeze + version governance tests (LingFrame P0-2).

Freeze the contract-governance contract: ONE canonical snapshot aggregates every
MCP tool input schema + payload kind; after freeze any runtime mutation fails
closed (ensureMutable); the diff gate treats removal/shape-change as breaking and
requires BOTH a version bump AND a migration note (additions are additive); the
committed baseline must match the live registry (the CI drift gate); and a skill
package may not declare a platform-reserved payload kind (ApiOverrideVerifier).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from polynoia import contracts as c
from polynoia import skills
from polynoia.governance import skill_manifest as sm
from polynoia.mcp.tools import TOOL_REGISTRY
from polynoia.runtime.events import payload_hash


def _e(ns: str, name: str, schema: dict) -> c.ContractEntry:
    return c.ContractEntry(ns, name, schema, payload_hash(schema))


def _snap(entries: list[c.ContractEntry], version: int = 1) -> c.ContractSnapshot:
    ordered = tuple(sorted(entries, key=lambda e: (e.namespace, e.name)))
    return c.ContractSnapshot(c.CONTRACT_SCHEMA, version, ordered, c._snapshot_sha(ordered, version))


# ── Snapshot aggregation ──────────────────────────────────────────────


def test_snapshot_covers_every_tool_and_payload_kind() -> None:
    s = c.build_live_snapshot()
    assert s.names(c.NS_TOOL) == frozenset(TOOL_REGISTRY)
    # every discriminated-union member's kind is present
    kinds = {m.model_fields["kind"].default for m in c._payload_models()}
    assert s.names(c.NS_PAYLOAD) == kinds
    assert len(s.entries) == len(TOOL_REGISTRY) + len(kinds)


def test_snapshot_is_deterministic_and_roundtrips() -> None:
    a = c.build_live_snapshot()
    b = c.build_live_snapshot()
    assert a.sha256 == b.sha256
    assert c.ContractSnapshot.from_dict(a.to_dict()).sha256 == a.sha256
    assert a.sha256.startswith("sha256:")


def test_entries_sorted_and_per_entry_hash_matches_schema() -> None:
    s = c.build_live_snapshot()
    keys = [(e.namespace, e.name) for e in s.entries]
    assert keys == sorted(keys)
    for e in s.entries:
        assert e.sha256 == payload_hash(e.schema)


def test_tool_entry_freezes_input_schema_not_prose() -> None:
    s = c.build_live_snapshot()
    read = s.entry_map()[(c.NS_TOOL, "read")]
    # the frozen shape IS the tool's input_schema (no description/annotations)
    assert read.schema == TOOL_REGISTRY["read"].input_schema
    assert "description" not in read.schema


def test_payload_entry_freezes_json_schema() -> None:
    s = c.build_live_snapshot()
    text = s.entry_map()[(c.NS_PAYLOAD, "text")]
    assert text.schema["properties"]["kind"]["const"] == "text"


# ── Freeze / ensureMutable ────────────────────────────────────────────


def test_declare_before_freeze_then_locks() -> None:
    reg = c.ContractRegistry()
    assert not reg.is_frozen
    reg.declare(_e(c.NS_TOOL, "x", {"type": "object"}))
    snap = reg.freeze()
    assert reg.is_frozen
    assert snap.entries[0].name == "x"
    assert reg.snapshot is snap


def test_declare_after_freeze_raises() -> None:
    reg = c.ContractRegistry()
    reg.declare(_e(c.NS_TOOL, "x", {"type": "object"}))
    reg.freeze()
    with pytest.raises(c.ContractFrozenError):
        reg.declare(_e(c.NS_TOOL, "y", {"type": "object"}))
    # even re-declaring the SAME shape is refused after freeze
    with pytest.raises(c.ContractFrozenError):
        reg.declare(_e(c.NS_TOOL, "x", {"type": "object"}))


def test_double_freeze_raises() -> None:
    reg = c.ContractRegistry()
    reg.freeze()
    with pytest.raises(c.ContractFrozenError):
        reg.freeze()


def test_freeze_contracts_locks_singleton_and_fails_fast_on_recall(monkeypatch) -> None:
    # The process-wide singleton may already be frozen by an earlier lifespan
    # test; swap in a fresh registry so this assertion is order-independent.
    monkeypatch.setattr(c, "CONTRACTS", c.ContractRegistry())
    snap = c.freeze_contracts()
    assert c.CONTRACTS.is_frozen
    assert snap.sha256 == c.build_live_snapshot().sha256
    with pytest.raises(c.ContractFrozenError):
        c.freeze_contracts()


# ── Diff gate ─────────────────────────────────────────────────────────


def test_identical_snapshots_have_no_changes() -> None:
    s = _snap([_e(c.NS_TOOL, "x", {"type": "object"})])
    assert c.diff_snapshots(s, s) == []
    assert c.verify_diff(s, s).ok


def test_added_contract_is_additive_not_breaking() -> None:
    old = _snap([_e(c.NS_TOOL, "x", {"type": "object"})])
    new = _snap([_e(c.NS_TOOL, "x", {"type": "object"}), _e(c.NS_PAYLOAD, "y", {"kind": "y"})])
    changes = c.diff_snapshots(old, new)
    assert len(changes) == 1
    assert changes[0].change == "added" and not changes[0].is_breaking
    report = c.verify_diff(old, new)
    assert report.ok and len(report.additive) == 1 and not report.breaking


def test_removed_contract_is_breaking() -> None:
    old = _snap([_e(c.NS_TOOL, "x", {"type": "object"}), _e(c.NS_TOOL, "y", {})])
    new = _snap([_e(c.NS_TOOL, "x", {"type": "object"})])
    changes = c.diff_snapshots(old, new)
    assert changes[0].change == "removed" and changes[0].is_breaking
    assert not c.verify_diff(old, new).ok


def test_schema_change_is_breaking() -> None:
    old = _snap([_e(c.NS_TOOL, "x", {"type": "object", "required": ["a"]})])
    new = _snap([_e(c.NS_TOOL, "x", {"type": "object", "required": ["a", "b"]})])
    changes = c.diff_snapshots(old, new)
    assert changes[0].change == "schema_changed" and changes[0].is_breaking


def test_breaking_requires_version_bump_and_migration_note() -> None:
    old = _snap([_e(c.NS_TOOL, "x", {"type": "object"})], version=1)
    new = _snap([_e(c.NS_TOOL, "x", {"type": "object", "extra": True})], version=1)
    # same version, no note → two violations
    r = c.verify_diff(old, new)
    assert not r.ok and len(r.violations) == 2
    # bump but no note → still fails
    bumped = _snap(new.entries, version=2)
    assert not c.verify_diff(old, bumped).ok
    # note but no bump → still fails
    assert not c.verify_diff(old, new, migration_note="migrate x").ok
    # bump AND note → acknowledged
    ok = c.verify_diff(old, bumped, migration_note="x gained an optional field; consumers ignore it")
    assert ok.ok and ok.version_bumped and not ok.violations


def test_additive_drift_needs_no_bump_or_note() -> None:
    old = _snap([_e(c.NS_TOOL, "x", {})], version=1)
    new = _snap([_e(c.NS_TOOL, "x", {}), _e(c.NS_TOOL, "z", {})], version=1)
    assert c.verify_diff(old, new).ok


# ── Reserved kinds (ApiOverrideVerifier) ──────────────────────────────


def test_reserved_sets_match_the_live_registries() -> None:
    assert frozenset(TOOL_REGISTRY) == c.RESERVED_TOOL_NAMES
    assert {"text", "tasks", "diff", "tool-call", "discussion"}.issubset(c.RESERVED_PAYLOAD_KINDS)


def test_reserved_kind_violations_flags_only_collisions() -> None:
    assert c.reserved_kind_violations(["text", "my-custom-card"]) == ["text"]
    assert c.reserved_kind_violations(["my-custom-card"]) == []
    assert c.reserved_kind_violations([]) == []
    # de-duplicated + sorted
    assert c.reserved_kind_violations(["diff", "text", "diff"]) == ["diff", "text"]


def test_verify_skill_contract_claims() -> None:
    assert c.verify_skill_contract_claims({"kinds": ["text"]}) == ["text"]
    assert c.verify_skill_contract_claims({"kinds": ["my-card"]}) == []
    assert c.verify_skill_contract_claims({}) == []
    assert c.verify_skill_contract_claims({"payload_kinds": ["diff"]}) == ["diff"]
    # a non-list kinds claim is structurally invalid elsewhere; guard stays inert
    assert c.verify_skill_contract_claims({"kinds": "text"}) == []


# ── Committed baseline (the CI drift gate) ────────────────────────────


def test_live_snapshot_matches_committed_baseline() -> None:
    baseline = c.load_baseline()
    assert baseline is not None, "contracts_baseline.json must be committed"
    live = c.build_live_snapshot()
    assert live.sha256 == baseline.sha256, (
        "shared contracts drifted from the frozen baseline — regenerate the baseline "
        "and, for a breaking change, bump CONTRACT_VERSION + add a migration note"
    )
    report = c.verify_against_baseline()
    assert report.ok and not report.breaking and not report.additive


def test_write_and_load_baseline_roundtrip(tmp_path) -> None:
    p = tmp_path / "baseline.json"
    snap = c.build_live_snapshot()
    c.write_baseline(snap, p)
    loaded = c.load_baseline(p)
    assert loaded is not None and loaded.sha256 == snap.sha256
    # human-readable indented JSON for CI diffs
    assert "\n  " in p.read_text("utf-8")


def test_missing_baseline_is_first_freeze_all_additive(tmp_path) -> None:
    assert c.load_baseline(tmp_path / "nope.json") is None
    report = c.verify_against_baseline(baseline_path=tmp_path / "nope.json")
    assert report.ok and not report.breaking
    assert len(report.additive) == len(c.build_live_snapshot().entries)


def test_corrupt_baseline_loads_as_none(tmp_path) -> None:
    p = tmp_path / "bad.json"
    p.write_text("{not json", encoding="utf-8")
    assert c.load_baseline(p) is None


# ── skill_manifest kinds field (additive, hash-preserving) ────────────


def _manifest_obj(**extra) -> dict:
    obj = {
        "schema": sm.MANIFEST_SCHEMA,
        "id": "demo-skill",
        "name": "Demo",
        "version": "1.0.0",
        "entry": "SKILL.md",
    }
    obj.update(extra)
    return obj


def test_manifest_without_kinds_hash_unchanged() -> None:
    m = sm.parse_manifest(_manifest_obj())
    assert m is not None and m.kinds == ()
    assert "kinds" not in m.as_dict()
    # an explicit empty kinds list is also omitted → identical canonical hash
    m2 = sm.parse_manifest(_manifest_obj(kinds=[]))
    assert m2 is not None and m2.content_hash() == m.content_hash()


def test_manifest_kinds_roundtrip_and_hash_changes_when_present() -> None:
    m = sm.parse_manifest(_manifest_obj(kinds=["my-card"]))
    assert m is not None and m.kinds == ("my-card",)
    assert m.as_dict()["kinds"] == ["my-card"]
    base = sm.parse_manifest(_manifest_obj())
    assert m.content_hash() != base.content_hash()


@pytest.mark.parametrize("bad", ["text", ["text", 3], {"a": 1}])
def test_manifest_invalid_kinds_rejected(bad) -> None:
    assert sm.validate_manifest(_manifest_obj(kinds=bad))
    assert sm.parse_manifest(_manifest_obj(kinds=bad)) is None


# ── Install-time contract-forgery rejection ───────────────────────────


def _write_source_skill(folder: Path, name: str, *, kinds: list[str] | None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: d\n---\n# {name}\n", encoding="utf-8"
    )
    manifest = _manifest_obj(id=name, name=name)
    if kinds is not None:
        manifest["kinds"] = kinds
    (folder / sm.MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    return folder


async def test_install_rejects_reserved_kind_claim(tmp_path, monkeypatch) -> None:
    installed = tmp_path / "installed"
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", installed)
    source = _write_source_skill(tmp_path / "src", "forged", kinds=["text"])
    with pytest.raises(ValueError, match="platform-reserved payload kind"):
        await skills.install_skill(str(source))
    assert not (installed / "forged").exists()


async def test_install_accepts_non_reserved_kind_claim(tmp_path, monkeypatch) -> None:
    installed = tmp_path / "installed"
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", installed)
    source = _write_source_skill(tmp_path / "src", "custom-card", kinds=["my-custom-card"])
    result = await skills.install_skill(str(source))
    assert [s["name"] for s in result] == ["custom-card"]
    assert (installed / "custom-card" / "SKILL.md").is_file()


async def test_install_without_manifest_still_works(tmp_path, monkeypatch) -> None:
    installed = tmp_path / "installed"
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", installed)
    source = tmp_path / "src"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text("---\nname: plain\ndescription: d\n---\n", encoding="utf-8")
    result = await skills.install_skill(str(source))
    assert [s["name"] for s in result] == ["plain"]
