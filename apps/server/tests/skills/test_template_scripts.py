"""Tests for the template-extractor / template-compliance bundled scripts.

Both are deterministic, stdlib-only aids shipped inside their skill folders.
We import them by path (not installed packages) and exercise the mechanical
parsing / compliance checks + the CLI exit contract (spec 08 §8.5 / §8.8).
"""

from __future__ import annotations

import importlib.util
import io
import json
import zipfile
from pathlib import Path

import pytest

from polynoia.skills import BUILTIN_SKILLS_DIR, native_skill_package_name


def _load(skill: str, script: str):
    path = BUILTIN_SKILLS_DIR / skill / "scripts" / script
    spec = importlib.util.spec_from_file_location(script.replace(".py", ""), path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, path


pt, _PT_PATH = _load("template-extractor", "parse_template.py")
cc, _CC_PATH = _load("template-compliance", "compliance_check.py")


def test_scripts_are_bundled() -> None:
    assert _PT_PATH.is_file()
    assert _CC_PATH.is_file()


def test_script_bearing_skills_are_native_safe() -> None:
    assert native_skill_package_name("template-extractor") == "template-extractor"
    assert native_skill_package_name("template-compliance") == "template-compliance"


# ── parse_template: LaTeX ────────────────────────────────────────────

_TEX = (
    "\\documentclass[11pt]{article}\n"
    "\\usepackage{acl}\n\\usepackage{graphicx,amsmath}\n"
    "\\section{Introduction}\n\\subsection{Motivation}\n\\section{Conclusion}\n"
    "\\bibliographystyle{acl_natbib}\n"
    "% limit: 8 pages, 5000 words\n"
)


def test_parse_tex_structure() -> None:
    out = pt.parse_tex(_TEX)
    assert out["documentclass"] == "article"
    assert out["documentclass_options"] == "11pt"
    assert set(out["packages"]) == {"acl", "graphicx", "amsmath"}
    assert [s["title"] for s in out["sections"]] == ["Introduction", "Motivation", "Conclusion"]
    assert out["sections"][1]["level"] == "subsection"
    assert out["bibliographystyle"] == "acl_natbib"
    assert {h["value"] for h in out["limit_hints"]} == {8, 5000}


def test_parse_tex_file(tmp_path) -> None:
    f = tmp_path / "acl.tex"
    f.write_text(_TEX, encoding="utf-8")
    out = pt.parse(f)
    assert out["kind"] == "latex"
    assert out["main_tex"] == "acl.tex"
    assert out["documentclass"] == "article"


def test_parse_zip_finds_main_tex(tmp_path) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("pkg/acl.tex", _TEX)
        zf.writestr("pkg/acl.cls", "% class")
        zf.writestr("pkg/refs.bst", "% bst")
    z = tmp_path / "pkg.zip"
    z.write_bytes(buf.getvalue())
    out = pt.parse(z)
    assert out["kind"] == "latex"
    assert out["documentclass"] == "article"
    assert "pkg/acl.cls" in out["assets"]
    assert out["main_tex"] == "pkg/acl.tex"


def test_parse_pdf_needs_text(tmp_path) -> None:
    f = tmp_path / "guide.pdf"
    f.write_bytes(b"%PDF-1.4 fake")
    out = pt.parse(f)
    assert out["kind"] == "pdf" and out["needs_text"] is True


# ── parse_template: docx ─────────────────────────────────────────────

_STYLES = (
    '<?xml version="1.0"?>'
    '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    '<w:style w:styleId="Heading1"><w:name w:val="heading 1"/>'
    '<w:rPr><w:sz w:val="28"/><w:rFonts w:ascii="Times New Roman"/></w:rPr></w:style>'
    "</w:styles>"
)
_DOC = (
    '<?xml version="1.0"?>'
    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    '<w:body><w:sectPr><w:pgSz w:w="12240" w:h="15840"/>'
    '<w:pgMar w:top="1440" w:bottom="1440" w:left="1440" w:right="1440"/>'
    "</w:sectPr></w:body></w:document>"
)


def test_parse_docx(tmp_path) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/styles.xml", _STYLES)
        zf.writestr("word/document.xml", _DOC)
    f = tmp_path / "school.docx"
    f.write_bytes(buf.getvalue())
    out = pt.parse(f)
    assert out["kind"] == "docx"
    assert out["headings"][0]["name"] == "heading 1"
    assert out["headings"][0]["half_points"] == 28
    assert "Times New Roman" in out["fonts"]
    assert out["margins_twips"]["top"] == "1440"
    assert out["page_size_twips"]["w"] == "12240"


# ── parse_template: CSL ──────────────────────────────────────────────

_CSL = (
    '<?xml version="1.0"?>'
    '<style xmlns="http://purl.org/net/xbiblio/csl" class="in-text" default-locale="en-US">'
    "<info><title>APA</title></info>"
    '<citation><layout><text variable="title"/></layout></citation>'
    '<bibliography><layout><names variable="author"/><date variable="issued"/></layout></bibliography>'
    "</style>"
)


def test_parse_csl(tmp_path) -> None:
    f = tmp_path / "apa.csl"
    f.write_text(_CSL, encoding="utf-8")
    out = pt.parse(f)
    assert out["kind"] == "csl"
    assert out["title"] == "APA"
    assert out["locale"] == "en-US"
    assert out["class"] == "in-text"
    assert any(e["element"] == "names" for e in out["bibliography_layout"])


def test_parse_main_writes_out(tmp_path) -> None:
    f = tmp_path / "acl.tex"
    f.write_text(_TEX, encoding="utf-8")
    out_file = tmp_path / "parsed.json"
    rc = pt.main([str(f), "--out", str(out_file)])
    assert rc == 0
    data = json.loads(out_file.read_text(encoding="utf-8"))
    assert data["documentclass"] == "article"


# ── compliance_check ─────────────────────────────────────────────────


def test_count_words_cjk_and_latin() -> None:
    out = cc.count_words("深度学习 transformer models")
    assert out["cjk_chars"] == 4
    assert out["latin_words"] == 2
    assert out["total"] == 6


def test_required_sections_found_and_missing() -> None:
    text = "# Introduction\nbody\n# Limitations\nwe discuss limits\n"
    profile = {"required_sections": [{"title": "Introduction"}, {"title": "Ethics Statement"}]}
    out = cc.check_required_sections(text, profile["required_sections"])
    assert out["found"] == ["Introduction"]
    assert out["missing"] == ["Ethics Statement"]


def test_word_cap_exceeded_is_hard_issue() -> None:
    text = "word " * 100
    profile = {"limits": {"word_cap": 50}}
    rep = cc.check(text, profile)
    assert rep["ok"] is False
    assert any("字数超限" in i for i in rep["issues"])


def test_missing_required_section_is_hard_issue() -> None:
    text = "# Introduction\nbody\n"
    profile = {"required_sections": [{"title": "Limitations"}]}
    rep = cc.check(text, profile)
    assert rep["ok"] is False
    assert any("缺少必需章节" in i for i in rep["issues"])


def test_clean_manuscript_passes() -> None:
    text = "# Introduction\nbody\n# Limitations\nlimits\n"
    profile = {
        "limits": {"word_cap": 1000},
        "required_sections": [{"title": "Introduction"}, {"title": "Limitations"}],
        "citations": {"system": "numeric"},
    }
    rep = cc.check(text, profile)
    assert rep["ok"] is True
    assert rep["issues"] == []


def test_citation_sampling_numeric_and_keyed() -> None:
    numeric = cc.sample_citations("see [1] and [2,3] and [4-6]", "numeric")
    assert numeric["detected_pattern"] == "numeric"
    assert numeric["numeric_count"] == 3
    keyed = cc.sample_citations("see \\cite{a,b} and \\citep{c}", "author-year")
    assert keyed["keyed_count"] == 2


def test_anonymization_flags_for_human() -> None:
    text = "Contact alice@university.edu\nAcknowledgements: thanks.\nFunded by grant No. 12345678."
    out = cc.scan_anonymization(text, double_blind=True)
    assert out["double_blind"] is True
    kinds = {f["kind"] for f in out["flags"]}
    assert {"email", "acknowledgement", "grant/funding"} <= kinds
    # flags are advisory (交人), not hard issues by themselves
    rep = cc.check(text, {"limits": {"double_blind": True}})
    assert rep["checks"]["anonymization"]["flag_count"] >= 3


def test_compliance_main_exit_codes(tmp_path) -> None:
    m = tmp_path / "paper.md"
    m.write_text("# Introduction\nbody\n# Limitations\nlimits\n", encoding="utf-8")
    profile = {"limits": {"word_cap": 1000}, "required_sections": [{"title": "Limitations"}]}
    p = tmp_path / "profile.json"
    p.write_text(json.dumps(profile), encoding="utf-8")
    out_file = tmp_path / "compliance.json"
    assert cc.main([str(m), "--profile", str(p), "--out", str(out_file)]) == 0
    assert json.loads(out_file.read_text(encoding="utf-8"))["ok"] is True

    # exceed the cap → exit 1
    p.write_text(json.dumps({"limits": {"word_cap": 1}}), encoding="utf-8")
    assert cc.main([str(m), "--profile", str(p)]) == 1