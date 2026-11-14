"""Unit tests for the AI-disclosure product logic (blueprint §9, B+A direction).

Pure helper — no DB, no network. Covers the 默认开·可关 policy, the honest
human-review stamp, and the sidecar wording (never over-claims approval).
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from polynoia.domain.messages import AIDisclosure
from polynoia.research import ai_disclosure as ad

NOW = datetime(2026, 11, 13, 8, 30, tzinfo=UTC)


# ── is_manuscript ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "name",
    ["paper.docx", "paper.pdf", "main.tex", "draft.md", "draft.markdown", "x.odt", "x.rtf"],
)
def test_is_manuscript_true_for_documents(name):
    assert ad.is_manuscript([name]) is True


@pytest.mark.parametrize("name", ["index.html", "app.py", "fig.png", "data.csv", "README"])
def test_is_manuscript_false_for_non_documents(name):
    assert ad.is_manuscript([name]) is False


def test_is_manuscript_empty():
    assert ad.is_manuscript([]) is False
    assert ad.is_manuscript(None) is False


def test_is_manuscript_mixed_bundle():
    assert ad.is_manuscript(["fig.png", "paper.docx"]) is True


# ── build_disclosure: 默认开·可关 ──────────────────────────────────────────────


def test_default_on_for_manuscript():
    d = ad.build_disclosure(paths=["paper.docx"], agent_id="agent-1", now=NOW)
    assert d is not None
    assert d["schema_version"] == "1.0"
    assert d["generated_by"] == "agent-1"
    assert d["generated_at"] == "2026-11-13"
    assert d["data_local"] is True
    assert d["opt_out"] is False
    # honest default: product cannot verify approval
    assert d["human_review"]["status"] == "unspecified"


def test_default_off_for_non_manuscript():
    assert ad.build_disclosure(paths=["index.html"], agent_id="a", now=NOW) is None
    assert ad.build_disclosure(paths=["app.py", "fig.png"], agent_id="a", now=NOW) is None


def test_opt_out_false_even_for_manuscript():
    assert ad.build_disclosure(paths=["paper.docx"], agent_id="a", override=False, now=NOW) is None


def test_explicit_opt_in_true_for_non_manuscript():
    d = ad.build_disclosure(paths=["index.html"], agent_id="a", override=True, now=NOW)
    assert d is not None
    assert d["opt_out"] is False


def test_override_dict_opt_out():
    assert (
        ad.build_disclosure(paths=["paper.docx"], agent_id="a", override={"opt_out": True}, now=NOW)
        is None
    )


def test_override_dict_merges_custom_fields():
    d = ad.build_disclosure(
        paths=["paper.docx"],
        agent_id="a",
        override={
            "scope": "AI 辅助综述",
            "note": "面向 Y 读者",
            "human_review": {"status": "approved", "ref": "G14", "note": "终稿批准"},
        },
        now=NOW,
    )
    assert d is not None
    assert d["scope"] == "AI 辅助综述"
    assert d["note"] == "面向 Y 读者"
    assert d["human_review"] == {"status": "approved", "ref": "G14", "note": "终稿批准"}


def test_unknown_review_status_coerced_to_unspecified():
    d = ad.build_disclosure(
        paths=["paper.docx"],
        agent_id="a",
        override={"human_review": {"status": "totally-approved"}},
        now=NOW,
    )
    assert d["human_review"]["status"] == "unspecified"


def test_generated_at_uses_now_utc():
    # A non-UTC instant still stamps the UTC date.
    other = datetime(2026, 11, 13, 23, 30, tzinfo=UTC)
    d = ad.build_disclosure(paths=["p.pdf"], agent_id="a", now=other)
    assert d["generated_at"] == "2026-11-13"


def test_built_record_validates_as_model():
    d = ad.build_disclosure(paths=["paper.docx"], agent_id="a", now=NOW)
    model = AIDisclosure.model_validate(d)
    assert model.generated_by == "a"
    assert model.human_review.status == "unspecified"


# ── render_sidecar: honest wording ────────────────────────────────────────────


def test_sidecar_approved_claims_approval():
    d = ad.build_disclosure(
        paths=["paper.docx"],
        agent_id="顾屿",
        override={"human_review": {"status": "approved", "ref": "G14"}},
        now=NOW,
    )
    md = ad.render_sidecar(d)
    assert "AI 生成披露" in md
    assert "已经人工评审与批准" in md
    assert "G14" in md
    assert "顾屿" in md
    assert "2026-11-13" in md
    assert "数据不出本机" in md


def test_sidecar_unspecified_does_not_claim_approval():
    d = ad.build_disclosure(paths=["paper.docx"], agent_id="a", now=NOW)
    md = ad.render_sidecar(d)
    assert "已经人工评审与批准" not in md
    assert "未完成人工批准前不应作为终稿" in md
    assert "未标注" in md


def test_sidecar_pending_wording():
    d = ad.build_disclosure(
        paths=["paper.docx"], agent_id="a", override={"human_review": {"status": "pending"}}, now=NOW
    )
    md = ad.render_sidecar(d)
    assert "人工评审进行中" in md
    assert "已经人工评审与批准" not in md
