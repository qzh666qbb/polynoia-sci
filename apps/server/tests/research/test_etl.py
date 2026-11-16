"""ETL step-chain + code export (ErgalicsStudio P1-5) — pure surfaces + tool.

Pins the load-bearing honest boundaries: 10 serializable transforms, the
restricted host expression evaluator (NO eval/exec/attribute/import escape),
per-step rows/ms trace that stops honestly on failure, immutable-prefix replay,
leading-zero identifiers preserved as raw CSV text, and 3-language export with
honest SQL pivot/melt placeholders (column names depend on data values unknown at
export time). Numeric aggregates are pinned to hand-computed table values.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from polynoia.mcp.tools import TOOL_REGISTRY, ToolContext
from polynoia.research import etl as e


def _step(kind: str, params: dict | None = None, **kw) -> e.EtlStep:
    # ``as`` is a Python keyword, so steps that use it pass a params dict instead
    # of kwargs; both forms merge here.
    return e.EtlStep(kind=kind, params={**(params or {}), **kw})


def _rows(*rs: dict) -> list[dict]:
    return [dict(r) for r in rs]


# ── filter ────────────────────────────────────────────────────────────────────
def test_filter_comparison_ops():
    rows = _rows({"x": 1}, {"x": 2}, {"x": 3})
    assert e.apply_step(rows, _step("filter", column="x", op="gt", value=1)).unwrap() == [{"x": 2}, {"x": 3}]
    assert e.apply_step(rows, _step("filter", column="x", op="lte", value=2)).unwrap() == [{"x": 1}, {"x": 2}]
    assert e.apply_step(rows, _step("filter", column="x", op="eq", value=2)).unwrap() == [{"x": 2}]
    assert e.apply_step(rows, _step("filter", column="x", op="ne", value=2)).unwrap() == [{"x": 1}, {"x": 3}]


def test_filter_membership_and_string_ops():
    rows = _rows({"s": "apple"}, {"s": "banana"}, {"s": "cherry"})
    assert e.apply_step(rows, _step("filter", column="s", op="in", value=["apple", "cherry"])).unwrap() == [{"s": "apple"}, {"s": "cherry"}]
    assert e.apply_step(rows, _step("filter", column="s", op="contains", value="an")).unwrap() == [{"s": "banana"}]
    assert e.apply_step(rows, _step("filter", column="s", op="startswith", value="a")).unwrap() == [{"s": "apple"}]
    assert e.apply_step(rows, _step("filter", column="s", op="endswith", value="y")).unwrap() == [{"s": "cherry"}]


def test_filter_null_ops_and_missing_ordering():
    rows = _rows({"x": 1}, {"x": None}, {"x": 3})
    assert e.apply_step(rows, _step("filter", column="x", op="is_null")).unwrap() == [{"x": None}]
    assert e.apply_step(rows, _step("filter", column="x", op="not_null")).unwrap() == [{"x": 1}, {"x": 3}]
    # a missing operand never satisfies an ordering comparison
    assert e.apply_step(rows, _step("filter", column="x", op="gt", value=0)).unwrap() == [{"x": 1}, {"x": 3}]


def test_filter_does_not_mutate_input():
    rows = _rows({"x": 1}, {"x": 2})
    e.apply_step(rows, _step("filter", column="x", op="eq", value=1))
    assert rows == [{"x": 1}, {"x": 2}]


# ── map + restricted evaluator ────────────────────────────────────────────────
def test_map_arithmetic_and_column_refs():
    rows = _rows({"x": 2, "y": 3}, {"x": 4, "y": 5})
    out = e.apply_step(rows, _step("map", column="z", expr="x * y + 1")).unwrap()
    assert out == [{"x": 2, "y": 3, "z": 7}, {"x": 4, "y": 5, "z": 21}]


def test_map_whitelisted_functions():
    assert e.eval_expr("sqrt(x) + abs(-2)", {"x": 9}).unwrap() == 5.0
    assert e.eval_expr("round(x / 3, 2)", {"x": 10}).unwrap() == 3.33
    assert e.eval_expr("floor(x) + ceil(y)", {"x": 1.7, "y": 2.1}).unwrap() == 4
    assert e.eval_expr("max(x, 5)", {"x": 3}).unwrap() == 5


def test_map_boolean_compare_and_ternary():
    assert e.eval_expr("x > 1 and y < 10", {"x": 2, "y": 3}).unwrap() is True
    assert e.eval_expr("'a' if x > 0 else 'b'", {"x": 1}).unwrap() == "a"
    assert e.eval_expr("x in [1, 2, 3]", {"x": 2}).unwrap() is True


def test_eval_rejects_code_escape():
    """The host sandbox must NOT be the browser's new Function: no imports, no
    file/network access, no attribute access, no lambdas/comprehensions, no
    arbitrary calls. Every one of these becomes an Err, never executes."""
    bad = [
        "__import__('os').system('echo pwned')",
        "open('/etc/passwd').read()",
        "x.__class__.__bases__",
        "(lambda: 1)()",
        "[c for c in ().__class__.__bases__]",
        "eval('1+1')",
        "exec('x=1')",
        "globals()",
        "().__class__.__bases__[0].__subclasses__()",
        "x.y",
        "{'a': 1}",
    ]
    for expr in bad:
        res = e.eval_expr(expr, {"x": 1})
        assert res.is_err, f"SECURITY: {expr!r} was not rejected"


def test_eval_unknown_column_is_err():
    assert e.eval_expr("nope + 1", {"x": 1}).is_err


def test_eval_syntax_error_is_err():
    assert e.eval_expr("x +", {"x": 1}).is_err
    assert e.eval_expr("", {"x": 1}).is_err


def test_eval_div_by_zero_is_err():
    assert e.eval_expr("x / 0", {"x": 1}).is_err


def test_eval_pow_guard():
    # an astronomical exponent is rejected rather than hanging the host
    assert e.eval_expr("2 ** 100000", {}).is_err
    assert e.eval_expr("2 ** 10", {}).unwrap() == 1024


def test_eval_length_cap():
    assert e.eval_expr("1 + " * 2000 + "1", {}).is_err


def test_map_step_failure_propagates_as_err():
    res = e.apply_step(_rows({"x": 1}), _step("map", column="z", expr="x / 0"))
    assert res.is_err


# ── reduce / aggregates ───────────────────────────────────────────────────────
def test_reduce_aggregates_pinned():
    rows = _rows({"x": 1}, {"x": 2}, {"x": 3}, {"x": 4})
    assert e.apply_step(rows, _step("reduce", {"column": "x", "op": "sum", "as": "s"})).unwrap() == [{"s": 10.0}]
    assert e.apply_step(rows, _step("reduce", {"column": "x", "op": "mean", "as": "m"})).unwrap() == [{"m": 2.5}]
    assert e.apply_step(rows, _step("reduce", {"column": "x", "op": "median", "as": "med"})).unwrap() == [{"med": 2.5}]
    assert e.apply_step(rows, _step("reduce", {"column": "x", "op": "min", "as": "lo"})).unwrap() == [{"lo": 1}]
    assert e.apply_step(rows, _step("reduce", {"column": "x", "op": "max", "as": "hi"})).unwrap() == [{"hi": 4}]
    assert e.apply_step(rows, _step("reduce", {"column": "x", "op": "count", "as": "n"})).unwrap() == [{"n": 4}]


def test_aggregate_std_is_sample_ddof1():
    # [1,2,3]: mean 2, sample variance (1+0+1)/2 = 1 → std 1 (matches pandas)
    assert e.apply_step(_rows({"x": 1}, {"x": 2}, {"x": 3}), _step("reduce", {"column": "x", "op": "std", "as": "s"})).unwrap() == [{"s": 1.0}]


def test_aggregate_ignores_missing():
    rows = _rows({"x": 2}, {"x": None}, {"x": 4})
    assert e.apply_step(rows, _step("reduce", {"column": "x", "op": "mean", "as": "m"})).unwrap() == [{"m": 3.0}]
    assert e.apply_step(rows, _step("reduce", {"column": "x", "op": "count", "as": "n"})).unwrap() == [{"n": 2}]
    assert e.apply_step(rows, _step("reduce", {"column": "x", "op": "nunique", "as": "u"})).unwrap() == [{"u": 2}]


def test_reduce_empty_numeric_is_none():
    assert e.apply_step([], _step("reduce", {"column": "x", "op": "mean", "as": "m"})).unwrap() == [{"m": None}]


# ── join ──────────────────────────────────────────────────────────────────────
def test_join_inner_left_right_outer():
    left = _rows({"id": 1, "a": "x"}, {"id": 2, "a": "y"})
    right = [{"id": 2, "b": "z"}, {"id": 3, "b": "w"}]
    inner = e.apply_step(left, _step("join", right=right, on="id", how="inner")).unwrap()
    assert inner == [{"id": 2, "a": "y", "b": "z"}]
    lj = e.apply_step(left, _step("join", right=right, on="id", how="left")).unwrap()
    assert len(lj) == 2 and lj[0] == {"id": 1, "a": "x"}
    rj = e.apply_step(left, _step("join", right=right, on="id", how="right")).unwrap()
    assert {r["id"] for r in rj} == {2, 3}
    oj = e.apply_step(left, _step("join", right=right, on="id", how="outer")).unwrap()
    assert {r["id"] for r in oj} == {1, 2, 3}


def test_join_composite_key():
    left = _rows({"a": 1, "b": 2, "v": "L"})
    right = [{"a": 1, "b": 2, "w": "R"}]
    out = e.apply_step(left, _step("join", right=right, on=["a", "b"], how="inner")).unwrap()
    assert out == [{"a": 1, "b": 2, "v": "L", "w": "R"}]


def test_join_rejects_non_list_right():
    assert e.apply_step(_rows({"id": 1}), _step("join", right="nope", on="id")).is_err


# ── groupBy ───────────────────────────────────────────────────────────────────
def test_group_by_sum_and_count():
    rows = _rows({"g": "a", "x": 1}, {"g": "b", "x": 2}, {"g": "a", "x": 3})
    out = e.apply_step(rows, _step("groupBy", by=["g"], aggs=[{"column": "x", "op": "sum", "as": "sx"}, {"column": "x", "op": "count", "as": "n"}])).unwrap()
    assert out == [{"g": "a", "sx": 4.0, "n": 2}, {"g": "b", "sx": 2.0, "n": 1}]


def test_group_by_preserves_first_seen_order():
    rows = _rows({"g": "z"}, {"g": "a"}, {"g": "z"})
    out = e.apply_step(rows, _step("groupBy", by=["g"], aggs=[{"column": "g", "op": "count", "as": "n"}])).unwrap()
    assert [r["g"] for r in out] == ["z", "a"]


def test_group_by_rejects_empty_aggs():
    assert e.apply_step(_rows({"g": "a"}), _step("groupBy", by=["g"], aggs=[])).is_err


# ── pivot / melt ──────────────────────────────────────────────────────────────
def test_pivot_wider_with_sum():
    rows = _rows({"g": "a", "k": "u", "v": 1}, {"g": "a", "k": "v", "v": 2}, {"g": "b", "k": "u", "v": 3})
    out = e.apply_step(rows, _step("pivot", index=["g"], column="k", values="v", agg="sum")).unwrap()
    assert out == [{"g": "a", "u": 1.0, "v": 2.0}, {"g": "b", "u": 3.0, "v": None}]


def test_pivot_preserves_leading_zero_column_names():
    rows = _rows({"g": "a", "k": "007", "v": 5})
    out = e.apply_step(rows, _step("pivot", index=["g"], column="k", values="v", agg="sum")).unwrap()
    assert "007" in out[0] and out[0]["007"] == 5.0


def test_melt_longer():
    rows = _rows({"id": 1, "a": 5, "b": 6})
    out = e.apply_step(rows, _step("melt", id_vars=["id"], value_vars=["a", "b"], var_name="var", value_name="val")).unwrap()
    assert out == [{"id": 1, "var": "a", "val": 5}, {"id": 1, "var": "b", "val": 6}]


def test_melt_defaults_to_all_non_id_columns():
    rows = _rows({"id": 1, "a": 5, "b": 6})
    out = e.apply_step(rows, _step("melt", id_vars=["id"])).unwrap()
    assert {r["variable"] for r in out} == {"a", "b"}


# ── impute ────────────────────────────────────────────────────────────────────
def test_impute_value_mean_median_mode():
    rows = _rows({"x": None}, {"x": 2}, {"x": 4})
    assert e.apply_step(rows, _step("impute", column="x", strategy="value", value=0)).unwrap()[0]["x"] == 0
    assert e.apply_step(rows, _step("impute", column="x", strategy="mean")).unwrap()[0]["x"] == 3.0
    assert e.apply_step(rows, _step("impute", column="x", strategy="median")).unwrap()[0]["x"] == 3.0
    mode_rows = _rows({"x": None}, {"x": 7}, {"x": 7}, {"x": 9})
    assert e.apply_step(mode_rows, _step("impute", column="x", strategy="mode")).unwrap()[0]["x"] == 7


def test_impute_ffill_bfill():
    rows = _rows({"x": None}, {"x": 5}, {"x": None}, {"x": 9}, {"x": None})
    ff = e.apply_step(rows, _step("impute", column="x", strategy="ffill")).unwrap()
    assert [r["x"] for r in ff] == [None, 5, 5, 9, 9]
    bf = e.apply_step(rows, _step("impute", column="x", strategy="bfill")).unwrap()
    assert [r["x"] for r in bf] == [5, 5, 9, 9, None]


# ── normalize ─────────────────────────────────────────────────────────────────
def test_normalize_minmax():
    rows = _rows({"x": 1}, {"x": 2}, {"x": 3})
    out = e.apply_step(rows, _step("normalize", {"column": "x", "method": "minmax", "as": "xn"})).unwrap()
    assert [r["xn"] for r in out] == [0.0, 0.5, 1.0]


def test_normalize_zscore_sample_std():
    rows = _rows({"x": 1}, {"x": 2}, {"x": 3})
    out = e.apply_step(rows, _step("normalize", column="x", method="zscore")).unwrap()
    assert [r["x"] for r in out] == [-1.0, 0.0, 1.0]


def test_normalize_constant_column_is_zero():
    rows = _rows({"x": 5}, {"x": 5})
    assert [r["x"] for r in e.apply_step(rows, _step("normalize", column="x", method="minmax")).unwrap()] == [0.0, 0.0]
    assert [r["x"] for r in e.apply_step(rows, _step("normalize", column="x", method="zscore")).unwrap()] == [0.0, 0.0]


# ── coerceType ────────────────────────────────────────────────────────────────
def test_coerce_types():
    rows = _rows({"x": "3"}, {"x": "4.5"}, {"x": "true"})
    assert e.apply_step(rows, _step("coerceType", column="x", to="integer", errors="coerce")).unwrap() == [{"x": 3}, {"x": None}, {"x": None}]
    assert e.apply_step(rows, _step("coerceType", column="x", to="number")).unwrap() == [{"x": 3.0}, {"x": 4.5}, {"x": None}]
    assert e.apply_step([{"x": 1}], _step("coerceType", column="x", to="string")).unwrap() == [{"x": "1"}]
    assert e.apply_step([{"x": "yes"}], _step("coerceType", column="x", to="boolean")).unwrap() == [{"x": True}]


def test_coerce_raise_policy_fails_step():
    res = e.apply_step(_rows({"x": "abc"}), _step("coerceType", column="x", to="integer", errors="raise"))
    assert res.is_err


def test_coerce_leading_zero_string_to_int_loses_zero_only_when_explicit():
    # raw text "007" stays a string until an EXPLICIT coerceType turns it into 7
    rows = _rows({"id": "007"})
    assert e.apply_step(rows, _step("coerceType", column="id", to="string")).unwrap() == [{"id": "007"}]
    assert e.apply_step(rows, _step("coerceType", column="id", to="integer")).unwrap() == [{"id": 7}]


# ── step / pipeline validation ────────────────────────────────────────────────
def test_step_from_dict_rejects_unknown_kind():
    assert e.step_from_dict({"kind": "bogus", "params": {}}).is_err


def test_step_from_dict_rejects_missing_params():
    assert e.step_from_dict({"kind": "filter", "params": {"column": "x"}}).is_err  # no op
    assert e.step_from_dict({"kind": "map", "params": {"column": "z"}}).is_err  # no expr


def test_step_from_dict_rejects_bad_enums():
    assert e.step_from_dict({"kind": "filter", "params": {"column": "x", "op": "bogus"}}).is_err
    assert e.step_from_dict({"kind": "join", "params": {"right": [], "on": "id", "how": "bogus"}}).is_err
    assert e.step_from_dict({"kind": "impute", "params": {"column": "x", "strategy": "bogus"}}).is_err
    assert e.step_from_dict({"kind": "normalize", "params": {"column": "x", "method": "bogus"}}).is_err
    assert e.step_from_dict({"kind": "coerceType", "params": {"column": "x", "to": "bogus"}}).is_err


def test_step_roundtrip_serializable():
    s = _step("filter", column="x", op="gt", value=1)
    s2 = e.step_from_dict(s.to_dict()).unwrap()
    assert s2 == s


def test_pipeline_from_dict_reports_index():
    res = e.pipeline_from_dict([{"kind": "filter", "params": {"column": "x", "op": "gt", "value": 1}}, {"kind": "bogus", "params": {}}])
    assert res.is_err and "step[1]" in res.error.message


def test_pipeline_from_dict_rejects_non_list():
    assert e.pipeline_from_dict({"kind": "filter"}).is_err


# ── run_pipeline + trace ──────────────────────────────────────────────────────
def test_run_pipeline_trace_rows_and_ms():
    rows = _rows({"x": 1}, {"x": 2}, {"x": 3})
    steps = [_step("filter", column="x", op="gt", value=1), _step("map", column="y", expr="x * 10")]
    out = e.run_pipeline(rows, steps)
    assert out.ok and out.error is None
    assert [t.kind for t in out.trace] == ["filter", "map"]
    assert out.trace[0].rows_in == 3 and out.trace[0].rows_out == 2
    assert out.trace[1].rows_in == 2 and out.trace[1].rows_out == 2
    assert all(t.ms >= 0 for t in out.trace)
    assert out.rows == [{"x": 2, "y": 20}, {"x": 3, "y": 30}]


def test_run_pipeline_stops_on_error_with_honest_trace():
    rows = _rows({"x": 1})
    steps = [_step("map", column="y", expr="x + 1"), _step("map", column="z", expr="x / 0"), _step("map", column="w", expr="x")]
    out = e.run_pipeline(rows, steps)
    assert not out.ok and out.error is not None
    assert len(out.trace) == 2  # stopped at the failing step, third never ran
    assert out.trace[0].ok and not out.trace[1].ok
    assert out.trace[1].error is not None
    # prior step output is kept so the caller sees where it broke
    assert out.rows == [{"x": 1, "y": 2}]


def test_run_pipeline_empty_steps_is_identity():
    rows = _rows({"x": 1})
    out = e.run_pipeline(rows, [])
    assert out.ok and out.rows == rows and out.trace == ()


# ── replay (immutable prefix = undo) ──────────────────────────────────────────
def test_replay_reproduces_prefix_and_clamps():
    rows = _rows({"x": 1}, {"x": 2}, {"x": 3})
    steps = [_step("filter", column="x", op="gt", value=1), _step("map", column="y", expr="x * 10")]
    full = e.run_pipeline(rows, steps)
    assert e.replay(rows, steps, 1).rows == [{"x": 2}, {"x": 3}]
    assert e.replay(rows, steps, 2).rows == full.rows
    assert e.replay(rows, steps, 0).rows == rows  # undo all
    assert e.replay(rows, steps, 99).rows == full.rows  # clamp high
    assert e.replay(rows, steps, -5).rows == rows  # clamp low


def test_replay_never_mutates_original_rows():
    rows = _rows({"x": 1})
    steps = [_step("map", column="y", expr="x + 1")]
    e.replay(rows, steps, 1)
    assert rows == [{"x": 1}]


# ── code export ───────────────────────────────────────────────────────────────
def test_pandas_export_is_valid_python():
    steps = [
        _step("filter", column="x", op="gte", value=1),
        _step("map", column="z", expr="x * 2 + 1"),
        _step("coerceType", column="x", to="number"),
        _step("impute", column="x", strategy="mean"),
        _step("normalize", {"column": "x", "method": "minmax", "as": "xn"}),
        _step("groupBy", by=["g"], aggs=[{"column": "x", "op": "sum", "as": "sx"}]),
        _step("reduce", {"column": "x", "op": "mean", "as": "m"}),
    ]
    code = e.to_pandas_code(steps)
    compile(code, "<pandas-export>", "exec")  # syntax gate: no malformed f-string braces
    assert 'df["z"] =' in code
    assert ".groupby(" in code and ".agg({" in code


def test_pandas_export_complex_map_is_honest_placeholder():
    # min() executes but is not in the vectorized print whitelist → placeholder
    steps = [_step("map", column="z", expr="min(x, 2)")]
    code = e.to_pandas_code(steps)
    assert "TODO map" in code and "min(x, 2)" in code
    compile(code, "<pandas-export>", "exec")


def test_r_export_constructs():
    steps = [_step("filter", column="x", op="gt", value=1), _step("map", column="z", expr="x ** 2")]
    code = e.to_r_code(steps)
    assert "df <- df[df$x > 1, ]" in code
    assert "df$z <- (df$x ^ 2)" in code


def test_sql_export_is_cte_chain():
    steps = [_step("filter", column="x", op="gt", value=1), _step("map", column="z", expr="x + 1")]
    code = e.to_sql_code(steps)
    assert "WITH step_0 AS (" in code
    assert "step_1 AS (" in code
    assert code.rstrip().endswith("SELECT * FROM step_1;")
    assert 'WHERE "x" > 1' in code


def test_sql_pivot_and_melt_are_honest_placeholders():
    piv = e.to_sql_code([_step("pivot", index=["g"], column="k", values="v")])
    assert "PLACEHOLDER pivot" in piv
    melt = e.to_sql_code([_step("melt", id_vars=["id"], value_vars=["a", "b"])])
    assert "PLACEHOLDER melt" in melt


def test_pandas_pivot_melt_are_real_dynamic_code():
    piv = e.to_pandas_code([_step("pivot", index=["g"], column="k", values="v", agg="sum")])
    assert "pivot_table(" in piv and "PLACEHOLDER" not in piv
    melt = e.to_pandas_code([_step("melt", id_vars=["id"], value_vars=["a", "b"])])
    assert ".melt(" in melt and "PLACEHOLDER" not in melt


def test_sql_filter_null_and_like():
    assert 'IS NULL' in e.to_sql_code([_step("filter", column="x", op="is_null")])
    assert "LIKE '%an%'" in e.to_sql_code([_step("filter", column="s", op="contains", value="an")])


def test_export_code_dialect_selection():
    steps = [_step("filter", column="x", op="gt", value=1)]
    out = e.export_code(steps, ["pandas", "sql"])
    assert set(out) == {"pandas", "sql"}
    assert e.export_code(steps, []) == {}


def test_export_empty_chain():
    assert "SELECT * FROM input_data;" in e.to_sql_code([])


# ── pipeline_artifact ─────────────────────────────────────────────────────────
def test_pipeline_artifact_shape_and_row_cap():
    rows = _rows(*[{"x": i} for i in range(10)])
    steps = [_step("map", column="y", expr="x + 1")]
    res = e.run_pipeline(rows, steps)
    art = e.pipeline_artifact(steps, res, row_cap=3)
    assert art["kind"] == "etl"
    assert art["steps"][0]["kind"] == "map"
    assert art["result"]["row_count"] == 10  # truthful total
    assert len(art["result"]["rows"]) == 3 and art["result"]["rows_truncated"] is True
    assert set(art["code"]) == {"pandas", "r", "sql"}


def test_pipeline_artifact_no_truncation_when_under_cap():
    res = e.run_pipeline(_rows({"x": 1}), [_step("map", column="y", expr="x")])
    art = e.pipeline_artifact([], res, row_cap=500)
    assert art["result"]["rows_truncated"] is False


# ── MCP tool ──────────────────────────────────────────────────────────────────
@pytest.fixture
async def ctx(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("polynoia.settings.settings.sandbox_root", tmp_path)
    c = ToolContext(conv_id="conv_test", agent_id="test-agent")
    await c.ensure_sandbox()
    yield c
    await c.sandbox.cleanup()


@pytest.mark.asyncio
async def test_tool_csv_preserves_leading_zero_until_explicit_coerce(ctx) -> None:
    (ctx.sandbox.root / "data.csv").write_text("id,x\n007,1\n008,2\n", encoding="utf-8")
    res = await TOOL_REGISTRY["run_etl"].execute(ctx, {
        "data_path": "data.csv",
        "steps": [{"kind": "filter", "params": {"column": "id", "op": "eq", "value": "007"}}],
    })
    assert res["kind"] == "etl" and res["result"]["ok"]
    # raw text preserved: filtering on the STRING "007" matches (not int 7)
    assert res["result"]["row_count"] == 1
    assert res["result"]["rows"][0]["id"] == "007"


@pytest.mark.asyncio
async def test_tool_inline_rows_with_export(ctx) -> None:
    res = await TOOL_REGISTRY["run_etl"].execute(ctx, {
        "rows": [{"x": 1}, {"x": 2}],
        "steps": [{"kind": "map", "params": {"column": "y", "expr": "x * 2"}}],
    })
    assert res["kind"] == "etl"
    assert res["result"]["rows"] == [{"x": 1, "y": 2}, {"x": 2, "y": 4}]
    assert "pandas" in res["code"] and "sql" in res["code"]


@pytest.mark.asyncio
async def test_tool_json_file(ctx) -> None:
    (ctx.sandbox.root / "data.json").write_text('[{"x": 3}]', encoding="utf-8")
    res = await TOOL_REGISTRY["run_etl"].execute(ctx, {
        "data_path": "data.json",
        "steps": [{"kind": "reduce", "params": {"column": "x", "op": "sum", "as": "s"}}],
    })
    assert res["result"]["rows"] == [{"s": 3.0}]


@pytest.mark.asyncio
async def test_tool_invalid_steps_is_error(ctx) -> None:
    res = await TOOL_REGISTRY["run_etl"].execute(ctx, {"rows": [{"x": 1}], "steps": [{"kind": "bogus", "params": {}}]})
    assert res["kind"] == "error"


@pytest.mark.asyncio
async def test_tool_missing_steps_is_error(ctx) -> None:
    res = await TOOL_REGISTRY["run_etl"].execute(ctx, {"rows": [{"x": 1}]})
    assert res["kind"] == "error"


@pytest.mark.asyncio
async def test_tool_requires_exactly_one_input(ctx) -> None:
    steps = [{"kind": "map", "params": {"column": "y", "expr": "x"}}]
    neither = await TOOL_REGISTRY["run_etl"].execute(ctx, {"steps": steps})
    both = await TOOL_REGISTRY["run_etl"].execute(ctx, {"steps": steps, "rows": [{"x": 1}], "data_path": "d.csv"})
    assert neither["kind"] == "error" and both["kind"] == "error"


@pytest.mark.asyncio
async def test_tool_row_cap_truncation_flag(ctx) -> None:
    res = await TOOL_REGISTRY["run_etl"].execute(ctx, {
        "rows": [{"x": i} for i in range(20)],
        "steps": [{"kind": "map", "params": {"column": "y", "expr": "x"}}],
        "row_cap": 5,
    })
    assert res["result"]["row_count"] == 20
    assert len(res["result"]["rows"]) == 5 and res["result"]["rows_truncated"] is True


@pytest.mark.asyncio
async def test_tool_export_skip(ctx) -> None:
    res = await TOOL_REGISTRY["run_etl"].execute(ctx, {
        "rows": [{"x": 1}],
        "steps": [{"kind": "map", "params": {"column": "y", "expr": "x"}}],
        "export": [],
    })
    assert res["code"] == {}


@pytest.mark.asyncio
async def test_tool_pipeline_failure_is_honest_not_crash(ctx) -> None:
    res = await TOOL_REGISTRY["run_etl"].execute(ctx, {
        "rows": [{"x": 1}],
        "steps": [{"kind": "map", "params": {"column": "y", "expr": "x / 0"}}],
    })
    assert res["kind"] == "etl"
    assert res["result"]["ok"] is False and res["result"]["error"] is not None


@pytest.mark.asyncio
async def test_tool_rejects_bad_extension(ctx) -> None:
    (ctx.sandbox.root / "data.txt").write_text("x", encoding="utf-8")
    res = await TOOL_REGISTRY["run_etl"].execute(ctx, {"data_path": "data.txt", "steps": []})
    assert res["kind"] == "error"


@pytest.mark.asyncio
async def test_tool_rejects_non_object_row(ctx) -> None:
    res = await TOOL_REGISTRY["run_etl"].execute(ctx, {"rows": [{"x": 1}, 5], "steps": []})
    assert res["kind"] == "error"


@pytest.mark.asyncio
async def test_tool_missing_file(ctx) -> None:
    res = await TOOL_REGISTRY["run_etl"].execute(ctx, {"data_path": "nope.csv", "steps": []})
    assert res["kind"] == "error"


@pytest.mark.asyncio
async def test_tool_map_cannot_escape_sandbox(ctx) -> None:
    res = await TOOL_REGISTRY["run_etl"].execute(ctx, {
        "rows": [{"x": 1}],
        "steps": [{"kind": "map", "params": {"column": "y", "expr": "__import__('os').getcwd()"}}],
    })
    assert res["result"]["ok"] is False  # rejected by the restricted evaluator