"""Writing-quality evaluation engine tests (blueprint §7 / §13.4 P1-D).

Covers the alignment judge authority chain (human gold > LLM > labelled proxy),
the four-metric per-case runner, recording into the EXISTING benchmark table,
version/variant-grouped panel aggregation, eval-set disk storage, and the
library-built positive/negative control set. Network is never touched:
verify_batch and the evidence chat are monkeypatched.
"""

from __future__ import annotations

import json

import pytest

from polynoia.domain.entities import Literature
from polynoia.research import writing_eval as we
from polynoia.research.evidence import EvidenceConfig, EvidenceError
from polynoia.storage import repo as storage_repo
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, SessionLocal, engine
from polynoia.storage.models import BenchmarkRunRow


@pytest.fixture
async def fresh_db(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "polynoia.settings.settings.db_url", f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"
    )
    monkeypatch.setattr(we.settings, "files_dir", tmp_path / "files")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


def _disabled_cfg() -> EvidenceConfig:
    return EvidenceConfig()  # no base_url/model → enabled False


@pytest.fixture
def no_network(monkeypatch):
    """Stub verify_batch (no Crossref/S2) and force the evidence model off."""

    async def _fake_verify(session, citations, inline_keys=None):
        n = len(citations)
        return {
            "results": [],
            "consistency": None,
            "summary": {
                "verified": n, "matched": 0, "mismatch": 0, "not_found": 0,
                "manual_review": 0, "error": 0, "total": n,
                "truth_rate": 1.0 if n else None,
            },
        }

    monkeypatch.setattr(we.citations, "verify_batch", _fake_verify)

    async def _fake_cfg(session):
        return _disabled_cfg()

    monkeypatch.setattr(we, "load_evidence_config", _fake_cfg)


# ── alignment judge ──────────────────────────────────────────────────


def test_lexical_alignment_discriminates() -> None:
    hi = we.lexical_alignment("Transformer 基于注意力机制", "Transformer 架构完全基于注意力机制摒弃循环")
    lo = we.lexical_alignment("Transformer 基于注意力机制", "城市居民通勤满意度调查样本量")
    assert hi > lo
    assert hi >= we.LEXICAL_PROXY_THRESHOLD
    assert lo < we.LEXICAL_PROXY_THRESHOLD


def test_judge_gold_label_has_top_priority() -> None:
    cfg = EvidenceConfig(api_base_url="http://x", api_model="m")  # enabled, but gold wins
    out = we.judge_alignment("任意论断", "任意证据", cfg, gold="not_supported")
    assert out["method"] == "gold-label"
    assert out["score"] == 0.0
    assert out["aligned"] is False


def test_judge_proxy_when_disabled_and_no_gold() -> None:
    out = we.judge_alignment("Transformer 基于注意力", "Transformer 基于注意力机制", _disabled_cfg())
    assert out["method"] == "lexical-proxy"
    assert "未标定" in out["note"]


def test_judge_llm_when_enabled(monkeypatch) -> None:
    cfg = EvidenceConfig(api_base_url="http://x", api_model="m")
    monkeypatch.setattr(
        we, "_chat",
        lambda c, s, u, **k: '{"verdict": "supported", "reason": "证据直接支持"}',
    )
    out = we.judge_alignment("论断", "证据", cfg)
    assert out["method"] == "llm-judge"
    assert out["score"] == 1.0
    assert out["aligned"] is True


def test_judge_llm_failure_falls_back_to_proxy(monkeypatch) -> None:
    cfg = EvidenceConfig(api_base_url="http://x", api_model="m")

    def _boom(c, s, u, **k):
        raise EvidenceError("network down")

    monkeypatch.setattr(we, "_chat", _boom)
    out = we.judge_alignment("Transformer 基于注意力", "Transformer 基于注意力机制", cfg)
    assert out["method"] == "lexical-proxy"
    assert "退回词面代理" in out["note"]


def test_judge_llm_bad_verdict_falls_back(monkeypatch) -> None:
    cfg = EvidenceConfig(api_base_url="http://x", api_model="m")
    monkeypatch.setattr(we, "_chat", lambda c, s, u, **k: '{"verdict": "maybe"}')
    out = we.judge_alignment("论断", "证据", cfg)
    assert out["method"] == "lexical-proxy"


# ── eval-set storage ─────────────────────────────────────────────────


def test_list_includes_bundled_seed(fresh_db) -> None:
    sets = we.list_eval_sets()
    seed = next(s for s in sets if s["set_id"] == "writing-seed-v1")
    assert seed["source"] == "bundled"
    assert seed["n_cases"] == 3
    assert seed["variant"] == "seed-example"


def test_save_load_delete_and_disk_authority(fresh_db) -> None:
    es = we.EvalSet(
        set_id="my-set", version="2.0", variant="stem-conf", discipline="stem",
        cases=[we.EvalCase(case_key="c1", claim="x")],
    )
    we.save_eval_set(es)
    loaded = we.load_eval_set("my-set")
    assert loaded.version == "2.0"
    assert loaded.created_at  # stamped on save
    assert any(s["set_id"] == "my-set" and s["source"] == "disk" for s in we.list_eval_sets())
    assert we.delete_eval_set("my-set") is True
    assert we.load_eval_set("my-set") is None
    assert we.delete_eval_set("my-set") is False


def test_disk_set_overrides_bundled_seed(fresh_db) -> None:
    # Same id as the seed but a disk version wins (disk authority).
    es = we.EvalSet(set_id="writing-seed-v1", version="9.9", variant="override")
    we.save_eval_set(es)
    loaded = we.load_eval_set("writing-seed-v1")
    assert loaded.version == "9.9"


@pytest.mark.parametrize("bad", ["../escape", "UPPER", "a" * 40, "x/y", ""])
def test_invalid_set_id_rejected(fresh_db, bad) -> None:
    with pytest.raises(ValueError):
        we.load_eval_set(bad)


def test_seed_loads_and_validates(fresh_db) -> None:
    es = we.load_eval_set("writing-seed-v1")
    assert es is not None
    assert es.schema_version == we.EVAL_SCHEMA_VERSION
    assert {c.case_key for c in es.cases} == {"stem-transformer", "humanities-source", "negative-control"}


# ── per-case runner ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_run_case_all_four_metrics(fresh_db, no_network) -> None:
    case = we.EvalCase(
        case_key="full",
        claim="Transformer 基于注意力机制",
        gold_evidence=we.GoldEvidence(content="Transformer 架构完全基于注意力机制摒弃循环"),
        alignment_gold="supported",
        citations=[{"key": "r1", "title": "Deep learning", "doi": "10.1038/nature14539"}],
        manuscript="See \\cite{r1}. \\bibitem{r1} LeCun. Deep learning.",
        review_rounds=2,
    )
    async with SessionLocal() as db:
        res = await we.run_case(db, case, ecfg=_disabled_cfg())
    m = res["metrics"]
    assert m[we.METRIC_TRUTH] == 1.0
    assert m[we.METRIC_ALIGNMENT] == 1.0
    assert m[we.METRIC_CONSISTENCY] == 1.0
    assert m[we.METRIC_ROUNDS] == 2
    assert res["methods"][we.METRIC_ALIGNMENT] == "gold-label"
    assert res["score"] == 1.0  # mean of the three quality rates
    assert {c["name"] for c in res["checks"]} == {
        we.METRIC_TRUTH, we.METRIC_ALIGNMENT, we.METRIC_CONSISTENCY, we.METRIC_ROUNDS
    }


@pytest.mark.asyncio
async def test_run_case_missing_inputs_omitted_not_fabricated(fresh_db, no_network) -> None:
    case = we.EvalCase(case_key="empty")
    async with SessionLocal() as db:
        res = await we.run_case(db, case, ecfg=_disabled_cfg())
    assert res["metrics"] == {}
    assert res["score"] is None
    assert res["checks"] == []


@pytest.mark.asyncio
async def test_run_case_consistency_failure_scores_zero(fresh_db, no_network) -> None:
    case = we.EvalCase(
        case_key="bad-cons",
        # A bibliography exists but the cited key is missing from it → dangling.
        manuscript="Cites \\cite{missing}. \\bibitem{other} Someone. A paper.",
    )
    async with SessionLocal() as db:
        res = await we.run_case(db, case, ecfg=_disabled_cfg())
    assert res["metrics"][we.METRIC_CONSISTENCY] == 0.0
    assert res["score"] == 0.0


# ── set runner → benchmark table → panel aggregation ─────────────────


@pytest.mark.asyncio
async def test_run_eval_set_records_benchmark_rows(fresh_db, no_network) -> None:
    es = we.load_eval_set("writing-seed-v1")
    async with SessionLocal() as db:
        agg = await we.run_eval_set(db, es, model="test-model")
    assert agg["set_id"] == "writing-seed-v1"
    assert agg["version"] == "1.0"
    assert agg["variant"] == "seed-example"
    assert agg["n_cases"] == 3
    assert agg["ran_at"]
    async with SessionLocal() as db:
        rows = (await db.execute(
            __import__("sqlalchemy").select(BenchmarkRunRow)
        )).scalars().all()
    assert len(rows) == 3
    assert all(r.case_key.startswith("writing/writing-seed-v1/") for r in rows)
    assert all(r.model == "test-model" for r in rows)
    # the caliber stamp travels in notes
    stamp = json.loads(rows[0].notes)
    assert stamp["version"] == "1.0"
    assert stamp["variant"] == "seed-example"
    assert "metrics" in stamp


@pytest.mark.asyncio
async def test_aggregate_groups_by_version_variant(fresh_db, no_network) -> None:
    es1 = we.EvalSet(
        set_id="set-a", version="1.0", variant="stem", discipline="stem",
        cases=[we.EvalCase(case_key="c1", claim="Transformer 注意力",
                           gold_evidence=we.GoldEvidence(content="Transformer 注意力机制"),
                           alignment_gold="supported", review_rounds=2)],
    )
    es2 = we.EvalSet(
        set_id="set-a", version="2.0", variant="stem", discipline="stem",
        cases=[we.EvalCase(case_key="c1", claim="Transformer 注意力",
                           gold_evidence=we.GoldEvidence(content="无关证据通勤调查"),
                           alignment_gold="not_supported", review_rounds=4)],
    )
    async with SessionLocal() as db:
        await we.run_eval_set(db, es1)
        await we.run_eval_set(db, es2)
        panel = await we.aggregate_writing_quality(db)
    assert panel["total_runs"] == 2
    assert len(panel["groups"]) == 2  # split by version
    by_ver = {g["version"]: g for g in panel["groups"]}
    assert by_ver["1.0"]["metrics"][we.METRIC_ALIGNMENT] == 1.0
    assert by_ver["2.0"]["metrics"][we.METRIC_ALIGNMENT] == 0.0
    assert by_ver["1.0"]["avg_review_rounds"] == 2.0
    assert by_ver["2.0"]["avg_review_rounds"] == 4.0
    # overall roll-up averages the two
    assert panel["overall"]["metrics"][we.METRIC_ALIGNMENT] == 0.5
    assert panel["overall"]["n_runs"] == 2


@pytest.mark.asyncio
async def test_aggregate_empty_when_no_writing_runs(fresh_db) -> None:
    async with SessionLocal() as db:
        panel = await we.aggregate_writing_quality(db)
    assert panel["total_runs"] == 0
    assert panel["groups"] == []
    assert panel["overall"]["composite"] is None


@pytest.mark.asyncio
async def test_unmeasurable_case_is_error_not_failed(fresh_db, no_network) -> None:
    # A case with no scoreable input must be "error" (unmeasurable), never
    # "failed" (below standard) — absence of evidence ≠ evidence of failure.
    es = we.EvalSet(
        set_id="empty-case", version="1.0",
        cases=[we.EvalCase(case_key="nothing")],
    )
    async with SessionLocal() as db:
        agg = await we.run_eval_set(db, es)
    assert agg["runs"][0]["status"] == "error"
    assert agg["runs"][0]["score"] is None
    assert agg["composite"] is None
    async with SessionLocal() as db:
        row = (await db.execute(
            __import__("sqlalchemy").select(BenchmarkRunRow)
        )).scalars().one()
    assert row.status == "error"


# ── build from the local literature library ──────────────────────────


async def _seed_library(ws: str | None = None) -> None:
    async with SessionLocal() as db:
        for i in range(3):
            lit = Literature(
                workspace_id=ws, title=f"Paper {i}", authors=[f"Author {i}"],
                year=2020 + i, doi=f"10.1234/p{i}",
            )
            await storage_repo.create_literature(db, lit)
            await storage_repo.replace_chunks(db, lit.id, [
                {"chunk_index": 0, "page": 1,
                 "content": f"This paper studies topic {i} with a novel method. More detail follows."},
            ])
        await db.commit()


@pytest.mark.asyncio
async def test_build_from_library_positive_negative_controls(fresh_db) -> None:
    await _seed_library("ws1")
    async with SessionLocal() as db:
        es = await we.build_eval_set_from_library(
            db, set_id="built", version="1.0", workspace_id="ws1", sample=3,
        )
    pos = [c for c in es.cases if c.case_key.startswith("pos-")]
    neg = [c for c in es.cases if c.case_key.startswith("neg-")]
    assert len(pos) == 3
    assert len(neg) == 3
    assert all(c.alignment_gold == "supported" for c in pos)
    assert all(c.alignment_gold == "not_supported" for c in neg)
    # positive citations carry the real paper metadata
    assert pos[0].citations[0]["doi"].startswith("10.1234/")
    # positive claim is drawn from its own evidence block
    assert pos[0].claim in pos[0].gold_evidence.content


@pytest.mark.asyncio
async def test_build_no_negative_controls(fresh_db) -> None:
    await _seed_library()
    async with SessionLocal() as db:
        es = await we.build_eval_set_from_library(
            db, set_id="built", version="1.0", sample=2, negative_controls=False,
        )
    assert all(c.case_key.startswith("pos-") for c in es.cases)


@pytest.mark.asyncio
async def test_build_empty_library_raises(fresh_db) -> None:
    async with SessionLocal() as db:
        with pytest.raises(ValueError, match="文献库为空"):
            await we.build_eval_set_from_library(db, set_id="x", version="1.0")
