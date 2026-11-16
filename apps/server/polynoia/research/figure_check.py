"""Publication figure templates + machine-decidable submission precheck
(ErgalicsStudio P1-1).

Pattern borrowed from ErgalicsStudio's ``figure/compose.ts`` (JOURNAL_TEMPLATES,
composeFigure grid clamp + tag escape), ``submit/checklist.ts`` (image/annotation/
text/metadata rule groups with fix keys) and ``caption.ts`` (draftCaption) — all
MIT, REWRITTEN for Python, not copied. Pure functions, zero SQLAlchemy / zero
I/O: figure metadata arrives as a mapping (the caller extracts a PNG header or
reads the matplotlib sidecar at the boundary).

Surfaces:
* ``JOURNAL_TEMPLATES`` / ``OKABE_ITO`` — IEEE/Elsevier/Nature mm column widths,
  minimum font pt + dpi, and the colorblind-safe Okabe-Ito palette.
* ``panel_labels`` / ``compose_grid`` / ``escape_tag`` — a/b/c panel labels, a
  near-square grid CLAMPED to 20 panels (anti-malicious spec), XML tag escape.
* ``matplotlib_rcparams`` / ``matplotlib_template_code`` — a host-side template
  that exports TRUE VECTOR PDF with embedded fonts (pdf.fonttype=42). We do NOT
  borrow Ergalics's raster-in-PDF compromise: host matplotlib does real vector.
* ``check_figure`` — four rule groups (image/annotation/text/metadata) over the
  metadata: dpi, color mode, font embed, panel-label format, min font pt, format
  whitelist, provenance binding. Every failing item carries a ``fix_key`` and a
  ``locator`` (the metadata field / control id) so a UI can jump to the fix.
* ``draft_caption`` — pure template + stats narrative fill, NO LLM.

Honest boundaries (never overclaim):
* The precheck is machine-decidable ONLY over the metadata it is given. dpi and
  pixel size can be read from a PNG header; font-embed / min-font-pt / color-mode
  / panel labels come from the sidecar the matplotlib template emits. A field
  that is absent is reported as ``*_unknown`` (INFO), NEVER fabricated as a pass.
* The precheck ADVISES. ``ok`` means "no ERROR-grade defect"; warnings/info do
  not fail it. Nothing here edits the figure or gates delivery — a human decides.
* Journal widths/thresholds are the standard venue column sizes and advisory
  minimums, a starting point — the authoritative source is the venue's CURRENT
  author guidelines, which the agent must confirm.
* ``draft_caption`` narrates ONLY the numbers handed to it; it invents no
  finding, no significance, no trend that was not provided.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from polynoia.domain.errors import ErrorCode, Result, Severity, err, ok

# Okabe-Ito (2008) colorblind-safe palette — the fixed project-wide cycle.
# Order matters: the first seven are the categorical cycle (black is reserved
# for text/axes, not a data series, so it is last).
OKABE_ITO: tuple[str, ...] = (
    "#E69F00",  # orange
    "#56B4E9",  # sky blue
    "#009E73",  # bluish green
    "#F0E442",  # yellow
    "#0072B2",  # blue
    "#D55E00",  # vermillion
    "#CC79A7",  # reddish purple
    "#000000",  # black
)
CATEGORICAL_CYCLE: tuple[str, ...] = OKABE_ITO[:7]

MAX_PANELS = 20  # grid clamp — a malicious/oversized spec cannot request >20
MM_PER_INCH = 25.4

# Raster formats need a dpi; vector formats do not (resolution-independent).
VECTOR_FORMATS = frozenset({"pdf", "svg", "eps"})
RASTER_FORMATS = frozenset({"png", "tiff", "tif", "jpg", "jpeg"})
FORMAT_WHITELIST = frozenset(VECTOR_FORMATS | RASTER_FORMATS)

# Standard venue column widths (mm) + advisory minimums. single/double are the
# print column widths; min_font_pt is the smallest legible text AT FINAL SIZE;
# min_dpi/line_dpi are halftone/line-art raster floors. Confirm against the
# venue's current author guidelines — these are a faithful starting point.
JOURNAL_TEMPLATES: dict[str, dict[str, Any]] = {
    "ieee": {
        "single_col_mm": 88.9,
        "double_col_mm": 181.9,
        "min_font_pt": 8.0,
        "min_dpi": 300,
        "line_dpi": 600,
        "color_mode": "rgb",
        "formats": ("pdf", "eps", "png", "tiff"),
    },
    "elsevier": {
        "single_col_mm": 90.0,
        "double_col_mm": 190.0,
        "min_font_pt": 7.0,
        "min_dpi": 300,
        "line_dpi": 600,
        "color_mode": "rgb",
        "formats": ("pdf", "eps", "png", "tiff"),
    },
    "nature": {
        "single_col_mm": 89.0,
        "double_col_mm": 183.0,
        "min_font_pt": 5.0,
        "min_dpi": 300,
        "line_dpi": 600,
        "color_mode": "rgb",
        "formats": ("pdf", "eps", "png", "tiff"),
    },
    "generic": {
        "single_col_mm": 89.0,
        "double_col_mm": 183.0,
        "min_font_pt": 7.0,
        "min_dpi": 300,
        "line_dpi": 600,
        "color_mode": "rgb",
        "formats": ("pdf", "svg", "eps", "png", "tiff"),
    },
}

_GROUPS = ("image", "annotation", "text", "metadata")
_ERROR_BAR_KINDS = frozenset({"sd", "sem", "ci95"})
_SEVERITIES = (Severity.ERROR, Severity.WARNING, Severity.INFO)


def mm_to_inch(mm: float) -> float:
    return mm / MM_PER_INCH


def journal_template(name: str) -> Result[dict[str, Any]]:
    """Look up a venue template by name (case-insensitive). Unknown -> err."""
    key = name.strip().lower()
    if key not in JOURNAL_TEMPLATES:
        return err(
            ErrorCode.EINVALID,
            f"unknown journal template '{name}' (have: {', '.join(sorted(JOURNAL_TEMPLATES))})",
        )
    return ok(dict(JOURNAL_TEMPLATES[key]))


def _resolve_template(template: str | Mapping[str, Any] | None) -> tuple[dict[str, Any], str | None]:
    """Resolve a template arg to (config, unknown_name). A custom mapping is used
    as-is; an unknown name falls back to generic and is reported, never silent."""
    if template is None:
        return dict(JOURNAL_TEMPLATES["generic"]), None
    if isinstance(template, Mapping):
        base = dict(JOURNAL_TEMPLATES["generic"])
        base.update(template)
        return base, None
    key = str(template).strip().lower()
    if key in JOURNAL_TEMPLATES:
        return dict(JOURNAL_TEMPLATES[key]), None
    return dict(JOURNAL_TEMPLATES["generic"]), str(template)


def panel_labels(n: int) -> tuple[str, ...]:
    """a, b, c … for n panels, CLAMPED to MAX_PANELS. n<=0 -> empty."""
    count = max(0, min(int(n), MAX_PANELS))
    return tuple(chr(ord("a") + i) for i in range(count))


def compose_grid(n: int) -> tuple[int, int]:
    """Near-square (rows, cols) grid for n panels, clamped to MAX_PANELS."""
    count = max(0, min(int(n), MAX_PANELS))
    if count == 0:
        return (0, 0)
    cols = math.ceil(math.sqrt(count))
    rows = math.ceil(count / cols)
    return (rows, cols)


def escape_tag(text: str) -> str:
    """Escape XML/SVG special chars so a panel label/tag cannot inject markup."""
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_PNG_COLOR = {0: "grayscale", 2: "rgb", 3: "rgb", 4: "grayscale", 6: "rgb"}


def png_metadata(data: bytes) -> dict[str, Any]:
    """Pure PNG header parse: IHDR pixel size + color type, pHYs dpi. Zero I/O —
    the caller reads the leading bytes at the boundary. Absent fields stay
    absent: dpi is unknown unless a pHYs chunk with metric unit (1) is present,
    and a truncated buffer stops honestly rather than guessing. Not a PNG -> {}.
    """
    out: dict[str, Any] = {}
    if not data.startswith(_PNG_SIG):
        return out
    pos, n = 8, len(data)
    for _ in range(128):  # bound the chunk scan
        if pos + 8 > n:
            break
        length = int.from_bytes(data[pos:pos + 4], "big")
        ctype = data[pos + 4:pos + 8]
        pos += 8
        if ctype in (b"IDAT", b"IEND"):
            break  # metadata chunks precede image data
        if length > 1_000_000 or pos + length + 4 > n:
            break  # oversized/truncated — stop, do not load or guess
        chunk = data[pos:pos + length]
        pos += length + 4  # skip data + CRC
        if ctype == b"IHDR" and len(chunk) >= 13:
            out["width_px"] = int.from_bytes(chunk[0:4], "big")
            out["height_px"] = int.from_bytes(chunk[4:8], "big")
            ct = chunk[9]
            if ct in _PNG_COLOR:
                out["color_mode"] = _PNG_COLOR[ct]
        elif ctype == b"pHYs" and len(chunk) >= 9:
            ppux = int.from_bytes(chunk[0:4], "big")
            unit = chunk[8]
            if unit == 1 and ppux > 0:
                out["dpi"] = round(ppux * 0.0254, 2)  # pixels/metre -> dpi
    return out


# ── metadata accessors (absent -> None, never a fabricated default) ────────────
def _num(meta: Mapping[str, Any], key: str) -> float | None:
    v = meta.get(key)
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)) and math.isfinite(v):
        return float(v)
    return None


def _bool(meta: Mapping[str, Any], key: str) -> bool | None:
    v = meta.get(key)
    return v if isinstance(v, bool) else None


def _str(meta: Mapping[str, Any], key: str) -> str | None:
    v = meta.get(key)
    return v if isinstance(v, str) and v.strip() else None


def _fmt(meta: Mapping[str, Any]) -> str | None:
    f = _str(meta, "format")
    return f.lower().lstrip(".") if f else None


@dataclass(frozen=True)
class FigureIssue:
    """One precheck verdict. ``fix_key`` is a machine-actionable fix identifier;
    ``locator`` is the metadata field / control id a UI can jump to."""

    group: str
    code: str
    severity: Severity
    message: str
    fix_key: str
    locator: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "group": self.group,
            "code": self.code,
            "severity": self.severity.value,
            "message": self.message,
            "fix_key": self.fix_key,
            "locator": self.locator,
        }


@dataclass(frozen=True)
class FigureCheckResult:
    template: str | None
    issues: tuple[FigureIssue, ...]
    error_count: int
    warning_count: int
    info_count: int
    unknown_count: int

    @property
    def ok(self) -> bool:
        """No ERROR/FATAL defect. Warnings/info are advice, they do not fail."""
        return self.error_count == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "template": self.template,
            "ok": self.ok,
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "info_count": self.info_count,
            "unknown_count": self.unknown_count,
            "issues": [i.to_dict() for i in self.issues],
        }


def check_figure(
    meta: Mapping[str, Any],
    *,
    template: str | Mapping[str, Any] | None = None,
) -> FigureCheckResult:
    """Run the four submission-precheck rule groups over figure metadata.

    Total (never raises on bad meta): absent fields become ``*_unknown`` INFO
    issues, explicit defects become WARNING/ERROR. Advisory — it reports, it
    never edits the figure or gates delivery.
    """
    cfg, unknown_name = _resolve_template(template)
    issues: list[FigureIssue] = []

    def add(group: str, code: str, sev: Severity, msg: str, fix: str, loc: str) -> None:
        issues.append(FigureIssue(group, code, sev, msg, fix, loc))

    if unknown_name is not None:
        add("metadata", "template_unknown", Severity.INFO,
            f"unknown template '{unknown_name}', using generic minimums",
            "choose_template", "template")

    fmt = _fmt(meta)
    min_font = float(cfg["min_font_pt"])
    min_dpi = int(cfg["min_dpi"])
    line_dpi = int(cfg["line_dpi"])
    want_color = cfg.get("color_mode")

    # ── image group ───────────────────────────────────────────────────────────
    if fmt is None:
        add("image", "format_unknown", Severity.INFO,
            "figure format unknown (provide format or a file extension)",
            "provide_format", "format")
    elif fmt not in FORMAT_WHITELIST:
        add("image", "format_not_accepted", Severity.ERROR,
            f"format '{fmt}' is not an accepted figure format",
            "use_accepted_format", "format")

    if fmt in RASTER_FORMATS:
        dpi = _num(meta, "dpi")
        art = _str(meta, "art_kind")
        floor = line_dpi if art == "line" else min_dpi
        if dpi is None:
            add("image", "dpi_unknown", Severity.INFO,
                "raster dpi unknown (read PNG pHYs or provide a sidecar)",
                "provide_dpi", "dpi")
        elif dpi < floor:
            add("image", "dpi_below_minimum", Severity.ERROR,
                f"dpi {dpi:g} below venue minimum {floor} for {art or 'halftone'} art",
                "increase_dpi", "dpi")
    elif fmt in VECTOR_FORMATS:
        if fmt == "pdf" and _bool(meta, "pdf_is_raster") is True:
            add("image", "pdf_is_raster", Severity.WARNING,
                "PDF embeds a raster image, not vector — host matplotlib can "
                "export true vector PDF (do not borrow the raster compromise)",
                "use_vector_pdf", "pdf_is_raster")

    color = _str(meta, "color_mode")
    if color is None:
        add("image", "color_mode_unknown", Severity.INFO,
            "color mode unknown (rgb/cmyk/grayscale)", "provide_color_mode", "color_mode")
    elif want_color and color.lower() != str(want_color).lower():
        add("image", "color_mode_mismatch", Severity.WARNING,
            f"color mode '{color}', venue prefers '{want_color}'",
            "set_color_mode", "color_mode")

    width_mm = _num(meta, "width_mm")
    if width_mm is not None:
        single = float(cfg["single_col_mm"])
        double = float(cfg["double_col_mm"])
        if not (abs(width_mm - single) <= 2.0 or abs(width_mm - double) <= 2.0):
            add("image", "width_off_column", Severity.WARNING,
                f"width {width_mm:g}mm matches neither single ({single:g}mm) "
                f"nor double ({double:g}mm) column",
                "match_column_width", "width_mm")

    # ── annotation group ──────────────────────────────────────────────────────
    labels_raw = meta.get("panel_labels")
    labels = [str(x) for x in labels_raw] if isinstance(labels_raw, (list, tuple)) else None
    count_raw = meta.get("panel_count")
    count = int(count_raw) if isinstance(count_raw, int) and not isinstance(count_raw, bool) else (len(labels) if labels else 0)
    if count > MAX_PANELS:
        add("annotation", "too_many_panels", Severity.ERROR,
            f"panel count {count} exceeds the clamp of {MAX_PANELS}",
            "clamp_panels", "panel_count")
    if labels is not None:
        expected = list(panel_labels(len(labels)))
        if [x.lower() for x in labels] != expected:
            add("annotation", "panel_labels_off_sequence", Severity.WARNING,
                f"panel labels {labels} are not the a/b/c sequence {expected}",
                "fix_panel_labels", "panel_labels")

    has_eb = _bool(meta, "has_error_bars")
    eb_kind = _str(meta, "error_bar_kind")
    if has_eb is True:
        if eb_kind is None or eb_kind.lower() not in _ERROR_BAR_KINDS:
            add("annotation", "error_bar_undefined", Severity.WARNING,
                "error bars drawn but meaning undefined (state sd/sem/ci95)",
                "define_error_bar", "error_bar_kind")
        elif _num(meta, "n") is None:
            add("annotation", "error_bar_n_missing", Severity.WARNING,
                f"error bars ({eb_kind}) without a stated sample size n",
                "state_n", "n")

    if _bool(meta, "significance_marked") is True and not _str(meta, "significance_test"):
        add("annotation", "significance_undefined", Severity.WARNING,
            "significance stars marked without a test name / p-value",
            "define_significance", "significance_test")

    # ── text group ────────────────────────────────────────────────────────────
    mf = _num(meta, "min_font_pt")
    if mf is None:
        add("text", "min_font_unknown", Severity.INFO,
            "smallest font size unknown (provide min_font_pt at final size)",
            "provide_min_font", "min_font_pt")
    elif mf < min_font:
        add("text", "font_below_minimum", Severity.WARNING,
            f"min font {mf:g}pt below venue minimum {min_font:g}pt at final size",
            "increase_font", "min_font_pt")

    if fmt in {"pdf", "eps"}:
        fe = _bool(meta, "fonts_embedded")
        if fe is False:
            add("text", "fonts_not_embedded", Severity.ERROR,
                "fonts not embedded (required for PDF/EPS submission)",
                "embed_fonts", "fonts_embedded")
        elif fe is None:
            add("text", "font_embed_unknown", Severity.INFO,
                "font embedding unknown (PDF/EPS must embed fonts)",
                "provide_font_embed", "fonts_embedded")

    if _bool(meta, "axis_labels_present") is False:
        add("text", "axis_labels_missing", Severity.WARNING,
            "axis labels missing", "add_axis_labels", "axis_labels_present")
    if _bool(meta, "units_present") is False:
        add("text", "units_missing", Severity.WARNING,
            "axis units missing", "add_units", "units_present")

    # ── metadata group (provenance — every figure binds a real run) ────────────
    if not _str(meta, "run_id"):
        add("metadata", "run_id_missing", Severity.WARNING,
            "figure not bound to a run_id (provenance: which run produced it)",
            "bind_run_id", "run_id")
    if not _str(meta, "source_data"):
        add("metadata", "source_data_missing", Severity.WARNING,
            "source data path missing (the figure must trace to real data)",
            "bind_source_data", "source_data")
    if not _str(meta, "script"):
        add("metadata", "script_missing", Severity.WARNING,
            "generation script path missing (one-click reproducibility)",
            "bind_script", "script")
    if not _str(meta, "caption"):
        add("metadata", "caption_missing", Severity.INFO,
            "caption missing (draft_caption can fill it from stats, no LLM)",
            "add_caption", "caption")

    error_count = sum(1 for i in issues if i.severity in (Severity.ERROR, Severity.FATAL))
    warning_count = sum(1 for i in issues if i.severity == Severity.WARNING)
    info_count = sum(1 for i in issues if i.severity == Severity.INFO)
    unknown_count = sum(1 for i in issues if i.code.endswith("_unknown"))
    name = unknown_name if unknown_name is not None else (
        template.strip().lower() if isinstance(template, str) else (
            "custom" if isinstance(template, Mapping) else "generic"
        )
    )
    return FigureCheckResult(
        template=name,
        issues=tuple(issues),
        error_count=error_count,
        warning_count=warning_count,
        info_count=info_count,
        unknown_count=unknown_count,
    )


def _fmt_num(v: Any) -> str:
    """Render a number without trailing float noise (3.0 -> '3', 2.50 -> '2.5')."""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (int, float)):
        f = float(v)
        if f.is_integer():
            return str(int(f))
        return repr(round(f, 6)).rstrip("0").rstrip(".") if isinstance(f, float) else str(f)
    return str(v)


def draft_caption(
    stats: Mapping[str, Any],
    *,
    label: str | None = None,
    title: str | None = None,
) -> str:
    """Pure template + stats narrative fill — NO LLM. Narrates ONLY the numbers
    handed in; an absent stat omits its clause, never invents a finding."""
    parts: list[str] = []
    if label:
        parts.append(f"Figure {label}.")
    if title:
        parts.append(f"{title}.")

    clauses: list[str] = []
    n = stats.get("n")
    mean = stats.get("mean")
    sd = stats.get("sd")
    sem = stats.get("sem")
    ci = stats.get("ci")
    if mean is not None and sd is not None:
        clauses.append(f"values are mean ± SD ({_fmt_num(mean)} ± {_fmt_num(sd)})")
    elif mean is not None and sem is not None:
        clauses.append(f"values are mean ± SEM ({_fmt_num(mean)} ± {_fmt_num(sem)})")
    elif mean is not None:
        clauses.append(f"mean = {_fmt_num(mean)}")
    if isinstance(ci, (list, tuple)) and len(ci) == 2:
        clauses.append(f"95% CI [{_fmt_num(ci[0])}, {_fmt_num(ci[1])}]")
    if n is not None:
        clauses.append(f"n = {_fmt_num(n)}")
    groups = stats.get("groups")
    if isinstance(groups, (list, tuple)) and groups:
        clauses.append("groups: " + ", ".join(str(g) for g in groups))
    test = stats.get("test")
    p = stats.get("p")
    if test and p is not None:
        clauses.append(f"{test}, p = {_fmt_num(p)}")
    elif p is not None:
        clauses.append(f"p = {_fmt_num(p)}")
    trend = stats.get("trend")
    if isinstance(trend, str) and trend.strip():
        clauses.append(trend.strip())

    if clauses:
        parts.append("; ".join(clauses) + ".")
    elif not title:
        parts.append("(caption stats not provided — nothing to narrate).")
    return " ".join(parts)


def matplotlib_rcparams(
    template: str | Mapping[str, Any] | None = None,
    *,
    columns: int = 1,
) -> Result[dict[str, Any]]:
    """JSON-safe rcParams for a venue template: mm-derived figsize, min font pt,
    embedded-font vector PDF (pdf.fonttype=42), svg text kept as text, and the
    Okabe-Ito color cycle. ``columns`` is 1 (single) or 2 (double)."""
    if columns not in (1, 2):
        return err(ErrorCode.EINVALID, "columns must be 1 (single) or 2 (double)")
    cfg, unknown_name = _resolve_template(template)
    if unknown_name is not None:
        return err(ErrorCode.EINVALID, f"unknown journal template '{unknown_name}'")
    width_mm = float(cfg["double_col_mm"] if columns == 2 else cfg["single_col_mm"])
    w_in = round(mm_to_inch(width_mm), 4)
    h_in = round(w_in * 0.62, 4)
    pt = float(cfg["min_font_pt"])
    return ok({
        "figure.figsize": [w_in, h_in],
        "font.size": pt,
        "axes.titlesize": pt,
        "axes.labelsize": pt,
        "xtick.labelsize": pt,
        "ytick.labelsize": pt,
        "legend.fontsize": pt,
        "pdf.fonttype": 42,        # embed TrueType (editable, not Type-3 raster)
        "ps.fonttype": 42,
        "svg.fonttype": "none",    # keep text as text, not paths
        "savefig.dpi": int(cfg["line_dpi"]),
        "axes.spines.top": False,
        "axes.spines.right": False,
        "figure.autolayout": True,
        "width_mm": width_mm,
        "color_cycle": list(CATEGORICAL_CYCLE),
    })


def matplotlib_template_code(
    template: str | Mapping[str, Any] | None = None,
    *,
    columns: int = 1,
) -> Result[str]:
    """A ready-to-paste host matplotlib snippet applying the venue template and
    exporting TRUE VECTOR PDF + a check_figure metadata sidecar. A faithful
    starting point — the agent fills real run data / run_id / paths."""
    rc = matplotlib_rcparams(template, columns=columns)
    if rc.is_err:
        return err(rc.error.code, rc.error.message)
    p = rc.unwrap()
    name = template.strip().lower() if isinstance(template, str) else "custom"
    w_in, h_in = p["figure.figsize"]
    pt = p["font.size"]
    dpi = p["savefig.dpi"]
    width_mm = p["width_mm"]
    cycle = ", ".join(f'"{c}"' for c in p["color_cycle"])
    lines = [
        f"# Matplotlib publication template — {name} ({columns}-column, {width_mm:g}mm).",
        "# Host-side TRUE VECTOR PDF with embedded fonts. Generated by research/figure_check.py.",
        "# A faithful starting point: bind REAL run data, run_id, source + script paths.",
        "import matplotlib",
        'matplotlib.use("Agg")',
        "import matplotlib.pyplot as plt",
        "from cycler import cycler",
        "",
        "plt.rcParams.update({",
        f'    "figure.figsize": ({w_in}, {h_in}),',
        f'    "font.size": {pt:g},',
        f'    "axes.titlesize": {pt:g},',
        f'    "axes.labelsize": {pt:g},',
        f'    "xtick.labelsize": {pt:g},',
        f'    "ytick.labelsize": {pt:g},',
        f'    "legend.fontsize": {pt:g},',
        '    "pdf.fonttype": 42,   # embed TrueType fonts (editable, not Type-3 raster)',
        '    "ps.fonttype": 42,',
        '    "svg.fonttype": "none",  # keep text as text',
        f'    "savefig.dpi": {dpi},',
        f'    "axes.prop_cycle": cycler("color", [{cycle}]),',
        '    "axes.spines.top": False,',
        '    "axes.spines.right": False,',
        '    "figure.autolayout": True,',
        "})",
        "",
        "# --- build the figure from REAL run data (no hand-drawn/fabricated points) ---",
        "# fig, ax = plt.subplots()",
        "# ax.plot(x, y)                      # bind run_id + source data",
        '# ax.set_xlabel("..."); ax.set_ylabel("...")   # labels + units',
        "",
        "# --- export TRUE VECTOR PDF (do NOT rasterize) + a sidecar for check_figure ---",
        '# fig.savefig("analysis/figures/fig1.pdf")   # vector, fonts embedded',
        "# import json, pathlib",
        '# meta = {"format": "pdf", "width_mm": ' + f"{width_mm:g}" + ', "min_font_pt": ' + f"{pt:g}" + ",",
        '#         "fonts_embedded": True, "pdf_is_raster": False, "color_mode": "rgb",',
        '#         "axis_labels_present": True, "units_present": True,',
        '#         "run_id": "<run>", "source_data": "<path>", "script": "<path>"}',
        '# pathlib.Path("analysis/figures/fig1.json").write_text(json.dumps(meta))',
        "# then: check_figure(figure_path='analysis/figures/fig1.pdf') + record_run(source='figure')",
    ]
    return ok("\n".join(lines) + "\n")


def figure_artifact(
    meta: Mapping[str, Any],
    result: FigureCheckResult,
    *,
    caption: str | None = None,
) -> dict[str, Any]:
    """The JSON artifact the web precheck panel reads: {kind, meta, check,
    caption}. ``meta`` is echoed as given (unknown fields stay absent/None)."""
    return {
        "kind": "figure_check",
        "meta": dict(meta),
        "check": result.to_dict(),
        "caption": caption,
    }