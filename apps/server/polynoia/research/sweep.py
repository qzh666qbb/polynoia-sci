"""Parameter sweeps + A/B run diff + response surface (ErgalicsStudio P1-3).

Pattern borrowed from ErgalicsStudio's ``sweep/expandPlan`` + ``runner.ts``
cell-key resume + ``diff.ts`` diffRuns + ``pages/sweeps/surface.ts`` (MIT) —
REWRITTEN for Python, not copied. Pure functions, zero SQLAlchemy / zero I/O:
plans, run param/metric mappings and recorded cells arrive as plain dicts (the
caller parses JSON at the boundary). This module DESIGNS and SUMMARIZES a sweep;
it never executes one. Execution is the host's deterministic compute (or, for an
LLM-per-cell sweep, the agent runtime under ``runtime/budget.py`` gating).

Surfaces:
* ``expand_plan``     — grid (full cartesian) / list (explicit cells) / LHS
  (seeded stratified one-per-stratum, permuted) → a ``SweepPlan`` of keyed cells.
* ``cell_key``        — content hash of a param dict: the resume identity.
* ``resume_cells``    — drop cells whose key is already done (breakpoint resume).
* ``diff_runs``       — key-set union, sorted, per-section A/B structural diff.
* ``response_surface``— 1-axis mean line / 2-axis mean heat grid over a metric.

Honest boundaries (never overclaim):
* LHS is seeded stratified random sampling — exactly one sample per stratum per
  axis with a random cross-axis pairing. It is NOT a space-filling / maximin
  optimized design; "latin hypercube" here means the stratification property only.
* ``cell_key`` is a CONTENT hash for resume identity, not a security token: two
  param dicts with the same canonical JSON collide by design (that is the point).
* ``response_surface`` aggregates the MEAN of recorded numeric metric values per
  sampled combination. It is NOT a fitted / interpolated / extrapolated surface:
  combinations never sampled stay absent, and non-numeric metrics are skipped
  (counted), never coerced to a number.
* ``diff_runs`` is a STRUCTURAL key-set comparison (same/changed/added/removed +
  numeric delta). It carries no statistical-significance claim — a changed number
  is not evidence of a real effect.
* A sweep over LLM runs costs one run per cell. This module only plans; the skill
  must check ``get_budget`` first and freeze caps (G6) before an LLM sweep.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from itertools import product
from typing import Any

from polynoia.domain.errors import ErrorCode, Result, err, ok

SWEEP_METHODS = ("grid", "list", "lhs")

# A hostile / pathological plan must not materialize an unbounded cell list.
# Exceeding the cap is an explicit error, NEVER a silent truncation.
MAX_CELLS = 10_000

SWEEP_LABEL = "扫描只生成参数组合不执行;LLM 逐格扫描成本高,须先过预算门禁(G6)"
DIFF_LABEL = "A/B 是键集结构差异非统计显著性;数值差仅供参考"
SURFACE_LABEL = "响应面是已采样组合的均值聚合,非拟合曲面;未采样组合不插值,非数值指标跳过"


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _sort_key(value: Any) -> tuple[int, Any]:
    """Order numeric axis values numerically, everything else lexically by str.
    Keeps a mixed / categorical axis deterministic without raising on compare."""
    if _is_number(value):
        return (0, float(value))
    return (1, str(value))


# ── Cell identity + resume ────────────────────────────────────────────────────
def cell_key(params: Mapping[str, Any]) -> str:
    """SHA-256 over the canonical (key-sorted, compact) JSON of a param dict.

    Order-independent: {a:1,b:2} and {b:2,a:1} share a key. This is the resume
    identity — a content hash, NOT a security token. Non-JSON values fall back to
    str() so a stray object still yields a stable key rather than raising.
    """
    canon = json.dumps(
        dict(params), sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SweepCell:
    params: dict[str, Any]
    cell_key: str

    def to_dict(self) -> dict[str, Any]:
        return {"params": dict(self.params), "cell_key": self.cell_key}


def _make_cell(params: Mapping[str, Any]) -> SweepCell:
    p = dict(params)
    return SweepCell(params=p, cell_key=cell_key(p))


def resume_cells(cells: Iterable[SweepCell], done_keys: Iterable[str]) -> list[SweepCell]:
    """Return the cells whose key is NOT already done — breakpoint resume.

    Pure filter; order preserved. ``done_keys`` is whatever the caller recorded
    (e.g. the cell keys of runs already in the ledger). An empty done set returns
    every cell; a fully-done plan returns []."""
    done = set(done_keys)
    return [c for c in cells if c.cell_key not in done]


# ── Plan expansion ────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class SweepAxis:
    """One swept dimension. ``values`` for grid; ``low``/``high`` for LHS."""

    name: str
    values: tuple[Any, ...] = ()
    low: float | None = None
    high: float | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"name": self.name}
        if self.values:
            d["values"] = list(self.values)
        if self.low is not None:
            d["low"] = self.low
        if self.high is not None:
            d["high"] = self.high
        return d


@dataclass(frozen=True)
class SweepPlan:
    method: str
    cells: tuple[SweepCell, ...]
    axes: tuple[SweepAxis, ...] = ()
    seed: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "axes": [a.to_dict() for a in self.axes],
            "cells": [c.to_dict() for c in self.cells],
            "n_cells": len(self.cells),
            "seed": self.seed,
            "label": SWEEP_LABEL,
        }


def _parse_grid_axes(raw: Any) -> Result[list[SweepAxis]]:
    if not isinstance(raw, list) or not raw:
        return err(ErrorCode.EINVALID, "grid sweep requires a non-empty axes list")
    axes: list[SweepAxis] = []
    seen: set[str] = set()
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            return err(ErrorCode.EINVALID, f"axes[{i}] must be an object")
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            return err(ErrorCode.EINVALID, f"axes[{i}] needs a non-empty name")
        name = name.strip()
        if name in seen:
            return err(ErrorCode.EINVALID, f"duplicate axis name: {name!r}")
        seen.add(name)
        values = item.get("values")
        if not isinstance(values, list) or not values:
            return err(ErrorCode.EINVALID, f"axis {name!r} needs a non-empty values list")
        axes.append(SweepAxis(name=name, values=tuple(values)))
    return ok(axes)


def _parse_lhs_axes(raw: Any) -> Result[list[SweepAxis]]:
    if not isinstance(raw, list) or not raw:
        return err(ErrorCode.EINVALID, "lhs sweep requires a non-empty axes list")
    axes: list[SweepAxis] = []
    seen: set[str] = set()
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            return err(ErrorCode.EINVALID, f"axes[{i}] must be an object")
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            return err(ErrorCode.EINVALID, f"axes[{i}] needs a non-empty name")
        name = name.strip()
        if name in seen:
            return err(ErrorCode.EINVALID, f"duplicate axis name: {name!r}")
        seen.add(name)
        low, high = item.get("low"), item.get("high")
        if not _is_number(low) or not _is_number(high):
            return err(ErrorCode.EINVALID, f"axis {name!r} needs numeric low/high")
        if float(low) >= float(high):
            return err(ErrorCode.EINVALID, f"axis {name!r} needs low < high (use grid/list for a fixed value)")
        axes.append(SweepAxis(name=name, low=float(low), high=float(high)))
    return ok(axes)


def _expand_grid(raw_axes: Any) -> Result[SweepPlan]:
    res = _parse_grid_axes(raw_axes)
    if res.is_err:
        return err(res.error.code, res.error.message, cause=res.error)
    axes = res.unwrap()
    size = math.prod(len(a.values) for a in axes)
    if size > MAX_CELLS:
        return err(
            ErrorCode.EOVERFLOW,
            f"grid expands to {size} cells (> {MAX_CELLS}); narrow the axes or use lhs",
        )
    names = [a.name for a in axes]
    cells = tuple(
        _make_cell(dict(zip(names, combo, strict=True)))
        for combo in product(*(a.values for a in axes))
    )
    return ok(SweepPlan(method="grid", cells=cells, axes=tuple(axes)))


def _expand_list(raw_cells: Any) -> Result[SweepPlan]:
    if not isinstance(raw_cells, list) or not raw_cells:
        return err(ErrorCode.EINVALID, "list sweep requires a non-empty cells list")
    if len(raw_cells) > MAX_CELLS:
        return err(ErrorCode.EOVERFLOW, f"list has {len(raw_cells)} cells (> {MAX_CELLS})")
    cells: list[SweepCell] = []
    axis_names: set[str] = set()
    for i, item in enumerate(raw_cells):
        if not isinstance(item, dict):
            return err(ErrorCode.EINVALID, f"cells[{i}] must be a param object")
        cells.append(_make_cell(item))
        axis_names.update(str(k) for k in item)
    axes = tuple(SweepAxis(name=n) for n in sorted(axis_names))
    return ok(SweepPlan(method="list", cells=tuple(cells), axes=axes))


def _expand_lhs(raw_axes: Any, n: int, seed: int) -> Result[SweepPlan]:
    res = _parse_lhs_axes(raw_axes)
    if res.is_err:
        return err(res.error.code, res.error.message, cause=res.error)
    axes = res.unwrap()
    if n > MAX_CELLS:
        return err(ErrorCode.EOVERFLOW, f"lhs n={n} (> {MAX_CELLS})")
    rng = random.Random(seed)
    columns: dict[str, list[float]] = {}
    for a in axes:
        # One sample per stratum: permute stratum order, jitter uniformly inside
        # each stratum. Exactly one point per stratum per axis (the LHS property).
        perm = list(range(n))
        rng.shuffle(perm)
        low, high = a.low, a.high  # validated numeric (low < high) by _parse_lhs_axes
        span = high - low
        samples: list[float] = []
        for j in range(n):
            u = rng.random()
            samples.append(low + (perm[j] + u) / n * span)
        columns[a.name] = samples
    cells = tuple(
        _make_cell({a.name: columns[a.name][j] for a in axes}) for j in range(n)
    )
    return ok(SweepPlan(method="lhs", cells=cells, axes=tuple(axes), seed=seed))


def expand_plan(plan: Any) -> Result[SweepPlan]:
    """Validate + expand a sweep spec into keyed cells (expected-failure boundary).

    grid: ``axes=[{name,values}]`` full cartesian. list: ``cells=[{param:val}]``.
    lhs: ``axes=[{name,low,high}]`` + ``n`` + optional ``seed`` (default 0).
    Mixing specs (grid+cells, list+axes, lhs+cells) is rejected, not coerced.
    Exceeding MAX_CELLS is an explicit EOVERFLOW, never a silent truncation.
    """
    if not isinstance(plan, dict):
        return err(ErrorCode.EINVALID, "sweep plan must be an object")
    method = plan.get("method", "grid")
    if not isinstance(method, str) or method not in SWEEP_METHODS:
        return err(
            ErrorCode.EINVALID,
            f"unknown sweep method: {method!r} (expected one of {', '.join(SWEEP_METHODS)})",
        )
    has_axes = plan.get("axes") is not None
    has_cells = plan.get("cells") is not None
    if method == "grid":
        if has_cells:
            return err(ErrorCode.EINVALID, "grid sweep takes axes, not cells (mixed spec rejected)")
        return _expand_grid(plan.get("axes"))
    if method == "list":
        if has_axes:
            return err(ErrorCode.EINVALID, "list sweep takes cells, not axes (mixed spec rejected)")
        return _expand_list(plan.get("cells"))
    # lhs
    if has_cells:
        return err(ErrorCode.EINVALID, "lhs sweep takes axes, not cells (mixed spec rejected)")
    n = plan.get("n")
    if not isinstance(n, int) or isinstance(n, bool) or n <= 0:
        return err(ErrorCode.EINVALID, "lhs sweep requires a positive integer n")
    seed = plan.get("seed", 0)
    if not isinstance(seed, int) or isinstance(seed, bool):
        return err(ErrorCode.EINVALID, "lhs seed must be an integer")
    return _expand_lhs(plan.get("axes"), n, seed)


# ── A/B structural diff ───────────────────────────────────────────────────────
DIFF_STATUSES = ("same", "changed", "added", "removed")


@dataclass(frozen=True)
class RunDiffEntry:
    key: str
    section: str  # "params" | "metrics"
    status: str  # same | changed | added | removed
    a_value: Any = None
    b_value: Any = None
    delta: float | None = None  # b - a, only when BOTH values are numeric

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "section": self.section,
            "status": self.status,
            "a_value": self.a_value,
            "b_value": self.b_value,
            "delta": self.delta,
        }


@dataclass(frozen=True)
class RunDiff:
    entries: tuple[RunDiffEntry, ...]
    counts: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "entries": [e.to_dict() for e in self.entries],
            "counts": dict(self.counts),
            "label": DIFF_LABEL,
        }


def _section_dict(run: Mapping[str, Any], section: str) -> dict[str, Any]:
    raw = run.get(section)
    return dict(raw) if isinstance(raw, dict) else {}


def _diff_section(
    a: Mapping[str, Any], b: Mapping[str, Any], section: str
) -> list[RunDiffEntry]:
    ad, bd = _section_dict(a, section), _section_dict(b, section)
    entries: list[RunDiffEntry] = []
    for key in sorted(set(ad) | set(bd), key=str):
        in_a, in_b = key in ad, key in bd
        av, bv = ad.get(key), bd.get(key)
        if in_a and in_b:
            status = "same" if av == bv else "changed"
        elif in_b:
            status = "added"
        else:
            status = "removed"
        delta = (
            float(bv) - float(av)
            if status in ("same", "changed") and _is_number(av) and _is_number(bv)
            else None
        )
        entries.append(
            RunDiffEntry(key=key, section=section, status=status, a_value=av, b_value=bv, delta=delta)
        )
    return entries


def diff_runs(a: Mapping[str, Any], b: Mapping[str, Any]) -> RunDiff:
    """Structural A/B diff over params + metrics (key-set union, sorted per section).

    Total: any two mappings produce a diff (a missing/non-dict section is empty).
    ``a`` is the reference: a key only in b is "added", only in a is "removed".
    Numeric delta is b-a only when both sides are finite numbers. No significance
    claim — see DIFF_LABEL."""
    entries = tuple(_diff_section(a, b, "params") + _diff_section(a, b, "metrics"))
    counts = {s: 0 for s in DIFF_STATUSES}
    for e in entries:
        counts[e.status] += 1
    return RunDiff(entries=entries, counts=counts)


# ── Response surface (mean aggregation, NOT a fitted surface) ──────────────────
@dataclass(frozen=True)
class SurfacePoint:
    x: Any
    mean: float
    n: int
    min: float
    max: float
    y: Any = None  # None for a 1-axis line; the second axis value for a heat grid

    def to_dict(self) -> dict[str, Any]:
        return {
            "x": self.x, "y": self.y, "mean": self.mean,
            "n": self.n, "min": self.min, "max": self.max,
        }


@dataclass(frozen=True)
class Surface:
    x_axis: str
    metric: str
    points: tuple[SurfacePoint, ...]
    y_axis: str | None = None
    n_cells: int = 0
    n_used: int = 0
    n_skipped: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "x_axis": self.x_axis,
            "y_axis": self.y_axis,
            "metric": self.metric,
            "points": [p.to_dict() for p in self.points],
            "n_cells": self.n_cells,
            "n_used": self.n_used,
            "n_skipped": self.n_skipped,
            "label": SURFACE_LABEL,
        }


def response_surface(
    cells: Iterable[Mapping[str, Any]],
    *,
    x_axis: str,
    metric: str,
    y_axis: str | None = None,
) -> Result[Surface]:
    """Aggregate recorded cells into a mean line (1-axis) or mean heat grid (2-axis).

    Each cell is ``{params:{...}, metrics:{...}}``. A cell is USED only when its
    x_axis (and y_axis, if given) param is present AND its metric is a finite
    number; otherwise it is skipped (counted), never coerced. Points are the MEAN
    per sampled combination — absent combinations stay absent (no interpolation /
    extrapolation / fitting). Empty input → an honest empty surface, not an error.
    """
    if not isinstance(x_axis, str) or not x_axis.strip():
        return err(ErrorCode.EINVALID, "response_surface requires a non-empty x_axis")
    if not isinstance(metric, str) or not metric.strip():
        return err(ErrorCode.EINVALID, "response_surface requires a non-empty metric")
    if y_axis is not None and (not isinstance(y_axis, str) or not y_axis.strip()):
        return err(ErrorCode.EINVALID, "y_axis must be a non-empty string or omitted")
    x_axis, metric = x_axis.strip(), metric.strip()
    y_axis = y_axis.strip() if isinstance(y_axis, str) else None

    groups: dict[tuple[Any, Any], list[float]] = {}
    n_cells = n_used = n_skipped = 0
    for cell in cells:
        n_cells += 1
        if not isinstance(cell, Mapping):
            n_skipped += 1
            continue
        params = cell.get("params")
        metrics = cell.get("metrics")
        params = params if isinstance(params, dict) else {}
        metrics = metrics if isinstance(metrics, dict) else {}
        if x_axis not in params or (y_axis is not None and y_axis not in params):
            n_skipped += 1
            continue
        m = metrics.get(metric)
        if not _is_number(m):
            n_skipped += 1
            continue
        x = params[x_axis]
        y = params[y_axis] if y_axis is not None else None
        groups.setdefault((x, y), []).append(float(m))
        n_used += 1

    points: list[SurfacePoint] = []
    for (x, y), vals in groups.items():
        points.append(
            SurfacePoint(
                x=x, y=y, mean=math.fsum(vals) / len(vals),
                n=len(vals), min=min(vals), max=max(vals),
            )
        )
    points.sort(key=lambda p: (_sort_key(p.x), _sort_key(p.y)))
    return ok(
        Surface(
            x_axis=x_axis, y_axis=y_axis, metric=metric, points=tuple(points),
            n_cells=n_cells, n_used=n_used, n_skipped=n_skipped,
        )
    )