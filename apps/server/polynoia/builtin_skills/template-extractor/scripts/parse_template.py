#!/usr/bin/env python3
"""Deterministic venue-template structure parser (spec 08 §8.5 step 1).

Stdlib-only structural extraction that runs BEFORE the LLM fill-in, so the
extractor skill grounds its profile in real template facts instead of guessing:

* .tex / .zip LaTeX pack → documentclass, usepackage list, section skeleton,
  bibliographystyle, page/word-limit comment hints, .cls/.sty asset inventory.
* .docx → styles.xml heading levels / fonts / page margins (zipfile + XML).
* .csl → citation / bibliography layout + locale (XML).
* .pdf → structural text is NOT parsed here (needs PyMuPDF); the script emits a
  ``needs_text`` hint so the skill falls back to the server PDF ingest or asks
  the user to paste the guideline. Honest dependency boundary (08 §8.12①②).

This script only REPORTS what it can deterministically see. It never invents
fields; anything unparsed is left for the LLM step with an explicit open question.

Usage:
    python parse_template.py <file-or-dir> [--format json|text] [--out FILE]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

# ── LaTeX ────────────────────────────────────────────────────────────

_DOCUMENTCLASS = re.compile(r"\\documentclass\s*(?:\[([^\]]*)\])?\s*\{([^}]+)\}")
_USEPACKAGE = re.compile(r"\\usepackage\s*(?:\[([^\]]*)\])?\s*\{([^}]+)\}")
_SECTION = re.compile(r"\\(section|subsection|subsubsection)\*?\s*\{([^}]+)\}")
_BIBSTYLE = re.compile(r"\\bibliographystyle\s*\{([^}]+)\}")
_BIBCMD = re.compile(r"\\(bibliography|addbibresource|printbibliography)\b")
_COMMENT = re.compile(r"%[^\n]*")
_LIMIT_HINT = re.compile(r"\b(\d+)\s*(pages?|pp\.?|words?|字数|页)\b", re.IGNORECASE)


def parse_tex(text: str) -> dict:
    sections = []
    for m in _SECTION.finditer(text):
        sections.append({"level": m.group(1), "title": m.group(2).strip()})
    packages = []
    for m in _USEPACKAGE.finditer(text):
        for pkg in m.group(2).split(","):
            pkg = pkg.strip()
            if pkg:
                packages.append(pkg)
    dc = _DOCUMENTCLASS.search(text)
    bib = _BIBSTYLE.search(text)
    limits = []
    for comment in _COMMENT.findall(text):
        for m in _LIMIT_HINT.finditer(comment):
            limits.append(
                {"value": int(m.group(1)), "unit": m.group(2).lower(), "raw": m.group(0).strip()}
            )
    return {
        "documentclass": dc.group(2).strip() if dc else None,
        "documentclass_options": dc.group(1).strip() if dc and dc.group(1) else None,
        "packages": sorted(set(packages)),
        "sections": sections,
        "bibliographystyle": bib.group(1).strip() if bib else None,
        "bibliography_commands": sorted({m.group(1) for m in _BIBCMD.finditer(text)}),
        "limit_hints": limits,
    }


def _find_main_tex(root: Path) -> Path | None:
    texs = sorted(root.rglob("*.tex"))
    if not texs:
        return None
    # Prefer a .tex that actually has \documentclass (the compile entry).
    for t in texs:
        try:
            if _DOCUMENTCLASS.search(t.read_text(encoding="utf-8", errors="ignore")):
                return t
        except OSError:
            continue
    return texs[0]


def parse_latex_path(path: Path) -> dict:
    if path.suffix.lower() == ".zip":
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            with zipfile.ZipFile(path) as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    target = (dest / info.filename).resolve()
                    try:
                        target.relative_to(dest.resolve())
                    except ValueError:
                        continue  # skip zip-slip entries
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(zf.read(info))
            return _parse_latex_dir(dest)
    if path.is_dir():
        return _parse_latex_dir(path)
    text = path.read_text(encoding="utf-8", errors="ignore")
    out = parse_tex(text)
    out["assets"] = [path.name]
    out["main_tex"] = path.name
    return out


def _parse_latex_dir(root: Path) -> dict:
    main = _find_main_tex(root)
    assets = sorted(
        str(p.relative_to(root)) for p in root.rglob("*") if p.suffix.lower() in {".cls", ".sty", ".bst", ".tex"}
    )
    out: dict = {"assets": assets, "main_tex": str(main.relative_to(root)) if main else None}
    if main is not None:
        out.update(parse_tex(main.read_text(encoding="utf-8", errors="ignore")))
    else:
        out.update({"documentclass": None, "packages": [], "sections": [], "bibliographystyle": None})
    return out


# ── docx ─────────────────────────────────────────────────────────────

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def parse_docx(path: Path) -> dict:
    out: dict = {"headings": [], "fonts": [], "margins_twips": None, "page_size_twips": None}
    try:
        with zipfile.ZipFile(path) as zf:
            if "word/styles.xml" in zf.namelist():
                root = ET.fromstring(zf.read("word/styles.xml"))
                for style in root.iter(f"{_W}style"):
                    name_el = style.find(f"{_W}name")
                    name = name_el.get(f"{_W}val") if name_el is not None else ""
                    if name and re.search(r"heading|标题", name, re.IGNORECASE):
                        sz = style.find(f"{_W}rPr/{_W}sz")
                        out["headings"].append(
                            {
                                "name": name,
                                "style_id": style.get(f"{_W}styleId"),
                                "half_points": int(sz.get(f"{_W}val")) if sz is not None else None,
                            }
                        )
                    rfonts = style.find(f"{_W}rPr/{_W}rFonts")
                    if rfonts is not None:
                        ascii_font = rfonts.get(f"{_W}ascii")
                        if ascii_font and ascii_font not in out["fonts"]:
                            out["fonts"].append(ascii_font)
            if "word/document.xml" in zf.namelist():
                doc = ET.fromstring(zf.read("word/document.xml"))
                pgmar = doc.find(f".//{_W}pgMar")
                if pgmar is not None:
                    out["margins_twips"] = {
                        k: pgmar.get(f"{_W}{k}") for k in ("top", "bottom", "left", "right")
                    }
                pgsz = doc.find(f".//{_W}pgSz")
                if pgsz is not None:
                    out["page_size_twips"] = {
                        "w": pgsz.get(f"{_W}w"), "h": pgsz.get(f"{_W}h")
                    }
    except (zipfile.BadZipFile, ET.ParseError, OSError) as exc:
        out["error"] = str(exc)
    return out


# ── CSL ──────────────────────────────────────────────────────────────

_CSL = "{http://purl.org/net/xbiblio/csl}"


def _csl_layout_text(el) -> str:
    if el is None:
        return ""
    parts = []
    for child in el.iter():
        tag = child.tag.replace(_CSL, "")
        if tag in {"text", "number", "names", "date", "label", "group"}:
            attrs = {k.replace(_CSL, ""): v for k, v in child.attrib.items()}
            parts.append({"element": tag, **attrs})
    return parts


def parse_csl(path: Path) -> dict:
    out: dict = {"title": None, "citation_layout": [], "bibliography_layout": [], "locale": None}
    try:
        root = ET.parse(path).getroot()
        title = root.find(f".//{_CSL}info/{_CSL}title")
        out["title"] = title.text if title is not None else None
        out["citation_layout"] = _csl_layout_text(root.find(f".//{_CSL}citation/{_CSL}layout"))
        out["bibliography_layout"] = _csl_layout_text(
            root.find(f".//{_CSL}bibliography/{_CSL}layout")
        )
        out["locale"] = root.get("default-locale")
        out["class"] = root.get("class")
    except (ET.ParseError, OSError) as exc:
        out["error"] = str(exc)
    return out


# ── dispatch ─────────────────────────────────────────────────────────


def parse(path: Path) -> dict:
    suffix = path.suffix.lower()
    if suffix in {".tex", ".zip"} or path.is_dir():
        return {"kind": "latex", **parse_latex_path(path)}
    if suffix == ".docx":
        return {"kind": "docx", **parse_docx(path)}
    if suffix == ".csl":
        return {"kind": "csl", **parse_csl(path)}
    if suffix == ".pdf":
        return {
            "kind": "pdf",
            "needs_text": True,
            "note": "PDF 结构需文本抽取：用服务器 PDF ingest（pymupdf）或请用户粘贴指南文本，再走 LLM 提取。",
        }
    return {"kind": "unknown", "note": f"未识别的模版类型: {suffix}"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Deterministic venue-template structure parser.")
    ap.add_argument("path", help="Template file (.tex/.zip/.docx/.csl/.pdf) or unpacked dir.")
    ap.add_argument("--format", choices=["json", "text"], default="json")
    ap.add_argument("--out", help="Write result to this file instead of stdout.")
    args = ap.parse_args(argv)

    path = Path(args.path)
    if not path.exists():
        print(f"path not found: {path}", file=sys.stderr)
        return 2
    result = parse(path)
    if args.format == "json":
        text = json.dumps(result, ensure_ascii=False, indent=2)
    else:
        text = "\n".join(f"{k}: {v}" for k, v in result.items())
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())