"""Platform shared-contract freeze + version governance (LingFrame P0-2).

Pattern borrowed from LingFrame's ``SharedApiClassLoader`` / ``SharedApiManager``
(preload -> freeze -> load; ``ensureMutable`` throws after freeze) and
``ApiOverrideVerifier`` (install-time contract-forgery detection) — Apache-2.0.
REWRITTEN for Python over Polynoia's own MCP tool registry + payload-kind union;
no Java code is copied and the ClassLoader body itself is NOT portable.

The MCP tool input schemas (server <-> adapter <-> web) and the message payload
kinds are a SHARED API. This module aggregates them into ONE canonical snapshot,
freezes it at startup, and refuses any runtime mutation of a published shape
(``ensureMutable``). A committed baseline + a pure diff gate make drift visible:
a breaking change must carry an explicit version bump AND a migration note.

Honest boundaries (never overclaim):
* We freeze the SHAPE of already-published contracts, not "no new kinds ever".
  New kinds/tools are added at DEV time (edit source -> regenerate baseline ->
  bump version + migration note); it is RUNTIME registration after freeze that
  fails closed. This mirrors LingFrame's "Shared API breaking change => restart".
* ONE hashing convention: ``canonical_json`` + ``payload_hash`` from
  ``runtime.events`` — the same primitive ``benchmark/provenance.py`` and
  ``governance/skill_manifest.py`` build on. No second manifest/hash impl (the
  very drift LingFrame's singleton SharedApiClassLoader prevents).
* Tool ``description`` prose and the advisory MCP annotations (readOnlyHint /
  destructiveHint) are deliberately NOT frozen — they are hints, not contract
  shape, and churn on them is not a breaking change.
* The diff gate is CI/dev discipline (a test asserts live == baseline). It never
  gates business execution at runtime; the startup hook is exception-isolated.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, get_args

from polynoia.domain.messages import MessagePayload
from polynoia.mcp.tools import TOOL_REGISTRY
from polynoia.runtime.events import payload_hash

# Frozen contract identifier + version. A breaking shape change must bump the
# version AND carry a migration note (the diff gate enforces both).
# v2: dispatch task items gained optional model_tier ("strong"|"cheap") for
# tiered model routing. Additive for callers (omitting it keeps prior behavior);
# shape-hash breaking per the freeze gate, hence the bump.
CONTRACT_SCHEMA = "polynoia.contracts/v1"
CONTRACT_VERSION = 2

NS_TOOL = "mcp_tool"
NS_PAYLOAD = "payload_kind"

BASELINE_FILENAME = "contracts_baseline.json"


class ContractFrozenError(RuntimeError):
    """A published contract shape was mutated after freeze (``ensureMutable``)."""


# ── Entries + snapshot ────────────────────────────────────────────────


@dataclass(frozen=True)
class ContractEntry:
    """One published contract: a tool input schema or a payload-kind schema."""

    namespace: str
    name: str
    schema: dict[str, Any]
    sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "namespace": self.namespace,
            "name": self.name,
            "schema": self.schema,
            "sha256": self.sha256,
        }


def _entry(namespace: str, name: str, schema: Mapping[str, Any]) -> ContractEntry:
    body = dict(schema)
    return ContractEntry(namespace=namespace, name=name, schema=body, sha256=payload_hash(body))


def _tool_entries() -> list[ContractEntry]:
    return [_entry(NS_TOOL, name, impl.input_schema) for name, impl in TOOL_REGISTRY.items()]


def _payload_models() -> list[Any]:
    # MessagePayload is Annotated[Union[...], Field(discriminator="kind")].
    union = get_args(MessagePayload)[0]
    return list(get_args(union))


def _payload_entries() -> list[ContractEntry]:
    out: list[ContractEntry] = []
    for model in _payload_models():
        kind = model.model_fields["kind"].default
        out.append(_entry(NS_PAYLOAD, kind, model.model_json_schema()))
    return out


def _snapshot_sha(entries: Iterable[ContractEntry], version: int) -> str:
    body = {
        "schema": CONTRACT_SCHEMA,
        "version": version,
        "entries": [e.to_dict() for e in entries],
    }
    return payload_hash(body)


@dataclass(frozen=True)
class ContractSnapshot:
    """The single canonical snapshot of every published shared contract."""

    schema: str
    version: int
    entries: tuple[ContractEntry, ...]
    sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "version": self.version,
            "sha256": self.sha256,
            "entries": [e.to_dict() for e in self.entries],
        }

    @classmethod
    def from_dict(cls, obj: Mapping[str, Any]) -> ContractSnapshot:
        entries = tuple(
            ContractEntry(
                namespace=e["namespace"],
                name=e["name"],
                schema=e["schema"],
                sha256=e["sha256"],
            )
            for e in obj["entries"]
        )
        return cls(
            schema=obj["schema"],
            version=int(obj["version"]),
            entries=entries,
            sha256=obj["sha256"],
        )

    def entry_map(self) -> dict[tuple[str, str], ContractEntry]:
        return {(e.namespace, e.name): e for e in self.entries}

    def names(self, namespace: str) -> frozenset[str]:
        return frozenset(e.name for e in self.entries if e.namespace == namespace)


def build_live_snapshot(version: int = CONTRACT_VERSION) -> ContractSnapshot:
    """Aggregate the live MCP tool schemas + payload-kind schemas, deterministically
    ordered, into one canonical snapshot. Pure read of the two registries."""
    entries = sorted(
        _tool_entries() + _payload_entries(), key=lambda e: (e.namespace, e.name)
    )
    return ContractSnapshot(
        schema=CONTRACT_SCHEMA,
        version=version,
        entries=tuple(entries),
        sha256=_snapshot_sha(entries, version),
    )


# ── Freeze registry (ensureMutable) ───────────────────────────────────


class ContractRegistry:
    """Preload mutable -> freeze immutable. After :meth:`freeze`, any
    :meth:`declare` fails closed (the ``ensureMutable`` pattern). A second freeze
    also raises (LingFrame ``init`` twice = fail-fast)."""

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], ContractEntry] = {}
        self._frozen = False
        self._snapshot: ContractSnapshot | None = None

    @property
    def is_frozen(self) -> bool:
        return self._frozen

    @property
    def snapshot(self) -> ContractSnapshot | None:
        return self._snapshot

    def _ensure_mutable(self) -> None:
        if self._frozen:
            raise ContractFrozenError(
                "contract registry is frozen; published shapes are immutable (ensureMutable)"
            )

    def declare(self, entry: ContractEntry) -> None:
        self._ensure_mutable()
        self._entries[(entry.namespace, entry.name)] = entry

    def freeze(self, version: int = CONTRACT_VERSION) -> ContractSnapshot:
        self._ensure_mutable()
        entries = tuple(
            sorted(self._entries.values(), key=lambda e: (e.namespace, e.name))
        )
        self._snapshot = ContractSnapshot(
            schema=CONTRACT_SCHEMA,
            version=version,
            entries=entries,
            sha256=_snapshot_sha(entries, version),
        )
        self._frozen = True
        return self._snapshot


# The process-wide registry, frozen once at startup by :func:`freeze_contracts`.
CONTRACTS = ContractRegistry()


def freeze_contracts(version: int = CONTRACT_VERSION) -> ContractSnapshot:
    """Startup hook: preload the live shared contracts and freeze them. After this
    any runtime ``declare`` fails closed. Calling twice raises ContractFrozenError
    (fail-fast on double-init); the startup caller isolates the exception."""
    for entry in _tool_entries() + _payload_entries():
        CONTRACTS.declare(entry)
    return CONTRACTS.freeze(version)


# ── Diff gate (breaking change => version bump + migration note) ──────


@dataclass(frozen=True)
class ContractChange:
    namespace: str
    name: str
    change: str  # "added" | "removed" | "schema_changed"
    old_sha256: str | None
    new_sha256: str | None

    @property
    def is_breaking(self) -> bool:
        # Removing a published contract or changing its shape breaks consumers;
        # adding a new one is additive (forward-compatible).
        return self.change in ("removed", "schema_changed")

    def to_dict(self) -> dict[str, Any]:
        return {
            "namespace": self.namespace,
            "name": self.name,
            "change": self.change,
            "old_sha256": self.old_sha256,
            "new_sha256": self.new_sha256,
            "breaking": self.is_breaking,
        }


def diff_snapshots(old: ContractSnapshot, new: ContractSnapshot) -> list[ContractChange]:
    om, nm = old.entry_map(), new.entry_map()
    changes: list[ContractChange] = []
    for key in sorted(set(om) | set(nm)):
        ns, name = key
        o, n = om.get(key), nm.get(key)
        if o is None and n is not None:
            changes.append(ContractChange(ns, name, "added", None, n.sha256))
        elif n is None and o is not None:
            changes.append(ContractChange(ns, name, "removed", o.sha256, None))
        elif o is not None and n is not None and o.sha256 != n.sha256:
            changes.append(ContractChange(ns, name, "schema_changed", o.sha256, n.sha256))
    return changes


@dataclass(frozen=True)
class ContractDiffReport:
    changes: tuple[ContractChange, ...]
    breaking: tuple[ContractChange, ...]
    additive: tuple[ContractChange, ...]
    version_bumped: bool
    migration_note: str
    ok: bool
    violations: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "version_bumped": self.version_bumped,
            "migration_note": self.migration_note,
            "breaking": [c.to_dict() for c in self.breaking],
            "additive": [c.to_dict() for c in self.additive],
            "violations": list(self.violations),
        }


def verify_diff(
    old: ContractSnapshot, new: ContractSnapshot, *, migration_note: str = ""
) -> ContractDiffReport:
    """A breaking change is acknowledged only with BOTH a higher version AND a
    non-empty migration note. Additive-only drift is always ok (freeze the shape,
    not the ability to add)."""
    changes = diff_snapshots(old, new)
    breaking = tuple(c for c in changes if c.is_breaking)
    additive = tuple(c for c in changes if not c.is_breaking)
    bumped = new.version > old.version
    note = migration_note.strip()
    violations: list[str] = []
    if breaking:
        if not bumped:
            violations.append(
                f"{len(breaking)} breaking contract change(s) require a version bump "
                f"(baseline={old.version}, live={new.version})"
            )
        if not note:
            violations.append("breaking contract change(s) require a migration note")
    return ContractDiffReport(
        changes=tuple(changes),
        breaking=breaking,
        additive=additive,
        version_bumped=bumped,
        migration_note=note,
        ok=not violations,
        violations=tuple(violations),
    )


# ── Committed baseline (the CI drift gate anchor) ─────────────────────


def default_baseline_path() -> Path:
    return Path(__file__).resolve().parent / BASELINE_FILENAME


def load_baseline(path: Path | None = None) -> ContractSnapshot | None:
    p = Path(path) if path is not None else default_baseline_path()
    if not p.is_file():
        return None
    try:
        return ContractSnapshot.from_dict(json.loads(p.read_text("utf-8")))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_baseline(snapshot: ContractSnapshot, path: Path | None = None) -> Path:
    """Regenerate the committed baseline (a DEV step, paired with a version bump
    + migration note for breaking changes). Indented sorted JSON for readable CI
    diffs; the integrity sha inside is canonical_json-based."""
    p = Path(path) if path is not None else default_baseline_path()
    p.write_text(
        json.dumps(snapshot.to_dict(), sort_keys=True, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return p


def verify_against_baseline(
    *,
    migration_note: str = "",
    baseline_path: Path | None = None,
    version: int = CONTRACT_VERSION,
) -> ContractDiffReport:
    """Diff the live contracts against the committed baseline. No baseline yet =
    first freeze (everything additive, ok)."""
    live = build_live_snapshot(version)
    baseline = load_baseline(baseline_path)
    if baseline is None:
        empty = ContractSnapshot(CONTRACT_SCHEMA, version, (), _snapshot_sha((), version))
        return verify_diff(empty, live, migration_note=migration_note)
    return verify_diff(baseline, live, migration_note=migration_note)


# ── Reserved kinds (ApiOverrideVerifier analog) ───────────────────────

# The platform owns these payload kinds + tool names. A skill package may not
# declare it defines/overrides one (contract forgery) — checked at install time.
RESERVED_PAYLOAD_KINDS = frozenset(e.name for e in _payload_entries())
RESERVED_TOOL_NAMES = frozenset(TOOL_REGISTRY)


def reserved_kind_violations(declared_kinds: Iterable[str]) -> list[str]:
    """Which declared kinds collide with a platform-reserved payload kind."""
    return sorted({str(k) for k in declared_kinds} & RESERVED_PAYLOAD_KINDS)


def verify_skill_contract_claims(manifest_obj: Mapping[str, Any]) -> list[str]:
    """Install-time contract-forgery guard: a skill manifest must not claim a
    platform-reserved payload kind. Additive — a manifest with no ``kinds`` claim
    (every existing skill) has zero violations."""
    kinds = manifest_obj.get("kinds")
    if kinds is None:
        kinds = manifest_obj.get("payload_kinds")
    if not isinstance(kinds, (list, tuple)):
        return []
    return reserved_kind_violations(kinds)
