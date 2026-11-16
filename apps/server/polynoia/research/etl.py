"""ETL step-chain + code export — auditable data tidying (ErgalicsStudio P1-5).

Pattern borrowed from ErgalicsStudio's ``dataeng/etl.ts`` + cleaning wizard (MIT)
— REWRITTEN for Python, not copied. Pure functions, zero SQLAlchemy / zero I/O:
rows arrive as a sequence of mappings (the caller parses CSV/JSON at the
boundary). The point is to turn an agent's opaque ``bash`` data munging into a
SERIALIZABLE, replayable step chain that exports to pandas / R / SQL and feeds
the P0-1 lineage ledger (``record_run`` source="etl") as an auditable artifact.

Surfaces:
* ``EtlStep`` / ``step_from_dict`` / ``pipeline_from_dict`` — 10 serializable
  transforms (filter/map/reduce/join/groupBy/pivot/melt/impute/normalize/
  coerceType), validated at the boundary into a ``Result``.
* ``apply_step``      — one pure transform, expected failures as ``Result``.
* ``run_pipeline``    — apply steps in order, recording rows_in/rows_out/ms per
  step; stops at the first failing step with an honest error in the trace.
* ``replay``          — immutable-prefix replay: re-running the first ``upto``
  steps IS the undo/forward mechanism (no mutable history to corrupt).
* ``to_pandas_code`` / ``to_r_code`` / ``to_sql_code`` — export the chain.

Honest boundaries (never overclaim):
* ``map`` expressions run in a RESTRICTED AST evaluator on the host — a whitelist
  of names (column refs), constants, arithmetic/compare/boolean operators and a
  fixed set of math/type functions. NO ``eval``/``exec``/``new Function``, no
  attribute access, no imports, no arbitrary calls: an expression cannot reach
  the filesystem, network, or Python globals. This is NOT the browser's
  ``new Function`` sandbox copied over.
* SQL export is a CTE chain. ``pivot``/``melt`` emit a PLACEHOLDER template in
  SQL because the resulting column names depend on data VALUES unknown at export
  time — pandas/R emit real dynamic code (pivot_table / pivot_wider / melt).
* A ``map`` expression too complex to print faithfully in a target dialect emits
  a placeholder comment with the original expression, never a silent mistranslation.
* Exported code is a faithful STARTING POINT, not a bit-level reproduction of the
  in-memory result (float ordering / null semantics differ across engines).
"""

from __future__ import annotations

import ast
import json
import math
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from polynoia.domain.errors import ErrorCode, Result, err, ok

# The 10 serializable transform kinds (order = canonical menu order).
STEP_KINDS = (
    "filter",
    "map",
    "reduce",
    "join",
    "groupBy",
    "pivot",
    "melt",
    "impute",
    "normalize",
    "coerceType",
)

_FILTER_OPS = frozenset(
    {"eq", "ne", "gt", "gte", "lt", "lte", "in", "not_in",
     "contains", "startswith", "endswith", "is_null", "not_null"}
)
_AGG_OPS = frozenset(
    {"sum", "mean", "min", "max", "count", "first", "last", "median", "std", "nunique"}
)
_JOIN_HOW = frozenset({"inner", "left", "right", "outer"})
_IMPUTE_STRATEGIES = frozenset({"value", "mean", "median", "mode", "ffill", "bfill"})
_NORMALIZE_METHODS = frozenset({"minmax", "zscore"})
_COERCE_TYPES = frozenset({"integer", "number", "string", "boolean"})
_COERCE_ERRORS = frozenset({"raise", "coerce"})

# Bounds that keep a hostile / pathological input from hanging the host.
_MAX_EXPR_LEN = 4000
_MAX_EXPR_DEPTH = 64
_MAX_POW_EXP = 1000
# Right-side rows embedded inline in exported code beyond this → a named-table
# placeholder (the data is still used verbatim at execution time).
_EXPORT_INLINE_ROW_CAP = 20
# Default cap on the row PREVIEW returned by the tool / artifact. row_count stays
# truthful; a truncated preview is flagged, never silently passed off as the total.
ROW_PREVIEW_CAP = 500


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _is_missing(value: Any) -> bool:
    """None or NaN is missing. Empty string is a VALUE (CSV blanks already
    coerce to None at the boundary), so it is not silently treated as null."""
    return value is None or (isinstance(value, float) and math.isnan(value))


def _hashable(value: Any) -> Any:
    try:
        hash(value)
        return value
    except TypeError:
        return repr(value)


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


# ── Restricted expression evaluator (the host-side ``map`` sandbox) ───────────
# Whitelisted scalar functions. Names resolve ONLY to row column values; these
# functions are a FIXED dict — an expression can never call anything else.
_EXPR_FUNCS: dict[str, Any] = {
    "abs": abs,
    "min": min,
    "max": max,
    "round": round,
    "len": len,
    "str": str,
    "int": int,
    "float": float,
    "bool": bool,
    "sqrt": math.sqrt,
    "log": math.log,
    "log10": math.log10,
    "exp": math.exp,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "floor": math.floor,
    "ceil": math.ceil,
    "pow": pow,
}


class _ExprError(Exception):
    """A restricted-evaluation violation (disallowed node / unknown column /
    numeric overflow). Converted to a Result at the ``eval_expr`` boundary."""


def _eval_node(node: ast.AST, row: Mapping[str, Any], depth: int) -> Any:
    if depth > _MAX_EXPR_DEPTH:
        raise _ExprError("expression too deeply nested")
    d = depth + 1
    if isinstance(node, ast.Expression):
        return _eval_node(node.body, row, d)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float, str, bool)) or node.value is None:
            return node.value
        raise _ExprError("unsupported constant")
    if isinstance(node, ast.Name):
        if node.id in row:
            return row[node.id]
        raise _ExprError(f"unknown column: {node.id}")
    if isinstance(node, ast.BinOp):
        left = _eval_node(node.left, row, d)
        right = _eval_node(node.right, row, d)
        op = node.op
        try:
            if isinstance(op, ast.Add):
                return left + right
            if isinstance(op, ast.Sub):
                return left - right
            if isinstance(op, ast.Mult):
                return left * right
            if isinstance(op, ast.Div):
                return left / right
            if isinstance(op, ast.FloorDiv):
                return left // right
            if isinstance(op, ast.Mod):
                return left % right
            if isinstance(op, ast.Pow):
                if _is_number(left) and _is_number(right) and abs(right) > _MAX_POW_EXP:
                    raise _ExprError("exponent too large")
                return left**right
        except _ExprError:
            raise
        except (TypeError, ValueError, OverflowError, ZeroDivisionError) as exc:
            raise _ExprError(f"arithmetic error: {exc}") from exc
        raise _ExprError("unsupported operator")
    if isinstance(node, ast.UnaryOp):
        operand = _eval_node(node.operand, row, d)
        if isinstance(node.op, ast.UAdd):
            return +operand
        if isinstance(node.op, ast.USub):
            return -operand
        if isinstance(node.op, ast.Not):
            return not operand
        raise _ExprError("unsupported unary operator")
    if isinstance(node, ast.BoolOp):
        values = [_eval_node(v, row, d) for v in node.values]
        if isinstance(node.op, ast.And):
            return all(values)
        if isinstance(node.op, ast.Or):
            return any(values)
        raise _ExprError("unsupported boolean operator")
    if isinstance(node, ast.Compare):
        left = _eval_node(node.left, row, d)
        for op, comparator in zip(node.ops, node.comparators, strict=True):
            right = _eval_node(comparator, row, d)
            if not _compare(op, left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.IfExp):
        test = _eval_node(node.test, row, d)
        return _eval_node(node.body if test else node.orelse, row, d)
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_eval_node(e, row, d) for e in node.elts]
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _EXPR_FUNCS:
            raise _ExprError("only whitelisted function calls are allowed")
        if node.keywords:
            raise _ExprError("keyword arguments are not allowed")
        args = [_eval_node(a, row, d) for a in node.args]
        try:
            return _EXPR_FUNCS[node.func.id](*args)
        except _ExprError:
            raise
        except (TypeError, ValueError, OverflowError, ZeroDivisionError) as exc:
            raise _ExprError(f"function error: {exc}") from exc
    raise _ExprError(f"disallowed expression node: {type(node).__name__}")


def _compare(op: ast.cmpop, left: Any, right: Any) -> bool:
    if isinstance(op, ast.Eq):
        return left == right
    if isinstance(op, ast.NotEq):
        return left != right
    if isinstance(op, ast.Is):
        return left is right
    if isinstance(op, ast.IsNot):
        return left is not right
    if isinstance(op, ast.In):
        return left in right
    if isinstance(op, ast.NotIn):
        return left not in right
    # Ordering comparisons: a missing operand never satisfies an ordering.
    if _is_missing(left) or _is_missing(right):
        return False
    try:
        if isinstance(op, ast.Lt):
            return left < right
        if isinstance(op, ast.LtE):
            return left <= right
        if isinstance(op, ast.Gt):
            return left > right
        if isinstance(op, ast.GtE):
            return left >= right
    except TypeError as exc:
        raise _ExprError(f"incomparable operands: {exc}") from exc
    raise _ExprError("unsupported comparison")


def eval_expr(expr: str, row: Mapping[str, Any]) -> Result[Any]:
    """Evaluate a restricted expression against one row. Expected failures
    (syntax / disallowed node / unknown column / numeric error) become an Err."""
    if not isinstance(expr, str) or not expr.strip():
        return err(ErrorCode.EINVALID, "map expression must be a non-empty string")
    if len(expr) > _MAX_EXPR_LEN:
        return err(ErrorCode.EOVERFLOW, f"map expression too long (>{_MAX_EXPR_LEN} chars)")
    try:
        tree = ast.parse(expr, mode="eval")
    except (SyntaxError, ValueError, RecursionError) as exc:
        return err(ErrorCode.EINVALID, f"invalid expression: {exc}")
    try:
        return ok(_eval_node(tree, row, 0))
    except _ExprError as exc:
        return err(ErrorCode.EINVALID, str(exc))
    except (TypeError, ValueError, OverflowError, ZeroDivisionError, RecursionError) as exc:
        return err(ErrorCode.EINVALID, f"expression evaluation failed: {exc}")


# ── Step contract ─────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class EtlStep:
    """One serializable transform. ``params`` is kind-specific and JSON-safe;
    ``label`` is an optional human note carried into the trace / artifact."""

    kind: str
    params: dict[str, Any] = field(default_factory=dict)
    label: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind, "params": dict(self.params)}
        if self.label is not None:
            out["label"] = self.label
        return out


# Required params per kind (validated at the boundary; types checked in apply).
_REQUIRED_PARAMS: dict[str, tuple[str, ...]] = {
    "filter": ("column", "op"),
    "map": ("column", "expr"),
    "reduce": ("column", "op", "as"),
    "join": ("right", "on"),
    "groupBy": ("by", "aggs"),
    "pivot": ("index", "column", "values"),
    "melt": ("id_vars",),
    "impute": ("column", "strategy"),
    "normalize": ("column", "method"),
    "coerceType": ("column", "to"),
}


def step_from_dict(obj: Any) -> Result[EtlStep]:
    """Validate one step dict into an EtlStep (expected-failure boundary)."""
    if not isinstance(obj, dict):
        return err(ErrorCode.EINVALID, "each step must be an object")
    kind = obj.get("kind")
    if not isinstance(kind, str) or kind not in STEP_KINDS:
        return err(ErrorCode.EINVALID, f"unknown step kind: {kind!r} (expected one of {', '.join(STEP_KINDS)})")
    params = obj.get("params", {})
    if not isinstance(params, dict):
        return err(ErrorCode.EINVALID, f"step '{kind}' params must be an object")
    for key in _REQUIRED_PARAMS[kind]:
        if key not in params:
            return err(ErrorCode.EINVALID, f"step '{kind}' missing required param: {key}")
    label = obj.get("label")
    if label is not None and not isinstance(label, str):
        return err(ErrorCode.EINVALID, "step label must be a string")
    if kind == "filter" and params["op"] not in _FILTER_OPS:
        return err(ErrorCode.EINVALID, f"filter op must be one of {', '.join(sorted(_FILTER_OPS))}")
    if kind == "reduce" and params["op"] not in _AGG_OPS:
        return err(ErrorCode.EINVALID, f"reduce op must be one of {', '.join(sorted(_AGG_OPS))}")
    if kind == "join" and params.get("how", "inner") not in _JOIN_HOW:
        return err(ErrorCode.EINVALID, f"join how must be one of {', '.join(sorted(_JOIN_HOW))}")
    if kind == "impute" and params["strategy"] not in _IMPUTE_STRATEGIES:
        return err(ErrorCode.EINVALID, f"impute strategy must be one of {', '.join(sorted(_IMPUTE_STRATEGIES))}")
    if kind == "normalize" and params["method"] not in _NORMALIZE_METHODS:
        return err(ErrorCode.EINVALID, f"normalize method must be one of {', '.join(sorted(_NORMALIZE_METHODS))}")
    if kind == "coerceType":
        if params["to"] not in _COERCE_TYPES:
            return err(ErrorCode.EINVALID, f"coerceType to must be one of {', '.join(sorted(_COERCE_TYPES))}")
        if params.get("errors", "coerce") not in _COERCE_ERRORS:
            return err(ErrorCode.EINVALID, "coerceType errors must be 'raise' or 'coerce'")
    return ok(EtlStep(kind=kind, params=dict(params), label=label))


def pipeline_from_dict(obj: Any) -> Result[list[EtlStep]]:
    """Validate a list of step dicts into a pipeline (expected-failure boundary)."""
    if not isinstance(obj, list):
        return err(ErrorCode.EINVALID, "pipeline must be a list of step objects")
    steps: list[EtlStep] = []
    for i, raw in enumerate(obj):
        res = step_from_dict(raw)
        if res.is_err:
            return err(ErrorCode.EINVALID, f"step[{i}]: {res.error.message}", cause=res.error)
        steps.append(res.unwrap())
    return ok(steps)


# ── Aggregation ───────────────────────────────────────────────────────────────
def _aggregate(values: Sequence[Any], op: str) -> Result[Any]:
    present = [v for v in values if not _is_missing(v)]
    if op == "count":
        return ok(len(present))
    if op == "nunique":
        return ok(len({_hashable(v) for v in present}))
    if op == "first":
        return ok(values[0] if values else None)
    if op == "last":
        return ok(values[-1] if values else None)
    nums = [v for v in present if _is_number(v)]
    if op in {"sum", "mean", "min", "max", "median", "std"} and not nums:
        return ok(None)
    if op == "sum":
        return ok(math.fsum(nums))
    if op == "mean":
        return ok(math.fsum(nums) / len(nums))
    if op == "min":
        return ok(min(nums))
    if op == "max":
        return ok(max(nums))
    if op == "median":
        s = sorted(nums)
        n = len(s)
        mid = n // 2
        return ok(s[mid] if n % 2 else (s[mid - 1] + s[mid]) / 2)
    if op == "std":
        n = len(nums)
        if n < 2:
            return ok(0.0)
        mean = math.fsum(nums) / n
        var = math.fsum((x - mean) ** 2 for x in nums) / (n - 1)  # sample (ddof=1), matches pandas
        return ok(math.sqrt(var))
    return err(ErrorCode.EINVALID, f"unknown aggregate op: {op}")


# ── Individual transforms ─────────────────────────────────────────────────────
def _filter_predicate(value: Any, op: str, target: Any) -> bool:
    if op == "is_null":
        return _is_missing(value)
    if op == "not_null":
        return not _is_missing(value)
    if op == "eq":
        return value == target
    if op == "ne":
        return value != target
    if op == "in":
        return value in _as_list(target)
    if op == "not_in":
        return value not in _as_list(target)
    if op == "contains":
        return isinstance(value, str) and isinstance(target, str) and target in value
    if op == "startswith":
        return isinstance(value, str) and isinstance(target, str) and value.startswith(target)
    if op == "endswith":
        return isinstance(value, str) and isinstance(target, str) and value.endswith(target)
    if _is_missing(value) or _is_missing(target):
        return False
    try:
        if op == "gt":
            return value > target
        if op == "gte":
            return value >= target
        if op == "lt":
            return value < target
        if op == "lte":
            return value <= target
    except TypeError:
        return False
    return False


def _apply_filter(rows: Sequence[Mapping[str, Any]], p: dict[str, Any]) -> Result[list[dict[str, Any]]]:
    col, op = p["column"], p["op"]
    target = p.get("value")
    return ok([dict(r) for r in rows if _filter_predicate(r.get(col), op, target)])


def _apply_map(rows: Sequence[Mapping[str, Any]], p: dict[str, Any]) -> Result[list[dict[str, Any]]]:
    col, expr = p["column"], p["expr"]
    out: list[dict[str, Any]] = []
    for i, r in enumerate(rows):
        res = eval_expr(expr, r)
        if res.is_err:
            return err(ErrorCode.EINVALID, f"map row[{i}]: {res.error.message}", cause=res.error)
        new = dict(r)
        new[col] = res.unwrap()
        out.append(new)
    return ok(out)


def _apply_reduce(rows: Sequence[Mapping[str, Any]], p: dict[str, Any]) -> Result[list[dict[str, Any]]]:
    res = _aggregate([r.get(p["column"]) for r in rows], p["op"])
    if res.is_err:
        return res
    return ok([{p["as"]: res.unwrap()}])


def _join_keys(row: Mapping[str, Any], on: list[str]) -> tuple[Any, ...]:
    return tuple(_hashable(row.get(k)) for k in on)


def _apply_join(rows: Sequence[Mapping[str, Any]], p: dict[str, Any]) -> Result[list[dict[str, Any]]]:
    right = p["right"]
    if not isinstance(right, list) or any(not isinstance(r, dict) for r in right):
        return err(ErrorCode.EINVALID, "join right must be a list of row objects")
    on = [str(k) for k in _as_list(p["on"])]
    if not on:
        return err(ErrorCode.EINVALID, "join on must name at least one key column")
    how = p.get("how", "inner")
    right_index: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for r in right:
        right_index.setdefault(_join_keys(r, on), []).append(r)
    out: list[dict[str, Any]] = []
    matched_right: set[tuple[Any, ...]] = set()
    for left in rows:
        key = _join_keys(left, on)
        matches = right_index.get(key, [])
        if matches:
            matched_right.add(key)
            for r in matches:
                merged = dict(left)
                for k, v in r.items():
                    if k not in on:
                        merged[k] = v
                out.append(merged)
        elif how in {"left", "outer"}:
            out.append(dict(left))
    if how in {"right", "outer"}:
        for r in right:
            if _join_keys(r, on) not in matched_right:
                out.append(dict(r))
    return ok(out)


def _apply_group_by(rows: Sequence[Mapping[str, Any]], p: dict[str, Any]) -> Result[list[dict[str, Any]]]:
    by = [str(k) for k in _as_list(p["by"])]
    aggs = p["aggs"]
    if not isinstance(aggs, list) or not aggs:
        return err(ErrorCode.EINVALID, "groupBy aggs must be a non-empty list")
    for a in aggs:
        if not isinstance(a, dict) or "column" not in a or "op" not in a or "as" not in a:
            return err(ErrorCode.EINVALID, "each groupBy agg needs column/op/as")
        if a["op"] not in _AGG_OPS:
            return err(ErrorCode.EINVALID, f"groupBy agg op must be one of {', '.join(sorted(_AGG_OPS))}")
    groups: dict[tuple[Any, ...], list[Mapping[str, Any]]] = {}
    order: list[tuple[Any, ...]] = []
    for r in rows:
        key = tuple(_hashable(r.get(k)) for k in by)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(r)
    out: list[dict[str, Any]] = []
    for key in order:
        members = groups[key]
        row: dict[str, Any] = {k: v for k, v in zip(by, key, strict=True)}
        for a in aggs:
            res = _aggregate([m.get(a["column"]) for m in members], a["op"])
            if res.is_err:
                return res
            row[a["as"]] = res.unwrap()
        out.append(row)
    return ok(out)


def _apply_pivot(rows: Sequence[Mapping[str, Any]], p: dict[str, Any]) -> Result[list[dict[str, Any]]]:
    index = [str(k) for k in _as_list(p["index"])]
    col, val = p["column"], p["values"]
    agg = p.get("agg", "mean")
    if agg not in _AGG_OPS:
        return err(ErrorCode.EINVALID, f"pivot agg must be one of {', '.join(sorted(_AGG_OPS))}")
    # cell[(index key, column value)] -> list of values
    cells: dict[tuple[Any, ...], list[Any]] = {}
    index_order: list[tuple[Any, ...]] = []
    index_seen: set[tuple[Any, ...]] = set()
    col_values: list[Any] = []
    col_seen: set[Any] = set()
    for r in rows:
        ikey = tuple(_hashable(r.get(k)) for k in index)
        cval = r.get(col)
        ck = _hashable(cval)
        if ikey not in index_seen:
            index_seen.add(ikey)
            index_order.append(ikey)
        if ck not in col_seen:
            col_seen.add(ck)
            col_values.append(cval)
        cells.setdefault((ikey, ck), []).append(r.get(val))
    out: list[dict[str, Any]] = []
    for ikey in index_order:
        row: dict[str, Any] = {k: v for k, v in zip(index, ikey, strict=True)}
        for cval in col_values:
            res = _aggregate(cells.get((ikey, _hashable(cval)), []), agg)
            if res.is_err:
                return res
            row[str(cval)] = res.unwrap()
        out.append(row)
    return ok(out)


def _apply_melt(rows: Sequence[Mapping[str, Any]], p: dict[str, Any]) -> Result[list[dict[str, Any]]]:
    id_vars = [str(k) for k in _as_list(p["id_vars"])]
    value_vars = p.get("value_vars")
    var_name = p.get("var_name", "variable")
    value_name = p.get("value_name", "value")
    out: list[dict[str, Any]] = []
    for r in rows:
        if value_vars is None:
            vv = [k for k in r if k not in id_vars]
        else:
            vv = [str(k) for k in _as_list(value_vars)]
        base = {k: r.get(k) for k in id_vars}
        for k in vv:
            row = dict(base)
            row[var_name] = k
            row[value_name] = r.get(k)
            out.append(row)
    return ok(out)


def _apply_impute(rows: Sequence[Mapping[str, Any]], p: dict[str, Any]) -> Result[list[dict[str, Any]]]:
    col, strategy = p["column"], p["strategy"]
    values = [r.get(col) for r in rows]
    fill: Any = None
    if strategy == "value":
        fill = p.get("value")
    elif strategy in {"mean", "median"}:
        res = _aggregate(values, strategy)
        if res.is_err:
            return res
        fill = res.unwrap()
    elif strategy == "mode":
        present = [v for v in values if not _is_missing(v)]
        if present:
            counts: dict[Any, int] = {}
            for v in present:
                counts[_hashable(v)] = counts.get(_hashable(v), 0) + 1
            fill = max(counts, key=lambda k: counts[k])
    out: list[dict[str, Any]] = []
    last_present: Any = None
    seen_present = False
    # bfill needs a backward pass: precompute the next present value per position.
    next_present: list[Any] = [None] * len(values)
    nxt: Any = None
    for i in range(len(values) - 1, -1, -1):
        next_present[i] = nxt
        if not _is_missing(values[i]):
            nxt = values[i]
    for i, r in enumerate(rows):
        new = dict(r)
        v = r.get(col)
        if _is_missing(v):
            if strategy == "ffill":
                new[col] = last_present if seen_present else None
            elif strategy == "bfill":
                new[col] = next_present[i]
            else:
                new[col] = fill
        else:
            last_present = v
            seen_present = True
        out.append(new)
    return ok(out)


def _apply_normalize(rows: Sequence[Mapping[str, Any]], p: dict[str, Any]) -> Result[list[dict[str, Any]]]:
    col, method = p["column"], p["method"]
    target = p.get("as") or col
    nums = [r.get(col) for r in rows if _is_number(r.get(col))]
    if not nums:
        return ok([{**dict(r), target: (None if _is_missing(r.get(col)) else r.get(col))} for r in rows])
    lo, hi = min(nums), max(nums)
    mean = math.fsum(nums) / len(nums)
    n = len(nums)
    std = math.sqrt(math.fsum((x - mean) ** 2 for x in nums) / (n - 1)) if n > 1 else 0.0
    out: list[dict[str, Any]] = []
    for r in rows:
        new = dict(r)
        v = r.get(col)
        if not _is_number(v):
            new[target] = None if _is_missing(v) else v
        elif method == "minmax":
            new[target] = (v - lo) / (hi - lo) if hi != lo else 0.0
        else:  # zscore
            new[target] = (v - mean) / std if std != 0 else 0.0
        out.append(new)
    return ok(out)


def _coerce_one(value: Any, to: str) -> Any:
    """Cast one value; raise ValueError on failure (caller maps to errors policy)."""
    if _is_missing(value):
        return None
    if to == "string":
        return str(value)
    if to == "integer":
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            if not math.isfinite(value) or value != int(value):
                raise ValueError(f"{value!r} is not an integer")
            return int(value)
        if isinstance(value, str):
            return int(value.strip())
        raise ValueError(f"cannot cast {type(value).__name__} to integer")
    if to == "number":
        if isinstance(value, bool):
            return float(value)
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            return float(value.strip())
        raise ValueError(f"cannot cast {type(value).__name__} to number")
    if to == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        if isinstance(value, str):
            t = value.strip().lower()
            if t in {"true", "1", "yes", "y", "t"}:
                return True
            if t in {"false", "0", "no", "n", "f"}:
                return False
        raise ValueError(f"cannot cast {value!r} to boolean")
    raise ValueError(f"unknown target type: {to}")


def _apply_coerce_type(rows: Sequence[Mapping[str, Any]], p: dict[str, Any]) -> Result[list[dict[str, Any]]]:
    col, to = p["column"], p["to"]
    errors = p.get("errors", "coerce")
    out: list[dict[str, Any]] = []
    for i, r in enumerate(rows):
        new = dict(r)
        try:
            new[col] = _coerce_one(r.get(col), to)
        except (ValueError, TypeError, OverflowError) as exc:
            if errors == "raise":
                return err(ErrorCode.EINVALID, f"coerceType row[{i}] column '{col}': {exc}")
            new[col] = None
        out.append(new)
    return ok(out)


_APPLYERS = {
    "filter": _apply_filter,
    "map": _apply_map,
    "reduce": _apply_reduce,
    "join": _apply_join,
    "groupBy": _apply_group_by,
    "pivot": _apply_pivot,
    "melt": _apply_melt,
    "impute": _apply_impute,
    "normalize": _apply_normalize,
    "coerceType": _apply_coerce_type,
}


def apply_step(rows: Sequence[Mapping[str, Any]], step: EtlStep) -> Result[list[dict[str, Any]]]:
    """Apply ONE pure transform. Never mutates the input rows. Expected failures
    (bad params / expression / cast) are returned as an Err, not raised."""
    fn = _APPLYERS.get(step.kind)
    if fn is None:
        return err(ErrorCode.EINVALID, f"unknown step kind: {step.kind}")
    try:
        return fn(rows, step.params)
    except (KeyError, TypeError, ValueError) as exc:
        return err(ErrorCode.EINVALID, f"step '{step.kind}' failed: {exc}")


# ── Pipeline + trace ──────────────────────────────────────────────────────────
@dataclass(frozen=True)
class StepTrace:
    index: int
    kind: str
    label: str | None
    rows_in: int
    rows_out: int
    ms: float
    ok: bool
    error: dict[str, Any] | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "kind": self.kind,
            "label": self.label,
            "rows_in": self.rows_in,
            "rows_out": self.rows_out,
            "ms": round(self.ms, 3),
            "ok": self.ok,
            "error": self.error,
        }


@dataclass(frozen=True)
class PipelineResult:
    rows: list[dict[str, Any]]
    trace: tuple[StepTrace, ...]
    ok: bool
    error: dict[str, Any] | None

    def to_dict(self, *, row_cap: int | None = None) -> dict[str, Any]:
        rows = self.rows if row_cap is None else self.rows[:row_cap]
        return {
            "ok": self.ok,
            "row_count": len(self.rows),
            "rows": rows,
            "rows_truncated": row_cap is not None and len(self.rows) > row_cap,
            "trace": [t.to_dict() for t in self.trace],
            "error": self.error,
        }


def run_pipeline(rows: Sequence[Mapping[str, Any]], steps: Sequence[EtlStep]) -> PipelineResult:
    """Apply steps in order, timing each and recording rows_in/rows_out. Stops at
    the first failing step (its error is in the trace); prior steps' output is
    kept so the caller can inspect exactly where the chain broke."""
    current: list[dict[str, Any]] = [dict(r) for r in rows]
    trace: list[StepTrace] = []
    for i, step in enumerate(steps):
        rows_in = len(current)
        start = time.perf_counter()
        res = apply_step(current, step)
        ms = (time.perf_counter() - start) * 1000.0
        if res.is_err:
            error = res.error.to_dict()
            trace.append(StepTrace(i, step.kind, step.label, rows_in, rows_in, ms, False, error))
            return PipelineResult(current, tuple(trace), False, error)
        current = res.unwrap()
        trace.append(StepTrace(i, step.kind, step.label, rows_in, len(current), ms, True, None))
    return PipelineResult(current, tuple(trace), True, None)


def replay(rows: Sequence[Mapping[str, Any]], steps: Sequence[EtlStep], upto: int) -> PipelineResult:
    """Immutable-prefix replay = undo/forward. Re-running the first ``upto`` steps
    from the ORIGINAL rows reproduces that prefix exactly (steps are pure, history
    is never mutated). ``upto`` is clamped to [0, len(steps)]."""
    n = max(0, min(upto, len(steps)))
    return run_pipeline(rows, steps[:n])


# ── Code export ───────────────────────────────────────────────────────────────
# A faithful STARTING POINT per dialect. pivot/melt → SQL placeholder (column
# names depend on data values unknown at export). Complex map expressions →
# placeholder comment, never a silent mistranslation.
class _PrintError(Exception):
    """An expression node the dialect printer cannot faithfully render."""


# Functions the printer can render vectorized-correct in EVERY dialect. The
# evaluator accepts a few more (min/max/len/str/int/float/bool/ifexp); those make
# the export fall back to an honest placeholder rather than mistranslate.
_PRINT_FUNCS: dict[str, dict[str, str]] = {
    "abs": {"pandas": "np.abs", "r": "abs", "sql": "ABS"},
    "sqrt": {"pandas": "np.sqrt", "r": "sqrt", "sql": "SQRT"},
    "log": {"pandas": "np.log", "r": "log", "sql": "LN"},
    "log10": {"pandas": "np.log10", "r": "log10", "sql": "LOG10"},
    "exp": {"pandas": "np.exp", "r": "exp", "sql": "EXP"},
    "sin": {"pandas": "np.sin", "r": "sin", "sql": "SIN"},
    "cos": {"pandas": "np.cos", "r": "cos", "sql": "COS"},
    "tan": {"pandas": "np.tan", "r": "tan", "sql": "TAN"},
    "floor": {"pandas": "np.floor", "r": "floor", "sql": "FLOOR"},
    "ceil": {"pandas": "np.ceil", "r": "ceiling", "sql": "CEIL"},
    "round": {"pandas": "np.round", "r": "round", "sql": "ROUND"},
    "pow": {"pandas": "np.power", "r": "^", "sql": "POWER"},
}


def _lit(value: Any, dialect: str) -> str:
    if value is None:
        return {"pandas": "None", "r": "NA", "sql": "NULL"}[dialect]
    if isinstance(value, bool):
        return {"pandas": str(value), "r": "TRUE" if value else "FALSE", "sql": "TRUE" if value else "FALSE"}[dialect]
    if isinstance(value, str):
        escaped = value.replace("'", "''")
        return f"'{escaped}'"
    if isinstance(value, (int, float)):
        return repr(value)
    raise _PrintError("unsupported literal")


def _col(name: str, dialect: str) -> str:
    if dialect == "pandas":
        return f'df["{name}"]'
    if dialect == "r":
        return f"df${name}"
    return f'"{name}"'


_BINOP_SYM = {
    ast.Add: {"pandas": "+", "r": "+", "sql": "+"},
    ast.Sub: {"pandas": "-", "r": "-", "sql": "-"},
    ast.Mult: {"pandas": "*", "r": "*", "sql": "*"},
    ast.Div: {"pandas": "/", "r": "/", "sql": "/"},
    ast.FloorDiv: {"pandas": "//", "r": "%/%", "sql": "/"},
    ast.Mod: {"pandas": "%", "r": "%%", "sql": "%"},
    ast.Pow: {"pandas": "**", "r": "^", "sql": "^"},
}
_CMPOP_SYM = {
    ast.Eq: {"pandas": "==", "r": "==", "sql": "="},
    ast.NotEq: {"pandas": "!=", "r": "!=", "sql": "<>"},
    ast.Lt: {"pandas": "<", "r": "<", "sql": "<"},
    ast.LtE: {"pandas": "<=", "r": "<=", "sql": "<="},
    ast.Gt: {"pandas": ">", "r": ">", "sql": ">"},
    ast.GtE: {"pandas": ">=", "r": ">=", "sql": ">="},
}


def _print_expr(node: ast.AST, dialect: str) -> str:
    if isinstance(node, ast.Expression):
        return _print_expr(node.body, dialect)
    if isinstance(node, ast.Constant):
        return _lit(node.value, dialect)
    if isinstance(node, ast.Name):
        return _col(node.id, dialect)
    if isinstance(node, ast.BinOp):
        sym = _BINOP_SYM.get(type(node.op))
        if sym is None:
            raise _PrintError("unsupported operator")
        left = _print_expr(node.left, dialect)
        right = _print_expr(node.right, dialect)
        if isinstance(node.op, ast.Pow) and dialect == "sql":
            return f"POWER({left}, {right})"
        if isinstance(node.op, ast.Mod) and dialect == "sql":
            return f"MOD({left}, {right})"
        return f"({left} {sym[dialect]} {right})"
    if isinstance(node, ast.UnaryOp):
        operand = _print_expr(node.operand, dialect)
        if isinstance(node.op, ast.USub):
            return f"(-{operand})"
        if isinstance(node.op, ast.UAdd):
            return f"(+{operand})"
        if isinstance(node.op, ast.Not):
            kw = {"pandas": "not ", "r": "!", "sql": "NOT "}[dialect]
            return f"({kw}{operand})"
        raise _PrintError("unsupported unary operator")
    if isinstance(node, ast.BoolOp):
        kw = {"pandas": " and ", "r": " & ", "sql": " AND "} if isinstance(node.op, ast.And) else {"pandas": " or ", "r": " | ", "sql": " OR "}
        parts = [_print_expr(v, dialect) for v in node.values]
        return "(" + kw[dialect].join(parts) + ")"
    if isinstance(node, ast.Compare):
        if len(node.ops) != 1:
            raise _PrintError("chained comparison")
        op = node.ops[0]
        left = _print_expr(node.left, dialect)
        right = _print_expr(node.comparators[0], dialect)
        if isinstance(op, (ast.In, ast.NotIn)):
            if not isinstance(node.comparators[0], (ast.List, ast.Tuple)):
                raise _PrintError("membership needs a literal list")
            items = ", ".join(_print_expr(e, dialect) for e in node.comparators[0].elts)
            if dialect == "pandas":
                return f"{left}.isin([{items}])" if isinstance(op, ast.In) else f"(~{left}.isin([{items}]))"
            if dialect == "r":
                return f"{left} %in% c({items})" if isinstance(op, ast.In) else f"(!({left} %in% c({items})))"
            return f"{left} IN ({items})" if isinstance(op, ast.In) else f"{left} NOT IN ({items})"
        sym = _CMPOP_SYM.get(type(op))
        if sym is None:
            raise _PrintError("unsupported comparison")
        return f"({left} {sym[dialect]} {right})"
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _PRINT_FUNCS or node.keywords:
            raise _PrintError("unsupported function")
        mapping = _PRINT_FUNCS[node.func.id]
        args = [_print_expr(a, dialect) for a in node.args]
        if node.func.id == "pow":
            if len(args) != 2:
                raise _PrintError("pow needs 2 args")
            if dialect == "r":
                return f"({args[0]} ^ {args[1]})"
            return f"{mapping[dialect]}({args[0]}, {args[1]})"
        if len(args) != 1:
            raise _PrintError("function needs 1 arg")
        return f"{mapping[dialect]}({args[0]})"
    raise _PrintError(f"disallowed node: {type(node).__name__}")


def _render_map_expr(expr: str, dialect: str) -> str | None:
    """Print a map expression for a dialect, or None if it cannot be rendered
    faithfully (caller emits an honest placeholder)."""
    try:
        tree = ast.parse(expr, mode="eval")
        return _print_expr(tree, dialect)
    except (SyntaxError, ValueError, _PrintError, RecursionError):
        return None


def _py_list(values: Iterable[Any]) -> str:
    return "[" + ", ".join(repr(v) for v in values) + "]"


def _sql_list(values: Iterable[Any]) -> str:
    return "(" + ", ".join(_lit(v, "sql") for v in values) + ")"


def _r_list(values: Iterable[Any]) -> str:
    items = list(values)
    if len(items) == 1:
        return _lit(items[0], "r")
    return "c(" + ", ".join(_lit(v, "r") for v in items) + ")"


def _sql_idents(names: Iterable[str]) -> str:
    return ", ".join('"' + str(n) + '"' for n in names)


def _agg_func(op: str, dialect: str) -> str | None:
    table = {
        "sum": {"pandas": "sum", "r": "sum", "sql": "SUM"},
        "mean": {"pandas": "mean", "r": "mean", "sql": "AVG"},
        "min": {"pandas": "min", "r": "min", "sql": "MIN"},
        "max": {"pandas": "max", "r": "max", "sql": "MAX"},
        "count": {"pandas": "count", "r": "length", "sql": "COUNT"},
        "median": {"pandas": "median", "r": "median", "sql": None},
        "std": {"pandas": "std", "r": "sd", "sql": "STDDEV_SAMP"},
        "first": {"pandas": "first", "r": "head", "sql": None},
        "last": {"pandas": "last", "r": "tail", "sql": None},
        "nunique": {"pandas": "nunique", "r": "unique", "sql": None},
    }
    return table.get(op, {}).get(dialect)


def _export_step(step: EtlStep, dialect: str, prev: str) -> list[str]:
    """Render one step as code lines for a dialect. ``prev`` is the input frame /
    CTE name. Returns lines; a leading '#'/'--' comment marks an honest placeholder."""
    p = step.params
    kind = step.kind
    cmt = "#" if dialect in {"pandas", "r"} else "--"
    out: list[str] = []

    if kind == "filter":
        col, op, target = p["column"], p["op"], p.get("value")
        rendered = _render_filter(col, op, target, dialect, prev)
        if rendered is None:
            out.append(f"{cmt} TODO filter '{col}' {op} {target!r} — translate manually")
            out.append(f"{prev} = {prev}" if dialect != "sql" else f"SELECT * FROM {prev}")
        else:
            out.append(rendered)
        return out

    if kind == "map":
        col, expr = p["column"], p["expr"]
        rendered = _render_map_expr(expr, dialect)
        if rendered is None:
            out.append(f"{cmt} TODO map '{col}' = {expr} — expression too complex to auto-translate")
            out.append(f"{prev} = {prev}" if dialect != "sql" else f"SELECT * FROM {prev}")
        elif dialect == "pandas":
            out.append(f'df["{col}"] = {rendered}')
        elif dialect == "r":
            out.append(f"df${col} <- {rendered}")
        else:
            out.append(f'SELECT *, {rendered} AS "{col}" FROM {prev}')
        return out

    if kind == "reduce":
        col, op, as_name = p["column"], p["op"], p["as"]
        fn = _agg_func(op, dialect)
        if fn is None:
            out.append(f"{cmt} TODO reduce {op}('{col}') AS '{as_name}' — no direct {dialect} aggregate")
            out.append(f"{prev} = {prev}" if dialect != "sql" else f"SELECT * FROM {prev}")
        elif dialect == "pandas":
            out.append(f'df = pd.DataFrame({{"{as_name}": [df["{col}"].{fn}()]}})')
        elif dialect == "r":
            arg = f"df${col}"
            val = f"{fn}({arg})" if op != "count" else f"sum(!is.na({arg}))"
            out.append(f'df <- data.frame("{as_name}" = {val})')
        else:
            out.append(f'SELECT {fn}("{col}") AS "{as_name}" FROM {prev}')
        return out

    if kind == "join":
        on = [str(k) for k in _as_list(p["on"])]
        how = p.get("how", "inner")
        right = p["right"]
        n = len(right) if isinstance(right, list) else 0
        if dialect == "pandas":
            if n <= _EXPORT_INLINE_ROW_CAP:
                out.append(f"right_df = pd.DataFrame({_json_rows(right)})")
            else:
                out.append(f"{cmt} right dataset: {n} rows — load as right_df")
            out.append(f'df = df.merge(right_df, on={_py_list(on)}, how="{how}")')
        elif dialect == "r":
            out.append(f"{cmt} right dataset: {n} rows — load as right_df")
            allx = "TRUE" if how in {"left", "outer"} else "FALSE"
            ally = "TRUE" if how in {"right", "outer"} else "FALSE"
            out.append(f"df <- merge(df, right_df, by={_r_list(on)}, all.x={allx}, all.y={ally})")
        else:
            out.append(f"{cmt} right dataset: {n} rows — materialize as right_tbl")
            join_kw = {"inner": "JOIN", "left": "LEFT JOIN", "right": "RIGHT JOIN", "outer": "FULL OUTER JOIN"}[how]
            cond = " AND ".join(f'{prev}."{k}" = right_tbl."{k}"' for k in on)
            out.append(f"SELECT * FROM {prev} {join_kw} right_tbl ON {cond}")
        return out

    if kind == "groupBy":
        by = [str(k) for k in _as_list(p["by"])]
        aggs = p["aggs"]
        if dialect == "pandas":
            spec = ", ".join(f'"{a["as"]}": ("{a["column"]}", "{a["op"]}")' for a in aggs)
            out.append(f"df = df.groupby({_py_list(by)}).agg({{{spec}}}).reset_index()")
        elif dialect == "r":
            out.append(f"{cmt} groupBy {by} — aggregate per group (dplyr::summarise)")
            for a in aggs:
                fn = _agg_func(a["op"], "r") or a["op"]
                out.append(f'{cmt}   "{a["as"]}" = {fn}(df${a["column"]})')
            out.append("df <- df")
        else:
            sel = [f'"{k}"' for k in by]
            for a in aggs:
                fn = _agg_func(a["op"], "sql")
                if fn is None:
                    sel.append(f'NULL AS "{a["as"]}" {cmt} TODO {a["op"]}')
                else:
                    sel.append(f'{fn}("{a["column"]}") AS "{a["as"]}"')
            out.append(f"SELECT {', '.join(sel)} FROM {prev} GROUP BY {_sql_idents(by)}")
        return out

    if kind == "pivot":
        index = [str(k) for k in _as_list(p["index"])]
        col, val, agg = p["column"], p["values"], p.get("agg", "mean")
        if dialect == "pandas":
            out.append(f'df = df.pivot_table(index={_py_list(index)}, columns="{col}", values="{val}", aggfunc="{agg}").reset_index()')
        elif dialect == "r":
            out.append(f'df <- tidyr::pivot_wider(df, id_cols={_r_list(index)}, names_from="{col}", values_from="{val}", values_fn={agg})')
        else:
            out.append(f"{cmt} PLACEHOLDER pivot: new column names depend on data VALUES in '{col}'")
            out.append(f"{cmt} unknown at export time. Enumerate them, then write one conditional aggregate each:")
            out.append(f"{cmt}   SELECT {_sql_idents(index)},")
            out.append(f"{cmt}     {agg.upper()}(CASE WHEN \"{col}\" = '<value>' THEN \"{val}\" END) AS \"<value>\"")
            out.append(f"{cmt}   FROM {prev} GROUP BY {_sql_idents(index)}")
            out.append(f"SELECT * FROM {prev}")
        return out

    if kind == "melt":
        id_vars = [str(k) for k in _as_list(p["id_vars"])]
        vv = p.get("value_vars")
        var_name = p.get("var_name", "variable")
        value_name = p.get("value_name", "value")
        if dialect == "pandas":
            vv_arg = f", value_vars={_py_list([str(k) for k in _as_list(vv)])}" if vv is not None else ""
            out.append(f'df = df.melt(id_vars={_py_list(id_vars)}{vv_arg}, var_name="{var_name}", value_name="{value_name}")')
        elif dialect == "r":
            cols_arg = f", cols={_r_list([str(k) for k in _as_list(vv)])}" if vv is not None else ""
            out.append(f'df <- tidyr::pivot_longer(df, cols=-c({_r_list(id_vars)}){cols_arg}, names_to="{var_name}", values_to="{value_name}")')
        else:
            out.append(f"{cmt} PLACEHOLDER melt: unpivot wide columns into '{var_name}'/'{value_name}'.")
            out.append(f"{cmt} With explicit value_vars, UNION ALL one SELECT per column:")
            out.append(f"{cmt}   SELECT {_sql_idents(id_vars)}, '<col>' AS \"{var_name}\", \"<col>\" AS \"{value_name}\" FROM {prev}")
            out.append(f"SELECT * FROM {prev}")
        return out

    if kind == "impute":
        col, strategy = p["column"], p["strategy"]
        if dialect == "pandas":
            if strategy == "value":
                out.append(f'df["{col}"] = df["{col}"].fillna({_lit(p.get("value"), "pandas")})')
            elif strategy in {"mean", "median"}:
                out.append(f'df["{col}"] = df["{col}"].fillna(df["{col}"].{strategy}())')
            elif strategy == "mode":
                out.append(f'df["{col}"] = df["{col}"].fillna(df["{col}"].mode().iloc[0])')
            else:
                out.append(f'df["{col}"] = df["{col}"].{strategy}()')
        elif dialect == "r":
            if strategy == "value":
                out.append(f"df${col}[is.na(df${col})] <- {_lit(p.get('value'), 'r')}")
            elif strategy in {"mean", "median"}:
                out.append(f"df${col}[is.na(df${col})] <- {strategy}(df${col}, na.rm=TRUE)")
            elif strategy == "mode":
                out.append(f"{cmt} mode impute: fill with the most frequent value of df${col}")
                out.append(f"df${col} <- df${col}")
            else:
                out.append(f"df${col} <- tidyr::fill(df, {col}, .direction=\"{'down' if strategy == 'ffill' else 'up'}\")${col}")
        else:
            if strategy == "value":
                out.append(f'SELECT COALESCE("{col}", {_lit(p.get("value"), "sql")}) AS "{col}" FROM {prev}')
            else:
                out.append(f"{cmt} PLACEHOLDER impute '{col}' via {strategy}: needs a window/aggregate subquery")
                out.append(f"SELECT * FROM {prev}")
        return out

    if kind == "normalize":
        col, method = p["column"], p["method"]
        target = p.get("as") or col
        if dialect == "pandas":
            if method == "minmax":
                out.append(f'df["{target}"] = (df["{col}"] - df["{col}"].min()) / (df["{col}"].max() - df["{col}"].min())')
            else:
                out.append(f'df["{target}"] = (df["{col}"] - df["{col}"].mean()) / df["{col}"].std()')
        elif dialect == "r":
            if method == "minmax":
                out.append(f'df${target} <- (df${col} - min(df${col}, na.rm=TRUE)) / (max(df${col}, na.rm=TRUE) - min(df${col}, na.rm=TRUE))')
            else:
                out.append(f'df${target} <- (df${col} - mean(df${col}, na.rm=TRUE)) / sd(df${col}, na.rm=TRUE)')
        else:
            if method == "minmax":
                out.append(f'SELECT ("{col}" - MIN("{col}") OVER()) / NULLIF(MAX("{col}") OVER() - MIN("{col}") OVER(), 0) AS "{target}" FROM {prev}')
            else:
                out.append(f'SELECT ("{col}" - AVG("{col}") OVER()) / NULLIF(STDDEV_SAMP("{col}") OVER(), 0) AS "{target}" FROM {prev}')
        return out

    if kind == "coerceType":
        col, to = p["column"], p["to"]
        errors = p.get("errors", "coerce")
        if dialect == "pandas":
            if to in {"integer", "number"}:
                cast = "Int64" if to == "integer" else "float64"
                out.append(f'df["{col}"] = pd.to_numeric(df["{col}"], errors="{errors}").astype("{cast}")')
            elif to == "string":
                out.append(f'df["{col}"] = df["{col}"].astype("string")')
            else:
                out.append(f'df["{col}"] = df["{col}"].astype("boolean")')
        elif dialect == "r":
            fn = {"integer": "as.integer", "number": "as.numeric", "string": "as.character", "boolean": "as.logical"}[to]
            out.append(f"df${col} <- {fn}(df${col})")
        else:
            sql_type = {"integer": "INTEGER", "number": "DOUBLE", "string": "TEXT", "boolean": "BOOLEAN"}[to]
            out.append(f'SELECT CAST("{col}" AS {sql_type}) AS "{col}" FROM {prev}')
        return out

    out.append(f"{cmt} unsupported step kind: {kind}")
    return out


def _json_rows(rows: Any) -> str:
    return json.dumps(rows, ensure_ascii=False)


def _render_filter(col: str, op: str, target: Any, dialect: str, prev: str) -> str | None:
    """Render a filter as a boolean-mask (pandas/R) or WHERE SELECT (SQL), or None
    if the op/target cannot be faithfully rendered (caller emits a placeholder)."""
    if dialect == "pandas":
        c = f"df[{_q(col)}]"
        if op == "is_null":
            return f"df = df[{c}.isna()]"
        if op == "not_null":
            return f"df = df[{c}.notna()]"
        if op in {"contains", "startswith", "endswith"}:
            if not isinstance(target, str):
                return None
            return f"df = df[{c}.str.{op}({_lit(target, 'pandas')}, na=False)]"
        if op in {"in", "not_in"}:
            base = f"{c}.isin({_py_list(_as_list(target))})"
            return f"df = df[{base}]" if op == "in" else f"df = df[~{base}]"
        sym = {"eq": "==", "ne": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}.get(op)
        if sym is None:
            return None
        return f"df = df[{c} {sym} {_lit(target, 'pandas')}]"
    if dialect == "r":
        c = f"df${col}"
        if op == "is_null":
            return f"df <- df[is.na({c}), ]"
        if op == "not_null":
            return f"df <- df[!is.na({c}), ]"
        if op in {"contains", "startswith", "endswith"}:
            if not isinstance(target, str):
                return None
            t = target.replace("'", "''")
            pat = {"contains": t, "startswith": f"^{t}", "endswith": f"{t}$"}[op]
            return f"df <- df[grepl('{pat}', {c}), ]"
        if op in {"in", "not_in"}:
            base = f"{c} %in% {_r_list(_as_list(target))}"
            return f"df <- df[{base}, ]" if op == "in" else f"df <- df[!({base}), ]"
        sym = {"eq": "==", "ne": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}.get(op)
        if sym is None:
            return None
        return f"df <- df[{c} {sym} {_lit(target, 'r')}, ]"
    c = f'"{col}"'
    if op == "is_null":
        return f"SELECT * FROM {prev} WHERE {c} IS NULL"
    if op == "not_null":
        return f"SELECT * FROM {prev} WHERE {c} IS NOT NULL"
    if op in {"contains", "startswith", "endswith"}:
        if not isinstance(target, str):
            return None
        t = target.replace("'", "''")
        like = {"contains": f"%{t}%", "startswith": f"{t}%", "endswith": f"%{t}"}[op]
        return f"SELECT * FROM {prev} WHERE {c} LIKE '{like}'"
    if op in {"in", "not_in"}:
        base = f"{c} IN {_sql_list(_as_list(target))}"
        return f"SELECT * FROM {prev} WHERE {base}" if op == "in" else f"SELECT * FROM {prev} WHERE NOT ({base})"
    sym = {"eq": "=", "ne": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}.get(op)
    if sym is None:
        return None
    return f"SELECT * FROM {prev} WHERE {c} {sym} {_lit(target, 'sql')}"


def _q(name: str) -> str:
    return f'"{name}"'


def _emit(steps: Sequence[EtlStep], dialect: str) -> str:
    lines: list[str] = []
    if dialect == "pandas":
        lines += [
            "import pandas as pd",
            "import numpy as np",
            "",
            '# df = pd.read_csv("input.csv", dtype=str)  # raw text; cast types explicitly in the chain',
            "",
        ]
        prev = "df"
        for step in steps:
            if step.label:
                lines.append(f"# {step.label}")
            lines += _export_step(step, dialect, prev)
            lines.append("")
    elif dialect == "r":
        lines += [
            '# df <- read.csv("input.csv", colClasses="character")  # raw text; cast explicitly',
            "# library(tidyr)  # for pivot/melt/fill",
            "",
        ]
        prev = "df"
        for step in steps:
            if step.label:
                lines.append(f"# {step.label}")
            lines += _export_step(step, dialect, prev)
            lines.append("")
    else:
        lines += ["-- SQL CTE chain: each step reads the previous step's output.", ""]
        if not steps:
            lines.append("SELECT * FROM input_data;")
            return "\n".join(lines)
        ctes: list[str] = []
        prev = "input_data"
        for i, step in enumerate(steps):
            name = f"step_{i}"
            body = _export_step(step, "sql", prev)
            # SQL steps render as a SELECT (or placeholder comment + SELECT).
            select_lines = [ln for ln in body if not ln.lstrip().startswith("--")]
            comment_lines = [ln for ln in body if ln.lstrip().startswith("--")]
            sql = " ".join(select_lines) if select_lines else f"SELECT * FROM {prev}"
            if step.label:
                comment_lines.insert(0, f"-- {step.label}")
            ctes.append("\n".join([*comment_lines, f"{name} AS (", f"  {sql}", ")"]))
            prev = name
        lines.append("WITH " + ",\n".join(ctes))
        lines.append(f"SELECT * FROM {prev};")
    return "\n".join(lines)


def to_pandas_code(steps: Sequence[EtlStep]) -> str:
    """Export the chain as a pandas script (numpy imported for vectorized map)."""
    return _emit(steps, "pandas")


def to_r_code(steps: Sequence[EtlStep]) -> str:
    """Export the chain as an R script (tidyr for pivot/melt/fill)."""
    return _emit(steps, "r")


def to_sql_code(steps: Sequence[EtlStep]) -> str:
    """Export the chain as a SQL CTE chain. pivot/melt emit honest placeholders
    (resulting column names depend on data values unknown at export time)."""
    return _emit(steps, "sql")


def export_code(steps: Sequence[EtlStep], dialects: Iterable[str] = ("pandas", "r", "sql")) -> dict[str, str]:
    """Export to the requested dialects (unknown dialects are skipped)."""
    fn = {"pandas": to_pandas_code, "r": to_r_code, "sql": to_sql_code}
    return {d: fn[d](steps) for d in dialects if d in fn}


# ── Auditable artifact (feeds P0-1 lineage via record_run source="etl") ───────
def pipeline_artifact(
    steps: Sequence[EtlStep],
    result: PipelineResult,
    *,
    dialects: Iterable[str] = ("pandas", "r", "sql"),
    row_cap: int | None = None,
) -> dict[str, Any]:
    """The serializable step-chain artifact a skill saves (analysis/etl-*.json)
    and records into the lineage ledger. Carries the steps, the per-step trace,
    the exported code, and a CAPPED row preview (truthful row_count, never a
    silently truncated total)."""
    return {
        "kind": "etl",
        "steps": [s.to_dict() for s in steps],
        "result": result.to_dict(row_cap=row_cap),
        "code": export_code(steps, dialects),
    }