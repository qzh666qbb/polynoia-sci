"""Publication figure templates + submission precheck (ErgalicsStudio P1-1).

Pins the load-bearing honest boundaries: the precheck is machine-decidable ONLY
over the metadata given (an absent field is ``*_unknown`` INFO, NEVER a fabricated
pass); ``ok`` means no ERROR-grade defect (warnings/info advise, never gate);
journal widths/thresholds are advisory starting points; the panel grid clamps to
20 (anti-malicious) and tags are escaped; ``draft_caption`` narrates ONLY the given
numbers (no LLM); the host matplotlib template exports TRUE VECTOR PDF with
embedded fonts (pdf.fonttype=42), not the Ergalics raster-in-PDF compromise; the
PNG header parse is pure/bounded and stops honestly on truncation.
"""

from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path

import pytest

from polynoia.domain.errors import Severity
from polynoia.mcp.tools import TOOL_REGISTRY, ToolContext
from polynoia.research import figure_check as fc


# ── PNG builder (real chunks + CRC) for the pure header parse + tool tests ──────
def _chunk(typ: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + typ + data + struct.pack(">I", zlib.crc32(typ + data) & 0xFFFFFFFF)


def _png(width: int, height: int, color_type: int = 2, dpi: int | None = None, *, unit: int = 1) -> bytes:
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    out = sig + _chunk(b"IHDR", ihdr)
    if dpi is not None:
        ppm = round(dpi / 0.0254)
        out += _chunk(b"pHYs", struct.pack(">IIB", ppm, ppm, unit))
    out += _chunk(b"IDAT", zlib.compress(b"\x00" * (width * height)))
    out += _chunk(b"IEND", b"")
    return out


def _codes(result: fc.FigureCheckResult) -> set[str]:
    return {i.code for i in result.issues}


def _issue(result: fc.FigureCheckResult, code: str) -> fc.FigureIssue:
    return next(i for i in result.issues if i.code == code)


# ── constants + small helpers ─────────────────────────────────────────────────
def test_okabe_ito_palette():
    assert len(fc.OKABE_ITO) == 8
    assert fc.OKABE_ITO[0] == "#E69F00"
    assert fc.OKABE_ITO[:7] == fc.CATEGORICAL_CYCLE  # black reserved for text/axes
    assert "#000000" not in fc.CATEGORICAL_CYCLE


def test_mm_to_inch():
    assert fc.mm_to_inch(25.4) == 1.0
    assert fc.mm_to_inch(88.9) == pytest.approx(3.5)


def test_journal_template_known_case_insensitive():
    r = fc.journal_template("IEEE")
    assert not r.is_err
    assert r.unwrap()["single_col_mm"] == 88.9
    assert r.unwrap()["double_col_mm"] == 181.9


def test_journal_template_unknown_errs():
    r = fc.journal_template("nope")
    assert r.is_err
    assert "unknown journal template" in r.error.message


def test_format_whitelist_partition():
    assert frozenset() == fc.VECTOR_FORMATS & fc.RASTER_FORMATS
    assert fc.FORMAT_WHITELIST == fc.VECTOR_FORMATS | fc.RASTER_FORMATS
    assert "pdf" in fc.VECTOR_FORMATS and "png" in fc.RASTER_FORMATS


def test_panel_labels_sequence():
    assert fc.panel_labels(3) == ("a", "b", "c")
    assert fc.panel_labels(1) == ("a",)


def test_panel_labels_clamped_to_20():
    assert len(fc.panel_labels(25)) == fc.MAX_PANELS == 20
    assert fc.panel_labels(20)[-1] == "t"


def test_panel_labels_nonpositive_empty():
    assert fc.panel_labels(0) == ()
    assert fc.panel_labels(-5) == ()


def test_compose_grid_near_square():
    assert fc.compose_grid(9) == (3, 3)
    assert fc.compose_grid(16) == (4, 4)
    assert fc.compose_grid(10) == (3, 4)
    assert fc.compose_grid(1) == (1, 1)
    assert fc.compose_grid(2) == (1, 2)


def test_compose_grid_clamped_and_zero():
    assert fc.compose_grid(25) == fc.compose_grid(20) == (4, 5)
    assert fc.compose_grid(0) == (0, 0)
    assert fc.compose_grid(-3) == (0, 0)


def test_escape_tag_all_entities():
    assert fc.escape_tag('<a & "b" \'c\'>') == "&lt;a &amp; &quot;b&quot; &apos;c&apos;&gt;"
    assert fc.escape_tag("plain") == "plain"


# ── png_metadata: pure, bounded, honest ───────────────────────────────────────
def test_png_metadata_size_color_dpi():
    m = fc.png_metadata(_png(640, 480, 2, 300))
    assert m["width_px"] == 640 and m["height_px"] == 480
    assert m["color_mode"] == "rgb"
    assert m["dpi"] == pytest.approx(300.0)


def test_png_metadata_grayscale_color_types():
    assert fc.png_metadata(_png(10, 10, 0))["color_mode"] == "grayscale"
    assert fc.png_metadata(_png(10, 10, 4))["color_mode"] == "grayscale"
    assert fc.png_metadata(_png(10, 10, 6))["color_mode"] == "rgb"
    assert fc.png_metadata(_png(10, 10, 3))["color_mode"] == "rgb"  # palette


def test_png_metadata_no_phys_no_dpi():
    m = fc.png_metadata(_png(10, 10, 2, None))
    assert "dpi" not in m  # absent stays absent, never fabricated
    assert m["width_px"] == 10


def test_png_metadata_non_metric_unit_no_dpi():
    m = fc.png_metadata(_png(10, 10, 2, 300, unit=0))
    assert "dpi" not in m  # unit 0 = aspect ratio only, not a real dpi


def test_png_metadata_not_png_empty():
    assert fc.png_metadata(b"hello world") == {}
    assert fc.png_metadata(b"") == {}


def test_png_metadata_signature_only_empty():
    assert fc.png_metadata(b"\x89PNG\r\n\x1a\n") == {}


def test_png_metadata_truncated_ihdr_stops():
    sig = b"\x89PNG\r\n\x1a\n"
    # claim a 13-byte IHDR but provide only 5 bytes -> truncated, stop honestly
    buf = sig + struct.pack(">I", 13) + b"IHDR" + b"\x00" * 5
    assert fc.png_metadata(buf) == {}


def test_png_metadata_stops_at_idat():
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">IIBBBBB", 20, 20, 8, 2, 0, 0, 0)
    ppm = round(300 / 0.0254)
    # pHYs placed AFTER IDAT must not be parsed (metadata precedes image data)
    buf = sig + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", b"x") + _chunk(b"pHYs", struct.pack(">IIB", ppm, ppm, 1))
    m = fc.png_metadata(buf)
    assert m["width_px"] == 20
    assert "dpi" not in m


def test_png_metadata_oversized_chunk_stops():
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">IIBBBBB", 30, 30, 8, 2, 0, 0, 0)
    # a chunk claiming >1MB length -> bounded scan stops, no load/guess
    buf = sig + _chunk(b"IHDR", ihdr) + struct.pack(">I", 2_000_000) + b"pHYs" + b"\x00" * 9
    m = fc.png_metadata(buf)
    assert m["width_px"] == 30
    assert "dpi" not in m


# ── check_figure: image group ─────────────────────────────────────────────────
def test_clean_vector_pdf_passes():
    meta = {
        "format": "pdf", "fonts_embedded": True, "width_mm": 89.0, "min_font_pt": 8.0,
        "color_mode": "rgb", "axis_labels_present": True, "units_present": True,
        "run_id": "R-1", "source_data": "d.csv", "script": "plot.py", "caption": "c",
    }
    r = fc.check_figure(meta)
    assert r.ok and r.error_count == 0 and r.warning_count == 0
    assert r.issues == ()
    assert r.template == "generic"


def test_empty_meta_honest_unknowns_ok():
    r = fc.check_figure({})
    assert r.ok  # no ERROR-grade defect
    assert r.error_count == 0
    assert r.unknown_count == 3
    assert {"format_unknown", "color_mode_unknown", "min_font_unknown"} <= _codes(r)
    # provenance gaps are warnings, caption gap is info — none fabricated as pass
    assert _issue(r, "run_id_missing").severity == Severity.WARNING
    assert _issue(r, "caption_missing").severity == Severity.INFO


def test_format_not_accepted_error():
    r = fc.check_figure({"format": "bmp"})
    assert not r.ok
    assert _issue(r, "format_not_accepted").severity == Severity.ERROR


def test_format_unknown_info():
    r = fc.check_figure({"run_id": "R"})
    assert _issue(r, "format_unknown").severity == Severity.INFO
    assert r.ok


def test_raster_dpi_below_minimum_error():
    r = fc.check_figure({"format": "png", "dpi": 72})
    assert not r.ok
    assert _issue(r, "dpi_below_minimum").severity == Severity.ERROR


def test_raster_dpi_unknown_info():
    r = fc.check_figure({"format": "png"})
    assert _issue(r, "dpi_unknown").severity == Severity.INFO
    assert r.ok  # unknown is not a defect


def test_line_art_uses_higher_dpi_floor():
    # 400 dpi passes halftone (300) but fails line art (600)
    half = fc.check_figure({"format": "png", "dpi": 400, "art_kind": "halftone"})
    line = fc.check_figure({"format": "png", "dpi": 400, "art_kind": "line"})
    assert "dpi_below_minimum" not in _codes(half)
    assert _issue(line, "dpi_below_minimum").severity == Severity.ERROR


def test_raster_dpi_at_floor_passes():
    r = fc.check_figure({"format": "png", "dpi": 300})
    assert "dpi_below_minimum" not in _codes(r)


def test_pdf_is_raster_warning():
    r = fc.check_figure({"format": "pdf", "pdf_is_raster": True, "fonts_embedded": True})
    assert _issue(r, "pdf_is_raster").severity == Severity.WARNING
    assert r.ok  # warning, not error


def test_color_mode_mismatch_warning():
    r = fc.check_figure({"format": "pdf", "color_mode": "cmyk"}, template="ieee")
    assert _issue(r, "color_mode_mismatch").severity == Severity.WARNING


def test_color_mode_match_no_issue():
    r = fc.check_figure({"format": "pdf", "color_mode": "RGB"}, template="ieee")
    assert "color_mode_mismatch" not in _codes(r)


def test_width_off_column_warning():
    r = fc.check_figure({"format": "pdf", "width_mm": 120.0})
    assert _issue(r, "width_off_column").severity == Severity.WARNING


def test_width_within_column_tolerance_passes():
    for w in (89.0, 183.0, 90.5, 181.5):
        r = fc.check_figure({"format": "pdf", "width_mm": w})
        assert "width_off_column" not in _codes(r), w


# ── check_figure: annotation group ────────────────────────────────────────────
def test_too_many_panels_error():
    r = fc.check_figure({"panel_count": 25})
    assert not r.ok
    assert _issue(r, "too_many_panels").severity == Severity.ERROR


def test_panel_count_at_clamp_passes():
    r = fc.check_figure({"panel_count": 20})
    assert "too_many_panels" not in _codes(r)


def test_panel_labels_off_sequence_warning():
    r = fc.check_figure({"panel_labels": ["a", "c", "b"]})
    assert _issue(r, "panel_labels_off_sequence").severity == Severity.WARNING


def test_panel_labels_correct_sequence_passes():
    r = fc.check_figure({"panel_labels": ["a", "b", "c"]})
    assert "panel_labels_off_sequence" not in _codes(r)


def test_error_bar_undefined_warning():
    r = fc.check_figure({"has_error_bars": True, "error_bar_kind": "bogus"})
    assert _issue(r, "error_bar_undefined").severity == Severity.WARNING


def test_error_bar_missing_kind_warning():
    r = fc.check_figure({"has_error_bars": True})
    assert _issue(r, "error_bar_undefined").severity == Severity.WARNING


def test_error_bar_n_missing_warning():
    r = fc.check_figure({"has_error_bars": True, "error_bar_kind": "sd"})
    assert _issue(r, "error_bar_n_missing").severity == Severity.WARNING


def test_error_bar_defined_with_n_passes():
    r = fc.check_figure({"has_error_bars": True, "error_bar_kind": "ci95", "n": 12})
    assert "error_bar_undefined" not in _codes(r)
    assert "error_bar_n_missing" not in _codes(r)


def test_no_error_bars_no_issue():
    r = fc.check_figure({"has_error_bars": False})
    assert "error_bar_undefined" not in _codes(r)


def test_significance_undefined_warning():
    r = fc.check_figure({"significance_marked": True})
    assert _issue(r, "significance_undefined").severity == Severity.WARNING


def test_significance_with_test_passes():
    r = fc.check_figure({"significance_marked": True, "significance_test": "t-test p=0.03"})
    assert "significance_undefined" not in _codes(r)


# ── check_figure: text group ──────────────────────────────────────────────────
def test_font_below_minimum_warning():
    r = fc.check_figure({"format": "pdf", "min_font_pt": 4.0}, template="ieee")
    assert _issue(r, "font_below_minimum").severity == Severity.WARNING


def test_min_font_unknown_info():
    r = fc.check_figure({"format": "pdf"})
    assert _issue(r, "min_font_unknown").severity == Severity.INFO


def test_fonts_not_embedded_error():
    r = fc.check_figure({"format": "pdf", "fonts_embedded": False})
    assert not r.ok
    assert _issue(r, "fonts_not_embedded").severity == Severity.ERROR


def test_font_embed_unknown_info_for_pdf():
    r = fc.check_figure({"format": "pdf"})
    assert _issue(r, "font_embed_unknown").severity == Severity.INFO


def test_font_embed_not_checked_for_png():
    r = fc.check_figure({"format": "png", "dpi": 300})
    assert "font_embed_unknown" not in _codes(r)
    assert "fonts_not_embedded" not in _codes(r)


def test_axis_labels_missing_warning():
    r = fc.check_figure({"axis_labels_present": False})
    assert _issue(r, "axis_labels_missing").severity == Severity.WARNING


def test_units_missing_warning():
    r = fc.check_figure({"units_present": False})
    assert _issue(r, "units_missing").severity == Severity.WARNING


def test_axis_labels_absent_not_flagged():
    # absent (unknown) is not the same as explicitly False — no fabricated defect
    r = fc.check_figure({})
    assert "axis_labels_missing" not in _codes(r)
    assert "units_missing" not in _codes(r)


# ── check_figure: metadata group + template resolution ────────────────────────
def test_provenance_missing_warnings():
    r = fc.check_figure({"format": "pdf"})
    for code in ("run_id_missing", "source_data_missing", "script_missing"):
        assert _issue(r, code).severity == Severity.WARNING


def test_provenance_present_passes():
    r = fc.check_figure({"format": "pdf", "run_id": "R", "source_data": "d", "script": "s"})
    assert not (_codes(r) & {"run_id_missing", "source_data_missing", "script_missing"})


def test_unknown_template_advisory_info():
    r = fc.check_figure({"format": "pdf"}, template="nope")
    assert r.ok  # falls back to generic, advisory only
    assert r.template == "nope"
    assert _issue(r, "template_unknown").severity == Severity.INFO
    assert _issue(r, "template_unknown").group == "metadata"


def test_custom_mapping_template():
    r = fc.check_figure({"format": "pdf", "min_font_pt": 9.0}, template={"min_font_pt": 10.0})
    assert r.template == "custom"
    assert _issue(r, "font_below_minimum").severity == Severity.WARNING


def test_every_issue_has_fix_key_and_locator():
    r = fc.check_figure({"format": "png", "dpi": 72, "panel_count": 30})
    assert r.issues
    for i in r.issues:
        assert i.fix_key and i.locator
        assert i.group in {"image", "annotation", "text", "metadata"}


def test_to_dict_severity_is_value_string():
    r = fc.check_figure({"format": "bmp"})
    d = r.to_dict()
    assert d["ok"] is False
    assert all(isinstance(i["severity"], str) for i in d["issues"])
    assert _issue(r, "format_not_accepted").to_dict()["severity"] == "error"


def test_warnings_do_not_fail_ok():
    r = fc.check_figure({"format": "pdf", "fonts_embedded": True, "width_mm": 120})
    assert r.warning_count >= 1
    assert r.error_count == 0 and r.ok


def test_check_figure_total_on_garbage_meta():
    # never raises on wrong-typed fields — absent/invalid -> unknown, not crash
    r = fc.check_figure({
        "dpi": "not-a-number", "width_mm": None, "panel_count": "x",
        "min_font_pt": True, "fonts_embedded": "yes", "panel_labels": "abc",
        "format": 123, "n": [], "has_error_bars": 1,
    })
    assert isinstance(r, fc.FigureCheckResult)
    assert r.ok  # nothing machine-decidable as an ERROR from garbage


def test_unknown_count_counts_unknown_codes():
    r = fc.check_figure({})
    assert r.unknown_count == sum(1 for i in r.issues if i.code.endswith("_unknown"))


# ── draft_caption: pure narrative, no LLM, no invention ───────────────────────
def test_caption_mean_sd():
    c = fc.draft_caption({"mean": 3.0, "sd": 0.5})
    assert "mean ± SD (3 ± 0.5)" in c


def test_caption_mean_sem_when_no_sd():
    c = fc.draft_caption({"mean": 3.0, "sem": 0.2})
    assert "mean ± SEM (3 ± 0.2)" in c


def test_caption_mean_only():
    c = fc.draft_caption({"mean": 3.0})
    assert "mean = 3" in c


def test_caption_ci_and_n():
    c = fc.draft_caption({"ci": [1.0, 2.0], "n": 12})
    assert "95% CI [1, 2]" in c
    assert "n = 12" in c


def test_caption_groups():
    c = fc.draft_caption({"groups": ["ctrl", "treat"]})
    assert "groups: ctrl, treat" in c


def test_caption_test_and_p():
    c = fc.draft_caption({"test": "t-test", "p": 0.03})
    assert "t-test, p = 0.03" in c


def test_caption_p_only():
    c = fc.draft_caption({"p": 0.001})
    assert "p = 0.001" in c


def test_caption_trend_verbatim():
    c = fc.draft_caption({"trend": "accuracy rises with epoch"})
    assert "accuracy rises with epoch" in c


def test_caption_label_and_title():
    c = fc.draft_caption({"n": 5}, label="2", title="Accuracy vs epoch")
    assert c.startswith("Figure 2. Accuracy vs epoch.")


def test_caption_empty_stats_honest():
    c = fc.draft_caption({})
    assert c == "(caption stats not provided — nothing to narrate)."


def test_caption_empty_stats_with_title():
    c = fc.draft_caption({}, title="Overview")
    assert c == "Overview."


def test_caption_invents_nothing():
    # only n given -> no mean/SD/CI/significance clause appears
    c = fc.draft_caption({"n": 10})
    assert "n = 10" in c
    assert "mean" not in c and "SD" not in c and "CI" not in c and "p =" not in c


def test_fmt_num_no_trailing_noise():
    assert fc._fmt_num(3.0) == "3"
    assert fc._fmt_num(2.50) == "2.5"
    assert fc._fmt_num(0.03) == "0.03"
    assert fc._fmt_num(12) == "12"


# ── matplotlib_rcparams + template_code: TRUE VECTOR PDF ──────────────────────
def test_rcparams_generic_single_column():
    p = fc.matplotlib_rcparams().unwrap()
    assert p["figure.figsize"][0] == pytest.approx(3.5039, abs=1e-4)
    assert p["font.size"] == 7.0
    assert p["width_mm"] == 89.0
    assert p["color_cycle"] == list(fc.CATEGORICAL_CYCLE)


def test_rcparams_embeds_fonts_vector_pdf():
    p = fc.matplotlib_rcparams("ieee").unwrap()
    assert p["pdf.fonttype"] == 42      # TrueType embed, not Type-3 raster
    assert p["ps.fonttype"] == 42
    assert p["svg.fonttype"] == "none"  # text stays text
    assert p["savefig.dpi"] == 600


def test_rcparams_ieee_double_column():
    p = fc.matplotlib_rcparams("ieee", columns=2).unwrap()
    assert p["width_mm"] == 181.9
    assert p["figure.figsize"][0] == pytest.approx(7.1614, abs=1e-4)
    assert p["font.size"] == 8.0


def test_rcparams_nature_min_font():
    assert fc.matplotlib_rcparams("nature").unwrap()["font.size"] == 5.0


def test_rcparams_bad_columns_errs():
    assert fc.matplotlib_rcparams("ieee", columns=3).is_err
    assert fc.matplotlib_rcparams("ieee", columns=0).is_err


def test_rcparams_unknown_template_errs():
    assert fc.matplotlib_rcparams("nope").is_err


def test_rcparams_custom_mapping_ok():
    p = fc.matplotlib_rcparams({"min_font_pt": 11.0, "single_col_mm": 100.0}).unwrap()
    assert p["font.size"] == 11.0
    assert p["width_mm"] == 100.0


def test_template_code_compiles():
    code = fc.matplotlib_template_code("ieee", columns=2).unwrap()
    compile(code, "<template>", "exec")  # must be valid Python
    assert "181.9" in code
    assert 'matplotlib.use("Agg")' in code
    assert "pdf.fonttype" in code
    assert "cycler" in code
    assert "check_figure" in code and "record_run" in code


def test_template_code_vector_not_raster():
    code = fc.matplotlib_template_code().unwrap()
    assert "TRUE VECTOR PDF" in code
    assert "fonts_embedded" in code


def test_template_code_unknown_template_errs():
    assert fc.matplotlib_template_code("nope").is_err


def test_template_code_bad_columns_errs():
    assert fc.matplotlib_template_code("ieee", columns=5).is_err


# ── figure_artifact ───────────────────────────────────────────────────────────
def test_figure_artifact_shape():
    meta = {"format": "pdf", "run_id": "R"}
    r = fc.check_figure(meta)
    a = fc.figure_artifact(meta, r, caption="hello")
    assert a["kind"] == "figure_check"
    assert a["meta"] == meta
    assert a["caption"] == "hello"
    assert a["check"]["ok"] == r.ok
    assert "issues" in a["check"]


def test_figure_artifact_caption_none():
    a = fc.figure_artifact({}, fc.check_figure({}))
    assert a["caption"] is None


# ── check_figure MCP tool endpoint (read-only, rides every builder tier) ──────
@pytest.fixture
async def ctx(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("polynoia.settings.settings.sandbox_root", tmp_path)
    c = ToolContext(conv_id="conv_test", agent_id="test-agent")
    await c.ensure_sandbox()
    yield c
    await c.sandbox.cleanup()


@pytest.mark.asyncio
async def test_tool_png_auto_sidecar_and_template(ctx) -> None:
    (ctx.sandbox.root / "fig1.png").write_bytes(_png(1200, 800, 2, 300))
    sidecar = {
        "width_mm": 88.9, "min_font_pt": 9.0, "color_mode": "rgb",
        "axis_labels_present": True, "units_present": True,
        "run_id": "R-1", "source_data": "d.csv", "script": "plot.py", "caption": "c",
    }
    (ctx.sandbox.root / "fig1.json").write_text(json.dumps(sidecar), encoding="utf-8")
    res = await TOOL_REGISTRY["check_figure"].execute(ctx, {"figure_path": "fig1.png", "template": "ieee"})
    assert res["kind"] == "figure_check"
    assert res["check"]["ok"] is True
    assert res["meta"]["dpi"] == pytest.approx(300.0)
    assert res["meta"]["width_px"] == 1200
    assert res["meta"]["format"] == "png"
    assert res["sidecar_path"].endswith("fig1.json")
    assert "template_code" in res and "rcparams" in res
    assert res["rcparams"]["pdf.fonttype"] == 42
    assert res["caption"] == "c"


@pytest.mark.asyncio
async def test_tool_bad_raster_fails(ctx) -> None:
    (ctx.sandbox.root / "bad.png").write_bytes(_png(300, 200, 2, 72))
    res = await TOOL_REGISTRY["check_figure"].execute(ctx, {
        "figure_path": "bad.png",
        "meta": {"panel_count": 30, "art_kind": "line"},
        "template": "nature",
    })
    assert res["check"]["ok"] is False
    assert res["check"]["error_count"] >= 2  # dpi + too_many_panels
    codes = {i["code"] for i in res["check"]["issues"]}
    assert {"dpi_below_minimum", "too_many_panels"} <= codes


@pytest.mark.asyncio
async def test_tool_empty_meta_honest_unknowns(ctx) -> None:
    res = await TOOL_REGISTRY["check_figure"].execute(ctx, {"meta": {}})
    assert res["kind"] == "figure_check"
    assert res["check"]["ok"] is True
    assert res["check"]["unknown_count"] == 3


@pytest.mark.asyncio
async def test_tool_inline_only_pdf_no_embed(ctx) -> None:
    res = await TOOL_REGISTRY["check_figure"].execute(ctx, {
        "meta": {"format": "pdf", "fonts_embedded": False, "run_id": "R", "source_data": "d", "script": "s"},
    })
    assert res["check"]["ok"] is False
    assert res["check"]["error_count"] == 1
    assert "template_code" not in res  # no template requested


@pytest.mark.asyncio
async def test_tool_caption_stats_drafted(ctx) -> None:
    res = await TOOL_REGISTRY["check_figure"].execute(ctx, {
        "meta": {"format": "svg"},
        "caption_stats": {"mean": 3.0, "sd": 0.5, "n": 12, "test": "t-test", "p": 0.03},
        "caption_label": "2",
    })
    assert res["caption"].startswith("Figure 2.")
    assert "mean ± SD (3 ± 0.5)" in res["caption"]
    assert "t-test, p = 0.03" in res["caption"]


@pytest.mark.asyncio
async def test_tool_unknown_template_advisory_no_code(ctx) -> None:
    res = await TOOL_REGISTRY["check_figure"].execute(ctx, {"meta": {"format": "svg"}, "template": "nope"})
    assert res["kind"] == "figure_check"
    assert res["check"]["ok"] is True
    assert res["check"]["template"] == "nope"
    assert "template_code" not in res  # unknown name -> skip code, never crash
    assert "template_unknown" in {i["code"] for i in res["check"]["issues"]}


@pytest.mark.asyncio
async def test_tool_explicit_sidecar(ctx) -> None:
    (ctx.sandbox.root / "fig.pdf").write_bytes(b"%PDF-1.4 fake")
    (ctx.sandbox.root / "meta.json").write_text(
        json.dumps({"fonts_embedded": True, "min_font_pt": 9, "run_id": "R", "source_data": "d", "script": "s", "caption": "c"}),
        encoding="utf-8",
    )
    res = await TOOL_REGISTRY["check_figure"].execute(ctx, {"figure_path": "fig.pdf", "sidecar_path": "meta.json"})
    assert res["meta"]["format"] == "pdf"
    assert res["sidecar_path"].endswith("meta.json")
    assert res["check"]["ok"] is True


@pytest.mark.asyncio
async def test_tool_real_extension_authoritative(ctx) -> None:
    (ctx.sandbox.root / "fig.png").write_bytes(_png(100, 100, 2, 300))
    res = await TOOL_REGISTRY["check_figure"].execute(ctx, {"figure_path": "fig.png", "meta": {"format": "pdf"}})
    assert res["meta"]["format"] == "png"  # a sidecar/inline cannot lie about the real file


@pytest.mark.asyncio
async def test_tool_inline_overrides_sidecar_dpi(ctx) -> None:
    (ctx.sandbox.root / "fig.png").write_bytes(_png(100, 100, 2, 72))
    res = await TOOL_REGISTRY["check_figure"].execute(ctx, {"figure_path": "fig.png", "meta": {"dpi": 600}})
    assert res["meta"]["dpi"] == 600  # explicit inline wins over the header
    assert "dpi_below_minimum" not in {i["code"] for i in res["check"]["issues"]}


@pytest.mark.asyncio
async def test_tool_requires_some_input(ctx) -> None:
    res = await TOOL_REGISTRY["check_figure"].execute(ctx, {})
    assert res["kind"] == "error"
    assert "provide" in res["error"]


@pytest.mark.asyncio
async def test_tool_missing_figure(ctx) -> None:
    res = await TOOL_REGISTRY["check_figure"].execute(ctx, {"figure_path": "nope.png"})
    assert res["kind"] == "error"
    assert "not found" in res["error"]


@pytest.mark.asyncio
async def test_tool_bad_columns(ctx) -> None:
    res = await TOOL_REGISTRY["check_figure"].execute(ctx, {"meta": {"format": "pdf"}, "columns": 3})
    assert res["kind"] == "error"
    assert "columns" in res["error"]


@pytest.mark.asyncio
async def test_tool_meta_must_be_object(ctx) -> None:
    res = await TOOL_REGISTRY["check_figure"].execute(ctx, {"meta": [1, 2]})
    assert res["kind"] == "error"
    assert "meta must be an object" in res["error"]


@pytest.mark.asyncio
async def test_tool_sidecar_must_be_object(ctx) -> None:
    (ctx.sandbox.root / "fig.pdf").write_bytes(b"%PDF fake")
    (ctx.sandbox.root / "bad.json").write_text(json.dumps([1, 2, 3]), encoding="utf-8")
    res = await TOOL_REGISTRY["check_figure"].execute(ctx, {"figure_path": "fig.pdf", "sidecar_path": "bad.json"})
    assert res["kind"] == "error"
    assert "JSON object" in res["error"]


@pytest.mark.asyncio
async def test_tool_template_must_be_name_or_object(ctx) -> None:
    res = await TOOL_REGISTRY["check_figure"].execute(ctx, {"meta": {"format": "pdf"}, "template": 5})
    assert res["kind"] == "error"
    assert "template" in res["error"]


@pytest.mark.asyncio
async def test_tool_custom_template_mapping(ctx) -> None:
    res = await TOOL_REGISTRY["check_figure"].execute(ctx, {
        "meta": {"format": "pdf", "min_font_pt": 9},
        "template": {"min_font_pt": 12.0, "single_col_mm": 100.0},
    })
    assert res["check"]["template"] == "custom"
    assert res["rcparams"]["font.size"] == 12.0
    assert "font_below_minimum" in {i["code"] for i in res["check"]["issues"]}