"""Findings-review consensus — structured ballots + deterministic tally.

Borrowed from CogitoAgent ``orchestrator.ts`` voting (parallel delegate → extract
verdict + reason → tally majority), rewritten as a STRUCTURED skeleton rather
than the fragile regex original: each reviewer submits a JSON ballot
``{verdict, reason, confidence}`` through the ``submit_ballot`` MCP tool, whose
input schema is validated at the adapter/tool boundary (``normalize_ballot``).
The tally here is deterministic — no LLM re-aggregation, no string scraping.

HONEST LABELING (non-negotiable):
  * An LLM panel vote is a MULTI-AGENT CONSENSUS SIGNAL, never a correctness
    proof. ``consensus_label`` ships with every result.
  * Ties and abstain-dominance are surfaced explicitly; the tally NEVER
    fabricates a majority (``decided`` stays False, ``majority`` stays None).
  * A reviewer who emits no parseable ballot is ``missing`` — not coerced into a
    vote, not silently dropped from the panel denominator.
  * Critical decisions (e.g. baseline waive) still require human approval
    downstream; this module only aggregates opinions, it gates nothing.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

VERDICTS = frozenset({"support", "oppose", "abstain"})
CONSENSUS_LABEL = "多 agent 共识信号,非正确性证明"
MIN_PANEL = 2
MAX_PANEL = 5
_REASON_MAX = 2000


@dataclass(frozen=True)
class Ballot:
    voter_id: str
    verdict: str  # support | oppose | abstain
    reason: str
    confidence: float | None  # None = unspecified (honest, never fabricated)

    def as_dict(self) -> dict[str, Any]:
        return {
            "voter_id": self.voter_id,
            "verdict": self.verdict,
            "reason": self.reason,
            "confidence": self.confidence,
        }


def normalize_ballot(voter_id: str, args: Any) -> Ballot | None:
    """Validate a ``submit_ballot`` payload into a Ballot, or None if invalid.

    Structured validation (the anti-regex piece): ``verdict`` must be one of
    VERDICTS and ``reason`` a non-empty string. ``confidence`` is auxiliary — a
    finite number is clamped to [0, 1]; anything else (absent / non-numeric /
    NaN) becomes None rather than invalidating the whole ballot. An invalid
    verdict/reason returns None so the caller records a MISSING ballot, never a
    coerced vote.
    """
    if not isinstance(args, dict):
        return None
    raw_verdict = args.get("verdict")
    if not isinstance(raw_verdict, str):
        return None
    verdict = raw_verdict.strip().lower()
    if verdict not in VERDICTS:
        return None
    raw_reason = args.get("reason")
    if not isinstance(raw_reason, str) or not raw_reason.strip():
        return None
    reason = raw_reason.strip()[:_REASON_MAX]
    confidence: float | None = None
    raw_conf = args.get("confidence")
    if (
        isinstance(raw_conf, (int, float))
        and not isinstance(raw_conf, bool)
        and math.isfinite(raw_conf)
    ):
        confidence = max(0.0, min(1.0, float(raw_conf)))
    return Ballot(voter_id=voter_id, verdict=verdict, reason=reason, confidence=confidence)


def tally(
    ballots: list[Ballot],
    *,
    question: str,
    panel_voters: list[str],
) -> dict[str, Any]:
    """Deterministic majority tally with explicit minority / abstain / missing.

    ``panel_voters`` is the full convened panel (denominator); ``ballots`` are the
    parseable submissions. Majority is decided over the DECISIVE votes
    (support + oppose); abstentions never tip a majority. A tie, an all-abstain
    panel, or fewer than MIN_PANEL valid ballots yields ``decided=False`` and
    ``majority=None`` — the result is presented honestly, not forced.
    """
    valid = [b for b in ballots if b.verdict in VERDICTS]
    # De-duplicate by voter (last submission wins) so a double submit_ballot
    # can't inflate a tally.
    by_voter: dict[str, Ballot] = {}
    for b in valid:
        by_voter[b.voter_id] = b
    valid = list(by_voter.values())

    support = [b for b in valid if b.verdict == "support"]
    oppose = [b for b in valid if b.verdict == "oppose"]
    abstain = [b for b in valid if b.verdict == "abstain"]
    s, o, a = len(support), len(oppose), len(abstain)
    decisive = s + o

    voted_ids = {b.voter_id for b in valid}
    missing = [v for v in panel_voters if v not in voted_ids]

    tie = decisive > 0 and s == o
    if s > o:
        majority: str | None = "support"
    elif o > s:
        majority = "oppose"
    else:
        majority = None  # tie or no decisive votes

    # A consensus needs a strict majority AND at least MIN_PANEL valid ballots.
    decided = majority is not None and len(valid) >= MIN_PANEL

    if majority == "support":
        minority = oppose
    elif majority == "oppose":
        minority = support
    else:
        minority = []

    if decided:
        note = (
            f"多数判定:{majority}({max(s, o)}/{decisive} 决定性票)。"
            "这是共识信号,不是正确性证明;关键裁决仍需人工审批。"
        )
    elif tie:
        note = f"平票({s} 支持 / {o} 反对),不硬凑多数;需人工裁决或补充评审。"
    elif decisive == 0:
        note = "无决定性票(全弃权或缺席),无法形成共识;需人工裁决。"
    else:
        note = f"有效票不足 {MIN_PANEL} 张,无法形成共识;需补充评审。"

    return {
        "kind": "vote_result",
        "question": question,
        "panel_size": len(panel_voters),
        "valid_count": len(valid),
        "counts": {"support": s, "oppose": o, "abstain": a},
        "majority": majority,
        "tie": tie,
        "decided": decided,
        "minority": [b.as_dict() for b in minority],
        "abstentions": [b.as_dict() for b in abstain],
        "missing": missing,
        "ballots": [b.as_dict() for b in valid],
        "consensus_label": CONSENSUS_LABEL,
        "note": note,
    }


def _verdict_zh(verdict: str) -> str:
    return {"support": "支持", "oppose": "反对", "abstain": "弃权"}.get(verdict, verdict)


def format_result_markdown(result: dict[str, Any]) -> str:
    """Render a tally as an honest Markdown card body (existing text renderer).

    Explicitly surfaces majority / minority / abstentions / missing and the
    consensus-signal label — never a forced consensus. Pure presentation: the
    structured ``result`` (archived to the ledger) remains the source of truth.
    """
    counts = result.get("counts") or {}
    s, o, a = counts.get("support", 0), counts.get("oppose", 0), counts.get("abstain", 0)
    majority = result.get("majority")
    if result.get("decided") and majority:
        verdict_line = f"**多数{_verdict_zh(majority)}**({max(s, o)}/{s + o} 决定性票)"
    elif result.get("tie"):
        verdict_line = f"**平票**({s} 支持 / {o} 反对),未形成多数"
    else:
        verdict_line = "**未形成共识**(有效票不足或无决定性票)"

    lines = [
        "## 评审表决结果",
        "",
        f"**议题**:{result.get('question') or '(未命名)'}",
        "",
        f"**票型**:支持 {s} · 反对 {o} · 弃权 {a}"
        f"(评审团 {result.get('panel_size', 0)} 人,有效票 {result.get('valid_count', 0)})",
        "",
        verdict_line,
        "",
        f"> ⚠️ {result.get('consensus_label') or CONSENSUS_LABEL}",
        "",
        result.get("note") or "",
    ]
    minority = result.get("minority") or []
    if minority:
        lines += ["", "### 少数意见(留档)"]
        lines += [
            f"- **{b.get('voter_id')}**({_verdict_zh(b.get('verdict', ''))}):{b.get('reason') or ''}"
            for b in minority
        ]
    abstentions = result.get("abstentions") or []
    if abstentions:
        lines += ["", "### 弃权(诚实保留,不硬凑多数)"]
        lines += [
            f"- **{b.get('voter_id')}**:{b.get('reason') or ''}" for b in abstentions
        ]
    missing = result.get("missing") or []
    if missing:
        lines += ["", "### 缺席(未提交有效票,按未验证对待)"]
        lines += [f"- {v}" for v in missing]
    return "\n".join(lines)