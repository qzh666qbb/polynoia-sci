"""Repro-lock route + repo integration (ErgalicsStudio P0-2).

Load-bearing: a lock is built from the ONE ledger and persisted (upsert by
scope+run); export ships JSON + a single-file HTML with a byte-exact integrity
anchor; import validates at the boundary and never trusts a claimed container
digest; verify reports six-category drift (version skew warn-only); reproduce is
an honest tolerance-compare of an already-recorded fresh run (never re-executes),
with LLM metrics excluded from the verdict. Scopes are isolated.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re

import pytest
from fastapi import HTTPException

from polynoia.api.repro_routes import (
    create_lock,
    delete_lock,
    export_lock,
    import_lock,
    list_locks,
    reproduce,
    verify,
)
from polynoia.research.lineage import run_record_from_dict
from polynoia.research.repro_lock import REPRO_LABEL, lock_from_dict
from polynoia.storage import repo as storage_repo
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, SessionLocal, engine


@pytest.fixture
async def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "polynoia.settings.settings.db_url",
        f"sqlite+aiosqlite:///{tmp_path / 'repro-routes.db'}",
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


async def _seed(scope: str, run_id: str, **kw) -> None:
    payload = {
        "run_id": run_id, "source": "experiment", "label": f"run {run_id}",
        "inputs": [{"file_id": "f1", "path": "data/in.csv", "sha256": "sha256:aaa"}],
        "outputs": [{"file_id": "f2", "path": "out/fit.json", "sha256": "sha256:bbb"}],
        "params": {"lr": 0.01, "epochs": 10},
        "metrics": {"rmse": 0.5, "r2": 0.9},
        "seed": "42", "code_commit": "abc123",
    }
    payload.update(kw)
    rec = run_record_from_dict(payload)
    assert rec is not None
    async with SessionLocal() as db:
        await storage_repo.record_run(
            db, scope_id=scope, workspace_id=scope, conv_id="c1", record=rec
        )
        await db.commit()


# ── build + persist + list ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_create_lock_requires_run_id_and_scope(fresh_db) -> None:
    with pytest.raises(HTTPException) as ei:
        await create_lock({"workspace_id": "ws1"})
    assert ei.value.status_code == 400
    with pytest.raises(HTTPException) as ei:
        await create_lock({"run_id": "r1"})
    assert ei.value.status_code == 400


@pytest.mark.asyncio
async def test_create_lock_404_when_run_not_recorded(fresh_db) -> None:
    with pytest.raises(HTTPException) as ei:
        await create_lock({"run_id": "ghost", "workspace_id": "ws1"})
    assert ei.value.status_code == 404


@pytest.mark.asyncio
async def test_create_lock_from_ledger_and_list(fresh_db) -> None:
    await _seed("ws1", "r1")
    out = await create_lock({"run_id": "r1", "workspace_id": "ws1"})
    assert out["kind"] == "repro_locked"
    assert out["label"] == REPRO_LABEL
    assert out["lock_hash"].startswith("sha256:")
    assert out["lock"]["container_digest"] == "unknown"
    assert out["lock"]["data"] == {"f1": "sha256:aaa"}
    locks = (await list_locks(workspace_id="ws1"))["locks"]
    assert len(locks) == 1 and locks[0]["run_id"] == "r1"
    # the persisted hash matches the persisted core content
    core = locks[0]["lock"]
    assert "sha256:" + hashlib.sha256(
        json.dumps(core, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest() == locks[0]["lock_hash"]


@pytest.mark.asyncio
async def test_relock_upserts_in_place(fresh_db) -> None:
    await _seed("ws1", "r1")
    await create_lock({"run_id": "r1", "workspace_id": "ws1"})
    await create_lock({"run_id": "r1", "workspace_id": "ws1", "tolerance_mode": "gpu"})
    locks = (await list_locks(workspace_id="ws1"))["locks"]
    assert len(locks) == 1
    assert locks[0]["lock"]["tolerance_mode"] == "gpu"


@pytest.mark.asyncio
async def test_llm_metrics_and_tolerance_mode_recorded(fresh_db) -> None:
    await _seed("ws1", "r1")
    out = await create_lock({
        "run_id": "r1", "workspace_id": "ws1",
        "llm_metrics": ["r2"], "tolerance_mode": "gpu",
    })
    assert out["lock"]["metric_flags"] == {"r2": True}
    assert out["lock"]["tolerance_mode"] == "gpu"


# ── export ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_export_json_and_html(fresh_db) -> None:
    await _seed("ws1", "r1")
    await create_lock({"run_id": "r1", "workspace_id": "ws1"})
    js = await export_lock("r1", workspace_id="ws1", format="json")
    assert js.media_type.startswith("application/json")
    assert 'attachment; filename="repro-r1.json"' in js.headers["content-disposition"]
    obj = json.loads(js.body.decode())
    assert obj["lock_hash"] and lock_from_dict(obj) is not None

    html = await export_lock("r1", workspace_id="ws1", format="html")
    assert html.media_type.startswith("text/html")
    body = html.body.decode()
    m = re.search(r'<script id="repro-lock-b64" type="text/plain">([^<]+)</script>', body)
    assert m is not None
    decoded = base64.b64decode(m.group(1)).decode()
    assert "sha256:" + hashlib.sha256(decoded.encode()).hexdigest() == obj["lock_hash"]
    assert "data/in.csv" not in body  # never embeds raw dataset paths/content


@pytest.mark.asyncio
async def test_export_bad_format_and_missing_lock(fresh_db) -> None:
    await _seed("ws1", "r1")
    with pytest.raises(HTTPException) as ei:
        await export_lock("r1", workspace_id="ws1", format="pdf")
    assert ei.value.status_code == 400
    with pytest.raises(HTTPException) as ei:
        await export_lock("r1", workspace_id="ws1")  # not locked yet
    assert ei.value.status_code == 404


# ── import ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_import_validates_and_forces_unknown_digest(fresh_db) -> None:
    await _seed("ws1", "r1")
    out = await create_lock({"run_id": "r1", "workspace_id": "ws1"})
    raw = out["lock"]
    raw["container_digest"] = "sha256:fabricated"
    imp = await import_lock({"lock": raw, "workspace_id": "ws1"})
    assert imp["kind"] == "repro_imported"
    assert imp["lock"]["container_digest"] == "unknown"
    with pytest.raises(HTTPException) as ei:
        await import_lock({"lock": {"run_id": "x"}, "workspace_id": "ws1"})
    assert ei.value.status_code == 400


# ── verify ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_verify_clean_against_same_run(fresh_db) -> None:
    await _seed("ws1", "r1")
    await create_lock({"run_id": "r1", "workspace_id": "ws1"})
    report = await verify({"run_id": "r1", "workspace_id": "ws1"})
    assert report["clean"] is True and report["findings"] == []


@pytest.mark.asyncio
async def test_verify_detects_data_drift_from_current_run(fresh_db) -> None:
    await _seed("ws1", "r1")
    await _seed("ws1", "r2", inputs=[{"file_id": "f1", "path": "data/in.csv", "sha256": "sha256:CHANGED"}])
    await create_lock({"run_id": "r1", "workspace_id": "ws1"})
    report = await verify({"run_id": "r1", "workspace_id": "ws1", "current_run_id": "r2"})
    assert report["clean"] is False
    assert any(f["category"] == "data" and f["state"] == "changed" for f in report["findings"])


@pytest.mark.asyncio
async def test_verify_version_skew_warn_only(fresh_db) -> None:
    await _seed("ws1", "r1")
    await create_lock({"run_id": "r1", "workspace_id": "ws1"})
    report = await verify({"run_id": "r1", "workspace_id": "ws1", "model_version": "gpt-next"})
    assert report["clean"] is True  # version skew never blocks
    assert any(f["category"] == "versions" and f["severity"] == "warning" for f in report["findings"])


@pytest.mark.asyncio
async def test_verify_missing_current_run_404(fresh_db) -> None:
    await _seed("ws1", "r1")
    await create_lock({"run_id": "r1", "workspace_id": "ws1"})
    with pytest.raises(HTTPException) as ei:
        await verify({"run_id": "r1", "workspace_id": "ws1", "current_run_id": "ghost"})
    assert ei.value.status_code == 404


@pytest.mark.asyncio
async def test_verify_with_inline_imported_lock(fresh_db) -> None:
    await _seed("ws1", "r1")
    out = await create_lock({"run_id": "r1", "workspace_id": "ws1"})
    report = await verify({"lock": out["lock"], "workspace_id": "ws1", "current_run_id": "r1"})
    assert report["clean"] is True


# ── reproduce ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_reproduce_true_for_matching_rerun(fresh_db) -> None:
    await _seed("ws1", "r1")
    await _seed("ws1", "r2")  # identical inputs/params/seed/metrics
    await create_lock({"run_id": "r1", "workspace_id": "ws1"})
    out = await reproduce({"run_id": "r1", "workspace_id": "ws1", "fresh_run_id": "r2"})
    assert out["reproduced"] is True
    assert out["fresh_run_id"] == "r2"
    assert out["label"] == REPRO_LABEL


@pytest.mark.asyncio
async def test_reproduce_false_on_metric_drift(fresh_db) -> None:
    await _seed("ws1", "r1")
    await _seed("ws1", "r2", metrics={"rmse": 9.0, "r2": 0.9})
    await create_lock({"run_id": "r1", "workspace_id": "ws1"})
    out = await reproduce({"run_id": "r1", "workspace_id": "ws1", "fresh_run_id": "r2"})
    assert out["reproduced"] is False
    assert out["metrics"]["all_deterministic_match"] is False


@pytest.mark.asyncio
async def test_reproduce_false_on_failed_rerun(fresh_db) -> None:
    await _seed("ws1", "r1")
    await _seed("ws1", "r2", status="failed", error="diverged")
    await create_lock({"run_id": "r1", "workspace_id": "ws1"})
    out = await reproduce({"run_id": "r1", "workspace_id": "ws1", "fresh_run_id": "r2"})
    assert out["reproduced"] is False


@pytest.mark.asyncio
async def test_reproduce_llm_drift_does_not_gate(fresh_db) -> None:
    await _seed("ws1", "r1")
    await _seed("ws1", "r2", metrics={"rmse": 0.5, "r2": 0.1})
    await create_lock({"run_id": "r1", "workspace_id": "ws1", "llm_metrics": ["r2"]})
    out = await reproduce({"run_id": "r1", "workspace_id": "ws1", "fresh_run_id": "r2"})
    assert out["reproduced"] is True  # deterministic rmse matched; LLM r2 excluded
    assert out["metrics"]["llm_count"] == 1


@pytest.mark.asyncio
async def test_reproduce_requires_fresh_run_id(fresh_db) -> None:
    await _seed("ws1", "r1")
    await create_lock({"run_id": "r1", "workspace_id": "ws1"})
    with pytest.raises(HTTPException) as ei:
        await reproduce({"run_id": "r1", "workspace_id": "ws1"})
    assert ei.value.status_code == 400
    with pytest.raises(HTTPException) as ei:
        await reproduce({"run_id": "r1", "workspace_id": "ws1", "fresh_run_id": "ghost"})
    assert ei.value.status_code == 404


# ── delete + scope isolation + empty ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_delete_lock(fresh_db) -> None:
    await _seed("ws1", "r1")
    await create_lock({"run_id": "r1", "workspace_id": "ws1"})
    out = await delete_lock("r1", workspace_id="ws1")
    assert out["deleted"] is True
    assert (await list_locks(workspace_id="ws1"))["locks"] == []


@pytest.mark.asyncio
async def test_scopes_isolated(fresh_db) -> None:
    await _seed("ws1", "r1")
    await _seed("ws2", "r1")
    await create_lock({"run_id": "r1", "workspace_id": "ws1"})
    assert len((await list_locks(workspace_id="ws1"))["locks"]) == 1
    assert (await list_locks(workspace_id="ws2"))["locks"] == []


@pytest.mark.asyncio
async def test_empty_scope_honest(fresh_db) -> None:
    assert (await list_locks())["locks"] == []
    assert (await list_locks())["label"] == REPRO_LABEL