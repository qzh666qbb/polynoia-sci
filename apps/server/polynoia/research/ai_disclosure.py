"""AI-generation disclosure — the product-level red line (writing blueprint §9).

§9: "产品内置 **AI 生成披露**（导出稿件可选标注）+ **终稿人工审批关卡**"; the
capability table classifies #21 as **真实产品面** (a real product surface, not a
skill convention). Sakana's license terms make "传播 AI 生成稿件必须显著声明" an
industry obligation. This module is the shared, pure logic behind that product
guarantee, used at the ONE delivery chokepoint every deliverable passes through:

* the MCP ``present`` tool — computes the disclosure, writes an
  ``AI-DISCLOSURE.md`` sidecar into the worktree (so it travels with the export),
  and forwards the record to the server;
* the ``/api/present`` endpoint — re-normalizes (default-on backstop) and stamps
  the durable ``FilesPayload.ai_disclosure`` so it is auditable in history;
* the web ``FilesPanelPart`` — renders a visible badge + details.

Policy (user-chosen): **默认开·可关** — manuscript-type documents get a disclosure
by default; ``override=False`` opts out; an ``override`` dict customizes the
record (e.g. the coordinator fills ``human_review`` from the G14/W9 approval).

HONESTY (blueprint §13.3 trust model): the product RECORDS and RENDERS the
human-review stamp; it cannot verify a human truly approved. ``human_review``
defaults to ``unspecified`` and the sidecar wording reflects the actual status —
never over-claiming approval. Nothing here fabricates data.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any

from polynoia.domain.messages import AIDisclosure, HumanReviewStamp

DISCLOSURE_SCHEMA_VERSION = "1.0"
SIDECAR_NAME = "AI-DISCLOSURE.md"

#: Document/manuscript export formats that get a disclosure by DEFAULT. Code,
#: images, HTML demos and data files are not "导出稿件" → no default disclosure
#: (the coordinator can still opt in explicitly). ``.md`` is included because
#: manuscripts are often Markdown; non-manuscript docs (README) opt out.
MANUSCRIPT_EXTS = frozenset({".docx", ".pdf", ".tex", ".odt", ".rtf", ".md", ".markdown"})

DEFAULT_SCOPE = "AI 辅助起草（人类始终在环）"
_REVIEW_STATUSES = ("approved", "pending", "rejected", "unspecified")


def is_manuscript(paths: list[str] | None) -> bool:
    """True if any presented path is a manuscript/document export format."""
    for p in paths or []:
        suffix = PurePosixPath(str(p)).suffix.lower()
        if suffix in MANUSCRIPT_EXTS:
            return True
    return False


def _coerce_review(raw: Any) -> HumanReviewStamp:
    """Normalize a human_review override into a valid stamp (unknown → unspecified)."""
    if isinstance(raw, HumanReviewStamp):
        return raw
    if not isinstance(raw, dict):
        return HumanReviewStamp()
    status = str(raw.get("status") or "unspecified").strip().lower()
    if status not in _REVIEW_STATUSES:
        status = "unspecified"
    return HumanReviewStamp(
        status=status,  # type: ignore[arg-type]
        ref=str(raw.get("ref") or ""),
        note=str(raw.get("note") or ""),
    )


def build_disclosure(
    *,
    paths: list[str] | None,
    agent_id: str,
    override: Any = None,
    now: datetime | None = None,
) -> dict | None:
    """Compute the disclosure record for a ``present`` bundle.

    ``override`` semantics (默认开·可关):
      * ``False``            → explicit opt-out → ``None``.
      * ``None`` (omitted)   → default-on iff a manuscript document is present.
      * ``True``             → explicit opt-in (even for non-manuscript files).
      * ``dict``             → opt-in + customize; ``opt_out: True`` inside the
                               dict also opts out. ``human_review`` is deep-merged.

    Returns a JSON-ready dict (``AIDisclosure.model_dump()``) or ``None``.
    """
    if override is False:
        return None
    if isinstance(override, dict) and override.get("opt_out") is True:
        return None

    explicit = override is True or isinstance(override, dict)
    if not explicit and not is_manuscript(paths):
        return None

    stamp = now or datetime.now(UTC)
    disc = AIDisclosure(
        schema_version=DISCLOSURE_SCHEMA_VERSION,
        scope=DEFAULT_SCOPE,
        generated_by=str(agent_id or ""),
        generated_at=stamp.astimezone(UTC).date().isoformat(),
        data_local=True,
        human_review=HumanReviewStamp(),
        note="",
        opt_out=False,
    )
    if isinstance(override, dict):
        if "scope" in override and str(override["scope"]).strip():
            disc.scope = str(override["scope"]).strip()
        if "note" in override:
            disc.note = str(override["note"] or "")
        if "generated_by" in override and str(override["generated_by"]).strip():
            disc.generated_by = str(override["generated_by"]).strip()
        if "data_local" in override:
            disc.data_local = bool(override["data_local"])
        if "human_review" in override:
            disc.human_review = _coerce_review(override["human_review"])
    return disc.model_dump()


def render_sidecar(disc: dict) -> str:
    """Render the disclosure as a human-readable Markdown sidecar that travels
    with the exported manuscript. Wording reflects the ACTUAL human-review
    status — it never claims approval that was not recorded."""
    review = disc.get("human_review") or {}
    status = str(review.get("status") or "unspecified")
    ref = str(review.get("ref") or "")
    rnote = str(review.get("note") or "")
    review_label = {
        "approved": "已人工评审批准",
        "pending": "人工评审进行中",
        "rejected": "人工评审未通过",
        "unspecified": "未标注（交付时未记录人工批准）",
    }.get(status, "未标注")
    review_line = review_label
    if ref:
        review_line += f"（关卡/决定：{ref}）"
    if rnote:
        review_line += f" — {rnote}"

    if status == "approved":
        statement = (
            "本稿件由 AI 辅助生成，**已经人工评审与批准**（见上）。人类作者对内容负责。"
        )
    else:
        statement = (
            "本稿件由 AI 辅助生成。人工评审状态见上；**未完成人工批准前不应作为终稿传播/投稿**。"
            "人类作者对内容负责。"
        )

    data_local = "数据不出本机（local-first）" if disc.get("data_local", True) else "未声明本机边界"
    note = str(disc.get("note") or "")
    lines = [
        "# AI 生成披露 · AI-Generation Disclosure",
        "",
        "> 本文件由 Polynoia 在交付（`present`）时自动生成，随稿件留存，供审计与传播声明。",
        "> 蓝图 §9：产品内置 AI 生成披露（导出稿件可选标注）+ 终稿人工审批关卡。",
        "",
        f"- **生成方式 / Scope**：{disc.get('scope') or DEFAULT_SCOPE}",
        f"- **生成者 / Generated by**：{disc.get('generated_by') or '—'}",
        f"- **生成日期 / Generated at**：{disc.get('generated_at') or '—'}",
        f"- **数据边界 / Data locality**：{data_local}",
        f"- **人工评审 / Human review**：{review_line}",
    ]
    if note:
        lines.append(f"- **备注 / Note**：{note}")
    lines += [
        "",
        "## 声明 / Statement",
        "",
        statement,
        "",
        "传播 / 投稿时请按目标刊物要求与行业共识（参见 Sakana AI 披露条款）**显著声明 AI 辅助**。",
        "",
        f"<!-- schema_version: {disc.get('schema_version') or DISCLOSURE_SCHEMA_VERSION} -->",
        "",
    ]
    return "\n".join(lines)
