"""Writing-quality evaluation set + runner (writing blueprint §7 / §13.4 P1-D).

The blueprint's thesis: "写得好" must be MEASURABLE, and the writing metrics
must land in the SAME quality panel as the agent benchmark (§7: 质量面板客观化,
写作指标并入同一面板). This module is the real backend behind that:

* A **versioned evaluation set** — a document of "论断 → 正确证据块" pairs
  (the LitQA2-style self-built citation/attribution check set), plus the
  citations to verify and an optional manuscript for the consistency pass.
  Sets are disk-authoritative (``files_dir/eval_sets/<set_id>.json``) with a
  bundled seed; a helper builds pairs from the actual local literature library.
* A **runner** that computes the four writing metrics per case:
    - 引用真实率        ``citation_truth_rate``   (verify_citations pass rate)
    - 论断-证据对齐率   ``claim_evidence_alignment`` (human gold / LLM judge / lexical proxy)
    - 一致性检查通过率  ``consistency_pass``      (academic-writing consistency_check)
    - 评审收敛轮数      ``review_rounds``         (recorded process metadata)
* **Panel integration with ZERO new schema**: each case is recorded as a
  ``BenchmarkRunRow`` whose ``case_key`` is namespaced ``writing/<set>/<case>``,
  whose ``checks`` carry the metrics, and whose ``notes`` carry the version /
  variant / discipline / method stamp. They therefore flow into the existing
  ``/api/benchmark/runs`` history and per-agent benchmark average automatically;
  ``aggregate_writing_quality`` reads them back for the panel's writing section.

RED LINE (blueprint §7): every result is stamped with version / date / variant
and the alignment METHOD — never a bare, uncalibrated number. The lexical proxy
is explicitly labelled a proxy; nothing here fabricates experimental data.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.domain.entities import new_ulid
from polynoia.research import citations
from polynoia.research.evidence import EvidenceConfig, EvidenceError, _chat, load_evidence_config
from polynoia.settings import settings
from polynoia.skills import BUILTIN_SKILLS_DIR
from polynoia.storage import repo as storage_repo
from polynoia.storage.models import BenchmarkRunRow

logger = logging.getLogger(__name__)

# ── caliber constants (the red line: version / variant must travel with data) ──
EVAL_SCHEMA_VERSION = "1.0"  # the eval-set DOCUMENT format version
WRITING_CASE_PREFIX = "writing/"  # benchmark case_key namespace for writing evals
PASS_THRESHOLD = 0.8  # composite ≥ this → status=passed (else failed)
ALIGNMENT_PARTIAL = 0.5
LEXICAL_PROXY_THRESHOLD = 0.5  # proxy containment ≥ this → "aligned" (uncalibrated)
MAX_CASES = 200
MAX_EVAL_SET_BYTES = 4 * 1024 * 1024

METRIC_TRUTH = "citation_truth_rate"
METRIC_ALIGNMENT = "claim_evidence_alignment"
METRIC_CONSISTENCY = "consistency_pass"
METRIC_ROUNDS = "review_rounds"
# The three 0..1 quality rates that form the composite (review_rounds is a
# process metric, reported separately — fewer rounds is better, not a rate).
_QUALITY_RATES = (METRIC_TRUTH, METRIC_ALIGNMENT, METRIC_CONSISTENCY)

_VERDICT_SCORE = {"supported": 1.0, "partial": ALIGNMENT_PARTIAL, "not_supported": 0.0}


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# ── consistency_check: load the bundled academic-writing skill script ─────────
# The deterministic consistency pass already ships inside the skill folder; we
# reuse it verbatim (single source of truth) rather than re-implementing it.
_CC_PATH = BUILTIN_SKILLS_DIR / "academic-writing" / "scripts" / "consistency_check.py"
_cc_spec = importlib.util.spec_from_file_location("_writing_eval_consistency", _CC_PATH)
consistency_check = importlib.util.module_from_spec(_cc_spec)
_cc_spec.loader.exec_module(consistency_check)


# ── evaluation-set document model ─────────────────────────────────────────────


class GoldEvidence(BaseModel):
    """The correct evidence block a claim should bind to (paper + page + chunk)."""

    content: str = ""
    literature_id: str | None = None
    chunk_id: str | None = None
    title: str | None = None
    page: int | None = None


class EvalCase(BaseModel):
    case_key: str = Field(min_length=1, max_length=64)
    claim: str = ""  # the 论断 under test
    gold_evidence: GoldEvidence | None = None  # the 正确证据块
    # Human gold label for the claim↔evidence alignment (highest authority).
    alignment_gold: Literal["supported", "partial", "not_supported"] | None = None
    citations: list[dict[str, Any]] = Field(default_factory=list)  # verify_citations input
    inline_keys: list[str] | None = None
    manuscript: str | None = None  # optional full text for the consistency pass
    bib: str | None = None
    glossary: list[str] | None = None
    review_rounds: int | None = None  # recorded 评审收敛轮数 (process metadata)
    note: str = ""


class EvalSet(BaseModel):
    set_id: str = Field(min_length=1, max_length=32, pattern=r"^[a-z0-9][a-z0-9._-]*$")
    version: str = Field(min_length=1, max_length=32)  # caliber version (red line)
    variant: str = Field(default="default", max_length=64)  # e.g. stem-conf / humanities-journal
    discipline: Literal["stem", "humanities", "mixed"] = "mixed"
    description: str = ""
    schema_version: str = EVAL_SCHEMA_VERSION
    created_at: str | None = None
    cases: list[EvalCase] = Field(default_factory=list)


# ── disk-authoritative storage (mirrors literature / templates pattern) ────────


def _eval_sets_root() -> Path:
    return settings.files_dir / "eval_sets"


def bundled_seed_path() -> Path:
    return Path(__file__).resolve().parent / "eval_sets" / "writing-seed-v1.json"


def _safe_set_id(set_id: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", set_id) or len(set_id) > 32:
        raise ValueError(f"invalid set_id: {set_id!r}")
    return set_id


def _parse_eval_set(raw: dict) -> EvalSet:
    es = EvalSet(**raw)
    if len(es.cases) > MAX_CASES:
        raise ValueError(f"eval set exceeds {MAX_CASES} cases")
    return es


def list_eval_sets() -> list[dict]:
    """Bundled seed + every disk set, newest first. Summary only (no cases)."""
    out: list[dict] = []
    seed = bundled_seed_path()
    if seed.is_file():
        try:
            es = _parse_eval_set(json.loads(seed.read_text("utf-8")))
            out.append(_set_summary(es, source="bundled"))
        except (ValueError, OSError, json.JSONDecodeError) as exc:
            logger.warning("bundled eval seed unreadable: %s", exc)
    root = _eval_sets_root()
    if root.is_dir():
        for p in sorted(root.glob("*.json")):
            try:
                es = _parse_eval_set(json.loads(p.read_text("utf-8")))
                out.append(_set_summary(es, source="disk"))
            except (ValueError, OSError, json.JSONDecodeError) as exc:
                logger.warning("eval set %s unreadable: %s", p.name, exc)
    out.sort(key=lambda s: (s.get("created_at") or "", s["set_id"]), reverse=True)
    return out


def _set_summary(es: EvalSet, *, source: str) -> dict:
    return {
        "set_id": es.set_id,
        "version": es.version,
        "variant": es.variant,
        "discipline": es.discipline,
        "description": es.description,
        "schema_version": es.schema_version,
        "created_at": es.created_at,
        "n_cases": len(es.cases),
        "source": source,
    }


def load_eval_set(set_id: str) -> EvalSet | None:
    """Disk set wins over the bundled seed of the same id (disk authority)."""
    _safe_set_id(set_id)
    p = _eval_sets_root() / f"{set_id}.json"
    if p.is_file():
        return _parse_eval_set(json.loads(p.read_text("utf-8")))
    seed = bundled_seed_path()
    if seed.is_file():
        es = _parse_eval_set(json.loads(seed.read_text("utf-8")))
        if es.set_id == set_id:
            return es
    return None


def save_eval_set(es: EvalSet) -> dict:
    _safe_set_id(es.set_id)
    if len(es.cases) > MAX_CASES:
        raise ValueError(f"eval set exceeds {MAX_CASES} cases")
    if not es.created_at:
        es.created_at = _utcnow().isoformat() + "Z"
    root = _eval_sets_root()
    root.mkdir(parents=True, exist_ok=True)
    payload = es.model_dump_json(indent=2)
    if len(payload.encode("utf-8")) > MAX_EVAL_SET_BYTES:
        raise ValueError("eval set too large")
    (root / f"{es.set_id}.json").write_text(payload, "utf-8")
    return _set_summary(es, source="disk")


def delete_eval_set(set_id: str) -> bool:
    _safe_set_id(set_id)
    p = _eval_sets_root() / f"{set_id}.json"
    if p.is_file():
        p.unlink()
        return True
    return False


# ── build a set from the actual local literature library (LitQA2-style) ────────


def _first_sentence(text: str) -> str:
    text = text.strip()
    m = re.split(r"(?<=[.!?。！？])\s+", text, maxsplit=1)
    return (m[0] if m else text)[:300].strip()


async def build_eval_set_from_library(
    session: AsyncSession,
    *,
    set_id: str,
    version: str,
    workspace_id: str | None = None,
    variant: str = "library-built",
    discipline: Literal["stem", "humanities", "mixed"] = "mixed",
    sample: int = 12,
    negative_controls: bool = True,
) -> EvalSet:
    """Construct "论断 → 正确证据块" pairs from real uploaded papers.

    Each sampled chunk yields a POSITIVE case (its opening sentence as the claim,
    the chunk itself as the gold evidence, gold=supported) and, optionally, a
    NEGATIVE control (the same claim paired with a different chunk,
    gold=not_supported). Citations come from the paper's real metadata so the
    truth-rate metric verifies actual references. Labels are derived from how the
    pairs were built — honest ground truth, not fabricated results.
    """
    _safe_set_id(set_id)
    chunks = await storage_repo.list_chunks(session, workspace_id=workspace_id)
    if not chunks:
        raise ValueError("文献库为空, 请先上传文献再构建评测集")
    lits = {it.id: it for it in await storage_repo.list_literature(session, workspace_id=workspace_id)}
    # Deterministic spread-sample across the library (no randomness → reproducible).
    sample = max(1, min(sample, MAX_CASES // 2, len(chunks)))
    step = max(1, len(chunks) // sample)
    picked = chunks[::step][:sample]

    cases: list[EvalCase] = []
    for i, c in enumerate(picked):
        lit = lits.get(c.literature_id)
        claim = _first_sentence(c.content)
        if not claim:
            continue
        evidence = GoldEvidence(
            content=c.content,
            literature_id=c.literature_id,
            chunk_id=c.id,
            title=lit.title if lit else None,
            page=c.page,
        )
        cite: dict[str, Any] = {}
        if lit is not None:
            cite = {
                "key": f"ref{i + 1}",
                "title": lit.title,
                "authors": lit.authors,
                "year": lit.year,
                "doi": lit.doi,
                "source_type": "secondary",
            }
        cases.append(
            EvalCase(
                case_key=f"pos-{i + 1}",
                claim=claim,
                gold_evidence=evidence,
                alignment_gold="supported",
                citations=[cite] if cite else [],
                note="positive control: claim drawn from its own evidence block",
            )
        )
        if negative_controls and len(picked) > 1:
            other = picked[(i + 1) % len(picked)]
            cases.append(
                EvalCase(
                    case_key=f"neg-{i + 1}",
                    claim=claim,
                    gold_evidence=GoldEvidence(
                        content=other.content,
                        literature_id=other.literature_id,
                        chunk_id=other.id,
                        title=lits.get(other.literature_id).title
                        if lits.get(other.literature_id)
                        else None,
                        page=other.page,
                    ),
                    alignment_gold="not_supported",
                    citations=[],
                    note="negative control: claim paired with an unrelated evidence block",
                )
            )
    es = EvalSet(
        set_id=set_id,
        version=version,
        variant=variant,
        discipline=discipline,
        description="从本地文献库自动构建的论断-证据配对评测集（含正/负对照）",
        created_at=_utcnow().isoformat() + "Z",
        cases=cases[:MAX_CASES],
    )
    return es


# ── the alignment judge (human gold → LLM judge → labelled lexical proxy) ──────

_CJK = re.compile(r"[一-鿿]")
_LATIN = re.compile(r"[A-Za-z0-9]+")
_STOP = frozenset(
    "the a an of to in on for and or is are was were be by with as at that this it its "
    "我们 的 了 和 与 在 是 对 中 为 及 等 该 其 之 也 都 而".split()
)


def _tokens(text: str) -> set[str]:
    """Content tokens: CJK characters + latin words (stopwords dropped)."""
    toks = {m.group(0).lower() for m in _LATIN.finditer(text)}
    toks.update(_CJK.findall(text))
    return {t for t in toks if t not in _STOP and len(t) > 0}


def lexical_alignment(claim: str, evidence: str) -> float:
    """Deterministic containment proxy: fraction of claim content tokens present
    in the evidence. UNCALIBRATED — a reproducible stand-in when no evidence model
    or human label is available, always labelled ``lexical-proxy``."""
    ct = _tokens(claim)
    if not ct:
        return 0.0
    et = _tokens(evidence)
    return round(len(ct & et) / len(ct), 4)


_ALIGN_SYSTEM = (
    "你是科研论断-证据对齐评审员。只依据给定的证据块判断论断是否被支持，"
    "绝不引入外部知识。输出严格 JSON，不要输出其他文字。"
)


def llm_alignment(claim: str, evidence: str, cfg: EvidenceConfig) -> dict:
    """LLM judge: supported / partial / not_supported + one-line reason.

    Raises EvidenceError on backend failure (caller falls back to the proxy).
    """
    user = (
        f"论断：{claim}\n\n证据块：\n{evidence[:4000]}\n\n"
        '任务：判断该论断是否被证据块支持。输出 JSON：'
        '{"verdict": "supported|partial|not_supported", "reason": "<一句话依据>"}'
        "\n口径：supported=证据直接支持论断；partial=部分支持/需限定；"
        "not_supported=证据无关或矛盾。"
    )
    raw = _chat(cfg, _ALIGN_SYSTEM, user, max_tokens=300)
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise EvidenceError("对齐评审模型未返回 JSON")
    data = json.loads(text[start : end + 1])
    verdict = str(data.get("verdict") or "").strip().lower()
    if verdict not in _VERDICT_SCORE:
        raise EvidenceError(f"对齐评审 verdict 非法: {verdict!r}")
    return {
        "aligned": verdict == "supported",
        "score": _VERDICT_SCORE[verdict],
        "method": "llm-judge",
        "verdict": verdict,
        "note": str(data.get("reason") or "")[:300],
    }


def judge_alignment(
    claim: str,
    evidence: str,
    cfg: EvidenceConfig,
    gold: str | None = None,
) -> dict:
    """Resolve the alignment judgment by authority: human gold > LLM > proxy.

    The method is ALWAYS recorded so the panel can show the caliber (red line).
    """
    if gold in _VERDICT_SCORE:
        return {
            "aligned": gold == "supported",
            "score": _VERDICT_SCORE[gold],
            "method": "gold-label",
            "verdict": gold,
            "note": "人工标注金标签",
        }
    if cfg.enabled and claim and evidence:
        try:
            return llm_alignment(claim, evidence, cfg)
        except (EvidenceError, ValueError, KeyError) as exc:
            logger.info("alignment LLM judge fell back to proxy: %s", exc)
            proxy = lexical_alignment(claim, evidence)
            return {
                "aligned": proxy >= LEXICAL_PROXY_THRESHOLD,
                "score": proxy,
                "method": "lexical-proxy",
                "verdict": "supported" if proxy >= LEXICAL_PROXY_THRESHOLD else "not_supported",
                "note": f"LLM 评审失败, 退回词面代理（未标定）: {exc}",
            }
    proxy = lexical_alignment(claim, evidence)
    return {
        "aligned": proxy >= LEXICAL_PROXY_THRESHOLD,
        "score": proxy,
        "method": "lexical-proxy",
        "verdict": "supported" if proxy >= LEXICAL_PROXY_THRESHOLD else "not_supported",
        "note": "词面代理（未标定）：建议配置证据模型或人工标注金标签",
    }


# ── per-case runner ───────────────────────────────────────────────────────────


async def run_case(session: AsyncSession, case: EvalCase, *, ecfg: EvidenceConfig) -> dict:
    """Compute the four writing metrics for one case. Missing inputs → metric
    omitted (never fabricated). Returns metrics + checks + composite score."""
    metrics: dict[str, Any] = {}
    checks: list[dict] = []
    methods: dict[str, str] = {}

    # 1) 引用真实率 — verify_citations pass rate over the case's references.
    if case.citations:
        vbatch = await citations.verify_batch(session, case.citations, case.inline_keys)
        truth = vbatch["summary"]["truth_rate"]
        metrics[METRIC_TRUTH] = truth
        checks.append(
            {
                "name": METRIC_TRUTH,
                "ok": truth is not None and truth >= 0.9999,
                "value": truth,
                "detail": f"{vbatch['summary']['verified'] + vbatch['summary']['matched']}"
                f"/{vbatch['summary']['total']} 核验通过",
            }
        )

    # 2) 论断-证据对齐率 — human gold / LLM judge / labelled lexical proxy.
    if case.claim and case.gold_evidence and case.gold_evidence.content:
        align = judge_alignment(case.claim, case.gold_evidence.content, ecfg, case.alignment_gold)
        metrics[METRIC_ALIGNMENT] = align["score"]
        methods[METRIC_ALIGNMENT] = align["method"]
        checks.append(
            {
                "name": METRIC_ALIGNMENT,
                "ok": align["aligned"],
                "value": align["score"],
                "method": align["method"],
                "detail": align["note"],
            }
        )

    # 3) 一致性检查通过率 — the bundled deterministic consistency pass.
    if case.manuscript:
        rep = consistency_check.check(case.manuscript, case.bib, case.glossary)
        metrics[METRIC_CONSISTENCY] = 1.0 if rep["ok"] else 0.0
        checks.append(
            {
                "name": METRIC_CONSISTENCY,
                "ok": rep["ok"],
                "value": metrics[METRIC_CONSISTENCY],
                "detail": "; ".join(rep["issues"])[:500] if rep["issues"] else "无硬性问题",
            }
        )

    # 4) 评审收敛轮数 — recorded process metadata (reported, not scored).
    if case.review_rounds is not None:
        metrics[METRIC_ROUNDS] = case.review_rounds
        checks.append(
            {"name": METRIC_ROUNDS, "ok": True, "value": case.review_rounds, "detail": "评审轮数"}
        )

    rates = [metrics[k] for k in _QUALITY_RATES if metrics.get(k) is not None]
    score = round(sum(rates) / len(rates), 4) if rates else None
    return {
        "case_key": case.case_key,
        "metrics": metrics,
        "methods": methods,
        "checks": checks,
        "score": score,
    }


# ── set runner: records each case into the EXISTING benchmark table ───────────


async def run_eval_set(
    session: AsyncSession,
    es: EvalSet,
    *,
    agent_id: str = "writing-eval",
    adapter_id: str = "eval-harness",
    model: str = "writing-eval",
    workspace_id: str | None = None,
) -> dict:
    """Run every case, persist each as a BenchmarkRunRow (writing/ namespace),
    and return the version/variant-stamped aggregate. Zero new schema."""
    ecfg = await load_evidence_config(session)
    ran_at = _utcnow()
    runs: list[dict] = []
    for case in es.cases:
        result = await run_case(session, case, ecfg=ecfg)
        stamp = {
            "set_id": es.set_id,
            "version": es.version,
            "variant": es.variant,
            "discipline": es.discipline,
            "schema_version": es.schema_version,
            "ran_at": ran_at.isoformat() + "Z",
            "metrics": result["metrics"],
            "methods": result["methods"],
        }
        case_key = f"{WRITING_CASE_PREFIX}{es.set_id}/{case.case_key}"[:64]
        score = result["score"]
        # No scoreable metric → "error" (unmeasurable), NOT "failed" (below
        # standard): absence of evidence ≠ evidence of failure (panel caliber).
        if score is None:
            status = "error"
        elif score >= PASS_THRESHOLD:
            status = "passed"
        else:
            status = "failed"
        row = BenchmarkRunRow(
            id=new_ulid(),
            case_key=case_key,
            agent_id=agent_id[:64],
            adapter_id=adapter_id[:64],
            model=model[:128],
            workspace_id=workspace_id,
            status=status,
            score=score,
            checks=result["checks"],
            notes=json.dumps(stamp, ensure_ascii=False)[:8000],
            started_at=ran_at,
            ended_at=_utcnow(),
        )
        session.add(row)
        runs.append(
            {
                "id": row.id,
                "case_key": case_key,
                "status": row.status,
                "score": score,
                "metrics": result["metrics"],
                "methods": result["methods"],
                "checks": result["checks"],
            }
        )
    await session.commit()
    return _aggregate(es, runs, ran_at)


def _mean(vals: list[float]) -> float | None:
    vals = [v for v in vals if v is not None]
    return round(sum(vals) / len(vals), 4) if vals else None


def _aggregate(es: EvalSet, runs: list[dict], ran_at: datetime) -> dict:
    metrics = {
        METRIC_TRUTH: _mean([r["metrics"].get(METRIC_TRUTH) for r in runs]),
        METRIC_ALIGNMENT: _mean([r["metrics"].get(METRIC_ALIGNMENT) for r in runs]),
        METRIC_CONSISTENCY: _mean([r["metrics"].get(METRIC_CONSISTENCY) for r in runs]),
    }
    rounds = [r["metrics"].get(METRIC_ROUNDS) for r in runs if r["metrics"].get(METRIC_ROUNDS) is not None]
    rates = [v for v in metrics.values() if v is not None]
    composite = round(sum(rates) / len(rates), 4) if rates else None
    methods = sorted({m for r in runs for m in r["methods"].values()})
    return {
        "set_id": es.set_id,
        "version": es.version,
        "variant": es.variant,
        "discipline": es.discipline,
        "schema_version": es.schema_version,
        "ran_at": ran_at.isoformat() + "Z",
        "n_cases": len(runs),
        "n_passed": sum(1 for r in runs if r["status"] == "passed"),
        "metrics": metrics,
        "avg_review_rounds": _mean([float(x) for x in rounds]),
        "composite": composite,
        "alignment_methods": methods,
        "runs": runs,
    }


# ── panel read-back: aggregate recorded writing runs by version / variant ──────


async def aggregate_writing_quality(session: AsyncSession, *, limit: int = 2000) -> dict:
    """Read writing/ benchmark runs back for the quality panel's writing section.

    Groups by (set_id, version, variant) parsed from the notes stamp, averages
    the four metrics per group, and computes an overall roll-up. The version /
    variant / method caliber travels with every group (red line)."""
    rows = (
        await session.execute(
            select(BenchmarkRunRow)
            .where(BenchmarkRunRow.case_key.like(f"{WRITING_CASE_PREFIX}%"))
            .order_by(BenchmarkRunRow.started_at.desc())
            .limit(max(1, min(limit, 5000)))
        )
    ).scalars().all()

    groups: dict[tuple, dict] = {}
    for r in rows:
        try:
            stamp = json.loads(r.notes) if r.notes else {}
        except (json.JSONDecodeError, TypeError):
            stamp = {}
        key = (
            stamp.get("set_id", "?"),
            stamp.get("version", "?"),
            stamp.get("variant", "?"),
        )
        g = groups.setdefault(
            key,
            {
                "set_id": key[0],
                "version": key[1],
                "variant": key[2],
                "discipline": stamp.get("discipline", "mixed"),
                "schema_version": stamp.get("schema_version", EVAL_SCHEMA_VERSION),
                "n_runs": 0,
                "n_passed": 0,
                "_truth": [],
                "_align": [],
                "_cons": [],
                "_rounds": [],
                "_methods": set(),
                "latest_ran_at": None,
            },
        )
        m = stamp.get("metrics", {}) if isinstance(stamp.get("metrics"), dict) else {}
        g["n_runs"] += 1
        if r.status == "passed":
            g["n_passed"] += 1
        if m.get(METRIC_TRUTH) is not None:
            g["_truth"].append(m[METRIC_TRUTH])
        if m.get(METRIC_ALIGNMENT) is not None:
            g["_align"].append(m[METRIC_ALIGNMENT])
        if m.get(METRIC_CONSISTENCY) is not None:
            g["_cons"].append(m[METRIC_CONSISTENCY])
        if m.get(METRIC_ROUNDS) is not None:
            g["_rounds"].append(float(m[METRIC_ROUNDS]))
        for meth in (stamp.get("methods") or {}).values():
            g["_methods"].add(meth)
        ran_at = stamp.get("ran_at") or (r.started_at.isoformat() + "Z")
        if g["latest_ran_at"] is None or ran_at > g["latest_ran_at"]:
            g["latest_ran_at"] = ran_at

    out_groups = []
    all_truth: list[float] = []
    all_align: list[float] = []
    all_cons: list[float] = []
    all_rounds: list[float] = []
    for g in groups.values():
        truth, align, cons = _mean(g["_truth"]), _mean(g["_align"]), _mean(g["_cons"])
        rounds = _mean(g["_rounds"])
        rates = [v for v in (truth, align, cons) if v is not None]
        out_groups.append(
            {
                "set_id": g["set_id"],
                "version": g["version"],
                "variant": g["variant"],
                "discipline": g["discipline"],
                "schema_version": g["schema_version"],
                "n_runs": g["n_runs"],
                "n_passed": g["n_passed"],
                "metrics": {
                    METRIC_TRUTH: truth,
                    METRIC_ALIGNMENT: align,
                    METRIC_CONSISTENCY: cons,
                },
                "avg_review_rounds": rounds,
                "composite": round(sum(rates) / len(rates), 4) if rates else None,
                "alignment_methods": sorted(g["_methods"]),
                "latest_ran_at": g["latest_ran_at"],
            }
        )
        all_truth += g["_truth"]
        all_align += g["_align"]
        all_cons += g["_cons"]
        all_rounds += g["_rounds"]
    out_groups.sort(key=lambda x: (x["latest_ran_at"] or "", x["set_id"]), reverse=True)

    o_truth, o_align, o_cons = _mean(all_truth), _mean(all_align), _mean(all_cons)
    o_rates = [v for v in (o_truth, o_align, o_cons) if v is not None]
    overall = {
        "n_runs": len(rows),
        "metrics": {
            METRIC_TRUTH: o_truth,
            METRIC_ALIGNMENT: o_align,
            METRIC_CONSISTENCY: o_cons,
        },
        "avg_review_rounds": _mean(all_rounds),
        "composite": round(sum(o_rates) / len(o_rates), 4) if o_rates else None,
    }
    return {"groups": out_groups, "overall": overall, "total_runs": len(rows)}
