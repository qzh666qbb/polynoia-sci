#!/usr/bin/env python3
"""Deterministic venue-compliance check (spec 02 §2.7 / 08 §8.8).

Script-based, NOT LLM-self-discipline: before delivery, mechanically verify the
manuscript against the frozen template profile. Stdlib-only.

Checks:
* word count vs profile.limits.word_cap (CJK chars + latin words).
* required sections presence (profile.required_sections[].title, normalized).
* citation-format sampling (style from profile.citations.system) → count + samples
  for human spot-check (does NOT judge correctness, only surfaces the pattern).
* anonymization scan (double-blind): emails / acknowledgements / grant numbers /
  funding text → FLAG for human review, never auto-delete (02 §2.7).

Page count needs the compiled PDF (pdfinfo / pymupdf) — out of scope for this
stdlib script; the skill SOP runs it separately when a TeX environment exists.

Usage:
    python compliance_check.py <manuscript> --profile profile.json [--out FILE]
                               [--format json|text]
Exit 0 if no hard issues, else 1.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

_CJK = re.compile(r"[一-鿿]")
_LATIN_WORD = re.compile(r"[A-Za-z0-9]+(?:['’\-][A-Za-z0-9]+)*")

_CITE_NUMERIC = re.compile(r"\[(\d+(?:\s*[,，\-–]\s*\d+)*)\]")
_CITE_KEYED = re.compile(r"\\(?:cite|citep|citet|textcite|parencite|footcite|autocite)\*?(?:\[[^\]]*\])*\{([^}]+)\}")
_CITE_PANDOC = re.compile(r"\[-?@([^\]]+)\]")
_CITE_AUTHOR_YEAR = re.compile(r"\(([A-Z][A-Za-z'’\-]+(?:\s+(?:et\s+al\.?|and\s+[A-Z][A-Za-z'’\-]+))?),?\s+(19|20)\d{2}\)")

_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_ACK = re.compile(r"acknowledg|致谢|謝辞", re.IGNORECASE)
_GRANT = re.compile(
    r"(?:grant|funded\s+by|funding|supported\s+by|基金|资助|資助|项目编号|項目編號|No\.\s*\d{4,})",
    re.IGNORECASE,
)


def count_words(text: str) -> dict:
    cjk = len(_CJK.findall(text))
    latin = len(_LATIN_WORD.findall(text))
    return {"cjk_chars": cjk, "latin_words": latin, "total": cjk + latin}


def _norm(s: str) -> str:
    s = (s or "").lower()
    s = re.sub(r"[^\w\s]", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


def check_required_sections(text: str, required: list) -> dict:
    norm_text = _norm(text)
    missing, found = [], []
    for item in required or []:
        title = item.get("title") if isinstance(item, dict) else str(item)
        if not title:
            continue
        if _norm(title) and _norm(title) in norm_text:
            found.append(title)
        else:
            missing.append(title)
    return {"required": len(required or []), "found": found, "missing": missing}


def sample_citations(text: str, system: str | None) -> dict:
    numeric = _CITE_NUMERIC.findall(text)
    keyed = _CITE_KEYED.findall(text)
    pandoc = _CITE_PANDOC.findall(text)
    author_year = _CITE_AUTHOR_YEAR.findall(text)
    detected = None
    samples: list[str] = []
    if system == "numeric" or (numeric and not keyed and not pandoc):
        detected = "numeric"
        samples = [f"[{n}]" for n in numeric[:8]]
    elif keyed or pandoc:
        detected = "keyed (latex/pandoc)"
        samples = (keyed + pandoc)[:8]
    elif author_year:
        detected = "author-year"
        samples = [f"{a}, {y}" for a, y in author_year[:8]]
    elif numeric:
        detected = "numeric"
        samples = [f"[{n}]" for n in numeric[:8]]
    return {
        "declared_system": system,
        "detected_pattern": detected,
        "numeric_count": len(numeric),
        "keyed_count": len(keyed) + len(pandoc),
        "author_year_count": len(author_year),
        "samples": samples,
        "note": "抽样供人工核对格式一致性；脚本不判定引用正确性（用 verify_citations）。",
    }


def scan_anonymization(text: str, double_blind: bool) -> dict:
    lines = text.splitlines()
    flags = []
    for i, ln in enumerate(lines, start=1):
        for label, rx in (("email", _EMAIL), ("acknowledgement", _ACK), ("grant/funding", _GRANT)):
            m = rx.search(ln)
            if m:
                flags.append({"line": i, "kind": label, "match": m.group(0)[:80], "snippet": ln.strip()[:120]})
    return {
        "double_blind": bool(double_blind),
        "flag_count": len(flags),
        "flags": flags[:50],
        "note": "匿名化疑似残留 → 标记交人复核，不自动删除 (02 §2.7)。" if flags else "未发现明显匿名化残留。",
    }


def check(manuscript: str, profile: dict) -> dict:
    limits = (profile or {}).get("limits") or {}
    citations = (profile or {}).get("citations") or {}
    required = (profile or {}).get("required_sections") or []

    words = count_words(manuscript)
    sections = check_required_sections(manuscript, required)
    cites = sample_citations(manuscript, citations.get("system"))
    anon = scan_anonymization(manuscript, limits.get("double_blind", False))

    issues = []
    word_cap = limits.get("word_cap")
    if isinstance(word_cap, int) and word_cap > 0 and words["total"] > word_cap:
        issues.append(f"字数超限: {words['total']} > word_cap {word_cap}")
    abstract_cap = limits.get("abstract_word_cap")
    if isinstance(abstract_cap, int) and abstract_cap > 0:
        m = re.search(r"(?is)\babstract\b[:\s—-]*(.{40,}?)(?=\n\s*(?:1[\s.]|introduction|keywords|index terms))", manuscript)
        if m:
            ac = count_words(m.group(1))["total"]
            if ac > abstract_cap:
                issues.append(f"摘要字数超限: {ac} > abstract_word_cap {abstract_cap}")
    for title in sections["missing"]:
        issues.append(f"缺少必需章节: {title}")

    return {
        "ok": not issues,
        "issues": issues,
        "checks": {
            "word_count": words,
            "required_sections": sections,
            "citations": cites,
            "anonymization": anon,
        },
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Deterministic venue-compliance check.")
    ap.add_argument("manuscript", help="Manuscript text file (.md/.tex/.txt).")
    ap.add_argument("--profile", help="Frozen profile.json (limits/required_sections/citations).")
    ap.add_argument("--out", help="Write result to this file instead of stdout.")
    ap.add_argument("--format", choices=["json", "text"], default="json")
    args = ap.parse_args(argv)

    mpath = Path(args.manuscript)
    if not mpath.is_file():
        print(f"manuscript not found: {mpath}", file=sys.stderr)
        return 2
    manuscript = mpath.read_text(encoding="utf-8", errors="ignore")
    profile = {}
    if args.profile:
        ppath = Path(args.profile)
        if ppath.is_file():
            try:
                profile = json.loads(ppath.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                print(f"profile parse error: {exc}", file=sys.stderr)
                return 2
    result = check(manuscript, profile)
    if args.format == "json":
        text = json.dumps(result, ensure_ascii=False, indent=2)
    else:
        lines = [f"ok: {result['ok']}"]
        lines += [f"ISSUE: {i}" for i in result["issues"]]
        lines.append(f"words: {result['checks']['word_count']['total']}")
        lines.append(f"missing sections: {result['checks']['required_sections']['missing']}")
        lines.append(f"anonymization flags: {result['checks']['anonymization']['flag_count']}")
        text = "\n".join(lines)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        print(text)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())