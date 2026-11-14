"""Tests for the academic-writing bundled consistency script (blueprint §2.7).

The script is a deterministic, stdlib-only refinement aid shipped inside the
skill folder. We import it by path (it is not an installed package) and exercise
the mechanical checks: citation↔bibliography, numbered citations, LaTeX
cross-refs, term-drift inventory, glossary coverage, and the CLI exit contract.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from polynoia.skills import BUILTIN_SKILLS_DIR

_SCRIPT = BUILTIN_SKILLS_DIR / "academic-writing" / "scripts" / "consistency_check.py"
_spec = importlib.util.spec_from_file_location("consistency_check", _SCRIPT)
cc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cc)


def test_script_is_bundled_with_skill() -> None:
    assert _SCRIPT.is_file(), "consistency script must ship inside the skill folder"


def test_script_bearing_skills_are_native_safe() -> None:
    """The bundled script only reaches the agent sandbox if its skill folder is
    delivered natively (native-safe name/description). If academic-writing ever
    fails the portability gate it falls back to inline text and the script is
    lost — guard both the script-bearing skill and the delivery skill."""
    from polynoia.skills import native_skill_package_name

    assert native_skill_package_name("academic-writing") == "academic-writing"
    assert native_skill_package_name("scientific-delivery") == "scientific-delivery"


# ── Citation ↔ bibliography ──────────────────────────────────────────


def test_keyed_citation_dangling_and_uncited() -> None:
    text = "See \\cite{a,b} and \\citep{c}. \\bibitem{a} A. \\bibitem{b} B. \\bibitem{d} D."
    rep = cc.check(text)
    assert rep["ok"] is False
    assert rep["citations"]["dangling"] == ["c"]
    assert rep["citations"]["uncited"] == ["d"]


def test_clean_keyed_citations_pass() -> None:
    text = "See \\cite{a,b}. \\bibitem{a} A. \\bibitem{b} B."
    rep = cc.check(text)
    assert rep["ok"] is True
    assert rep["citations"]["dangling"] == []
    assert rep["citations"]["uncited"] == []


def test_pandoc_citations_and_bibtex_bib() -> None:
    text = "Prior work [@smith2020; @lee2021] and [-@old]."
    bib = "@article{smith2020, title={X}}\n@inproceedings{lee2021, title={Y}}"
    rep = cc.check(text, bib=bib)
    assert set(rep["citations"]["cited_keys"]) == {"smith2020", "lee2021", "old"}
    assert rep["citations"]["dangling"] == ["old"]
    assert rep["citations"]["uncited"] == []


def test_no_bibliography_skips_keyed_check() -> None:
    rep = cc.check("We cite \\cite{a} but there is no bib here.")
    assert "note" in rep["citations"]
    assert "dangling" not in rep["citations"]
    assert rep["ok"] is True  # nothing hard-fails without a bib


def test_multkey_cite_splits_commas() -> None:
    keys = cc.extract_citation_keys("\\cite{a, b,c} \\citet{d}")
    assert keys == {"a", "b", "c", "d"}


# ── Numbered citations ───────────────────────────────────────────────


def test_numeric_citation_out_of_range() -> None:
    text = "Results [1] and [2-4] and [9]. \\bibitem{a} A. \\bibitem{b} B. \\bibitem{c} C."
    rep = cc.check(text)
    assert rep["numbered"]["bibitem_count"] == 3
    assert rep["numbered"]["out_of_range"] == [4, 9]
    assert rep["ok"] is False


def test_numeric_citation_in_range_passes() -> None:
    text = "See [1] and [2,3]. \\bibitem{a} A. \\bibitem{b} B. \\bibitem{c} C."
    rep = cc.check(text)
    assert rep["numbered"]["out_of_range"] == []
    assert rep["ok"] is True


def test_numeric_range_expansion() -> None:
    assert cc.extract_numeric_citations("[1-3] and [5,7]") == {1, 2, 3, 5, 7}


# ── LaTeX cross-references ───────────────────────────────────────────


def test_undefined_ref_and_duplicate_label() -> None:
    text = (
        "\\label{fig:1} \\label{fig:1} "
        "\\ref{fig:1} \\eqref{eq:2} \\autoref{fig:missing}"
    )
    rep = cc.check(text)
    assert rep["latex_refs"]["duplicate_labels"] == ["fig:1"]
    assert rep["latex_refs"]["undefined_refs"] == ["eq:2", "fig:missing"]
    assert rep["ok"] is False


def test_clean_labels_refs_pass() -> None:
    text = "\\label{fig:1} \\label{eq:2} \\ref{fig:1} \\eqref{eq:2}"
    rep = cc.check(text)
    assert rep["latex_refs"]["undefined_refs"] == []
    assert rep["latex_refs"]["duplicate_labels"] == []
    assert rep["ok"] is True


# ── Term inventory + drift ───────────────────────────────────────────


def test_glossary_variant_drift_is_advisory() -> None:
    text = "We use Graph RAG. The graph-rag pipeline is fast. GRAPH RAG scales."
    rep = cc.check(text, glossary=["Graph RAG"])
    variants = rep["terms"]["glossary_variants"]
    assert len(variants) == 1
    assert variants[0]["canonical"] == "Graph RAG"
    assert set(variants[0]["forms"]) == {"graph-rag", "GRAPH RAG"}
    # Case/separator drift is advisory (may be intentional): no hard issue.
    assert rep["terms"]["glossary_missing"] == []
    assert rep["ok"] is True


def test_acronym_inventory() -> None:
    rep = cc.check("RCS scores evidence. The LLM uses RCS. GPT too.")
    assert rep["terms"]["acronyms"]["RCS"] == 2
    assert "LLM" in rep["terms"]["acronyms"]


def test_glossary_missing_terms() -> None:
    rep = cc.check("We discuss transformer models.", glossary=["transformer", "attention"])
    assert rep["terms"]["glossary_missing"] == ["attention"]
    assert rep["ok"] is False  # a frozen glossary term never used is a hard issue


def test_glossary_all_present_passes() -> None:
    rep = cc.check("transformer and attention", glossary=["transformer", "attention"])
    assert rep["terms"]["glossary_missing"] == []
    assert rep["ok"] is True


# ── CLI contract ─────────────────────────────────────────────────────


def test_main_exit_codes_and_out_file(tmp_path: Path) -> None:
    bad = tmp_path / "bad.tex"
    bad.write_text("\\cite{missing}. \\bibitem{a} A.", "utf-8")
    out = tmp_path / "report.json"
    code = cc.main([str(bad), "--out", str(out)])
    assert code == 1
    report = json.loads(out.read_text("utf-8"))
    assert report["citations"]["dangling"] == ["missing"]

    good = tmp_path / "good.tex"
    good.write_text("\\cite{a}. \\bibitem{a} A.", "utf-8")
    assert cc.main([str(good), "--format", "text"]) == 0


def test_main_separate_bib_and_glossary(tmp_path: Path) -> None:
    ms = tmp_path / "ms.md"
    ms.write_text("Prior work [@a]. We use attention.", "utf-8")
    bib = tmp_path / "refs.bib"
    bib.write_text("@article{a, title={X}}", "utf-8")
    glossary = tmp_path / "terms.txt"
    glossary.write_text("# canonical\nattention\ntransformer\n", "utf-8")
    out = tmp_path / "r.json"
    code = cc.main([str(ms), "--bib", str(bib), "--glossary", str(glossary), "--out", str(out)])
    assert code == 1  # glossary term "transformer" missing
    report = json.loads(out.read_text("utf-8"))
    assert report["citations"]["dangling"] == []
    assert report["terms"]["glossary_missing"] == ["transformer"]