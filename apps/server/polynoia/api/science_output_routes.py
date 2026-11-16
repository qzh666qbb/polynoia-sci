"""Unified science-output read API (ErgalicsStudio P0-3).

The presentation bus's read surface: aggregate the scope's recorded runs and
writing-eval groups into per-source ``ScienceMetric`` strips via the pure
``polynoia.research.science_output`` normalizer. One endpoint feeds both the
lineage run detail (every figure/result carries its numeric conclusion) and the
quality panel's writing section - the SAME bus, no second metric semantics.

Delivery is read-primary and refresh-safe: the web store publishes idempotently
(JSON-compare by the output hash), so re-fetching on a view mount or an SSE
reconnect never re-triggers the count-up animation. The recorder bypass archives
each normalized fact on recording (``runtime.science_output_observed``); it never
gates a run. Honest coverage mirrors lineage: only recorded runs are presented,
historical skill CSV ledgers are not backfilled, and an uncalibrated proxy keeps
its warning caliber wherever it is shown.
"""

from __future__ import annotations

from fastapi import APIRouter

from polynoia.research.lineage import RunRecord
from polynoia.research.science_output import (
    SCIENCE_OUTPUT_LABEL,
    from_metrics,
    from_run,
    output,
)
from polynoia.research.writing_eval import METRIC_ALIGNMENT, aggregate_writing_quality
from polynoia.storage import repo as storage_repo
from polynoia.storage.db import SessionLocal

router = APIRouter()


def _scope(workspace_id: str | None, conv_id: str | None) -> str | None:
    return workspace_id or conv_id or None


def _writing_method(alignment_methods: list[str]) -> str:
    """The LOWEST-authority caliber present dominates the alignment hint, so a
    group that ever fell back to the lexical proxy is never shown as judged."""
    for method in ("lexical-proxy", "llm-judge", "gold-label"):
        if method in alignment_methods:
            return method
    return ""


def _writing_output(group: dict, *, lang: str) -> dict:
    metrics = dict(group.get("metrics") or {})
    rounds = group.get("avg_review_rounds")
    if rounds is not None:
        metrics["review_rounds"] = rounds
    methods = {METRIC_ALIGNMENT: _writing_method(group.get("alignment_methods") or [])}
    set_id = group.get("set_id") or "?"
    version = group.get("version") or "?"
    variant = group.get("variant") or "?"
    source_id = f"{set_id}/{version}/{variant}"
    label = f"{set_id} {version} ({variant})"
    sm = from_metrics(metrics, methods=methods, lang=lang)
    return output("writing", source_id, label, sm, lang=lang)


@router.get("/api/science-output")
async def get_science_output(
    workspace_id: str | None = None,
    conv_id: str | None = None,
    run_id: str | None = None,
    lang: str = "zh",
):
    """Per-source science-output strips for a scope.

    With ``run_id``: only that recorded run's strip (the lineage run detail).
    Without: every recorded run's strip PLUS the writing-eval groups (the quality
    panel consumes the same bus). No scope -> empty, honestly labelled.
    """
    lang = lang if lang in ("zh", "en") else "zh"
    scope = _scope(workspace_id, conv_id)
    if scope is None:
        return {"outputs": [], "label": SCIENCE_OUTPUT_LABEL}
    async with SessionLocal() as session:
        records: list[RunRecord] = await storage_repo.load_run_records(session, scope_id=scope)
        if run_id and run_id.strip():
            rid = run_id.strip()
            outputs = [from_run(r, lang=lang) for r in records if r.run_id == rid]
            return {"outputs": outputs, "label": SCIENCE_OUTPUT_LABEL}
        outputs = [from_run(r, lang=lang) for r in records]
        writing = await aggregate_writing_quality(session)
        outputs += [_writing_output(g, lang=lang) for g in writing.get("groups", [])]
    return {"outputs": outputs, "label": SCIENCE_OUTPUT_LABEL}