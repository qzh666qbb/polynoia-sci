"""BenchStore-style research task catalog (adapted from DeepScientist AISB/catalog).

One YAML file = one benchmark task entry; dropping a file into a catalog dir IS
the registration (auto-discovery, no manual registry). Two sources, scanned in
order: the bundled seed dir ``bench_entries/`` plus the user extension dir
``~/.polynoia/bench_catalog/``. ``<stem>.zh.yaml`` is a FULL Chinese replacement
(not a field-by-field merge); locale=zh (the default) prefers it.

Catalog + fit advice only, NOT an installer: entries are reference facts for
task selection in experiment-design (time band / difficulty / resources /
risk); downloads and execution still go through bash with normal approval.
Entries carrying risk_flags / risk_notes are NEVER recommended (they can only
be listed explicitly) — same exclusion semantics as DeepScientist.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
from pathlib import Path
from typing import Any

import yaml

from polynoia.settings import settings

_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_TIME_BAND_RE = re.compile(r"^(\d+)(?:-(\d+))?([mhd])(\+?)$")
_UNIT_MINUTES = {"m": 1, "h": 60, "d": 1440}

DIFFICULTIES = ("easy", "medium", "hard", "expert")
COST_BANDS = ("very_low", "low", "medium", "high", "very_high")
SNAPSHOT_STATUSES = (
    "runnable", "runnable_not_verified", "partial",
    "restore_needed", "external_eval_required", "data_only",
)
SUPPORT_LEVELS = ("turnkey", "advanced", "recovery")

_LIST_FIELDS = (
    "capability_tags", "track_fit", "primary_outputs",
    "risk_flags", "risk_notes", "launch_profiles",
)
_OBJECT_FIELDS = (
    "environment", "dataset_download", "credential_requirements",
    "paper", "download", "display", "commercial", "resources",
)
_NESTED_LIST_FIELDS = {
    "environment": ("key_packages", "notes"),
    "dataset_download": ("sources", "notes"),
    "credential_requirements": ("items", "notes"),
}
_RESOURCE_KEYS = ("cpu_cores", "ram_gb", "disk_gb", "gpu_count", "gpu_vram_gb")


def default_catalog_dirs() -> list[Path]:
    return [
        Path(__file__).parent / "bench_entries",
        settings.polynoia_home / "bench_catalog",
    ]


def parse_time_band(band: Any) -> tuple[int, int | None] | None:
    """'30m' / '1-2h' / '6h+' -> (low_minutes, high_minutes|None). Unparseable
    input returns None — the entry still lists, but time filtering treats it as
    unknown instead of inventing a number."""
    if not isinstance(band, str):
        return None
    m = _TIME_BAND_RE.match(band.strip())
    if not m:
        return None
    low, high, unit, open_ended = m.groups()
    factor = _UNIT_MINUTES[unit]
    lo = int(low) * factor
    if open_ended:
        return lo, None
    hi = int(high) * factor if high else lo
    if hi < lo:
        return None
    return lo, hi


def device_specs(*, gpu_count: int = 0) -> dict[str, Any]:
    """Resources visible on this machine. CPU/RAM are probed directly; GPU is
    NOT guessed across platforms — defaults to 0 and the caller passes a count
    only when the user confirmed a card. Unknown dimensions never block."""
    ram_gb: float | None = None
    with contextlib.suppress(ValueError, OSError, AttributeError):
        ram_gb = round(
            os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / (1024**3), 1
        )
    return {
        "cpu_cores": os.cpu_count() or 1,
        "ram_gb": ram_gb,
        "gpu_count": max(0, int(gpu_count)),
    }


def resource_fit(entry: dict, specs: dict[str, Any]) -> tuple[bool, list[str]]:
    """Compare resources.minimum against local specs. No minimum written =
    runnable (unknown does not block); each numeric key present is checked,
    and dimensions unknown on this machine neither block nor endorse."""
    minimum = (entry.get("resources") or {}).get("minimum") or {}
    shortfalls: list[str] = []
    for key in _RESOURCE_KEYS:
        need = minimum.get(key)
        if not isinstance(need, (int, float)):
            continue
        have = specs.get(key)
        if isinstance(have, (int, float)) and have < need:
            shortfalls.append(f"{key}: 需要 {need}, 本机 {have}")
    return not shortfalls, shortfalls


def _validate_entry(payload: Any, *, entry_id: str) -> list[str]:
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["YAML 根必须是对象"]
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        errors.append("name 必须是非空字符串")
    if "id" in payload and not isinstance(payload["id"], str):
        errors.append("id 必须是字符串")
    if not _ID_RE.match(entry_id):
        errors.append(f"id {entry_id!r} 含非法字符 (只允许字母/数字/._-)")
    for field in _LIST_FIELDS:
        if field in payload and not isinstance(payload[field], list):
            errors.append(f"{field} 必须是列表")
    for field in _OBJECT_FIELDS:
        if field in payload and not isinstance(payload[field], dict):
            errors.append(f"{field} 必须是对象")
    resources = payload.get("resources")
    if isinstance(resources, dict):
        for tier in ("minimum", "recommended"):
            if tier in resources and not isinstance(resources[tier], dict):
                errors.append(f"resources.{tier} 必须是对象")
    for parent, fields in _NESTED_LIST_FIELDS.items():
        obj = payload.get(parent)
        if isinstance(obj, dict):
            for field in fields:
                if field in obj and not isinstance(obj[field], list):
                    errors.append(f"{parent}.{field} 必须是列表")
    profiles = payload.get("launch_profiles")
    if isinstance(profiles, list) and any(not isinstance(p, dict) for p in profiles):
        errors.append("launch_profiles 的每一项必须是对象")
    return errors


def load_catalog(
    dirs: list[Path] | None = None, *, locale: str = "zh"
) -> dict[str, Any]:
    """Scan dirs -> {entries, invalid}. id defaults to the file stem; ids must
    be unique across the whole catalog (a later duplicate is marked invalid).
    With locale=zh, <stem>.zh.yaml fully replaces the English file."""
    scan_dirs = dirs if dirs is not None else default_catalog_dirs()
    # base_stem -> {"base"|"zh": (path, payload, errors)}
    variants: dict[str, dict[str, tuple[Path, Any, list[str]]]] = {}
    invalid: list[dict[str, str]] = []
    for directory in scan_dirs:
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*.yaml")):
            stem = path.name[: -len(".yaml")]
            is_zh = stem.endswith(".zh")
            base_stem = stem[: -len(".zh")] if is_zh else stem
            try:
                payload = yaml.safe_load(path.read_text(encoding="utf-8"))
            except (yaml.YAMLError, UnicodeDecodeError, OSError) as exc:
                invalid.append({"file": str(path), "error": f"YAML 解析失败: {exc}"})
                continue
            entry_id = (
                payload.get("id") if isinstance(payload, dict) and payload.get("id") else base_stem
            )
            errors = _validate_entry(payload, entry_id=str(entry_id))
            slot = variants.setdefault(base_stem, {})
            key = "zh" if is_zh else "base"
            if key in slot:
                invalid.append({"file": str(path), "error": f"重复的条目文件: {base_stem}"})
                continue
            slot[key] = (path, payload, errors)

    entries: list[dict[str, Any]] = []
    seen_ids: dict[str, str] = {}
    for base_stem in sorted(variants):
        slot = variants[base_stem]
        chosen = slot.get("zh") if locale == "zh" and "zh" in slot else slot.get("base")
        if chosen is None:
            continue
        path, payload, errors = chosen
        if errors:
            invalid.append({"file": str(path), "error": "; ".join(errors)})
            continue
        entry_id = str(payload.get("id") or base_stem)
        if entry_id in seen_ids:
            invalid.append({
                "file": str(path),
                "error": f"id {entry_id!r} 与 {seen_ids[entry_id]} 重复",
            })
            continue
        seen_ids[entry_id] = str(path)
        entries.append({
            **payload,
            "id": entry_id,
            "schema_version": payload.get("schema_version", 1),
            "source_file": str(path),
        })
    return {"entries": entries, "invalid": invalid}


def _entry_summary(entry: dict, specs: dict[str, Any]) -> dict[str, Any]:
    fits, shortfalls = resource_fit(entry, specs)
    return {
        "id": entry["id"],
        "name": entry.get("name"),
        "one_line": entry.get("one_line"),
        "task_mode": entry.get("task_mode"),
        "capability_tags": entry.get("capability_tags") or [],
        "time_band": entry.get("time_band"),
        "cost_band": entry.get("cost_band"),
        "difficulty": entry.get("difficulty"),
        "data_access": entry.get("data_access"),
        "snapshot_status": entry.get("snapshot_status"),
        "support_level": entry.get("support_level"),
        "resources_minimum": (entry.get("resources") or {}).get("minimum"),
        "risk_flags": entry.get("risk_flags") or [],
        "risk_notes": entry.get("risk_notes") or [],
        "device_fit": fits,
        "device_shortfalls": shortfalls,
    }


def recommend(
    entries: list[dict],
    *,
    query: str = "",
    max_minutes: int | None = None,
    difficulty: str | None = None,
    specs: dict[str, Any] | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """Recommend = hard filters (risk exclusion / time budget / difficulty /
    device fit) + stable ordering. Risky entries never enter recommendations
    (visible via excluded_risky); unknown time bands don't block but rank last."""
    specs = specs if specs is not None else device_specs()
    q = query.strip().lower()
    excluded_risky = 0
    kept: list[tuple[tuple, dict]] = []
    for entry in entries:
        if entry.get("risk_flags") or entry.get("risk_notes"):
            excluded_risky += 1
            continue
        if difficulty and entry.get("difficulty") != difficulty:
            continue
        band = parse_time_band(entry.get("time_band"))
        if max_minutes is not None and band is not None and band[0] > max_minutes:
            # Optimistic lower bound: only exclude when even the low estimate
            # exceeds the budget; over-budget upper bounds just rank later.
            continue
        fits, _ = resource_fit(entry, specs)
        if not fits:
            continue
        if q:
            haystack = " ".join(
                str(entry.get(k) or "")
                for k in ("name", "one_line", "task_description")
            ).lower() + " " + " ".join(entry.get("capability_tags") or []).lower()
            if q not in haystack:
                continue
        over_budget = (
            max_minutes is not None and band is not None and band[1] is not None
            and band[1] > max_minutes
        )
        rank = (
            entry.get("snapshot_status") != "runnable",
            over_budget,
            band is None,
            SUPPORT_LEVELS.index(entry["support_level"])
            if entry.get("support_level") in SUPPORT_LEVELS else len(SUPPORT_LEVELS),
            DIFFICULTIES.index(entry["difficulty"])
            if entry.get("difficulty") in DIFFICULTIES else len(DIFFICULTIES),
            entry["id"],
        )
        kept.append((rank, entry))
    kept.sort(key=lambda pair: pair[0])
    results = [_entry_summary(e, specs) for _, e in kept[: max(1, limit)]]
    return {
        "results": results,
        "total_matched": len(kept),
        "excluded_risky": excluded_risky,
        "device": specs,
    }


def verify_sha256(path: Path, expected: str) -> dict[str, Any]:
    """Streaming integrity check for a downloaded bundle. A missing/empty
    expectation honestly returns no_expectation — never a fake pass."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    actual = digest.hexdigest()
    expected = (expected or "").strip().lower()
    if not expected:
        return {"verified": False, "reason": "no_expectation", "sha256": actual}
    return {"verified": actual == expected, "sha256": actual, "expected": expected}