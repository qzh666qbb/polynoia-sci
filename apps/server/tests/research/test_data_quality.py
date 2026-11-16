"""Data-quality engine (ErgalicsStudio P0-5) — GIGO defense pure surfaces.

Pins the load-bearing honest boundaries: lazy FULL collection (one bad row never
hides the rest), capped row_indices vs truthful row_count, dead-letter isolation
(error quarantines, warning does NOT), heuristic profiling, and Result-only at
the expectations parsing boundary.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from polynoia.domain.errors import ErrorCode, Severity
from polynoia.mcp.tools import TOOL_REGISTRY, ToolContext
from polynoia.research.data_quality import (
    ROW_INDEX_CAP,
    ColumnExpectation,
    IssueBag,
    TableExpectations,
    ValidationIssue,
    array_of,
    chain,
    evaluate_quality,
    expectations_from_dict,
    object_schema,
    pattern,
    profile,
    required,
    split_rows,
    type_of,
    union,
)


# ── evaluate_quality: lazy full collection + capped indices ───────────────────
def test_collects_every_bad_row_not_just_the_first() -> None:
    exp = TableExpectations((ColumnExpectation("x", required=True),))
    rows = [{"x": 1}, {"x": None}, {"x": 2}, {"x": None}, {"x": None}]
    report = evaluate_quality(rows, exp)
    assert report.row_count == 5
    assert report.error_row_count == 3
    null_issue = next(i for i in report.issues if i.code == "null_value")
    assert null_issue.row_count == 3
    assert null_issue.row_indices == (1, 3, 4)
    assert report.ok is False


def test_row_indices_capped_but_row_count_truthful() -> None:
    exp = TableExpectations((ColumnExpectation("x", required=True),))
    rows = [{"x": None} for _ in range(120)]
    report = evaluate_quality(rows, exp)
    issue = report.issues[0]
    assert len(issue.row_indices) == ROW_INDEX_CAP == 50
    assert issue.row_count == 120
    assert issue.to_dict()["row_indices_capped"] is True
    assert report.error_row_count == 120


def test_works_on_a_lazy_generator() -> None:
    exp = TableExpectations((ColumnExpectation("x", kind="integer"),))
    report = evaluate_quality(({"x": v} for v in [1, "bad", 3, "bad"]), exp)
    assert report.row_count == 4
    mismatch = next(i for i in report.issues if i.code == "type_mismatch")
    assert mismatch.row_count == 2
    assert mismatch.row_indices == (1, 3)


def test_warning_severity_does_not_fail_report() -> None:
    exp = TableExpectations((ColumnExpectation("x", maximum=10, severity=Severity.WARNING),))
    report = evaluate_quality([{"x": 99}], exp)
    assert report.issues[0].severity is Severity.WARNING
    assert report.error_row_count == 0
    assert report.ok is True


def test_range_allowed_and_pattern_rules() -> None:
    exp = TableExpectations((
        ColumnExpectation("score", minimum=0, maximum=1),
        ColumnExpectation("group", allowed=("a", "b")),
        ColumnExpectation("code", pattern=r"^[A-Z]{2}$"),
    ))
    rows = [{"score": 1.5, "group": "c", "code": "xyz"}]
    codes = {i.code for i in evaluate_quality(rows, exp).issues}
    assert {"above_maximum", "not_allowed", "pattern_mismatch"} <= codes


def test_unique_column_and_composite_key_duplicates() -> None:
    exp = TableExpectations(
        (ColumnExpectation("id", unique=True),),
        unique_keys=(("a", "b"),),
    )
    rows = [
        {"id": 1, "a": "p", "b": "q"},
        {"id": 1, "a": "p", "b": "q"},  # dup id AND dup composite
        {"id": 2, "a": "p", "b": "q"},  # dup composite only
    ]
    report = evaluate_quality(rows, exp)
    dup_val = next(i for i in report.issues if i.code == "duplicate_value")
    dup_key = next(i for i in report.issues if i.code == "duplicate_key")
    assert dup_val.row_indices == (1,)
    assert dup_key.row_indices == (1, 2)
    assert dup_key.column is None


# ── split_rows: dead-letter isolation ─────────────────────────────────────────
def test_error_row_quarantined_warning_row_accepted() -> None:
    exp = TableExpectations((
        ColumnExpectation("x", required=True),
        ColumnExpectation("y", maximum=10, severity=Severity.WARNING),
    ))
    rows = [
        {"x": 1, "y": 5},     # good
        {"x": None, "y": 5},  # error → rejected
        {"x": 3, "y": 99},    # warning only → accepted
    ]
    split = split_rows(rows, exp)
    assert split.accepted_count == 2
    assert split.rejected_count == 1
    assert split.rejected[0].index == 1
    assert split.accepted[1]["y"] == 99  # warning row kept, not quarantined


def test_good_rows_not_blocked_by_bad_rows() -> None:
    exp = TableExpectations((ColumnExpectation("x", kind="integer"),))
    rows = [{"x": i} if i % 2 == 0 else {"x": "bad"} for i in range(10)]
    split = split_rows(rows, exp)
    assert split.accepted_count == 5
    assert split.rejected_count == 5
    assert all(r["x"] % 2 == 0 for r in split.accepted)


# ── profile: single-pass + IQR + inferred schema ──────────────────────────────
def test_profile_counts_kind_and_nulls() -> None:
    rows = [{"a": 1, "b": "x"}, {"a": 2, "b": None}, {"a": 3, "b": "y"}]
    prof = profile(rows)
    assert prof.row_count == 3
    a = next(c for c in prof.columns if c.column == "a")
    b = next(c for c in prof.columns if c.column == "b")
    assert a.inferred_kind == "integer"
    assert a.null_count == 0
    assert a.minimum == 1 and a.maximum == 3 and a.mean == 2
    assert b.inferred_kind == "string"
    assert b.null_count == 1 and b.nullable is True
    assert b.distinct_count == 2


def test_profile_iqr_outlier_is_heuristic_candidate() -> None:
    rows = [{"v": v} for v in [1, 2, 3, 4, 5, 6, 7, 8, 9, 100]]
    col = profile(rows).columns[0]
    assert col.iqr_outlier_count == 1
    assert col.iqr_outlier_indices == (9,)
    assert col.to_dict()["iqr_outliers_heuristic"] is True


def test_profile_small_column_skips_iqr() -> None:
    col = profile([{"v": 1}, {"v": 100}]).columns[0]
    assert col.iqr_outlier_count == 0  # <4 values: not enough spread to judge


# ── expectations_from_dict: Result at the boundary ────────────────────────────
def test_expectations_parse_ok() -> None:
    res = expectations_from_dict({
        "columns": [{"column": "x", "kind": "number", "required": True, "minimum": 0}],
        "unique_keys": [["a", "b"]],
    })
    assert res.is_ok
    exp = res.unwrap()
    assert exp.columns[0].kind == "number"
    assert exp.unique_keys == (("a", "b"),)


@pytest.mark.parametrize("bad", [
    [],                                            # not an object
    {"columns": "nope"},                           # columns not a list
    {"columns": [{"column": ""}]},                 # empty column name
    {"columns": [{"column": "x", "kind": "float"}]},  # unknown kind
    {"columns": [{"column": "x", "pattern": "("}]},   # invalid regex
    {"columns": [{"column": "x", "minimum": "lo"}]},  # non-numeric bound
    {"unique_keys": [[]]},                         # empty composite key
])
def test_expectations_parse_err_is_value_not_exception(bad) -> None:
    res = expectations_from_dict(bad)
    assert res.is_err
    assert res.error.code is ErrorCode.EINVALID


# ── validation combinators + IssueBag path prefix ─────────────────────────────
def test_object_schema_required_key_and_nested_path() -> None:
    v = object_schema({"name": chain(required(), type_of("string"))}, required_keys=["name"])
    assert v({"name": "ok"}, "") == []
    missing = v({}, "")
    assert missing[0].code == "missing_key" and missing[0].path == "name"
    null = v({"name": None}, "")
    assert null[0].code == "null_value" and null[0].path == "name"


def test_array_of_indexes_paths() -> None:
    issues = array_of(type_of("integer"))([1, "x", 3], "items")
    assert len(issues) == 1
    assert issues[0].path == "items[1]"


def test_union_passes_if_any_branch_passes() -> None:
    v = union(type_of("string"), type_of("integer"))
    assert v("x", "") == []
    assert v(3, "") == []
    assert len(v(3.5, "")) == 2  # both branches fail → report both


def test_chain_collects_all_issues() -> None:
    issues = chain(pattern("^a"), pattern("z$"))("b", "code")
    assert len(issues) == 2
    assert all(i.path == "code" for i in issues)


def test_issue_bag_merge_prefixes_paths() -> None:
    child = IssueBag([ValidationIssue("name", "null_value", "required"), ValidationIssue("[0]", "type_mismatch", "bad")])
    parent = IssueBag()
    parent.merge(child, "user")
    assert [i.path for i in parent.issues] == ["user.name", "user[0]"]
    assert parent.ok is False


def test_issue_bag_merge_root_path() -> None:
    parent = IssueBag()
    parent.merge(IssueBag([ValidationIssue("", "type_mismatch", "expected object")]), "user")
    assert parent.issues[0].path == "user"


# ── check_data_quality tool endpoint (read-only, rides every builder tier) ────
@pytest.fixture
async def ctx(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("polynoia.settings.settings.sandbox_root", tmp_path)
    c = ToolContext(conv_id="conv_test", agent_id="test-agent")
    await c.ensure_sandbox()
    yield c
    await c.sandbox.cleanup()


@pytest.mark.asyncio
async def test_tool_csv_dead_letter_split(ctx) -> None:
    (ctx.sandbox.root / "data.csv").write_text("x,y\n1,5\n,5\n3,99\n", encoding="utf-8")
    res = await TOOL_REGISTRY["check_data_quality"].execute(ctx, {
        "data_path": "data.csv",
        "expectations": {
            "columns": [
                {"column": "x", "required": True},
                {"column": "y", "maximum": 10, "severity": "warning"},
            ]
        },
    })
    assert res["kind"] == "data_quality"
    assert res["row_count"] == 3
    assert res["ok"] is False
    assert res["split"]["rejected_count"] == 1   # the null-x error row
    assert res["split"]["accepted_count"] == 2   # good row + warning-only row kept
    assert res["split"]["rejected_sample"][0]["index"] == 1


@pytest.mark.asyncio
async def test_tool_profile_only_without_expectations(ctx) -> None:
    res = await TOOL_REGISTRY["check_data_quality"].execute(ctx, {
        "rows": [{"a": 1}, {"a": None}, {"a": 3}],
    })
    assert res["kind"] == "data_quality"
    assert res["ok"] is True
    assert res["quality"]["issues"] == []
    assert res["split"]["accepted_count"] == 3
    col = res["profile"]["columns"][0]
    assert col["inferred_kind"] == "integer"
    assert col["null_count"] == 1


@pytest.mark.asyncio
async def test_tool_csv_string_column_preserves_leading_zeros(ctx) -> None:
    (ctx.sandbox.root / "ids.csv").write_text("id,score\n01234,0.5\n007,1.5\n", encoding="utf-8")
    res = await TOOL_REGISTRY["check_data_quality"].execute(ctx, {
        "data_path": "ids.csv",
        "expectations": {"columns": [
            {"column": "id", "kind": "string"},
            {"column": "score", "kind": "number"},
        ]},
    })
    assert res["ok"] is True  # id stayed text "01234"; score coerced to float
    assert res["quality"]["issues"] == []


@pytest.mark.asyncio
async def test_tool_invalid_expectations_surface_result_err(ctx) -> None:
    res = await TOOL_REGISTRY["check_data_quality"].execute(ctx, {
        "rows": [{"a": 1}],
        "expectations": {"columns": [{"column": "a", "kind": "float"}]},
    })
    assert res["kind"] == "error"
    assert res["code"] == ErrorCode.EINVALID.value


@pytest.mark.asyncio
async def test_tool_error_paths(ctx) -> None:
    tool = TOOL_REGISTRY["check_data_quality"]
    assert (await tool.execute(ctx, {}))["kind"] == "error"          # neither source
    assert (await tool.execute(ctx, {"rows": [], "data_path": "x.csv"}))["kind"] == "error"  # both
    assert (await tool.execute(ctx, {"rows": "nope"}))["kind"] == "error"   # not a list
    assert (await tool.execute(ctx, {"rows": [1, 2]}))["kind"] == "error"   # row not object
    assert (await tool.execute(ctx, {"data_path": "missing.csv"}))["kind"] == "error"
    (ctx.sandbox.root / "bad.txt").write_text("x", encoding="utf-8")
    assert (await tool.execute(ctx, {"data_path": "bad.txt"}))["kind"] == "error"  # bad ext


def test_experiment_data_skill_calls_quality_endpoint() -> None:
    """P0-5 落点: the experiment-data skill must route 阶段1 数据体检 through the
    machine-checkable endpoint, carrying the honest boundaries (dead-letter only
    isolates errors, IQR outliers are heuristic candidates, never auto-delete)."""
    from polynoia import skills

    loaded = skills.read_skill_instructions("experiment-data")
    assert loaded is not None
    body = loaded["instructions"]
    assert "check_data_quality" in body
    assert "dead-letter" in body
    assert "启发式" in body          # IQR outliers are candidates, not verdicts
    assert "kind=string" in body     # leading-zero identifier preservation
    assert "不静默丢弃" in body       # rejected rows are ledgered, not dropped