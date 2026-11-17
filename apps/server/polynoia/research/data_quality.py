"""Data-quality engine — the GIGO defense for real experiment data.

Pattern borrowed from ErgalicsStudio's data-quality / validation layers (MIT) —
REWRITTEN for Python, not copied. Consumes the shared ``domain/errors`` taxonomy
(``Severity`` / ``ErrorCode`` / ``Result``) built once for CogitoAgent P1-2 +
ErgalicsStudio P0-5.

Three pure surfaces, zero SQLAlchemy / zero I/O (rows arrive as an iterable of
mappings; the caller parses CSV/JSON at the boundary):

* ``evaluate_quality`` — declarative expectations, **lazy full collection**: it
  iterates every row and gathers EVERY issue, never short-circuiting on the first
  bad row, so one bad row cannot hide the rest.
* ``profile``          — single-pass column profiling + IQR outlier candidates +
  inferred schema (heuristic, labelled as such — not ground truth).
* ``split_rows``       — **dead-letter isolation**: a row is quarantined only on
  ERROR/FATAL evidence; warning/info rows stay accepted. "99.9% good rows are not
  blocked by bad rows."

Plus a nested-value validation layer (``(value, path) => issues[]`` combinators +
``IssueBag`` path-prefix merge) for tool-arg / contract validation.

Honest boundaries:
* ``QualityIssue.row_indices`` is CAPPED (default 50) so a million bad rows cannot
  bloat the report; ``row_count`` is the truthful affected total, never truncated.
* ``Result`` is used ONLY at expected-failure boundaries (``expectations_from_dict``).
  Programmer errors still raise — this does not replace Python exceptions.
* IQR outliers and inferred column kinds are CANDIDATES for a human to confirm,
  not automatic deletion rules (deleting data is a declared-contract decision).
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Any

from polynoia.domain.errors import ErrorCode, Result, Severity, err, ok
from polynoia.research import units as _units

ROW_INDEX_CAP = 50
_ISOLATING = frozenset({Severity.ERROR, Severity.FATAL})
_KINDS = frozenset({"number", "integer", "string", "boolean"})


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _is_numeric(value: Any) -> bool:
    """Numeric for profiling/kind inference (includes non-finite floats; stats
    below filter to finite values separately)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _kind_ok(value: Any, kind: str) -> bool:
    if kind == "number":
        return _is_number(value)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "string":
        return isinstance(value, str)
    return True


def _hashable(value: Any) -> Any:
    try:
        hash(value)
        return value
    except TypeError:
        return repr(value)


# ── Quality issues + report ───────────────────────────────────────────────────
@dataclass(frozen=True)
class QualityIssue:
    """One rule's verdict, aggregated across rows. ``row_indices`` is capped for
    display; ``row_count`` is the truthful number of affected rows."""

    code: str
    severity: Severity
    message: str
    column: str | None
    row_indices: tuple[int, ...]
    row_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity.value,
            "message": self.message,
            "column": self.column,
            "row_indices": list(self.row_indices),
            "row_count": self.row_count,
            "row_indices_capped": self.row_count > len(self.row_indices),
        }


@dataclass(frozen=True)
class QualityReport:
    row_count: int
    issues: tuple[QualityIssue, ...]
    error_row_count: int

    @property
    def ok(self) -> bool:
        """No ERROR/FATAL rows. Warnings/info do NOT fail the report (advice)."""
        return self.error_row_count == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "row_count": self.row_count,
            "error_row_count": self.error_row_count,
            "ok": self.ok,
            "issues": [i.to_dict() for i in self.issues],
        }


@dataclass
class _IssueAcc:
    code: str
    severity: Severity
    message: str
    column: str | None
    row_indices: list[int] = field(default_factory=list)
    row_count: int = 0

    def add(self, idx: int, cap: int) -> None:
        if len(self.row_indices) < cap:
            self.row_indices.append(idx)
        self.row_count += 1

    def to_issue(self) -> QualityIssue:
        return QualityIssue(
            self.code, self.severity, self.message, self.column,
            tuple(self.row_indices), self.row_count,
        )


# ── Declarative expectations ──────────────────────────────────────────────────
@dataclass(frozen=True)
class ColumnExpectation:
    column: str
    required: bool = False
    kind: str | None = None
    unique: bool = False
    minimum: float | None = None
    maximum: float | None = None
    allowed: tuple[str, ...] | None = None
    pattern: str | None = None
    unit: str | None = None
    severity: Severity = Severity.ERROR


@lru_cache(maxsize=512)
def _declared_unit(expr: str) -> Result[_units.Unit]:
    """Memoized parse of a column's declared unit (validated at build time).

    Caching keeps the per-row dimensional check cheap over a full collection;
    the expression is guaranteed parseable because ``expectations_from_dict``
    rejects an invalid unit up front."""
    return _units.parse_unit(expr)


@dataclass(frozen=True)
class TableExpectations:
    columns: tuple[ColumnExpectation, ...] = ()
    unique_keys: tuple[tuple[str, ...], ...] = ()


def expectations_from_dict(obj: Any) -> Result[TableExpectations]:
    """Parse a JSON expectations object at the expected-failure boundary → Result.

    Malformed input is an ``Err(EINVALID)`` value, not an exception: the caller
    (tool endpoint) surfaces it to the agent without a stack trace.
    """
    if not isinstance(obj, dict):
        return err(ErrorCode.EINVALID, "expectations must be a JSON object")
    cols_raw = obj.get("columns", [])
    if not isinstance(cols_raw, list):
        return err(ErrorCode.EINVALID, "expectations.columns must be a list")
    columns: list[ColumnExpectation] = []
    for i, c in enumerate(cols_raw):
        if not isinstance(c, dict):
            return err(ErrorCode.EINVALID, f"columns[{i}] must be an object")
        name = c.get("column")
        if not isinstance(name, str) or not name.strip():
            return err(ErrorCode.EINVALID, f"columns[{i}].column must be a non-empty string")
        kind = c.get("kind")
        if kind is not None and kind not in _KINDS:
            return err(ErrorCode.EINVALID, f"columns[{i}].kind must be one of {sorted(_KINDS)}")
        try:
            severity = Severity(c.get("severity", "error"))
        except ValueError:
            return err(ErrorCode.EINVALID, f"columns[{i}].severity is not a valid severity")
        allowed = c.get("allowed")
        if allowed is not None:
            if not isinstance(allowed, list) or not all(isinstance(a, str) for a in allowed):
                return err(ErrorCode.EINVALID, f"columns[{i}].allowed must be a list of strings")
            allowed = tuple(allowed)
        minimum, maximum = c.get("minimum"), c.get("maximum")
        for label, val in (("minimum", minimum), ("maximum", maximum)):
            if val is not None and not _is_number(val):
                return err(ErrorCode.EINVALID, f"columns[{i}].{label} must be a finite number")
        pattern = c.get("pattern")
        if pattern is not None:
            if not isinstance(pattern, str):
                return err(ErrorCode.EINVALID, f"columns[{i}].pattern must be a string")
            try:
                re.compile(pattern)
            except re.error as exc:
                return err(ErrorCode.EINVALID, f"columns[{i}].pattern is an invalid regex: {exc}")
        unit = c.get("unit")
        if unit is not None:
            if not isinstance(unit, str) or not unit.strip():
                return err(ErrorCode.EINVALID, f"columns[{i}].unit must be a non-empty unit expression")
            parsed_unit = _units.parse_unit(unit)
            if parsed_unit.is_err:
                return err(
                    ErrorCode.EINVALID,
                    f"columns[{i}].unit is not a valid unit expression: {parsed_unit.error.message}",
                )
        columns.append(
            ColumnExpectation(
                column=name,
                required=bool(c.get("required", False)),
                kind=kind,
                unique=bool(c.get("unique", False)),
                minimum=minimum,
                maximum=maximum,
                allowed=allowed,
                pattern=pattern,
                unit=unit,
                severity=severity,
            )
        )
    keys_raw = obj.get("unique_keys", [])
    if not isinstance(keys_raw, list):
        return err(ErrorCode.EINVALID, "expectations.unique_keys must be a list")
    keys: list[tuple[str, ...]] = []
    for i, k in enumerate(keys_raw):
        if not isinstance(k, list) or not k or not all(isinstance(x, str) and x.strip() for x in k):
            return err(ErrorCode.EINVALID, f"unique_keys[{i}] must be a non-empty list of column names")
        keys.append(tuple(k))
    return ok(TableExpectations(tuple(columns), tuple(keys)))


# ── Per-row checks (shared by evaluate_quality + split_rows) ──────────────────
def _column_issues(row: Mapping[str, Any], idx: int, exp: ColumnExpectation) -> list[QualityIssue]:
    v = row.get(exp.column)
    if v is None:
        if exp.required:
            return [QualityIssue(
                "null_value", exp.severity,
                f"column {exp.column!r} is required but null", exp.column, (idx,), 1,
            )]
        return []
    issues: list[QualityIssue] = []
    if exp.kind is not None and not _kind_ok(v, exp.kind):
        issues.append(QualityIssue(
            "type_mismatch", exp.severity,
            f"column {exp.column!r} expected kind {exp.kind!r}", exp.column, (idx,), 1,
        ))
    if exp.minimum is not None and _is_number(v) and v < exp.minimum:
        issues.append(QualityIssue(
            "below_minimum", exp.severity,
            f"column {exp.column!r} below minimum {exp.minimum}", exp.column, (idx,), 1,
        ))
    if exp.maximum is not None and _is_number(v) and v > exp.maximum:
        issues.append(QualityIssue(
            "above_maximum", exp.severity,
            f"column {exp.column!r} above maximum {exp.maximum}", exp.column, (idx,), 1,
        ))
    if exp.allowed is not None and v not in exp.allowed:
        issues.append(QualityIssue(
            "not_allowed", exp.severity,
            f"column {exp.column!r} value not in allowed set", exp.column, (idx,), 1,
        ))
    if exp.pattern is not None and isinstance(v, str) and re.search(exp.pattern, v) is None:
        issues.append(QualityIssue(
            "pattern_mismatch", exp.severity,
            f"column {exp.column!r} does not match pattern {exp.pattern!r}", exp.column, (idx,), 1,
        ))
    if exp.unit is not None:
        issues.extend(_unit_issues(v, idx, exp.column, exp.unit, exp.severity))
    return issues


def _unit_issues(
    v: Any, idx: int, col: str, unit_expr: str, severity: Severity
) -> list[QualityIssue]:
    """Dimensional check (ErgalicsStudio P1-4): a plain number is assumed to be
    in the column's declared unit; a quantity string must parse AND be
    dimensionally compatible. Catches an agent's unit error — e.g. a ``'5 J'``
    value in a column declared ``m``. Finiteness is left to the kind/min/max
    checks; this rule cares only about dimension."""
    du = _declared_unit(unit_expr).unwrap()
    if _is_numeric(v):
        return []
    if isinstance(v, str):
        q = _units.parse_quantity(v)
        if q.is_err:
            return [QualityIssue(
                "unit_unparseable", severity,
                f"column {col!r} value {v!r} is not a parseable quantity", col, (idx,), 1,
            )]
        qu = q.unwrap().unit
        if qu is None:
            return []  # bare numeric string — assumed to be in the declared unit
        if not _units.compatible(qu, du):
            return [QualityIssue(
                "unit_incompatible", severity,
                f"column {col!r} value unit {qu.symbol!r} incompatible with declared {du.symbol!r}",
                col, (idx,), 1,
            )]
        return []
    return [QualityIssue(
        "unit_unparseable", severity,
        f"column {col!r} value is not a quantity (expected a number or quantity string)",
        col, (idx,), 1,
    )]


class _UniqueTracker:
    """Cross-row duplicate state for single-column ``unique`` and composite
    ``unique_keys``. The 2nd+ occurrence of a value is the flagged row."""

    def __init__(self, expectations: TableExpectations) -> None:
        self._cols: dict[str, dict[Any, int]] = {
            c.column: {} for c in expectations.columns if c.unique
        }
        self._keys: dict[tuple[str, ...], dict[tuple[Any, ...], int]] = {
            k: {} for k in expectations.unique_keys
        }

    def check(self, row: Mapping[str, Any], idx: int) -> list[QualityIssue]:
        issues: list[QualityIssue] = []
        for col, seen in self._cols.items():
            v = row.get(col)
            if v is None:
                continue
            h = _hashable(v)
            if h in seen:
                issues.append(QualityIssue(
                    "duplicate_value", Severity.ERROR,
                    f"duplicate value in unique column {col!r}", col, (idx,), 1,
                ))
            else:
                seen[h] = idx
        for key, seen_k in self._keys.items():
            vals = tuple(row.get(c) for c in key)
            if any(v is None for v in vals):
                continue
            h = tuple(_hashable(v) for v in vals)
            if h in seen_k:
                issues.append(QualityIssue(
                    "duplicate_key", Severity.ERROR,
                    f"duplicate composite key {list(key)}", None, (idx,), 1,
                ))
            else:
                seen_k[h] = idx
        return issues


def _row_issues(
    row: Mapping[str, Any], idx: int, expectations: TableExpectations, tracker: _UniqueTracker
) -> list[QualityIssue]:
    out: list[QualityIssue] = []
    for exp in expectations.columns:
        out.extend(_column_issues(row, idx, exp))
    out.extend(tracker.check(row, idx))
    return out


def evaluate_quality(
    rows: Iterable[Mapping[str, Any]],
    expectations: TableExpectations,
    *,
    row_index_cap: int = ROW_INDEX_CAP,
) -> QualityReport:
    """Lazy full collection: consume every row, aggregate every issue by rule.

    Issues merge on (code, column, severity, message) so each rule reports once
    with capped ``row_indices`` + truthful ``row_count``. ``error_row_count`` is
    the uncapped number of rows carrying ERROR/FATAL evidence.
    """
    tracker = _UniqueTracker(expectations)
    accs: dict[tuple[str, str | None, Severity, str], _IssueAcc] = {}
    error_rows: set[int] = set()
    n = 0
    for idx, row in enumerate(rows):
        n = idx + 1
        has_error = False
        for qi in _row_issues(row, idx, expectations, tracker):
            if qi.severity in _ISOLATING:
                has_error = True
            key = (qi.code, qi.column, qi.severity, qi.message)
            acc = accs.get(key)
            if acc is None:
                acc = accs[key] = _IssueAcc(qi.code, qi.severity, qi.message, qi.column)
            acc.add(idx, row_index_cap)
        if has_error:
            error_rows.add(idx)
    return QualityReport(n, tuple(a.to_issue() for a in accs.values()), len(error_rows))


# ── Dead-letter row isolation ─────────────────────────────────────────────────
@dataclass(frozen=True)
class RejectedRow:
    index: int
    row: Mapping[str, Any]
    issues: tuple[QualityIssue, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "row": dict(self.row),
            "issues": [i.to_dict() for i in self.issues],
        }


@dataclass(frozen=True)
class SplitResult:
    accepted: tuple[Mapping[str, Any], ...]
    rejected: tuple[RejectedRow, ...]

    @property
    def accepted_count(self) -> int:
        return len(self.accepted)

    @property
    def rejected_count(self) -> int:
        return len(self.rejected)

    def to_dict(self) -> dict[str, Any]:
        return {
            "accepted_count": self.accepted_count,
            "rejected_count": self.rejected_count,
            "rejected": [r.to_dict() for r in self.rejected],
        }


def split_rows(
    rows: Iterable[Mapping[str, Any]], expectations: TableExpectations
) -> SplitResult:
    """Partition rows into accepted / rejected (dead-letter). A row is rejected
    ONLY if it carries ERROR/FATAL evidence; warning/info rows stay accepted, so
    a soft hint never quarantines otherwise-good data."""
    tracker = _UniqueTracker(expectations)
    accepted: list[Mapping[str, Any]] = []
    rejected: list[RejectedRow] = []
    for idx, row in enumerate(rows):
        errs = tuple(
            qi for qi in _row_issues(row, idx, expectations, tracker)
            if qi.severity in _ISOLATING
        )
        if errs:
            rejected.append(RejectedRow(idx, row, errs))
        else:
            accepted.append(row)
    return SplitResult(tuple(accepted), tuple(rejected))


# ── Single-pass profiling + IQR outliers + inferred schema ────────────────────
def _quartile(sorted_vals: list[float], q: float) -> float:
    pos = (len(sorted_vals) - 1) * q
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


@dataclass
class _ColAcc:
    column: str
    count: int = 0
    null_count: int = 0
    distinct: set[Any] = field(default_factory=set)
    numeric_count: int = 0
    int_count: int = 0
    bool_count: int = 0
    finite: list[tuple[int, float]] = field(default_factory=list)

    def observe(self, v: Any, idx: int) -> None:
        self.count += 1
        if v is None:
            self.null_count += 1
            return
        self.distinct.add(_hashable(v))
        if isinstance(v, bool):
            self.bool_count += 1
        elif isinstance(v, int):
            self.int_count += 1
            self.numeric_count += 1
            self.finite.append((idx, float(v)))
        elif isinstance(v, float):
            self.numeric_count += 1
            if math.isfinite(v):
                self.finite.append((idx, v))

    def _inferred_kind(self) -> str:
        non_null = self.count - self.null_count
        if non_null == 0:
            return "unknown"
        if self.bool_count == non_null:
            return "boolean"
        if self.int_count == non_null:
            return "integer"
        if self.numeric_count == non_null:
            return "number"
        return "string"

    def finalize(self, cap: int) -> ColumnProfile:
        vals = [v for _, v in self.finite]
        minimum = min(vals) if vals else None
        maximum = max(vals) if vals else None
        mean = (sum(vals) / len(vals)) if vals else None
        outlier_idx: list[int] = []
        outlier_count = 0
        if len(vals) >= 4:
            s = sorted(vals)
            q1, q3 = _quartile(s, 0.25), _quartile(s, 0.75)
            iqr = q3 - q1
            if iqr > 0:
                lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
                for idx, v in self.finite:
                    if v < lo or v > hi:
                        outlier_count += 1
                        if len(outlier_idx) < cap:
                            outlier_idx.append(idx)
        return ColumnProfile(
            column=self.column,
            count=self.count,
            null_count=self.null_count,
            distinct_count=len(self.distinct),
            inferred_kind=self._inferred_kind(),
            nullable=self.null_count > 0,
            minimum=minimum,
            maximum=maximum,
            mean=mean,
            iqr_outlier_indices=tuple(outlier_idx),
            iqr_outlier_count=outlier_count,
        )


@dataclass(frozen=True)
class ColumnProfile:
    column: str
    count: int
    null_count: int
    distinct_count: int
    inferred_kind: str
    nullable: bool
    minimum: float | None
    maximum: float | None
    mean: float | None
    iqr_outlier_indices: tuple[int, ...]
    iqr_outlier_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "column": self.column,
            "count": self.count,
            "null_count": self.null_count,
            "distinct_count": self.distinct_count,
            "inferred_kind": self.inferred_kind,
            "nullable": self.nullable,
            "minimum": self.minimum,
            "maximum": self.maximum,
            "mean": self.mean,
            "iqr_outlier_indices": list(self.iqr_outlier_indices),
            "iqr_outlier_count": self.iqr_outlier_count,
            "iqr_outliers_heuristic": True,
        }


@dataclass(frozen=True)
class ProfileReport:
    row_count: int
    columns: tuple[ColumnProfile, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "row_count": self.row_count,
            "columns": [c.to_dict() for c in self.columns],
        }


def profile(
    rows: Iterable[Mapping[str, Any]], *, row_index_cap: int = ROW_INDEX_CAP
) -> ProfileReport:
    """Single pass over rows: per-column counts, exact distinct cardinality,
    inferred kind, finite numeric min/max/mean, and IQR outlier CANDIDATES
    (heuristic — a human confirms before any deletion)."""
    cols: dict[str, _ColAcc] = {}
    n = 0
    for idx, row in enumerate(rows):
        n = idx + 1
        for k, v in row.items():
            acc = cols.get(k)
            if acc is None:
                acc = cols[k] = _ColAcc(k)
            acc.observe(v, idx)
    return ProfileReport(n, tuple(a.finalize(row_index_cap) for a in cols.values()))


# ── Nested-value validation: (value, path) => issues[] + IssueBag ─────────────
@dataclass(frozen=True)
class ValidationIssue:
    path: str
    code: str
    message: str
    severity: Severity = Severity.ERROR

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "code": self.code,
            "message": self.message,
            "severity": self.severity.value,
        }


def _join_path(prefix: str, path: str) -> str:
    if not prefix:
        return path
    if not path:
        return prefix
    if path.startswith("["):
        return prefix + path
    return f"{prefix}.{path}"


class IssueBag:
    """Collects validation issues; ``merge`` re-prefixes another bag's paths so a
    sub-validator's local paths become absolute under the parent field."""

    def __init__(self, issues: Iterable[ValidationIssue] = ()) -> None:
        self._issues: list[ValidationIssue] = list(issues)

    @property
    def issues(self) -> tuple[ValidationIssue, ...]:
        return tuple(self._issues)

    def __len__(self) -> int:
        return len(self._issues)

    @property
    def ok(self) -> bool:
        return not self._issues

    def add(self, issue: ValidationIssue) -> None:
        self._issues.append(issue)

    def extend(self, issues: Iterable[ValidationIssue]) -> None:
        self._issues.extend(issues)

    def merge(self, other: IssueBag, prefix: str) -> None:
        for iss in other.issues:
            self._issues.append(replace(iss, path=_join_path(prefix, iss.path)))

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "issues": [i.to_dict() for i in self._issues]}


type Validator = Callable[[Any, str], list[ValidationIssue]]


def required() -> Validator:
    def v(value: Any, path: str) -> list[ValidationIssue]:
        if value is None:
            return [ValidationIssue(path, "null_value", "value is required")]
        return []
    return v


def type_of(kind: str) -> Validator:
    def v(value: Any, path: str) -> list[ValidationIssue]:
        if value is None:
            return []
        if not _kind_ok(value, kind):
            return [ValidationIssue(path, "type_mismatch", f"expected kind {kind!r}")]
        return []
    return v


def pattern(regex: str) -> Validator:
    def v(value: Any, path: str) -> list[ValidationIssue]:
        if not isinstance(value, str):
            return []
        if re.search(regex, value) is None:
            return [ValidationIssue(path, "pattern_mismatch", f"does not match {regex!r}")]
        return []
    return v


def object_schema(
    fields: Mapping[str, Validator], *, required_keys: Iterable[str] = ()
) -> Validator:
    def v(value: Any, path: str) -> list[ValidationIssue]:
        if not isinstance(value, dict):
            return [ValidationIssue(path, "type_mismatch", "expected object")]
        issues: list[ValidationIssue] = []
        for k in required_keys:
            if k not in value:
                issues.append(ValidationIssue(_join_path(path, k), "missing_key", f"required key {k!r} missing"))
        for k, validator in fields.items():
            if k in value:
                issues.extend(validator(value[k], _join_path(path, k)))
        return issues
    return v


def array_of(item: Validator) -> Validator:
    def v(value: Any, path: str) -> list[ValidationIssue]:
        if not isinstance(value, list):
            return [ValidationIssue(path, "type_mismatch", "expected array")]
        issues: list[ValidationIssue] = []
        for i, el in enumerate(value):
            issues.extend(item(el, f"{path}[{i}]"))
        return issues
    return v


def union(*validators: Validator) -> Validator:
    """Pass if ANY branch passes; otherwise report every branch's issues."""
    def v(value: Any, path: str) -> list[ValidationIssue]:
        collected: list[ValidationIssue] = []
        for validator in validators:
            iss = validator(value, path)
            if not iss:
                return []
            collected.extend(iss)
        return collected
    return v


def chain(*validators: Validator) -> Validator:
    """Run ALL validators and collect every issue (lazy full collection)."""
    def v(value: Any, path: str) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        for validator in validators:
            issues.extend(validator(value, path))
        return issues
    return v