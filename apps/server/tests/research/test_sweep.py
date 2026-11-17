"""Parameter sweeps + A/B diff + response surface (ErgalicsStudio P1-3).

Pins the load-bearing honest boundaries: grid/list/LHS expansion with mixed-spec
rejection and an explicit MAX_CELLS overflow (never silent truncation); LHS is
seeded stratified one-per-stratum (reproducible, NOT a space-filling guarantee);
cell_key is an order-independent content hash for resume; diff_runs is a STRUCTURAL
key-set comparison (numeric delta only when both sides numeric, no significance
claim); response_surface is the MEAN per sampled combination — absent combinations
stay absent (no interpolation/extrapolation) and non-numeric metrics are skipped,
never coerced. Numeric aggregates pinned to hand-computed table values.
"""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from polynoia.domain.errors import ErrorCode
from polynoia.mcp.tools import TOOL_REGISTRY, ToolContext
from polynoia.research import sweep as s


# ── cell_key + resume ─────────────────────────────────────────────────────────
def test_cell_key_order_independent():
    assert s.cell_key({"a": 1, "b": 2}) == s.cell_key({"b": 2, "a": 1})


def test_cell_key_content_sensitive():
    assert s.cell_key({"a": 1}) != s.cell_key({"a": 2})
    assert s.cell_key({"a": 1}) != s.cell_key({"a": 1, "b": 2})


def test_cell_key_is_sha256_hex():
    k = s.cell_key({"lr": 0.1})
    assert len(k) == 64 and all(c in "0123456789abcdef" for c in k)


def test_cell_key_nested_order_independent():
    assert s.cell_key({"p": {"x": 1, "y": 2}}) == s.cell_key({"p": {"y": 2, "x": 1}})


def test_resume_cells_filters_done():
    plan = s.expand_plan({"method": "grid", "axes": [{"name": "lr", "values": [0.1, 0.2, 0.3]}]}).unwrap()
    done = [plan.cells[0].cell_key, plan.cells[2].cell_key]
    pending = s.resume_cells(plan.cells, done)
    assert [c.params["lr"] for c in pending] == [0.2]


def test_resume_cells_empty_done_returns_all():
    plan = s.expand_plan({"method": "list", "cells": [{"a": 1}, {"a": 2}]}).unwrap()
    assert len(s.resume_cells(plan.cells, [])) == 2


def test_resume_cells_all_done_returns_empty():
    plan = s.expand_plan({"method": "list", "cells": [{"a": 1}, {"a": 2}]}).unwrap()
    assert s.resume_cells(plan.cells, [c.cell_key for c in plan.cells]) == []


# ── grid expansion ────────────────────────────────────────────────────────────
def test_grid_full_cartesian():
    plan = s.expand_plan({
        "method": "grid",
        "axes": [{"name": "lr", "values": [0.1, 0.2]}, {"name": "bs", "values": [16, 32, 64]}],
    }).unwrap()
    assert plan.method == "grid"
    assert len(plan.cells) == 6
    combos = {(c.params["lr"], c.params["bs"]) for c in plan.cells}
    assert combos == {(0.1, 16), (0.1, 32), (0.1, 64), (0.2, 16), (0.2, 32), (0.2, 64)}
    assert [a.name for a in plan.axes] == ["lr", "bs"]


def test_grid_single_axis():
    plan = s.expand_plan({"method": "grid", "axes": [{"name": "x", "values": [1, 2, 3]}]}).unwrap()
    assert [c.params["x"] for c in plan.cells] == [1, 2, 3]


def test_grid_default_method_is_grid():
    plan = s.expand_plan({"axes": [{"name": "x", "values": [1, 2]}]}).unwrap()
    assert plan.method == "grid" and len(plan.cells) == 2


def test_grid_mixed_spec_rejected():
    res = s.expand_plan({"method": "grid", "axes": [{"name": "a", "values": [1]}], "cells": [{"a": 1}]})
    assert res.is_err and res.error.code == ErrorCode.EINVALID


def test_grid_overflow_is_explicit_not_truncated():
    res = s.expand_plan({
        "method": "grid",
        "axes": [{"name": "a", "values": list(range(200))}, {"name": "b", "values": list(range(200))}],
    })
    assert res.is_err and res.error.code == ErrorCode.EOVERFLOW
    assert "40000" in res.error.message


def test_grid_at_cap_is_allowed():
    # 100 x 100 == MAX_CELLS exactly → allowed (cap is inclusive).
    plan = s.expand_plan({
        "method": "grid",
        "axes": [{"name": "a", "values": list(range(100))}, {"name": "b", "values": list(range(100))}],
    }).unwrap()
    assert len(plan.cells) == s.MAX_CELLS


def test_grid_empty_axes_rejected():
    assert s.expand_plan({"method": "grid", "axes": []}).is_err
    assert s.expand_plan({"method": "grid"}).is_err


def test_grid_empty_values_rejected():
    assert s.expand_plan({"method": "grid", "axes": [{"name": "a", "values": []}]}).is_err


def test_grid_duplicate_axis_name_rejected():
    res = s.expand_plan({"method": "grid", "axes": [{"name": "a", "values": [1]}, {"name": "a", "values": [2]}]})
    assert res.is_err and "duplicate" in res.error.message


def test_grid_axis_needs_name():
    assert s.expand_plan({"method": "grid", "axes": [{"values": [1]}]}).is_err
    assert s.expand_plan({"method": "grid", "axes": [{"name": "  ", "values": [1]}]}).is_err


# ── list expansion ────────────────────────────────────────────────────────────
def test_list_explicit_cells():
    plan = s.expand_plan({"method": "list", "cells": [{"lr": 0.1, "bs": 16}, {"lr": 0.2, "bs": 32}]}).unwrap()
    assert plan.method == "list" and len(plan.cells) == 2
    assert plan.cells[0].params == {"lr": 0.1, "bs": 16}


def test_list_axes_derived_from_union_sorted():
    plan = s.expand_plan({"method": "list", "cells": [{"b": 1}, {"a": 2, "c": 3}]}).unwrap()
    assert [a.name for a in plan.axes] == ["a", "b", "c"]


def test_list_mixed_spec_rejected():
    res = s.expand_plan({"method": "list", "cells": [{"a": 1}], "axes": [{"name": "a", "values": [1]}]})
    assert res.is_err and res.error.code == ErrorCode.EINVALID


def test_list_empty_rejected():
    assert s.expand_plan({"method": "list", "cells": []}).is_err
    assert s.expand_plan({"method": "list"}).is_err


def test_list_non_object_cell_rejected():
    res = s.expand_plan({"method": "list", "cells": [{"a": 1}, 5]})
    assert res.is_err and res.error.code == ErrorCode.EINVALID


def test_list_overflow():
    res = s.expand_plan({"method": "list", "cells": [{"a": i} for i in range(s.MAX_CELLS + 1)]})
    assert res.is_err and res.error.code == ErrorCode.EOVERFLOW


# ── LHS expansion ─────────────────────────────────────────────────────────────
def _lhs(n=8, seed=42):
    return s.expand_plan({
        "method": "lhs",
        "axes": [{"name": "x", "low": 0, "high": 1}, {"name": "y", "low": 10, "high": 20}],
        "n": n, "seed": seed,
    }).unwrap()


def test_lhs_deterministic_same_seed():
    a, b = _lhs(seed=42), _lhs(seed=42)
    assert [c.cell_key for c in a.cells] == [c.cell_key for c in b.cells]
    assert [c.params for c in a.cells] == [c.params for c in b.cells]


def test_lhs_different_seed_differs():
    assert [c.cell_key for c in _lhs(seed=1).cells] != [c.cell_key for c in _lhs(seed=2).cells]


def test_lhs_stratification_one_per_stratum():
    plan = _lhs(n=8, seed=42)
    xs = sorted(c.params["x"] for c in plan.cells)
    assert [int(x * 8) for x in xs] == list(range(8))
    ys = sorted(c.params["y"] for c in plan.cells)
    assert [int((y - 10) / 10 * 8) for y in ys] == list(range(8))


def test_lhs_within_bounds():
    plan = _lhs(n=50, seed=7)
    assert all(0 <= c.params["x"] <= 1 for c in plan.cells)
    assert all(10 <= c.params["y"] <= 20 for c in plan.cells)


def test_lhs_n_cells_equals_n():
    assert len(_lhs(n=13).cells) == 13


def test_lhs_default_seed_zero_reproducible():
    a = s.expand_plan({"method": "lhs", "axes": [{"name": "x", "low": 0, "high": 1}], "n": 5}).unwrap()
    b = s.expand_plan({"method": "lhs", "axes": [{"name": "x", "low": 0, "high": 1}], "n": 5, "seed": 0}).unwrap()
    assert a.seed == 0
    assert [c.cell_key for c in a.cells] == [c.cell_key for c in b.cells]


def test_lhs_requires_positive_int_n():
    base = {"method": "lhs", "axes": [{"name": "x", "low": 0, "high": 1}]}
    assert s.expand_plan({**base, "n": 0}).is_err
    assert s.expand_plan({**base, "n": -3}).is_err
    assert s.expand_plan({**base, "n": 2.5}).is_err
    assert s.expand_plan({**base, "n": True}).is_err
    assert s.expand_plan(base).is_err


def test_lhs_seed_must_be_int():
    base = {"method": "lhs", "axes": [{"name": "x", "low": 0, "high": 1}], "n": 4}
    assert s.expand_plan({**base, "seed": "x"}).is_err
    assert s.expand_plan({**base, "seed": 1.5}).is_err


def test_lhs_low_high_validation():
    assert s.expand_plan({"method": "lhs", "axes": [{"name": "x", "low": 1, "high": 1}], "n": 4}).is_err
    assert s.expand_plan({"method": "lhs", "axes": [{"name": "x", "low": 2, "high": 1}], "n": 4}).is_err
    assert s.expand_plan({"method": "lhs", "axes": [{"name": "x", "low": "a", "high": 1}], "n": 4}).is_err
    assert s.expand_plan({"method": "lhs", "axes": [{"name": "x", "low": 0, "high": math.inf}], "n": 4}).is_err


def test_lhs_mixed_spec_rejected():
    res = s.expand_plan({"method": "lhs", "axes": [{"name": "x", "low": 0, "high": 1}], "n": 4, "cells": [{"x": 0.5}]})
    assert res.is_err and res.error.code == ErrorCode.EINVALID


def test_lhs_overflow():
    res = s.expand_plan({"method": "lhs", "axes": [{"name": "x", "low": 0, "high": 1}], "n": s.MAX_CELLS + 1})
    assert res.is_err and res.error.code == ErrorCode.EOVERFLOW


def test_unknown_method_rejected():
    res = s.expand_plan({"method": "random", "axes": [{"name": "x", "values": [1]}]})
    assert res.is_err and res.error.code == ErrorCode.EINVALID


def test_non_object_plan_rejected():
    assert s.expand_plan([1, 2]).is_err
    assert s.expand_plan("grid").is_err


# ── diff_runs ─────────────────────────────────────────────────────────────────
def test_diff_status_categories():
    d = s.diff_runs(
        {"params": {"lr": 0.1, "bs": 16}, "metrics": {"acc": 0.9}},
        {"params": {"lr": 0.2, "wd": 0.01}, "metrics": {"acc": 0.9}},
    )
    by_key = {(e.section, e.key): e for e in d.entries}
    assert by_key[("params", "lr")].status == "changed"
    assert by_key[("params", "bs")].status == "removed"
    assert by_key[("params", "wd")].status == "added"
    assert by_key[("metrics", "acc")].status == "same"
    assert d.counts == {"same": 1, "changed": 1, "added": 1, "removed": 1}


def test_diff_numeric_delta_only_both_numeric():
    d = s.diff_runs({"metrics": {"a": 0.9, "b": 1, "c": "x", "d": True}},
                    {"metrics": {"a": 0.95, "b": 3, "c": "y", "d": False}})
    by_key = {e.key: e for e in d.entries}
    assert by_key["a"].delta == pytest.approx(0.05)
    assert by_key["b"].delta == pytest.approx(2.0)
    assert by_key["c"].delta is None  # strings changed but no numeric delta
    assert by_key["d"].delta is None  # bools are NOT numbers


def test_diff_delta_none_for_added_removed():
    d = s.diff_runs({"params": {"a": 1}}, {"params": {"b": 2}})
    assert all(e.delta is None for e in d.entries)


def test_diff_key_set_union_sorted_per_section():
    d = s.diff_runs({"params": {"z": 1, "a": 2}, "metrics": {"m": 1}},
                    {"params": {"a": 2, "k": 3}, "metrics": {"z": 2}})
    params_keys = [e.key for e in d.entries if e.section == "params"]
    metrics_keys = [e.key for e in d.entries if e.section == "metrics"]
    assert params_keys == ["a", "k", "z"]
    assert metrics_keys == ["m", "z"]


def test_diff_params_and_metrics_namespaces_separate():
    # same key name in params vs metrics must not collide
    d = s.diff_runs({"params": {"x": 1}, "metrics": {"x": 2}},
                    {"params": {"x": 1}, "metrics": {"x": 3}})
    px = [e for e in d.entries if e.key == "x" and e.section == "params"]
    mx = [e for e in d.entries if e.key == "x" and e.section == "metrics"]
    assert px[0].status == "same" and mx[0].status == "changed"


def test_diff_missing_section_is_empty():
    d = s.diff_runs({"params": {"a": 1}}, {"metrics": {"b": 2}})
    assert d.counts["removed"] == 1 and d.counts["added"] == 1
    assert all(e.section in ("params", "metrics") for e in d.entries)


def test_diff_non_dict_section_treated_empty():
    d = s.diff_runs({"params": "junk"}, {"params": None})
    assert d.entries == ()


def test_diff_identical_runs_all_same():
    run = {"params": {"a": 1}, "metrics": {"m": 0.5}}
    d = s.diff_runs(run, run)
    assert d.counts == {"same": 2, "changed": 0, "added": 0, "removed": 0}
    assert all(e.delta == 0 for e in d.entries)


def test_diff_to_dict_shape():
    d = s.diff_runs({"params": {"a": 1}}, {"params": {"a": 2}})
    out = d.to_dict()
    assert out["label"] == s.DIFF_LABEL
    assert out["entries"][0]["key"] == "a"
    assert out["counts"]["changed"] == 1


# ── response_surface ──────────────────────────────────────────────────────────
def test_surface_1axis_mean_min_max_n():
    cells = [
        {"params": {"lr": 0.1}, "metrics": {"acc": 0.8}},
        {"params": {"lr": 0.1}, "metrics": {"acc": 1.0}},
        {"params": {"lr": 0.2}, "metrics": {"acc": 0.5}},
    ]
    sf = s.response_surface(cells, x_axis="lr", metric="acc").unwrap()
    assert sf.y_axis is None and len(sf.points) == 2
    p0 = sf.points[0]
    assert p0.x == 0.1 and p0.mean == pytest.approx(0.9)
    assert p0.min == 0.8 and p0.max == 1.0 and p0.n == 2
    assert sf.n_used == 3 and sf.n_skipped == 0 and sf.n_cells == 3


def test_surface_2axis_heat_grid():
    cells = [
        {"params": {"x": 1, "y": 2}, "metrics": {"m": 4}},
        {"params": {"x": 1, "y": 2}, "metrics": {"m": 6}},
        {"params": {"x": 1, "y": 3}, "metrics": {"m": 10}},
    ]
    sf = s.response_surface(cells, x_axis="x", y_axis="y", metric="m").unwrap()
    assert sf.y_axis == "y" and len(sf.points) == 2
    assert sf.points[0].x == 1 and sf.points[0].y == 2 and sf.points[0].mean == pytest.approx(5.0)
    assert sf.points[1].y == 3 and sf.points[1].mean == pytest.approx(10.0)


def test_surface_skips_non_numeric_metric():
    cells = [
        {"params": {"x": 1}, "metrics": {"m": 2}},
        {"params": {"x": 2}, "metrics": {"m": "bad"}},
        {"params": {"x": 3}, "metrics": {"m": None}},
        {"params": {"x": 4}, "metrics": {"m": True}},
        {"params": {"x": 5}, "metrics": {"m": math.nan}},
    ]
    sf = s.response_surface(cells, x_axis="x", metric="m").unwrap()
    assert sf.n_used == 1 and sf.n_skipped == 4
    assert [p.x for p in sf.points] == [1]


def test_surface_skips_missing_axis():
    cells = [
        {"params": {"x": 1}, "metrics": {"m": 2}},
        {"params": {"other": 9}, "metrics": {"m": 3}},
        {"params": {"x": 2, "y": 5}, "metrics": {"m": 4}},
    ]
    sf = s.response_surface(cells, x_axis="x", y_axis="y", metric="m").unwrap()
    # cell 0 missing y, cell 1 missing x and y → only cell 2 used
    assert sf.n_used == 1 and sf.n_skipped == 2
    assert sf.points[0].x == 2 and sf.points[0].y == 5


def test_surface_absent_combos_stay_absent_no_interpolation():
    cells = [{"params": {"x": 1}, "metrics": {"m": 10}}, {"params": {"x": 3}, "metrics": {"m": 30}}]
    sf = s.response_surface(cells, x_axis="x", metric="m").unwrap()
    assert [p.x for p in sf.points] == [1, 3]  # x=2 NOT fabricated


def test_surface_sorted_by_x():
    cells = [{"params": {"x": x}, "metrics": {"m": x}} for x in (3, 1, 2)]
    sf = s.response_surface(cells, x_axis="x", metric="m").unwrap()
    assert [p.x for p in sf.points] == [1, 2, 3]


def test_surface_categorical_x_sorted_lexically():
    cells = [{"params": {"x": k}, "metrics": {"m": 1}} for k in ("c", "a", "b")]
    sf = s.response_surface(cells, x_axis="x", metric="m").unwrap()
    assert [p.x for p in sf.points] == ["a", "b", "c"]


def test_surface_empty_input_is_honest_empty_not_error():
    sf = s.response_surface([], x_axis="x", metric="m").unwrap()
    assert sf.points == () and sf.n_cells == 0 and sf.n_used == 0 and sf.n_skipped == 0


def test_surface_all_skipped_is_empty():
    cells = [{"params": {"x": 1}, "metrics": {"m": "no"}}]
    sf = s.response_surface(cells, x_axis="x", metric="m").unwrap()
    assert sf.points == () and sf.n_used == 0 and sf.n_skipped == 1


def test_surface_requires_axis_and_metric_names():
    assert s.response_surface([], x_axis="", metric="m").is_err
    assert s.response_surface([], x_axis="x", metric="  ").is_err
    assert s.response_surface([], x_axis="x", metric="m", y_axis="").is_err


def test_surface_non_mapping_cell_skipped():
    cells = [{"params": {"x": 1}, "metrics": {"m": 2}}, "junk", 5]
    sf = s.response_surface(cells, x_axis="x", metric="m").unwrap()
    assert sf.n_used == 1 and sf.n_skipped == 2


def test_surface_to_dict_shape():
    sf = s.response_surface([{"params": {"x": 1}, "metrics": {"m": 2}}], x_axis="x", metric="m").unwrap()
    out = sf.to_dict()
    assert out["label"] == s.SURFACE_LABEL
    assert out["x_axis"] == "x" and out["metric"] == "m"
    assert out["points"][0]["mean"] == 2.0


def test_plan_to_dict_shape():
    plan = s.expand_plan({"method": "grid", "axes": [{"name": "x", "values": [1, 2]}]}).unwrap()
    out = plan.to_dict()
    assert out["method"] == "grid" and out["n_cells"] == 2 and out["label"] == s.SWEEP_LABEL
    assert out["cells"][0]["cell_key"] == plan.cells[0].cell_key


# ── tool surface (inline-only, read-only) ─────────────────────────────────────
@pytest.fixture
async def ctx(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("polynoia.settings.settings.sandbox_root", tmp_path)
    c = ToolContext(conv_id="conv_test", agent_id="test-agent")
    await c.ensure_sandbox()
    yield c
    await c.sandbox.cleanup()


@pytest.mark.asyncio
async def test_tool_plan_sweep_grid(ctx):
    res = await TOOL_REGISTRY["plan_sweep"].execute(ctx, {
        "method": "grid", "axes": [{"name": "lr", "values": [0.1, 0.2]}],
    })
    assert res["kind"] == "sweep_plan" and res["n_cells"] == 2
    assert res["resume"]["n_pending"] == 2 and res["resume"]["n_done"] == 0


@pytest.mark.asyncio
async def test_tool_plan_sweep_resume(ctx):
    args = {"method": "grid", "axes": [{"name": "lr", "values": [0.1, 0.2, 0.3]}]}
    full = await TOOL_REGISTRY["plan_sweep"].execute(ctx, args)
    done = [full["cells"][0]["cell_key"]]
    res = await TOOL_REGISTRY["plan_sweep"].execute(ctx, {**args, "done_keys": done})
    assert res["resume"]["n_done"] == 1 and res["resume"]["n_pending"] == 2
    assert done[0] not in [c["cell_key"] for c in res["resume"]["pending"]]


@pytest.mark.asyncio
async def test_tool_plan_sweep_lhs(ctx):
    res = await TOOL_REGISTRY["plan_sweep"].execute(ctx, {
        "method": "lhs", "axes": [{"name": "x", "low": 0, "high": 1}], "n": 6, "seed": 3,
    })
    assert res["kind"] == "sweep_plan" and res["method"] == "lhs" and res["n_cells"] == 6


@pytest.mark.asyncio
async def test_tool_plan_sweep_errors(ctx):
    assert (await TOOL_REGISTRY["plan_sweep"].execute(ctx, {"method": "bogus"}))["kind"] == "error"
    mixed = await TOOL_REGISTRY["plan_sweep"].execute(ctx, {
        "method": "grid", "axes": [{"name": "a", "values": [1]}], "cells": [{"a": 1}],
    })
    assert mixed["kind"] == "error"
    bad_done = await TOOL_REGISTRY["plan_sweep"].execute(ctx, {
        "method": "list", "cells": [{"a": 1}], "done_keys": "not-a-list",
    })
    assert bad_done["kind"] == "error"


@pytest.mark.asyncio
async def test_tool_diff_runs(ctx):
    res = await TOOL_REGISTRY["diff_runs"].execute(ctx, {
        "a": {"params": {"lr": 0.1}, "metrics": {"acc": 0.9}},
        "b": {"params": {"lr": 0.2}, "metrics": {"acc": 0.95}},
    })
    assert res["kind"] == "run_diff" and res["counts"]["changed"] == 2
    assert res["label"] == s.DIFF_LABEL


@pytest.mark.asyncio
async def test_tool_diff_runs_requires_objects(ctx):
    assert (await TOOL_REGISTRY["diff_runs"].execute(ctx, {"a": 1, "b": {}}))["kind"] == "error"
    assert (await TOOL_REGISTRY["diff_runs"].execute(ctx, {"a": {}}))["kind"] == "error"


@pytest.mark.asyncio
async def test_tool_sweep_surface(ctx):
    res = await TOOL_REGISTRY["sweep_surface"].execute(ctx, {
        "cells": [{"params": {"lr": 0.1}, "metrics": {"acc": 0.8}},
                  {"params": {"lr": 0.1}, "metrics": {"acc": 1.0}}],
        "x_axis": "lr", "metric": "acc",
    })
    assert res["kind"] == "sweep_surface"
    assert res["points"][0]["mean"] == pytest.approx(0.9) and res["n_used"] == 2


@pytest.mark.asyncio
async def test_tool_sweep_surface_errors(ctx):
    assert (await TOOL_REGISTRY["sweep_surface"].execute(ctx, {
        "cells": {}, "x_axis": "x", "metric": "m",
    }))["kind"] == "error"
    assert (await TOOL_REGISTRY["sweep_surface"].execute(ctx, {
        "cells": [], "x_axis": "", "metric": "m",
    }))["kind"] == "error"
    assert (await TOOL_REGISTRY["sweep_surface"].execute(ctx, {
        "cells": [], "x_axis": "x", "metric": "m", "y_axis": 5,
    }))["kind"] == "error"


@pytest.mark.asyncio
async def test_sweep_tools_are_concurrent_safe(ctx):
    for name in ("plan_sweep", "diff_runs", "sweep_surface"):
        assert TOOL_REGISTRY[name].is_concurrent_safe is True