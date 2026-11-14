#!/usr/bin/env python3
"""Full-text consistency pass — deterministic checks (blueprint §2.7).

Parallel section drafting drifts in terminology / notation / numbering. This
script does the MECHANICAL part of the refinement pass so it costs no model
context: it extracts citation keys, bibliography entries, LaTeX cross-refs and
a term inventory, then reports mismatches as a compact JSON document. The
writer/coordinator reads the report and fixes the flagged items; the LLM-only
checks (abstract↔conclusion alignment, faithful paraphrase, language polish)
stay in the SKILL.md refinement checklist.

What it checks (hard issues → exit 1):
  · citations: inline keys cited but missing from the bibliography (dangling),
    and bibliography entries never cited (uncited).
  · latex_refs: \\ref/\\eqref/\\autoref/\\cref pointing at an undefined \\label,
    and duplicate \\label definitions.
  · numbered: [n] inline citations out of range of a numbered \\bibitem list.

Advisory (does NOT fail the run):
  · terms: acronym inventory + case/space/hyphen variant clusters that may be
    terminology drift (e.g. "GraphRAG" / "Graph RAG" / "graph-rag").

Usage:
    python consistency_check.py MANUSCRIPT [--bib BIB] [--glossary TERMS]
                                [--out REPORT.json] [--format json|text]

MANUSCRIPT/ BIB may be .md or .tex. If --bib is omitted, bibliography entries
are read from the manuscript itself (\\bibitem / BibTeX). --glossary is an
optional canonical-term list (one term per line); when given, the report also
flags which canonical terms never appear. Stdlib only; Python 3.10+.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

# ── Citation extraction ──────────────────────────────────────────────
# Keyed LaTeX citations: \cite{a,b}, \citep, \citet, \textcite, \nocite, \parencite.
_LATEX_CITE = re.compile(
    r"\\(?:no)?cite[pt]?\*?(?:\[[^\]]*\])*\{([^}]+)\}"
    r"|\\(?:textcite|parencite|autocite|footcite)\*?(?:\[[^\]]*\])*\{([^}]+)\}"
)
# Pandoc / Markdown keyed citations: [@key], [@a; @b], [-@key] (suppress-author).
_PANDOC_CITE = re.compile(r"\[-?@([^\]]+)\]")
# Numeric inline citations: [1], [1,2], [1-3], [1, 2-4] (digits only).
_NUMERIC_CITE = re.compile(r"\[(\d+(?:\s*[,–-]\s*\d+)*)\]")
# Bibliography keys: \bibitem{key} and BibTeX @type{key, .
_BIBITEM = re.compile(r"\\bibitem(?:\[[^\]]*\])?\{([^}]+)\}")
_BIBTEX = re.compile(r"@\w+\s*\{\s*([^,\s]+)\s*,")


def _split_keys(raw: str) -> list[str]:
    return [k.strip() for k in raw.split(",") if k.strip()]


def extract_citation_keys(text: str) -> set[str]:
    keys: set[str] = set()
    for m in _LATEX_CITE.finditer(text):
        raw = m.group(1) or m.group(2) or ""
        keys.update(_split_keys(raw))
    for m in _PANDOC_CITE.finditer(text):
        for part in m.group(1).split(";"):
            # strip suppress-author '-' and the '@' sigil on subsequent keys
            part = part.strip().lstrip("-@").strip()
            # drop locator suffixes like "@key p. 3" → keep leading key token
            if part:
                keys.add(part.split()[0])
    return keys


def extract_numeric_citations(text: str) -> set[int]:
    nums: set[int] = set()
    for m in _NUMERIC_CITE.finditer(text):
        for token in re.split(r"[,]", m.group(1)):
            token = token.strip()
            range_m = re.match(r"(\d+)\s*[–-]\s*(\d+)", token)
            if range_m:
                lo, hi = int(range_m.group(1)), int(range_m.group(2))
                if lo <= hi and hi - lo < 1000:  # guard absurd ranges
                    nums.update(range(lo, hi + 1))
            elif token.isdigit():
                nums.add(int(token))
    return nums


def extract_bib_keys(text: str) -> tuple[set[str], int]:
    """Return (keyed bib entries, count of numbered \\bibitem entries)."""
    keys = {m.group(1).strip() for m in _BIBITEM.finditer(text)}
    keys.update(m.group(1).strip() for m in _BIBTEX.finditer(text))
    numbered = len(_BIBITEM.findall(text))
    return keys, numbered


# ── LaTeX cross-references ───────────────────────────────────────────
_LABEL = re.compile(r"\\label\{([^}]+)\}")
_REF = re.compile(r"\\(?:eqref|autoref|cref|Cref|ref|pageref)\*?\{([^}]+)\}")


def extract_labels_refs(text: str) -> tuple[list[str], set[str]]:
    labels = [m.group(1).strip() for m in _LABEL.finditer(text)]
    refs: set[str] = set()
    for m in _REF.finditer(text):
        refs.update(_split_keys(m.group(1)))
    return labels, refs


# ── Term inventory + drift (glossary-anchored, deterministic) ────────
_ACRONYM = re.compile(r"\b[A-Z][A-Z0-9]{1,}\b")  # RCS, GPT, LLM2 …


def _skeleton(term: str) -> str:
    return re.sub(r"[^a-z0-9]", "", term.lower())


def _term_pattern(term: str) -> re.Pattern:
    """Case-insensitive pattern matching a term with flexible space/hyphen
    separators, so 'Graph RAG' also matches 'graph-rag' / 'GRAPH RAG'."""
    words = [w for w in re.split(r"[ \-]+", term) if w]
    body = r"[ \-]+".join(re.escape(w) for w in words)
    return re.compile(r"\b" + body + r"\b", re.IGNORECASE)


def extract_terms(text: str, glossary: list[str] | None = None) -> dict:
    """Acronym inventory (a review aid) + glossary coverage/drift.

    Drift detection is anchored to the FROZEN glossary: for each canonical term
    we collect every surface form in the text that normalizes to it but differs
    in case/spacing/hyphenation. Without a glossary there is no authoritative
    term list, so we only surface the acronym inventory for the writer to review
    (free-floating phrase clustering is too noisy to be deterministic)."""
    acronyms = Counter(_ACRONYM.findall(text))
    out: dict = {"acronyms": dict(acronyms.most_common())}
    if glossary:
        missing: list[str] = []
        variants: list[dict] = []
        for term in glossary:
            if not term:
                continue
            pat = _term_pattern(term)
            surfaces = set(pat.findall(text))
            if not surfaces:
                missing.append(term)
                continue
            differing = sorted(s for s in surfaces if s != term)
            if differing:
                variants.append({"canonical": term, "forms": differing})
        out["glossary_missing"] = missing
        out["glossary_variants"] = variants
    return out


# ── Report assembly ──────────────────────────────────────────────────
def check(manuscript: str, bib: str | None = None, glossary: list[str] | None = None) -> dict:
    bib_text = bib if bib is not None else manuscript
    cited = extract_citation_keys(manuscript)
    bib_keys, numbered = extract_bib_keys(bib_text)
    numeric = extract_numeric_citations(manuscript)
    labels, refs = extract_labels_refs(manuscript)

    issues: list[str] = []

    # A numbered bibliography (\bibitem + [n] inline) cites by POSITION, not by
    # key — so the keyed "uncited" comparison is meaningless there and would
    # false-flag every entry. Detect that style and rely on the range check.
    numbered_style = bool(numeric) and numbered > 0

    # Citation ↔ bibliography (keyed). Only meaningful when a bib exists.
    citations: dict = {"cited_keys": sorted(cited), "bib_keys": sorted(bib_keys)}
    if bib_keys:
        dangling = sorted(cited - bib_keys)
        citations["dangling"] = dangling
        if dangling:
            issues.append(f"{len(dangling)} cited key(s) missing from bibliography: {dangling}")
        if numbered_style:
            citations["uncited"] = []
            citations["note"] = "numbered style (\\bibitem + [n]); entries cited by position"
        else:
            uncited = sorted(bib_keys - cited)
            citations["uncited"] = uncited
            if uncited:
                issues.append(f"{len(uncited)} bibliography entry/entries never cited: {uncited}")
    else:
        citations["note"] = "no keyed bibliography detected (\\bibitem / BibTeX); keyed check skipped"

    # Numbered [n] citations vs a numbered \bibitem list.
    numbered_report: dict = {"bibitem_count": numbered, "inline_numbers": sorted(numeric)}
    if numbered and numeric:
        out_of_range = sorted(n for n in numeric if n < 1 or n > numbered)
        numbered_report["out_of_range"] = out_of_range
        if out_of_range:
            issues.append(f"numeric citation(s) out of range [1..{numbered}]: {out_of_range}")

    # LaTeX cross-refs.
    label_counts = Counter(labels)
    duplicate_labels = sorted(l for l, c in label_counts.items() if c > 1)
    undefined_refs = sorted(refs - set(labels))
    latex_refs = {
        "labels": sorted(set(labels)),
        "refs": sorted(refs),
        "duplicate_labels": duplicate_labels,
        "undefined_refs": undefined_refs,
    }
    if duplicate_labels:
        issues.append(f"duplicate \\label(s): {duplicate_labels}")
    if undefined_refs:
        issues.append(f"\\ref to undefined label(s): {undefined_refs}")

    terms = extract_terms(manuscript, glossary)
    if terms.get("glossary_missing"):
        issues.append(f"glossary term(s) never used: {terms['glossary_missing']}")

    return {
        "ok": not issues,
        "issues": issues,
        "citations": citations,
        "numbered": numbered_report,
        "latex_refs": latex_refs,
        "terms": terms,
    }


def _text_report(report: dict) -> str:
    lines = ["Consistency pass: " + ("OK — no hard issues" if report["ok"] else "ISSUES FOUND")]
    for issue in report["issues"]:
        lines.append(f"  ✗ {issue}")
    cit = report["citations"]
    lines.append(f"  citations: {len(cit['cited_keys'])} cited / {len(cit['bib_keys'])} in bib")
    lr = report["latex_refs"]
    lines.append(f"  latex: {len(lr['labels'])} labels / {len(lr['refs'])} refs")
    variants = report["terms"].get("glossary_variants", [])
    if variants:
        lines.append(f"  term drift (glossary): {len(variants)} canonical term(s) with variant spellings (review)")
        for v in variants[:10]:
            lines.append(f"    · {v['canonical']} → {' / '.join(v['forms'])}")
    if report["terms"].get("glossary_missing"):
        lines.append(f"  glossary missing: {report['terms']['glossary_missing']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Deterministic full-text consistency pass.")
    ap.add_argument("manuscript", help="manuscript file (.md / .tex)")
    ap.add_argument("--bib", help="bibliography file (default: read from manuscript)")
    ap.add_argument("--glossary", help="canonical-term list, one term per line")
    ap.add_argument("--out", help="write JSON report to this file (default: stdout)")
    ap.add_argument("--format", choices=["json", "text"], default="json")
    args = ap.parse_args(argv)

    manuscript = Path(args.manuscript).read_text("utf-8", errors="replace")
    bib = Path(args.bib).read_text("utf-8", errors="replace") if args.bib else None
    glossary = None
    if args.glossary:
        glossary = [
            ln.strip()
            for ln in Path(args.glossary).read_text("utf-8", errors="replace").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]

    report = check(manuscript, bib, glossary)
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(payload, "utf-8")
    if args.format == "text":
        print(_text_report(report))
    elif not args.out:
        print(payload)
    else:
        print(_text_report(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())