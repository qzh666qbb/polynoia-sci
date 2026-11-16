"""Schema inference + data contract + drift detection (ErgalicsStudio P1-2).

Pattern borrowed from ErgalicsStudio's ``dataeng/schema.ts`` (MIT) — REWRITTEN
for Python, not copied. Pure functions, zero SQLAlchemy / zero I/O: rows arrive
as an iterable of mappings (the caller parses CSV/JSON at the boundary). Builds
on the P0-5 data-quality engine — ``suggest_contract`` emits a
``TableExpectations`` and ``validate_against_schema`` delegates to
``evaluate_quality``, so there is ONE validation source of truth, not two.

Surfaces:
* ``infer_schema``        — 7 column types + regex fingerprints, primary-key
  candidates, functional-dependency A->B candidates (<=40 cols to bound
  O(c^2 n)) and numeric Pearson>=0.7 correlation candidates.
* ``to_json_schema``      — JSON Schema draft-07 projection of an inferred schema.
* ``suggest_contract``    — a declarative data contract (P0-5 expectations).
* ``validate_against_schema`` — row-level validation via the P0-5 engine.
* ``diff_schemas``        — 7 drift kinds graded info/warning/error.

Honest boundaries (never overclaim):
* Column types, primary keys, functional dependencies and correlations are
  HEURISTIC CANDIDATES for a human to confirm — not ground truth. Functional
  dependency A->B only means "each observed A value mapped to one B value in
  THIS sample"; it is not a proven constraint. Every report carries the
  ``*_heuristic`` flag so a consumer cannot mistake a candidate for a fact.
* Type inference works on raw text too: a leading-zero identifier ("007") stays
  a string instead of collapsing to integer 7, so codes are not silently lost.
* Drift grading is advisory: ``error`` marks a contract-breaking change (type
  change), ``warning`` a risky one (column removed, nullability tightened,
  category set expanded, range drift), ``info`` a benign one. Nothing here
  edits, deletes, or gates data — it reports.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from polynoia.domain.errors import Severity
from polynoia.research.data_quality import (
    ColumnExpectation,
    QualityReport,
    TableExpectations,
    evaluate_quality,
)

# The 7 inferred column types (+ "unknown" for an all-null column).
COLUMN_TYPES = (
    "integer",
    "number",
    "boolean",
    "date",
    "datetime",
    "categorical",
    "string",
)
UNKNOWN = "unknown"

MAX_FD_COLS = 40            # bound functional-dependency search to O(c^2 n), c<=40
CORR_THRESHOLD = 0.7        # |Pearson r| >= this -> a correlation CANDIDATE
CATEGORICAL_MAX_DISTINCT = 50
CATEGORICAL_MAX_RATIO = 0.5
CATEGORY_CAP = 100          # cap stored enum values so a high-card column cannot bloat
MIN_CORR_PAIRS = 3          # need >=3 paired finite points for a meaningful r

_BOOLEAN_RE = re.compile(r"^(true|false|yes|no|t|f|y|n)$", re.IGNORECASE)
_INTEGER_RE = re.compile(r"^[+-]?\d+$")
_NUMBER_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?(\.\d+)?(Z|[+-]\d{2}:?\d{2})?$"
)

# Named regex fingerprints characterizing a string column's values. Order matters:
# the first pattern that covers the most values wins (ties broken by this order).
_FINGERPRINTS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("email", re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")),
    ("uuid", re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")),
    ("url", re.compile(r"^https?://[^\s]+$", re.IGNORECASE)),
    ("iso_datetime", _DATETIME_RE),
    ("iso_date", _DATE_RE),
    ("integer", _INTEGER_RE),
    ("number", _NUMBER_RE),
    ("boolean", _BOOLEAN_RE),
)


def _hashable(value: Any) -> Any:
    try:
        hash(value)
        return value
    except TypeError:
        return repr(value)


def _is_finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _has_leading_zero(s: str) -> bool:
    """A numeric-looking token with a significant leading zero ("007", "0123")
    is an identifier, not a quantity — keep it as text."""
    body = s.lstrip("+-")
    return len(body) > 1 and body[0] == "0" and body[1] != "."


def _value_type(value: Any) -> str | None:
    """Per-value candidate type. None means null/missing (excluded from typing)."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number" if math.isfinite(value) else "string"
    if isinstance(value, str):
        s = value.strip()
        if s == "":
            return None
        if _BOOLEAN_RE.match(s):
            return "boolean"
        if _INTEGER_RE.match(s) and not _has_leading_zero(s):
            return "integer"
        if _NUMBER_RE.match(s) and not _has_leading_zero(s):
            return "number"
        if _DATETIME_RE.match(s):
            return "datetime"
        if _DATE_RE.match(s):
            return "date"
        return "string"
    return "string"


def _as_finite(value: Any) -> float | None:
    if _is_finite_number(value):
        return float(value)
    if isinstance(value, str):
        s = value.strip()
        if _NUMBER_RE.match(s) and not _has_leading_zero(s):
            try:
                f = float(s)
            except ValueError:
                return None
            return f if math.isfinite(f) else None
    return None


def _fingerprint(values: list[str]) -> tuple[str | None, float]:
    """Dominant named regex pattern over non-empty string values + its coverage."""
    if not values:
        return None, 0.0
    best_name: str | None = None
    best_hits = 0
    for name, pat in _FINGERPRINTS:
        hits = sum(1 for v in values if pat.match(v))
        if hits > best_hits:
            best_hits, best_name = hits, name
    if best_name is None or best_hits == 0:
        return None, 0.0
    return best_name, best_hits / len(values)


# ── Inferred schema structures ────────────────────────────────────────────────
@dataclass(frozen=True)
class ColumnSchema:
    name: str
    type: str
    nullable: bool
    count: int
    null_count: int
    distinct_count: int
    unique_ratio: float
    pk_candidate: bool
    fingerprint: str | None
    fingerprint_coverage: float
    minimum: float | None
    maximum: float | None
    mean: float | None
    categories: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": self.type,
            "nullable": self.nullable,
            "count": self.count,
            "null_count": self.null_count,
            "distinct_count": self.distinct_count,
            "unique_ratio": self.unique_ratio,
            "pk_candidate": self.pk_candidate,
            "fingerprint": self.fingerprint,
            "fingerprint_coverage": self.fingerprint_coverage,
            "minimum": self.minimum,
            "maximum": self.maximum,
            "mean": self.mean,
            "categories": list(self.categories),
            "type_heuristic": True,
            "pk_candidate_heuristic": True,
        }

    @staticmethod
    def from_dict(obj: Mapping[str, Any]) -> ColumnSchema:
        cats = obj.get("categories") or []
        return ColumnSchema(
            name=str(obj.get("name", "")),
            type=str(obj.get("type", UNKNOWN)),
            nullable=bool(obj.get("nullable", False)),
            count=int(obj.get("count", 0)),
            null_count=int(obj.get("null_count", 0)),
            distinct_count=int(obj.get("distinct_count", 0)),
            unique_ratio=float(obj.get("unique_ratio", 0.0)),
            pk_candidate=bool(obj.get("pk_candidate", False)),
            fingerprint=obj.get("fingerprint"),
            fingerprint_coverage=float(obj.get("fingerprint_coverage", 0.0)),
            minimum=obj.get("minimum"),
            maximum=obj.get("maximum"),
            mean=obj.get("mean"),
            categories=tuple(str(c) for c in cats),
        )


@dataclass(frozen=True)
class FunctionalDependency:
    determinant: str
    dependent: str
    support: int          # distinct determinant values observed
    heuristic: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "determinant": self.determinant,
            "dependent": self.dependent,
            "support": self.support,
            "heuristic": self.heuristic,
        }


@dataclass(frozen=True)
class Correlation:
    col_a: str
    col_b: str
    pearson_r: float
    n: int
    candidate: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "col_a": self.col_a,
            "col_b": self.col_b,
            "pearson_r": self.pearson_r,
            "n": self.n,
            "candidate": self.candidate,
        }


@dataclass(frozen=True)
class SchemaReport:
    row_count: int
    columns: tuple[ColumnSchema, ...]
    primary_key_candidates: tuple[str, ...]
    functional_dependencies: tuple[FunctionalDependency, ...]
    correlations: tuple[Correlation, ...]
    fd_search_skipped: bool   # True when >MAX_FD_COLS columns (FD not attempted)

    def to_dict(self) -> dict[str, Any]:
        return {
            "row_count": self.row_count,
            "columns": [c.to_dict() for c in self.columns],
            "primary_key_candidates": list(self.primary_key_candidates),
            "functional_dependencies": [f.to_dict() for f in self.functional_dependencies],
            "correlations": [c.to_dict() for c in self.correlations],
            "fd_search_skipped": self.fd_search_skipped,
            "fd_heuristic": True,
            "correlation_heuristic": True,
        }

    @staticmethod
    def from_dict(obj: Mapping[str, Any]) -> SchemaReport:
        cols = tuple(ColumnSchema.from_dict(c) for c in obj.get("columns", []))
        fds = tuple(
            FunctionalDependency(
                determinant=str(f.get("determinant", "")),
                dependent=str(f.get("dependent", "")),
                support=int(f.get("support", 0)),
            )
            for f in obj.get("functional_dependencies", [])
        )
        corrs = tuple(
            Correlation(
                col_a=str(c.get("col_a", "")),
                col_b=str(c.get("col_b", "")),
                pearson_r=float(c.get("pearson_r", 0.0)),
                n=int(c.get("n", 0)),
            )
            for c in obj.get("correlations", [])
        )
        return SchemaReport(
            row_count=int(obj.get("row_count", 0)),
            columns=cols,
            primary_key_candidates=tuple(str(p) for p in obj.get("primary_key_candidates", [])),
            functional_dependencies=fds,
            correlations=corrs,
            fd_search_skipped=bool(obj.get("fd_search_skipped", False)),
        )


@dataclass
class _ColAcc:
    name: str
    count: int = 0
    null_count: int = 0
    distinct: set[Any] = field(default_factory=set)
    types: set[str] = field(default_factory=set)
    finite: list[float] = field(default_factory=list)
    strings: list[str] = field(default_factory=list)

    def observe(self, v: Any) -> None:
        self.count += 1
        t = _value_type(v)
        if t is None:
            self.null_count += 1
            return
        self.distinct.add(_hashable(v))
        self.types.add(t)
        f = _as_finite(v)
        if f is not None:
            self.finite.append(f)
        if isinstance(v, str) and v.strip():
            self.strings.append(v.strip())

    def _resolve_type(self) -> str:
        non_null = self.count - self.null_count
        if non_null == 0 or not self.types:
            return UNKNOWN
        if self.types == {"integer"}:
            return "integer"
        if self.types <= {"integer", "number"}:
            return "number"
        if self.types == {"boolean"}:
            return "boolean"
        if self.types == {"date"}:
            return "date"
        if self.types == {"datetime"}:
            return "datetime"
        if self.types == {"string"}:
            ratio = len(self.distinct) / non_null
            if (
                len(self.distinct) <= CATEGORICAL_MAX_DISTINCT
                and ratio <= CATEGORICAL_MAX_RATIO
            ):
                return "categorical"
            return "string"
        return "string"   # mixed value types fall back to text

    def finalize(self) -> ColumnSchema:
        ctype = self._resolve_type()
        non_null = self.count - self.null_count
        unique_ratio = (len(self.distinct) / non_null) if non_null else 0.0
        pk = non_null > 0 and self.null_count == 0 and unique_ratio == 1.0
        minimum = min(self.finite) if self.finite else None
        maximum = max(self.finite) if self.finite else None
        mean = (sum(self.finite) / len(self.finite)) if self.finite else None
        fp_name, fp_cov = _fingerprint(self.strings)
        categories: tuple[str, ...] = ()
        if ctype == "categorical":
            categories = tuple(sorted(str(d) for d in self.distinct)[:CATEGORY_CAP])
        return ColumnSchema(
            name=self.name,
            type=ctype,
            nullable=self.null_count > 0,
            count=self.count,
            null_count=self.null_count,
            distinct_count=len(self.distinct),
            unique_ratio=unique_ratio,
            pk_candidate=pk,
            fingerprint=fp_name,
            fingerprint_coverage=fp_cov,
            minimum=minimum,
            maximum=maximum,
            mean=mean,
            categories=categories,
        )


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < MIN_CORR_PAIRS or n != len(ys):
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx <= 0 or syy <= 0:
        return None   # zero variance -> undefined correlation, not 0
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    r = sxy / math.sqrt(sxx * syy)
    return max(-1.0, min(1.0, r))


def _functional_dependencies(
    columns: list[str], value_maps: dict[str, list[Any]]
) -> tuple[FunctionalDependency, ...]:
    """A->B holds when every observed non-null A value maps to exactly one
    distinct non-null B value. Heuristic candidate, bounded to <=MAX_FD_COLS."""
    fds: list[FunctionalDependency] = []
    for a in columns:
        a_vals = value_maps[a]
        for b in columns:
            if a == b:
                continue
            b_vals = value_maps[b]
            groups: dict[Any, set[Any]] = {}
            ok = True
            support = 0
            for av, bv in zip(a_vals, b_vals, strict=True):
                if av is None or bv is None:
                    continue
                ka, kb = _hashable(av), _hashable(bv)
                if ka not in groups:
                    groups[ka] = set()
                    support += 1
                groups[ka].add(kb)
                if len(groups[ka]) > 1:
                    ok = False
                    break
            if ok and support > 0:
                fds.append(FunctionalDependency(a, b, support))
    return tuple(fds)


def _correlations(
    numeric_cols: list[str], value_maps: dict[str, list[Any]]
) -> tuple[Correlation, ...]:
    out: list[Correlation] = []
    for i, a in enumerate(numeric_cols):
        for b in numeric_cols[i + 1:]:
            xs: list[float] = []
            ys: list[float] = []
            for av, bv in zip(value_maps[a], value_maps[b], strict=True):
                fa, fb = _as_finite(av), _as_finite(bv)
                if fa is not None and fb is not None:
                    xs.append(fa)
                    ys.append(fb)
            r = _pearson(xs, ys)
            if r is not None and abs(r) >= CORR_THRESHOLD:
                out.append(Correlation(a, b, r, len(xs)))
    return tuple(out)


def infer_schema(
    rows: Iterable[Mapping[str, Any]],
    *,
    max_fd_cols: int = MAX_FD_COLS,
    corr_threshold: float = CORR_THRESHOLD,
) -> SchemaReport:
    """Single pass to infer per-column types + a second bounded pass for
    functional-dependency / correlation CANDIDATES. Heuristic, not ground truth."""
    materialized = [dict(r) for r in rows]
    row_count = len(materialized)
    columns: list[str] = []
    seen: set[str] = set()
    for row in materialized:
        for k in row:
            if k not in seen:
                seen.add(k)
                columns.append(k)

    accs = {c: _ColAcc(c) for c in columns}
    value_maps: dict[str, list[Any]] = {c: [] for c in columns}
    for row in materialized:
        for c in columns:
            v = row.get(c)
            accs[c].observe(v)
            value_maps[c].append(v)

    col_schemas = tuple(accs[c].finalize() for c in columns)
    pk_candidates = tuple(c.name for c in col_schemas if c.pk_candidate)

    fd_skipped = len(columns) > max_fd_cols
    fds: tuple[FunctionalDependency, ...] = ()
    if not fd_skipped and row_count > 0:
        fds = _functional_dependencies(columns, value_maps)

    numeric_cols = [c.name for c in col_schemas if c.type in ("integer", "number")]
    corrs: tuple[Correlation, ...] = ()
    if row_count > 0:
        corrs = _correlations(numeric_cols, value_maps)
        if corr_threshold != CORR_THRESHOLD:
            corrs = tuple(c for c in corrs if abs(c.pearson_r) >= corr_threshold)

    return SchemaReport(
        row_count=row_count,
        columns=col_schemas,
        primary_key_candidates=pk_candidates,
        functional_dependencies=fds,
        correlations=corrs,
        fd_search_skipped=fd_skipped,
    )


# ── JSON Schema draft-07 projection ───────────────────────────────────────────
_JSON_TYPE = {
    "integer": "integer",
    "number": "number",
    "boolean": "boolean",
    "date": "string",
    "datetime": "string",
    "categorical": "string",
    "string": "string",
}


def to_json_schema(report: SchemaReport, *, title: str = "Inferred data schema") -> dict[str, Any]:
    """Project an inferred schema to JSON Schema draft-07. A CANDIDATE contract
    derived from a sample — a human confirms it before it becomes authoritative."""
    properties: dict[str, Any] = {}
    required: list[str] = []
    for col in report.columns:
        if col.type == UNKNOWN:
            properties[col.name] = {}
            continue
        base = _JSON_TYPE.get(col.type, "string")
        types = [base, "null"] if col.nullable else [base]
        prop: dict[str, Any] = {"type": types if col.nullable else base}
        if col.type == "date":
            prop["format"] = "date"
        elif col.type == "datetime":
            prop["format"] = "date-time"
        elif col.type == "categorical" and col.categories:
            enum: list[Any] = list(col.categories)
            if col.nullable:
                enum.append(None)
            prop["enum"] = enum
        if col.type in ("integer", "number"):
            if col.minimum is not None:
                prop["minimum"] = col.minimum
            if col.maximum is not None:
                prop["maximum"] = col.maximum
        properties[col.name] = prop
        if not col.nullable:
            required.append(col.name)
    schema: dict[str, Any] = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "title": title,
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = required
    return schema


# ── Data contract (reuses the P0-5 expectations engine) ───────────────────────
_CONTRACT_KIND = {
    "integer": "integer",
    "number": "number",
    "boolean": "boolean",
    "date": "string",
    "datetime": "string",
    "categorical": "string",
    "string": "string",
}


def suggest_contract(report: SchemaReport) -> TableExpectations:
    """Turn an inferred schema into a declarative P0-5 data contract. The contract
    is a SUGGESTION (heuristic types/ranges); severity defaults to warning so an
    inferred contract advises rather than hard-blocks until a human confirms it."""
    cols: list[ColumnExpectation] = []
    for c in report.columns:
        if c.type == UNKNOWN:
            continue
        kind = _CONTRACT_KIND.get(c.type, "string")
        pattern: str | None = None
        allowed: tuple[str, ...] | None = None
        if c.type == "date":
            pattern = _DATE_RE.pattern
        elif c.type == "datetime":
            pattern = _DATETIME_RE.pattern
        elif c.type == "categorical" and c.categories:
            allowed = c.categories
        cols.append(
            ColumnExpectation(
                column=c.name,
                required=not c.nullable,
                kind=kind,
                unique=c.pk_candidate,
                minimum=c.minimum if c.type in ("integer", "number") else None,
                maximum=c.maximum if c.type in ("integer", "number") else None,
                allowed=allowed,
                pattern=pattern,
                severity=Severity.WARNING,
            )
        )
    return TableExpectations(columns=tuple(cols))


def contract_to_dict(contract: TableExpectations) -> dict[str, Any]:
    """Serialize a suggested contract to the JSON shape ``expectations_from_dict``
    parses, so it can be saved as an expectations file and reused by P0-5."""
    return {
        "columns": [
            {
                "column": c.column,
                "required": c.required,
                "kind": c.kind,
                "unique": c.unique,
                "minimum": c.minimum,
                "maximum": c.maximum,
                "allowed": list(c.allowed) if c.allowed is not None else None,
                "pattern": c.pattern,
                "severity": c.severity.value,
            }
            for c in contract.columns
        ],
        "unique_keys": [list(k) for k in contract.unique_keys],
    }


def validate_against_schema(
    rows: Iterable[Mapping[str, Any]], report: SchemaReport
) -> QualityReport:
    """Row-level validation against an inferred schema, via the P0-5 engine —
    one validation source of truth. Lazy full collection; capped row indices."""
    return evaluate_quality(rows, suggest_contract(report))


# ── Schema drift (7 kinds, info/warning/error) ────────────────────────────────
DRIFT_KINDS = (
    "column_added",
    "column_removed",
    "type_changed",
    "nullability_changed",
    "categories_expanded",
    "categories_shrunk",
    "range_drift",
)
_RANGE_DRIFT_TOL = 0.1   # 10% relative shift of a numeric bound -> range drift


@dataclass(frozen=True)
class DriftIssue:
    kind: str
    severity: Severity
    column: str
    message: str
    old_value: Any
    new_value: Any

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "severity": self.severity.value,
            "column": self.column,
            "message": self.message,
            "old_value": self.old_value,
            "new_value": self.new_value,
        }


@dataclass(frozen=True)
class DriftReport:
    issues: tuple[DriftIssue, ...]

    @property
    def ok(self) -> bool:
        """No ERROR-grade drift. Warnings/info are advisory, not blocking."""
        return not any(i.severity in (Severity.ERROR, Severity.FATAL) for i in self.issues)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "issues": [i.to_dict() for i in self.issues],
            "error_count": sum(1 for i in self.issues if i.severity == Severity.ERROR),
            "warning_count": sum(1 for i in self.issues if i.severity == Severity.WARNING),
            "info_count": sum(1 for i in self.issues if i.severity == Severity.INFO),
        }


def _range_shifted(old: float | None, new: float | None) -> bool:
    if old is None or new is None:
        return False
    if old == new:
        return False
    denom = abs(old) if old != 0 else 1.0
    return abs(new - old) / denom > _RANGE_DRIFT_TOL


def diff_schemas(old: SchemaReport, new: SchemaReport) -> DriftReport:
    """Compare two inferred schemas across 7 drift kinds. Advisory grading:
    type change is error (contract-breaking); removal / tightened nullability /
    expanded categories / range drift are warning; addition / relaxed nullability
    / shrunk categories are info. Reports only — never edits or gates data."""
    old_cols = {c.name: c for c in old.columns}
    new_cols = {c.name: c for c in new.columns}
    issues: list[DriftIssue] = []

    for name in new_cols:
        if name not in old_cols:
            issues.append(DriftIssue(
                "column_added", Severity.INFO, name,
                f"column {name!r} added", None, new_cols[name].type,
            ))
    for name in old_cols:
        if name not in new_cols:
            issues.append(DriftIssue(
                "column_removed", Severity.WARNING, name,
                f"column {name!r} removed (downstream consumers may break)",
                old_cols[name].type, None,
            ))

    for name in old_cols:
        if name not in new_cols:
            continue
        o, n = old_cols[name], new_cols[name]
        if o.type != n.type and UNKNOWN not in (o.type, n.type):
            issues.append(DriftIssue(
                "type_changed", Severity.ERROR, name,
                f"column {name!r} type changed {o.type} -> {n.type}", o.type, n.type,
            ))
        if o.nullable != n.nullable:
            if n.nullable:
                issues.append(DriftIssue(
                    "nullability_changed", Severity.INFO, name,
                    f"column {name!r} became nullable", o.nullable, n.nullable,
                ))
            else:
                issues.append(DriftIssue(
                    "nullability_changed", Severity.WARNING, name,
                    f"column {name!r} became required (nulls now violate contract)",
                    o.nullable, n.nullable,
                ))
        if o.categories or n.categories:
            os_, ns_ = set(o.categories), set(n.categories)
            added = ns_ - os_
            removed = os_ - ns_
            if added:
                issues.append(DriftIssue(
                    "categories_expanded", Severity.WARNING, name,
                    f"column {name!r} gained {len(added)} new category value(s)",
                    sorted(os_), sorted(ns_),
                ))
            if removed:
                issues.append(DriftIssue(
                    "categories_shrunk", Severity.INFO, name,
                    f"column {name!r} dropped {len(removed)} category value(s)",
                    sorted(os_), sorted(ns_),
                ))
        if (
            o.type in ("integer", "number")
            and n.type in ("integer", "number")
            and (_range_shifted(o.minimum, n.minimum) or _range_shifted(o.maximum, n.maximum))
        ):
            issues.append(DriftIssue(
                "range_drift", Severity.WARNING, name,
                f"column {name!r} numeric range drifted beyond "
                f"{int(_RANGE_DRIFT_TOL * 100)}%",
                [o.minimum, o.maximum], [n.minimum, n.maximum],
            ))

    order = {s: i for i, s in enumerate((Severity.ERROR, Severity.WARNING, Severity.INFO))}
    issues.sort(key=lambda d: (order.get(d.severity, 9), d.column, d.kind))
    return DriftReport(issues=tuple(issues))