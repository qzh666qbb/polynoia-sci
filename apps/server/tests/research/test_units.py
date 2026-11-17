"""Unit system + significant figures (ErgalicsStudio P1-4).

Pins the load-bearing honest boundaries: linear dimensional algebra over the 7
SI base exponents (mul/div/power only, NOT full quantity calculus); exact-symbol-
first then longest-first prefix resolution (cd = candela not centi-day, min =
minute not milli-inch); gram mass base so prefixes attach (kg = kilo+gram);
°C/°F are AFFINE — difference-only conversion (Δ°F = 5/9·ΔK, Δ°C = ΔK), absolute
offset conversion INTENTIONALLY refused (EUNSUPPORTED, never a fake number);
conversion factors are exact SI definitions / pinned constants (eV, cal, atm, Da)
not measured uncertainty; sigfigs decompose the WRITTEN string (integer trailing
zeros without a decimal point are NOT significant — a stated convention, never
invented precision). Numeric conversions pinned to hand-computed exact values.

Also pins the check_units tool surface, the P0-5 data-quality ``unit`` expectation
(a plain number is assumed the declared unit; a quantity string must parse AND be
dimensionally compatible), and the STEM skill wiring.
"""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from polynoia.domain.errors import ErrorCode, Severity
from polynoia.mcp.tools import TOOL_REGISTRY, ToolContext
from polynoia.research import units as un
from polynoia.research.data_quality import (
    ColumnExpectation,
    TableExpectations,
    evaluate_quality,
    expectations_from_dict,
    split_rows,
)


# ── parse_unit: SI base + derived dimension vectors ───────────────────────────
def test_parse_si_base_dimensions():
    assert un.parse_unit("m").unwrap().dim == (1, 0, 0, 0, 0, 0, 0)
    assert un.parse_unit("g").unwrap().dim == (0, 1, 0, 0, 0, 0, 0)
    assert un.parse_unit("s").unwrap().dim == (0, 0, 1, 0, 0, 0, 0)
    assert un.parse_unit("A").unwrap().dim == (0, 0, 0, 1, 0, 0, 0)
    assert un.parse_unit("K").unwrap().dim == (0, 0, 0, 0, 1, 0, 0)
    assert un.parse_unit("mol").unwrap().dim == (0, 0, 0, 0, 0, 1, 0)
    assert un.parse_unit("cd").unwrap().dim == (0, 0, 0, 0, 0, 0, 1)


def test_parse_derived_dimensions():
    assert un.parse_unit("N").unwrap().dim == (1, 1, -2, 0, 0, 0, 0)
    assert un.parse_unit("J").unwrap().dim == (2, 1, -2, 0, 0, 0, 0)
    assert un.parse_unit("W").unwrap().dim == (2, 1, -3, 0, 0, 0, 0)
    assert un.parse_unit("Pa").unwrap().dim == (-1, 1, -2, 0, 0, 0, 0)


def test_parse_compound_molar_entropy():
    # J/(mol·K) = m²·kg·s⁻²·K⁻¹·mol⁻¹ — molar entropy / heat capacity, NOT energy.
    u = un.parse_unit("J/(mol·K)").unwrap()
    assert u.dim == (2, 1, -2, 0, -1, -1, 0)
    assert u.symbol == "J/(mol·K)"


def test_parse_pressure_volume_is_energy():
    assert un.parse_unit("Pa·m^3").unwrap().dim == un.parse_unit("J").unwrap().dim


def test_parse_velocity():
    assert un.parse_unit("km/h").unwrap().dim == (1, 0, -1, 0, 0, 0, 0)
    assert un.parse_unit("m/s^2").unwrap().dim == (1, 0, -2, 0, 0, 0, 0)


def test_parse_dimensionless_one():
    u = un.parse_unit("1").unwrap()
    assert u.dim == (0, 0, 0, 0, 0, 0, 0)
    assert u.scale == 1.0


# ── prefix resolution: exact-symbol-first, then longest-first ─────────────────
def test_exact_symbol_beats_prefix_decomposition():
    # cd is candela (luminous), NOT centi-day (time); min is minute, NOT milli-inch.
    assert un.parse_unit("cd").unwrap().dim == (0, 0, 0, 0, 0, 0, 1)
    minute = un.parse_unit("min").unwrap()
    assert minute.dim == (0, 0, 1, 0, 0, 0, 0)
    assert minute.scale == 60.0


def test_gram_mass_base_prefixes_attach():
    assert un.parse_unit("kg").unwrap().scale == pytest.approx(1.0)      # kilo+gram
    assert un.parse_unit("mg").unwrap().scale == pytest.approx(1e-6)     # milli+gram (kg)
    assert un.parse_unit("g").unwrap().scale == pytest.approx(1e-3)
    assert un.parse_unit("km").unwrap().scale == pytest.approx(1000.0)
    assert un.parse_unit("cm").unwrap().scale == pytest.approx(0.01)


def test_micro_sign_and_greek_mu_alias():
    assert un.parse_unit("µm").unwrap().scale == pytest.approx(1e-6)  # U+00B5 micro sign
    assert un.parse_unit("μm").unwrap().scale == pytest.approx(1e-6)  # U+03BC greek mu


def test_superscript_normalization():
    assert un.parse_unit("m²").unwrap().dim == (2, 0, 0, 0, 0, 0, 0)
    assert un.parse_unit("m⁻²").unwrap().dim == (-2, 0, 0, 0, 0, 0, 0)
    assert un.parse_unit("s⁻¹").unwrap().dim == (0, 0, -1, 0, 0, 0, 0)
    assert un.parse_unit("m²").unwrap().dim == un.parse_unit("m^2").unwrap().dim


def test_longest_prefix_first():
    # da (deca, 1e1) must win over d (deci, 1e-1) when both could prefix a base.
    assert un.parse_unit("dam").unwrap().scale == pytest.approx(10.0)
    assert un.parse_unit("dm").unwrap().scale == pytest.approx(0.1)


# ── parse_unit: honest failure boundaries (Result, not exceptions) ────────────
def test_parse_invalid_expression_is_err():
    for bad in ("foo", "", "m +", "J/(mol·K", "*/m", "m^^2"):
        r = un.parse_unit(bad)
        assert r.is_err, bad
        assert r.error.code is ErrorCode.EINVALID, bad


def test_parse_exponent_guard():
    assert un.parse_unit("m^100").unwrap().dim == (100, 0, 0, 0, 0, 0, 0)
    assert un.parse_unit("m^-100").unwrap().dim == (-100, 0, 0, 0, 0, 0, 0)
    assert un.parse_unit("m^101").is_err          # abs > _MAX_EXPONENT
    assert un.parse_unit("m^-101").is_err
    assert un.parse_unit("m^1000").is_err


def test_prefix_on_affine_rejected():
    assert un.parse_unit("°C").unwrap().affine is True
    assert un.parse_unit("k°C").is_err            # a prefixed affine unit is meaningless


def test_parse_non_string_is_err():
    assert un.parse_unit(5).is_err  # type: ignore[arg-type]


# ── compatible / units_compatible ─────────────────────────────────────────────
def test_molar_entropy_not_energy():
    assert un.units_compatible("J/(mol·K)", "J").unwrap() is False


def test_molar_entropy_compat_pressure_volume_per_mole_kelvin():
    assert un.units_compatible("J/(mol·K)", "Pa·m^3/(mol·K)").unwrap() is True


def test_area_units_compat():
    assert un.units_compatible("Å²", "nm²").unwrap() is True


def test_molar_mass_not_single_particle_mass():
    # g/mol (mass/amount) vs Da (mass) are dimensionally DISTINCT — the numerical
    # equality is via Avogadro, not dimensional identity. Honest, not a bug.
    assert un.units_compatible("g/mol", "Da").unwrap() is False


def test_units_compatible_bad_expr_is_err():
    assert un.units_compatible("m", "foo").is_err
    assert un.units_compatible("foo", "m").is_err


def test_compatible_takes_unit_objects():
    a = un.parse_unit("km").unwrap()
    b = un.parse_unit("m").unwrap()
    assert un.compatible(a, b) is True
    assert un.compatible(a, un.parse_unit("s").unwrap()) is False


# ── convert: exact SI factors (pinned hand-computed values) ───────────────────
def _cv(value, a, b):
    return un.convert(value, un.parse_unit(a).unwrap(), un.parse_unit(b).unwrap())


def test_convert_km_to_m():
    assert _cv(1, "km", "m").unwrap() == pytest.approx(1000.0)
    assert _cv(5, "m", "km").unwrap() == pytest.approx(0.005)


def test_convert_ev_to_joule_exact():
    assert _cv(1, "eV", "J").unwrap() == pytest.approx(1.602176634e-19, rel=1e-12)


def test_convert_calorie_to_joule_exact():
    assert _cv(1, "cal", "J").unwrap() == pytest.approx(4.184, rel=1e-12)


def test_convert_atm_to_pascal_exact():
    assert _cv(1, "atm", "Pa").unwrap() == pytest.approx(101325.0, rel=1e-12)


def test_convert_dalton_to_kg_exact():
    assert _cv(1, "Da", "kg").unwrap() == pytest.approx(1.66053906660e-27, rel=1e-12)


def test_convert_square_angstrom_to_square_nm():
    assert _cv(1, "Å²", "nm²").unwrap() == pytest.approx(0.01, rel=1e-12)


def test_convert_kmh_to_ms():
    assert _cv(1, "km/h", "m/s").unwrap() == pytest.approx(1000.0 / 3600.0, rel=1e-12)


def test_convert_incompatible_is_einvalid():
    r = _cv(5, "J", "m")
    assert r.is_err and r.error.code is ErrorCode.EINVALID


def test_convert_absolute_celsius_refused_eunsupported():
    r = _cv(100, "°C", "K")
    assert r.is_err and r.error.code is ErrorCode.EUNSUPPORTED
    r2 = _cv(32, "°F", "K")
    assert r2.is_err and r2.error.code is ErrorCode.EUNSUPPORTED


def test_convert_non_number_value_is_einvalid():
    r = _cv("x", "m", "km")
    assert r.is_err and r.error.code is ErrorCode.EINVALID


def test_convert_overflow_is_eoverflow():
    r = _cv(1e308, "km", "m")          # 1e308 * 1000 → inf
    assert r.is_err and r.error.code is ErrorCode.EOVERFLOW


# ── convert_difference: affine offsets cancel (the honest temperature path) ───
def _cd(delta, a, b):
    return un.convert_difference(delta, un.parse_unit(a).unwrap(), un.parse_unit(b).unwrap())


def test_difference_fahrenheit_to_kelvin():
    assert _cd(1, "°F", "K").unwrap() == pytest.approx(5.0 / 9.0, rel=1e-12)
    assert _cd(9, "°F", "K").unwrap() == pytest.approx(5.0, rel=1e-12)


def test_difference_celsius_to_kelvin():
    assert _cd(1, "°C", "K").unwrap() == pytest.approx(1.0)
    assert _cd(-40, "°C", "K").unwrap() == pytest.approx(-40.0)


def test_difference_linear_same_as_convert():
    assert _cd(1, "km", "m").unwrap() == pytest.approx(1000.0)


def test_difference_incompatible_is_einvalid():
    r = _cd(1, "°C", "m")
    assert r.is_err and r.error.code is ErrorCode.EINVALID


# ── sigfigs: written-string decomposition (stated conventions) ────────────────
@pytest.mark.parametrize(("s", "n"), [
    ("0.00123", 3),
    ("1.2300", 5),
    ("100", 1),          # integer trailing zeros NOT significant (convention)
    ("100.", 3),         # decimal point makes them significant
    ("1.00e2", 3),       # scientific notation mantissa
    ("1002", 4),
    ("0", 1),            # all-zero → 1 (convention)
    ("0.0", 1),
    ("5.0", 2),
    (".5", 1),
    ("123000", 3),
    ("1.23e-4", 3),
    ("0.000", 1),
    ("123", 3),
])
def test_sigfigs_pinned(s, n):
    assert un.sigfigs(s).unwrap() == n


def test_sigfigs_non_numeric_is_err():
    assert un.sigfigs("abc").is_err
    assert un.sigfigs("").is_err
    assert un.sigfigs(123).is_err  # type: ignore[arg-type]


def test_sigfigs_never_rederives_from_float():
    # The written precision is preserved: "1.2300" keeps 5 even though float
    # 1.23 would render as 3 — sigfigs takes the STRING, not a float.
    assert un.sigfigs("1.2300").unwrap() == 5
    assert un.sigfigs("1.23").unwrap() == 3


# ── round_sigfigs / format_sigfigs ────────────────────────────────────────────
def test_round_sigfigs():
    assert un.round_sigfigs(123.456, 3) == pytest.approx(123.0)
    assert un.round_sigfigs(0.001234, 2) == pytest.approx(0.0012)
    assert un.round_sigfigs(0, 3) == 0.0


def test_format_sigfigs():
    assert un.format_sigfigs(123.456, 3) == "123"
    assert un.format_sigfigs(1.23, 5) == "1.23"


def test_round_format_reject_bad_n():
    for bad_n in (0, -1, True):
        with pytest.raises(ValueError):
            un.round_sigfigs(1.0, bad_n)
        with pytest.raises(ValueError):
            un.format_sigfigs(1.0, bad_n)


def test_round_format_reject_non_finite():
    with pytest.raises(ValueError):
        un.round_sigfigs(math.inf, 3)
    with pytest.raises(ValueError):
        un.format_sigfigs(math.nan, 3)


# ── parse_quantity / Quantity ─────────────────────────────────────────────────
def test_parse_quantity_value_sigfigs_unit():
    q = un.parse_quantity("1.2300 J/(mol·K)").unwrap()
    assert q.value == pytest.approx(1.23)
    assert q.sigfigs == 5
    assert q.unit is not None and q.unit.symbol == "J/(mol·K)"
    assert q.raw == "1.2300 J/(mol·K)"


def test_parse_quantity_bare_number_dimensionless():
    q = un.parse_quantity("42").unwrap()
    assert q.value == pytest.approx(42.0)
    assert q.unit is None


def test_parse_quantity_simple():
    q = un.parse_quantity("5 J").unwrap()
    assert q.value == pytest.approx(5.0)
    assert q.unit is not None and q.unit.dim == (2, 1, -2, 0, 0, 0, 0)


def test_parse_quantity_errors():
    assert un.parse_quantity("abc").is_err       # no leading number
    assert un.parse_quantity("").is_err
    assert un.parse_quantity("5 foo").is_err     # bad unit expression
    r = un.parse_quantity("1e999 J")             # value overflow
    assert r.is_err and r.error.code is ErrorCode.EOVERFLOW


def test_quantity_to_dict_shape():
    d = un.parse_quantity("5 J").unwrap().to_dict()
    assert d["value"] == pytest.approx(5.0)
    assert d["unit"]["symbol"] == "J"
    assert d["raw"] == "5 J"
    assert un.parse_quantity("42").unwrap().to_dict()["unit"] is None


def test_unit_to_dict_named_integral_exponents():
    d = un.parse_unit("J/(mol·K)").unwrap().to_dict()
    assert d["symbol"] == "J/(mol·K)"
    assert d["dimension"] == {"m": 2, "kg": 1, "s": -2, "A": 0, "K": -1, "mol": -1, "cd": 0}
    assert d["affine"] is False
    assert un.parse_unit("°C").unwrap().to_dict()["affine"] is True


# ── check_units tool surface (inline-only, read-only) ─────────────────────────
@pytest.fixture
async def ctx(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("polynoia.settings.settings.sandbox_root", tmp_path)
    c = ToolContext(conv_id="conv_test", agent_id="test-agent")
    await c.ensure_sandbox()
    yield c
    await c.sandbox.cleanup()


@pytest.mark.asyncio
async def test_tool_parse_expr(ctx):
    res = await TOOL_REGISTRY["check_units"].execute(ctx, {"expr": "J/(mol·K)"})
    assert res["kind"] == "unit_check"
    assert res["unit"]["symbol"] == "J/(mol·K)"
    assert res["label"] == un.UNITS_LABEL


@pytest.mark.asyncio
async def test_tool_compatible_with(ctx):
    res = await TOOL_REGISTRY["check_units"].execute(ctx, {
        "expr": "J/(mol·K)", "compatible_with": "J",
    })
    assert res["compatible"] is False
    assert res["compatible_with"]["symbol"] == "J"


@pytest.mark.asyncio
async def test_tool_conversion(ctx):
    res = await TOOL_REGISTRY["check_units"].execute(ctx, {
        "expr": "km", "value": 5, "to": "m",
    })
    assert res["conversion"]["ok"] is True
    assert res["conversion"]["result"] == pytest.approx(5000.0)
    assert res["conversion"]["difference"] is False


@pytest.mark.asyncio
async def test_tool_difference_conversion(ctx):
    res = await TOOL_REGISTRY["check_units"].execute(ctx, {
        "expr": "°F", "value": 9, "to": "K", "difference": True,
    })
    assert res["conversion"]["ok"] is True
    assert res["conversion"]["result"] == pytest.approx(5.0)
    assert res["conversion"]["difference"] is True


@pytest.mark.asyncio
async def test_tool_absolute_temperature_refused(ctx):
    res = await TOOL_REGISTRY["check_units"].execute(ctx, {
        "expr": "°C", "value": 100, "to": "K",
    })
    assert res["conversion"]["ok"] is False
    assert res["conversion"]["code"] == ErrorCode.EUNSUPPORTED.value


@pytest.mark.asyncio
async def test_tool_sigfigs(ctx):
    res = await TOOL_REGISTRY["check_units"].execute(ctx, {"sigfigs": "1.2300"})
    assert res["kind"] == "unit_check"
    assert res["sigfigs"] == {"input": "1.2300", "count": 5}
    assert "unit" not in res


@pytest.mark.asyncio
async def test_tool_expr_and_sigfigs_together(ctx):
    res = await TOOL_REGISTRY["check_units"].execute(ctx, {"expr": "m", "sigfigs": "100"})
    assert res["unit"]["symbol"] == "m"
    assert res["sigfigs"]["count"] == 1


@pytest.mark.asyncio
async def test_tool_error_paths(ctx):
    tool = TOOL_REGISTRY["check_units"]
    assert (await tool.execute(ctx, {}))["kind"] == "error"                  # neither
    assert (await tool.execute(ctx, {"compatible_with": "m"}))["kind"] == "error"
    assert (await tool.execute(ctx, {"expr": "foo"}))["kind"] == "error"     # bad expr
    assert (await tool.execute(ctx, {"expr": "m", "compatible_with": "foo"}))["kind"] == "error"
    assert (await tool.execute(ctx, {"expr": "m", "value": 5}))["kind"] == "error"   # no to
    assert (await tool.execute(ctx, {"expr": "m", "to": "km"}))["kind"] == "error"   # no value
    assert (await tool.execute(ctx, {"expr": "m", "value": 1, "to": "foo"}))["kind"] == "error"
    assert (await tool.execute(ctx, {"sigfigs": "abc"}))["kind"] == "error"


@pytest.mark.asyncio
async def test_tool_incompatible_conversion_reports_code(ctx):
    res = await TOOL_REGISTRY["check_units"].execute(ctx, {
        "expr": "J", "value": 5, "to": "m",
    })
    assert res["conversion"]["ok"] is False
    assert res["conversion"]["code"] == ErrorCode.EINVALID.value


# ── P0-5 data-quality ``unit`` expectation (reuses the same engine) ───────────
def test_expectations_build_accepts_valid_unit():
    r = expectations_from_dict({"columns": [{"column": "x", "unit": "J/(mol·K)"}]})
    assert r.is_ok
    assert r.unwrap().columns[0].unit == "J/(mol·K)"


def test_expectations_build_rejects_invalid_unit():
    for bad in ("foo", "", 5):
        r = expectations_from_dict({"columns": [{"column": "x", "unit": bad}]})
        assert r.is_err, bad
        assert r.error.code is ErrorCode.EINVALID, bad


def test_unit_expectation_plain_number_assumed_declared_unit():
    exp = TableExpectations((ColumnExpectation("x", unit="m"),))
    report = evaluate_quality([{"x": 5}, {"x": 1.5}], exp)
    assert report.ok is True
    assert report.issues == ()


def test_unit_expectation_bare_numeric_string_assumed_declared_unit():
    exp = TableExpectations((ColumnExpectation("x", unit="m"),))
    assert evaluate_quality([{"x": "5"}], exp).ok is True


def test_unit_expectation_compatible_quantity_string_accepted():
    exp = TableExpectations((ColumnExpectation("x", unit="m"),))
    report = evaluate_quality([{"x": "5 cm"}, {"x": "2 km"}], exp)
    assert report.ok is True
    assert report.issues == ()


def test_unit_expectation_incompatible_quantity_string_flagged():
    exp = TableExpectations((ColumnExpectation("x", unit="m"),))
    report = evaluate_quality([{"x": "5 J"}], exp)
    assert report.ok is False
    issue = next(i for i in report.issues if i.code == "unit_incompatible")
    assert issue.column == "x"
    assert issue.row_count == 1


def test_unit_expectation_unparseable_string_flagged():
    exp = TableExpectations((ColumnExpectation("x", unit="m"),))
    report = evaluate_quality([{"x": "abc"}], exp)
    assert any(i.code == "unit_unparseable" for i in report.issues)


def test_unit_expectation_non_quantity_value_flagged():
    exp = TableExpectations((ColumnExpectation("x", unit="m"),))
    report = evaluate_quality([{"x": True}], exp)   # bool is not a quantity
    assert any(i.code == "unit_unparseable" for i in report.issues)


def test_unit_expectation_same_dimension_accepted():
    exp = TableExpectations((ColumnExpectation("x", unit="J"),))
    assert evaluate_quality([{"x": "5 J"}, {"x": "2 N·m"}], exp).ok is True


def test_unit_expectation_error_severity_quarantines_row():
    exp = TableExpectations((ColumnExpectation("x", unit="m", severity=Severity.ERROR),))
    split = split_rows([{"x": "5 J"}, {"x": "5 cm"}], exp)
    assert split.rejected_count == 1
    assert split.accepted_count == 1
    assert split.rejected[0].index == 0


def test_unit_expectation_warning_severity_does_not_quarantine():
    exp = TableExpectations((ColumnExpectation("x", unit="m", severity=Severity.WARNING),))
    rows = [{"x": "5 J"}]
    report = evaluate_quality(rows, exp)
    assert report.ok is True                      # warning is advice, not a gate
    assert any(i.code == "unit_incompatible" for i in report.issues)
    split = split_rows(rows, exp)
    assert split.accepted_count == 1 and split.rejected_count == 0


# ── STEM skill wiring (P1-4 落点: analysis / writing skills call check_units) ──
def test_experiment_data_skill_calls_check_units():
    from polynoia import skills

    body = skills.read_skill_instructions("experiment-data")["instructions"]
    assert "check_units" in body
    assert "unit" in body                 # the P0-5 unit expectation is documented
    assert "EUNSUPPORTED" in body         # absolute °C/°F refusal is honest
    assert "差值" in body                 # difference-only temperature conversion


def test_data_analyst_skill_calls_check_units():
    from polynoia import skills

    body = skills.read_skill_instructions("data-analyst")["instructions"]
    assert "check_units" in body
    assert "dimensional" in body.lower()


def test_scientific_delivery_skill_calls_check_units():
    from polynoia import skills

    body = skills.read_skill_instructions("scientific-delivery")["instructions"]
    assert "check_units" in body


def test_chem_informatics_skill_calls_check_units():
    from polynoia import skills

    body = skills.read_skill_instructions("chem-informatics")["instructions"]
    assert "check_units" in body
    assert "g/mol" in body and "Da" in body   # the honest dimensional distinction


def test_stem_writing_profile_calls_check_units():
    from polynoia import skills

    stem = (skills.BUILTIN_SKILLS_DIR / "academic-writing" / "profiles" / "stem.md").read_text(
        encoding="utf-8"
    )
    assert "check_units" in stem
    assert "有效数字" in stem