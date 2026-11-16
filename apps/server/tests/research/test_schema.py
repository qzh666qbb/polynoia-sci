"""Schema inference + contract + drift (ErgalicsStudio P1-2) — pure surfaces.

Pins the load-bearing honest boundaries: 7-type heuristic inference (labelled
candidate, not ground truth), leading-zero identifiers preserved as text,
primary-key / functional-dependency / Pearson correlation CANDIDATES, the <=40
column FD bound, JSON Schema draft-07 projection, contract reuse of the P0-5
engine, and the 7 drift kinds graded info/warning/error. A scipy table value
pins the Pearson implementation.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from polynoia.domain.errors import Severity
from polynoia.mcp.tools import TOOL_REGISTRY, ToolContext
from polynoia.research import schema as sc
from polynoia.research.data_quality import TableExpectations


def _col(report: sc.SchemaReport, name: str) -> sc.ColumnSchema:
    return next(c for c in report.columns if c.name == name)


# ── 7-type inference ──────────────────────────────────────────────────────────
def test_infer_integer():
    r = sc.infer_schema([{"x": 1}, {"x": 2}, {"x": 3}])
    assert _col(r, "x").type == "integer"


def test_infer_number_from_floats():
    r = sc.infer_schema([{"x": 1.5}, {"x": 2.5}])
    assert _col(r, "x").type == "number"


def test_infer_number_from_int_float_mix():
    r = sc.infer_schema([{"x": 1}, {"x": 2.5}])
    assert _col(r, "x").type == "number"


def test_infer_boolean_native_and_text():
    assert _col(sc.infer_schema([{"x": True}, {"x": False}]), "x").type == "boolean"
    assert _col(sc.infer_schema([{"x": "true"}, {"x": "false"}]), "x").type == "boolean"


def test_infer_date():
    r = sc.infer_schema([{"d": "2024-01-01"}, {"d": "2024-02-01"}])
    assert _col(r, "d").type == "date"


def test_infer_datetime():
    r = sc.infer_schema([{"t": "2024-01-01T10:00:00Z"}, {"t": "2024-01-02 11:30:00"}])
    assert _col(r, "t").type == "datetime"


def test_infer_categorical_low_cardinality():
    rows = [{"c": v} for v in (["red", "green", "blue"] * 4)]
    col = _col(sc.infer_schema(rows), "c")
    assert col.type == "categorical"
    assert col.categories == ("blue", "green", "red")


def test_infer_string_high_cardinality():
    rows = [{"s": f"unique-text-{i}"} for i in range(20)]
    assert _col(sc.infer_schema(rows), "s").type == "string"


def test_infer_unknown_all_null():
    col = _col(sc.infer_schema([{"x": None}, {"x": None}]), "x")
    assert col.type == "unknown"
    assert col.nullable is True


def test_leading_zero_identifier_stays_string():
    # "007" must NOT collapse to integer 7 — codes/identifiers are preserved.
    col = _col(sc.infer_schema([{"id": "007"}, {"id": "008"}, {"id": "009"}]), "id")
    assert col.type == "string"
    assert col.fingerprint == "integer"


def test_mixed_types_fall_back_to_string():
    col = _col(sc.infer_schema([{"x": 1}, {"x": "abc"}]), "x")
    assert col.type == "string"


def test_type_is_labelled_heuristic():
    d = _col(sc.infer_schema([{"x": 1}]), "x").to_dict()
    assert d["type_heuristic"] is True
    assert d["pk_candidate_heuristic"] is True


# ── regex fingerprints ────────────────────────────────────────────────────────
def test_fingerprint_email():
    rows = [{"e": f"user{i}@example.com"} for i in range(6)]
    col = _col(sc.infer_schema(rows), "e")
    assert col.fingerprint == "email"
    assert col.fingerprint_coverage == 1.0


def test_fingerprint_uuid():
    rows = [{"u": f"123e4567-e89b-12d3-a456-42661417400{i}"} for i in range(6)]
    assert _col(sc.infer_schema(rows), "u").fingerprint == "uuid"


def test_fingerprint_url():
    rows = [{"u": f"https://example.org/{i}"} for i in range(6)]
    assert _col(sc.infer_schema(rows), "u").fingerprint == "url"


# ── primary-key candidates ────────────────────────────────────────────────────
def test_pk_candidate_unique_no_null():
    r = sc.infer_schema([{"id": 1, "v": "a"}, {"id": 2, "v": "a"}])
    assert _col(r, "id").pk_candidate is True
    assert _col(r, "v").pk_candidate is False
    assert r.primary_key_candidates == ("id",)


def test_pk_not_candidate_when_null_or_duplicate():
    r = sc.infer_schema([{"id": 1}, {"id": 1}, {"id": None}])
    assert _col(r, "id").pk_candidate is False
    assert r.primary_key_candidates == ()


# ── functional dependencies (heuristic, bounded) ──────────────────────────────
def test_fd_one_direction_holds():
    # a->b holds (1->x, 2->x); b->a does NOT (x->{1,2}).
    r = sc.infer_schema([{"a": 1, "b": "x"}, {"a": 2, "b": "x"}])
    pairs = {(f.determinant, f.dependent) for f in r.functional_dependencies}
    assert ("a", "b") in pairs
    assert ("b", "a") not in pairs
    assert all(f.heuristic for f in r.functional_dependencies)


def test_fd_skipped_above_40_columns():
    row = {f"c{i}": i for i in range(41)}
    r = sc.infer_schema([row, row])
    assert r.fd_search_skipped is True
    assert r.functional_dependencies == ()


def test_fd_attempted_at_40_columns():
    row = {f"c{i}": i for i in range(40)}
    r = sc.infer_schema([row, row])
    assert r.fd_search_skipped is False


# ── correlations (Pearson pinned to a scipy table value) ──────────────────────
def test_pearson_pinned_table_value():
    # scipy.stats.pearsonr([1,2,3,4,5],[2,4,5,4,5]) = 0.7745966692414834
    rows = [{"x": x, "y": y} for x, y in zip([1, 2, 3, 4, 5], [2, 4, 5, 4, 5], strict=True)]
    r = sc.infer_schema(rows)
    assert len(r.correlations) == 1
    c = r.correlations[0]
    assert math.isclose(c.pearson_r, 0.7745966692414834, rel_tol=1e-9)
    assert c.n == 5
    assert c.candidate is True


def test_pearson_perfect_correlation():
    rows = [{"x": i, "y": 2 * i + 1} for i in range(5)]
    c = sc.infer_schema(rows).correlations[0]
    assert math.isclose(c.pearson_r, 1.0, abs_tol=1e-12)


def test_weak_correlation_not_reported():
    rows = [{"x": x, "y": y} for x, y in zip([1, 2, 3, 4, 5], [2, 4, 5, 4, 5], strict=True)]
    # threshold 0.9 excludes r=0.7746
    r = sc.infer_schema(rows, corr_threshold=0.9)
    assert r.correlations == ()


def test_zero_variance_no_correlation():
    rows = [{"x": i, "y": 7} for i in range(5)]
    assert sc.infer_schema(rows).correlations == ()


# ── JSON Schema draft-07 ──────────────────────────────────────────────────────
def test_json_schema_draft07_shape():
    r = sc.infer_schema([{"id": 1, "name": "a"}, {"id": 2, "name": "b"}])
    js = sc.to_json_schema(r, title="T")
    assert js["$schema"] == "http://json-schema.org/draft-07/schema#"
    assert js["type"] == "object"
    assert js["title"] == "T"
    assert js["additionalProperties"] is False
    assert set(js["required"]) == {"id", "name"}
    assert js["properties"]["id"]["type"] == "integer"


def test_json_schema_nullable_type_array():
    r = sc.infer_schema([{"x": 1}, {"x": None}])
    js = sc.to_json_schema(r)
    assert js["properties"]["x"]["type"] == ["integer", "null"]
    assert "required" not in js   # the only column is nullable


def test_json_schema_categorical_enum_and_date_format():
    rows = [{"c": v, "d": "2024-01-01"} for v in (["red", "green"] * 3)]
    js = sc.to_json_schema(sc.infer_schema(rows))
    assert js["properties"]["c"]["enum"] == ["green", "red"]
    assert js["properties"]["d"]["format"] == "date"


def test_json_schema_numeric_bounds():
    r = sc.infer_schema([{"x": 0}, {"x": 10}])
    prop = sc.to_json_schema(r)["properties"]["x"]
    assert prop["minimum"] == 0
    assert prop["maximum"] == 10


# ── contract reuse of the P0-5 engine ─────────────────────────────────────────
def test_suggest_contract_is_table_expectations():
    r = sc.infer_schema([{"id": 1, "v": 2.5}, {"id": 2, "v": 3.5}])
    contract = sc.suggest_contract(r)
    assert isinstance(contract, TableExpectations)
    by_name = {c.column: c for c in contract.columns}
    assert by_name["id"].kind == "integer"
    assert by_name["id"].unique is True       # pk candidate -> unique
    assert by_name["id"].required is True     # non-nullable -> required
    assert by_name["v"].kind == "number"
    # an inferred contract ADVISES (warning) until a human confirms it
    assert all(c.severity == Severity.WARNING for c in contract.columns)


def test_validate_against_schema_collects_issues():
    r = sc.infer_schema([{"x": 1}, {"x": 2}, {"x": 3}])
    report = sc.validate_against_schema([{"x": 4}, {"x": "bad"}], r)
    assert report.row_count == 2
    assert any(i.column == "x" for i in report.issues)
    # warning-grade inferred contract does not hard-fail
    assert report.ok is True


# ── 7 drift kinds + grading ───────────────────────────────────────────────────
def test_drift_column_added_info():
    old = sc.infer_schema([{"a": 1}])
    new = sc.infer_schema([{"a": 1, "b": 2}])
    d = sc.diff_schemas(old, new)
    added = [i for i in d.issues if i.kind == "column_added"]
    assert len(added) == 1 and added[0].severity == Severity.INFO


def test_drift_column_removed_warning():
    old = sc.infer_schema([{"a": 1, "b": 2}])
    new = sc.infer_schema([{"a": 1}])
    removed = [i for i in sc.diff_schemas(old, new).issues if i.kind == "column_removed"]
    assert len(removed) == 1 and removed[0].severity == Severity.WARNING


def test_drift_type_changed_error():
    old = sc.infer_schema([{"a": 1}, {"a": 2}])
    new = sc.infer_schema([{"a": "x"}, {"a": "y"}])
    d = sc.diff_schemas(old, new)
    tc = [i for i in d.issues if i.kind == "type_changed"]
    assert len(tc) == 1 and tc[0].severity == Severity.ERROR
    assert d.ok is False


def test_drift_nullability_both_directions():
    old = sc.infer_schema([{"a": 1}, {"a": 2}])
    new = sc.infer_schema([{"a": 1}, {"a": None}])
    became_nullable = [i for i in sc.diff_schemas(old, new).issues if i.kind == "nullability_changed"]
    assert became_nullable[0].severity == Severity.INFO
    became_required = [i for i in sc.diff_schemas(new, old).issues if i.kind == "nullability_changed"]
    assert became_required[0].severity == Severity.WARNING


def test_drift_categories_expanded_and_shrunk():
    old = sc.infer_schema([{"c": v} for v in (["red", "green"] * 3)])
    new = sc.infer_schema([{"c": v} for v in (["red", "green", "blue"] * 3)])
    exp = [i for i in sc.diff_schemas(old, new).issues if i.kind == "categories_expanded"]
    assert exp and exp[0].severity == Severity.WARNING
    shr = [i for i in sc.diff_schemas(new, old).issues if i.kind == "categories_shrunk"]
    assert shr and shr[0].severity == Severity.INFO


def test_drift_range_warning():
    old = sc.infer_schema([{"x": 0}, {"x": 10}])
    new = sc.infer_schema([{"x": 0}, {"x": 100}])
    rd = [i for i in sc.diff_schemas(old, new).issues if i.kind == "range_drift"]
    assert len(rd) == 1 and rd[0].severity == Severity.WARNING


def test_drift_identical_schemas_ok():
    r = sc.infer_schema([{"a": 1, "b": "x"}, {"a": 2, "b": "y"}])
    d = sc.diff_schemas(r, r)
    assert d.issues == ()
    assert d.ok is True


def test_drift_report_counts():
    old = sc.infer_schema([{"a": 1}])
    new = sc.infer_schema([{"a": "x", "b": 2}])
    d = sc.diff_schemas(old, new).to_dict()
    assert d["error_count"] == 1     # type change
    assert d["info_count"] == 1      # column added
    assert d["ok"] is False


# ── serialization round-trip ──────────────────────────────────────────────────
def test_schema_dict_roundtrip_no_drift():
    r = sc.infer_schema([{"id": 1, "c": "red", "x": 1.5}, {"id": 2, "c": "green", "x": 2.5}])
    restored = sc.SchemaReport.from_dict(r.to_dict())
    assert sc.diff_schemas(r, restored).issues == ()
    assert restored.row_count == r.row_count
    assert {c.name for c in restored.columns} == {c.name for c in r.columns}


def test_empty_rows_schema():
    r = sc.infer_schema([])
    assert r.row_count == 0
    assert r.columns == ()
    assert r.functional_dependencies == ()
    assert r.correlations == ()


# ── infer_schema MCP tool endpoint (read-only, rides every builder tier) ───────
@pytest.fixture
async def ctx(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("polynoia.settings.settings.sandbox_root", tmp_path)
    c = ToolContext(conv_id="conv_test", agent_id="test-agent")
    await c.ensure_sandbox()
    yield c
    await c.sandbox.cleanup()


@pytest.mark.asyncio
async def test_tool_csv_inference_preserves_leading_zero(ctx) -> None:
    (ctx.sandbox.root / "data.csv").write_text("id,x\n007,1.5\n008,2.5\n", encoding="utf-8")
    res = await TOOL_REGISTRY["infer_schema"].execute(ctx, {"data_path": "data.csv"})
    assert res["kind"] == "schema"
    assert res["row_count"] == 2
    cols = {c["name"]: c for c in res["schema"]["columns"]}
    # leading-zero identifier stays TEXT (not silently turned into an int)
    assert cols["id"]["type"] == "string"
    assert cols["id"]["fingerprint"] == "integer"
    assert cols["x"]["type"] == "number"
    # the three companion projections are present and shaped
    assert res["json_schema"]["type"] == "object"
    assert res["contract"]["columns"][0]["severity"] == "warning"


@pytest.mark.asyncio
async def test_tool_inline_rows(ctx) -> None:
    res = await TOOL_REGISTRY["infer_schema"].execute(
        ctx, {"rows": [{"a": 1, "b": "x"}, {"a": 2, "b": "y"}]}
    )
    assert res["kind"] == "schema"
    assert res["row_count"] == 2
    cols = {c["name"]: c for c in res["schema"]["columns"]}
    assert cols["a"]["type"] == "integer"
    assert cols["a"]["pk_candidate"] is True


@pytest.mark.asyncio
async def test_tool_json_file(ctx) -> None:
    (ctx.sandbox.root / "data.json").write_text(
        json.dumps([{"x": 1}, {"x": 2}]), encoding="utf-8"
    )
    res = await TOOL_REGISTRY["infer_schema"].execute(ctx, {"data_path": "data.json"})
    assert res["kind"] == "schema"
    assert {c["name"] for c in res["schema"]["columns"]} == {"x"}


@pytest.mark.asyncio
async def test_tool_drift_against_baseline(ctx) -> None:
    baseline = sc.infer_schema([{"a": 1}]).to_dict()
    (ctx.sandbox.root / "base.json").write_text(json.dumps(baseline), encoding="utf-8")
    res = await TOOL_REGISTRY["infer_schema"].execute(ctx, {
        "rows": [{"a": "text", "b": 2}],
        "baseline_schema_path": "base.json",
    })
    assert res["kind"] == "schema"
    assert "drift" in res
    assert res["drift"]["error_count"] == 1   # a: integer -> string
    assert res["drift"]["info_count"] == 1    # b added
    assert res["drift"]["ok"] is False


@pytest.mark.asyncio
async def test_tool_baseline_must_be_report_not_json_schema(ctx) -> None:
    # a JSON Schema projection has no top-level "columns" list -> rejected
    (ctx.sandbox.root / "js.json").write_text(
        json.dumps({"type": "object", "properties": {"a": {"type": "integer"}}}),
        encoding="utf-8",
    )
    res = await TOOL_REGISTRY["infer_schema"].execute(ctx, {
        "rows": [{"a": 1}],
        "baseline_schema_path": "js.json",
    })
    assert res["kind"] == "error"
    assert "schema report" in res["error"]


@pytest.mark.asyncio
async def test_tool_requires_exactly_one_input(ctx) -> None:
    neither = await TOOL_REGISTRY["infer_schema"].execute(ctx, {})
    assert neither["kind"] == "error"
    both = await TOOL_REGISTRY["infer_schema"].execute(
        ctx, {"data_path": "x.csv", "rows": [{"a": 1}]}
    )
    assert both["kind"] == "error"


@pytest.mark.asyncio
async def test_tool_rejects_bad_extension(ctx) -> None:
    (ctx.sandbox.root / "data.txt").write_text("a,b\n1,2\n", encoding="utf-8")
    res = await TOOL_REGISTRY["infer_schema"].execute(ctx, {"data_path": "data.txt"})
    assert res["kind"] == "error"
    assert ".csv or .json" in res["error"]


@pytest.mark.asyncio
async def test_tool_rejects_non_object_row(ctx) -> None:
    res = await TOOL_REGISTRY["infer_schema"].execute(ctx, {"rows": [{"a": 1}, 5]})
    assert res["kind"] == "error"
    assert "row[1]" in res["error"]


@pytest.mark.asyncio
async def test_tool_missing_file(ctx) -> None:
    res = await TOOL_REGISTRY["infer_schema"].execute(ctx, {"data_path": "nope.csv"})
    assert res["kind"] == "error"
    assert "not found" in res["error"]