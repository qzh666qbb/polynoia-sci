"""Unified science-output presentation bus (ErgalicsStudio P0-3).

Pattern borrowed from ErgalicsStudio's ``research/scienceOutput.ts`` (MIT) -
REWRITTEN for Python, not copied. Polynoia already has STRONGER governance than
Ergalics: ``metric_contract.py`` freezes the baseline<->experiment metric ids with
explicit provenance, and ``evidence`` / ``writing_eval`` produce structured
metrics. What was missing is a PRESENTATION layer that unifies those scattered
numbers into ONE per-source output strip ("every figure carries its numeric
conclusion"). This module is that pure normalization layer.

Honest boundaries (the doc's red line: avoid two metric semantics):

* It NEVER creates a new metric contract. ``ScienceMetric.key`` is an EXISTING
  metric id (writing_eval's four, common regression/classification ids, evidence
  ``relevance_score``). The registry only knows how to LABEL ids that already
  exist; an unknown id passes through with a generic label, never invented
  semantics. When a ``metric_contract`` is supplied its description/source_ref
  enrich the label/hint - the contract stays the authority for WHICH ids matter.
* ``severity`` / ``hint`` align with the metric's PROVENANCE, not its magnitude or
  pass/fail (that is the contract's job). A lexical-proxy alignment is ``warning``
  + "uncalibrated proxy" - the SAME honest caliber ``QualityPanel.methodLabel``
  shows - never a bare judged score. An unmeasurable value (None) is ``info`` +
  "no data", NOT an error: absence of evidence is not evidence of failure.
* Idempotency: ``hash`` is the platform canonical-JSON SHA-256 over the source
  identity + the metric NUMBERS (order-independent, locale-independent), so an
  SSE reconnect or a language switch re-publishing the SAME result is a no-op on
  the web bus - no duplicate count-up animation.

Pure module: zero SQLAlchemy / zero I/O. Normalizers take already-computed
metrics / checks / evidence hits and shape them for presentation; the API route
reads the ledger and the recorder bypass archives the fact (never gates a run).

Presentation convention: ``value`` stays the RAW number (a 0..1 rate for
``unit == "%"``); the web strip formats and count-ups it. ``method`` carries the
provenance caliber (gold-label / llm-judge / lexical-proxy) alongside severity.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from polynoia.runtime.events import canonical_json, payload_hash

SEVERITIES = ("ok", "warning", "error", "info")
SOURCE_KINDS = ("run", "writing", "evidence")
SCIENCE_OUTPUT_LABEL = "统一呈现层,复用现有指标 id,不新建契约;代理/非确定性口径随值标注"

# Presentation metadata for KNOWN metric ids. A LABEL lookup, NOT a new contract:
# these ids already exist (writing_eval / common science metrics / evidence).
# ``rate`` marks a 0..1 value the web renders as a percentage. severity is derived
# from provenance at normalization time, never frozen here, so an uncalibrated
# proxy can never be presented as a judged score.
_REGISTRY: dict[str, dict[str, Any]] = {
    # writing_eval's four (research.writing_eval)
    "citation_truth_rate": {"zh": "引用真实率", "en": "Citation truth", "unit": "%", "rate": True},
    "claim_evidence_alignment": {
        "zh": "论断-证据对齐",
        "en": "Claim-evidence alignment",
        "unit": "%",
        "rate": True,
    },
    "consistency_pass": {"zh": "一致性通过", "en": "Consistency pass", "unit": "%", "rate": True},
    "review_rounds": {"zh": "评审收敛轮数", "en": "Review rounds", "unit": "轮", "rate": False},
    # evidence relevance (research.evidence.annotate_hits, model-judged 0..1)
    "relevance_score": {"zh": "证据相关性", "en": "Evidence relevance", "unit": "%", "rate": True},
    # common regression / classification ids the host scipy/numpy produce
    "r2": {"zh": "R2", "en": "R2", "unit": "", "rate": False},
    "rmse": {"zh": "RMSE", "en": "RMSE", "unit": "", "rate": False},
    "mae": {"zh": "MAE", "en": "MAE", "unit": "", "rate": False},
    "mse": {"zh": "MSE", "en": "MSE", "unit": "", "rate": False},
    "accuracy": {"zh": "准确率", "en": "Accuracy", "unit": "%", "rate": True},
    "precision": {"zh": "精确率", "en": "Precision", "unit": "%", "rate": True},
    "recall": {"zh": "召回率", "en": "Recall", "unit": "%", "rate": True},
    "f1": {"zh": "F1", "en": "F1", "unit": "%", "rate": True},
    "auc": {"zh": "AUC", "en": "AUC", "unit": "", "rate": False},
    "loss": {"zh": "损失", "en": "Loss", "unit": "", "rate": False},
}


@dataclass(frozen=True)
class ScienceMetric:
    """One normalized numeric conclusion for the output strip.

    ``value`` is the raw number (or None when unmeasurable, or a pre-formatted
    string); ``unit == "%"`` signals a 0..1 rate. ``method`` is the provenance
    caliber that ``severity`` / ``hint`` align with.
    """

    key: str
    label: str
    value: Any = None
    unit: str = ""
    severity: str = "info"
    hint: str = ""
    method: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "value": self.value,
            "unit": self.unit,
            "severity": self.severity,
            "hint": self.hint,
            "method": self.method,
        }


def _is_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _caliber(value: Any, method: str) -> tuple[str, str]:
    """severity + hint from PROVENANCE (not magnitude/pass-fail - the contract
    owns that, so the two surfaces never disagree)."""
    if method == "lexical-proxy":
        return "warning", "词面代理(未标定),非评审判定"
    if value is None:
        return "info", "未测量/无数据"
    if method == "llm-judge":
        return "info", "LLM 评审(非确定性)"
    if method == "gold-label":
        return "ok", "人工金标签"
    return "info", ""


def _label_for(key: str, meta: Mapping[str, Any] | None, lang: str, fallback: str) -> str:
    if meta:
        return str(meta.get(lang) or meta.get("zh") or fallback)
    return fallback


def from_metrics(
    metrics: Mapping[str, Any],
    *,
    methods: Mapping[str, str] | None = None,
    contract: Any = None,
    lang: str = "zh",
) -> list[ScienceMetric]:
    """Shape a flat {metric_id: value} dict (a recorded run's metrics, or a
    writing_eval result) into presentation metrics.

    ``methods`` carries the per-id provenance caliber (writing_eval's methods
    map). ``contract`` is the OPTIONAL metric_contract: when present a contract
    metric's description labels an otherwise-unknown id and its source_ref
    enriches the hint - the registry NEVER overrides the contract's ids.
    """
    methods = methods or {}
    cm = (
        contract.get("metrics")
        if isinstance(contract, dict) and isinstance(contract.get("metrics"), dict)
        else {}
    )
    out: list[ScienceMetric] = []
    for key, value in metrics.items():
        if not isinstance(key, str) or not key:
            continue
        meta = _REGISTRY.get(key)
        centry = cm.get(key) if isinstance(cm.get(key), dict) else {}
        description = centry.get("description")
        fallback = description if isinstance(description, str) and description.strip() else key
        label = _label_for(key, meta, lang, fallback)
        unit = str(meta.get("unit", "")) if meta else ""
        method = methods.get(key) if isinstance(methods.get(key), str) else ""
        severity, hint = _caliber(value, method)
        source_ref = centry.get("source_ref")
        if isinstance(source_ref, str) and source_ref.strip():
            hint = f"{hint}; 来源 {source_ref}" if hint else f"来源 {source_ref}"
        out.append(
            ScienceMetric(
                key=key,
                label=label,
                value=value,
                unit=unit,
                severity=severity,
                hint=hint,
                method=method,
            )
        )
    return out


def from_checks(checks: Any, *, lang: str = "zh") -> list[ScienceMetric]:
    """Shape writing_eval / benchmark checks [{name, ok, value, detail, method?}]
    into presentation metrics. A failed check is ``warning``; a lexical-proxy
    check stays ``warning`` regardless of ok (provenance outranks the boolean)."""
    if not isinstance(checks, list):
        return []
    out: list[ScienceMetric] = []
    for c in checks:
        if not isinstance(c, dict):
            continue
        name = c.get("name")
        if not isinstance(name, str) or not name:
            continue
        meta = _REGISTRY.get(name)
        label = _label_for(name, meta, lang, name)
        unit = str(meta.get("unit", "")) if meta else ""
        method = c.get("method") if isinstance(c.get("method"), str) else ""
        value = c.get("value")
        detail = c.get("detail") if isinstance(c.get("detail"), str) else ""
        if method == "lexical-proxy":
            severity = "warning"
            hint = "词面代理(未标定),非评审判定"
            if detail:
                hint = f"{hint}; {detail}"
        elif bool(c.get("ok")):
            severity, hint = "ok", detail
        else:
            severity, hint = "warning", detail or "检查未通过"
        out.append(
            ScienceMetric(
                key=name,
                label=label,
                value=value,
                unit=unit,
                severity=severity,
                hint=hint,
                method=method,
            )
        )
    return out


def from_evidence(hits: Any, *, lang: str = "zh") -> list[ScienceMetric]:
    """Aggregate model-judged relevance over annotated evidence hits into the
    EXISTING ``relevance_score`` id (mean of the annotated 0..1 scores). No
    annotated hits -> nothing to present (never fabricate a score)."""
    if not isinstance(hits, list):
        return []
    scores = [
        h["relevance_score"]
        for h in hits
        if isinstance(h, dict) and _is_num(h.get("relevance_score"))
    ]
    if not scores:
        return []
    mean = round(sum(scores) / len(scores), 4)
    meta = _REGISTRY["relevance_score"]
    label = _label_for("relevance_score", meta, lang, "relevance_score")
    hint = f"{len(scores)} 个片段模型判定相关性均值(非确定性)"
    return [
        ScienceMetric(
            key="relevance_score",
            label=label,
            value=mean,
            unit=str(meta["unit"]),
            severity="info",
            hint=hint,
            method="llm-judge",
        )
    ]


def _identity(source_kind: str, source_id: str, metric_dicts: list[dict[str, Any]]) -> dict[str, Any]:
    """Order-independent semantic identity used for the idempotency hash. Locale
    chrome (label/lang) is excluded so a language switch does not re-animate."""
    return {
        "source_kind": source_kind,
        "source_id": source_id,
        "metrics": sorted(metric_dicts, key=lambda m: str(m.get("key", ""))),
    }


def output(
    source_kind: str,
    source_id: str,
    label: str,
    metrics: list[ScienceMetric],
    *,
    lang: str = "zh",
) -> dict[str, Any]:
    """Wrap normalized metrics into a per-source output envelope with an
    idempotency ``hash``. Unknown source kinds fall back to ``run``."""
    kind = source_kind if source_kind in SOURCE_KINDS else "run"
    metric_dicts = [m.as_dict() for m in metrics]
    return {
        "source_kind": kind,
        "source_id": source_id,
        "label": label,
        "lang": lang,
        "metrics": metric_dicts,
        "hash": payload_hash(_identity(kind, source_id, metric_dicts)),
    }


def from_run(record: Any, *, lang: str = "zh") -> dict[str, Any]:
    """Build a run-source output from a RunRecord (or its ``as_dict()``). Reads
    optional provenance (methods / metric_contract) from the run's params if the
    recording agent supplied them; absent provenance is simply not enriched."""
    d = record.as_dict() if hasattr(record, "as_dict") else record
    if not isinstance(d, dict):
        return output("run", "", "", [], lang=lang)
    run_id = d.get("run_id") if isinstance(d.get("run_id"), str) else ""
    label = d.get("label") if isinstance(d.get("label"), str) and d.get("label") else run_id
    metrics = d.get("metrics") if isinstance(d.get("metrics"), dict) else {}
    params = d.get("params") if isinstance(d.get("params"), dict) else {}
    methods = params.get("methods") if isinstance(params.get("methods"), dict) else None
    contract = params.get("metric_contract")
    sm = from_metrics(metrics, methods=methods, contract=contract, lang=lang)
    return output("run", run_id, label, sm, lang=lang)


def same_output(a: Any, b: Any) -> bool:
    """JSON-compare two outputs for idempotent publish (the web bus mirrors this).
    Compares the semantic identity, so locale/order differences are equal."""
    if not isinstance(a, dict) or not isinstance(b, dict):
        return False
    ha, hb = a.get("hash"), b.get("hash")
    if isinstance(ha, str) and isinstance(hb, str) and ha and hb:
        return ha == hb
    return canonical_json(
        _identity(str(a.get("source_kind")), str(a.get("source_id")), a.get("metrics") or [])
    ) == canonical_json(
        _identity(str(b.get("source_kind")), str(b.get("source_id")), b.get("metrics") or [])
    )