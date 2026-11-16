"""Science-output read API integration (ErgalicsStudio P0-3).

Load-bearing: the read endpoint aggregates recorded runs + writing-eval groups
into per-source strips through the pure normalizer; run_id filters to one run;
scopes are isolated; an empty scope is honest (not an error); the writing
alignment keeps its lexical-proxy warning caliber on the SAME bus; and recording
a run archives the normalized presentation fact via the bypass recorder.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from starlette.requests import Request

from polynoia.api.execution import RUNTIME
from polynoia.api.lineage_routes import record_lineage_run
from polynoia.api.science_output_routes import get_science_output
from polynoia.domain.entities import Conversation
from polynoia.research.science_output import SCIENCE_OUTPUT_LABEL
from polynoia.storage import repo as storage_repo
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, SessionLocal, engine
from polynoia.storage.models import BenchmarkRunRow, RuntimeEventRow


@pytest.fixture
async def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "polynoia.settings.settings.db_url",
        f"sqlite+aiosqlite:///{tmp_path / 'science-output-routes.db'}",
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


def _request(conv_id: str, actor: str) -> Request:
    token = RUNTIME.issue_internal_callback_capability(conv_id, actor)
    headers = {
        "x-polynoia-internal-token": token,
        "x-polynoia-conv-id": conv_id,
        "x-polynoia-agent-id": actor,
    }
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/",
            "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
        }
    )


async def _create_conv(conv_id: str, workspace_id: str | None, members: list[str]) -> None:
    async with SessionLocal() as db:
        await storage_repo.create_conversation(
            db,
            Conversation(id=conv_id, title="sci", workspace_id=workspace_id, members=members),
        )
        await db.commit()


async def _record(conv_id: str, actor: str, payload: dict) -> dict:
    return await record_lineage_run(conv_id, payload, _request(conv_id, actor))


async def _seed_writing_row(workspace_id: str, *, method: str = "lexical-proxy") -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    stamp = {
        "set_id": "set1",
        "version": "v1",
        "variant": "default",
        "discipline": "stem",
        "metrics": {
            "citation_truth_rate": 1.0,
            "claim_evidence_alignment": 0.8,
            "consistency_pass": 1.0,
        },
        "methods": {"claim_evidence_alignment": method},
        "ran_at": now.isoformat() + "Z",
    }
    async with SessionLocal() as db:
        db.add(
            BenchmarkRunRow(
                id="w1",
                case_key="writing/set1/pos-1",
                agent_id="writing-eval",
                adapter_id="eval-harness",
                model="writing-eval",
                workspace_id=workspace_id,
                status="passed",
                score=0.93,
                checks=[],
                notes=json.dumps(stamp, ensure_ascii=False),
                started_at=now,
                ended_at=now,
            )
        )
        await db.commit()


async def test_empty_scope_is_honest_not_error(fresh_db) -> None:
    res = await get_science_output()
    assert res["outputs"] == [] and res["label"] == SCIENCE_OUTPUT_LABEL


async def test_recorded_run_produces_strip(fresh_db) -> None:
    await _create_conv("c1", "ws1", ["you", "alice"])
    await _record("c1", "alice", {
        "run_id": "r1", "source": "experiment", "label": "fit",
        "metrics": {"rmse": 0.5, "r2": 0.9},
    })
    res = await get_science_output(workspace_id="ws1")
    run_outputs = [o for o in res["outputs"] if o["source_kind"] == "run"]
    assert len(run_outputs) == 1
    o = run_outputs[0]
    assert o["source_id"] == "r1" and o["label"] == "fit"
    assert {m["key"] for m in o["metrics"]} == {"rmse", "r2"}
    assert o["hash"].startswith("sha256:")


async def test_run_id_filters_to_one_run(fresh_db) -> None:
    await _create_conv("c1", "ws1", ["you", "alice"])
    await _record("c1", "alice", {"run_id": "r1", "source": "experiment", "label": "a", "metrics": {"rmse": 0.5}})
    await _record("c1", "alice", {"run_id": "r2", "source": "experiment", "label": "b", "metrics": {"rmse": 0.6}})
    res = await get_science_output(workspace_id="ws1", run_id="r2")
    assert len(res["outputs"]) == 1
    assert res["outputs"][0]["source_id"] == "r2"
    # run_id filter excludes writing groups too
    assert all(o["source_kind"] == "run" for o in res["outputs"])


async def test_writing_group_on_same_bus_keeps_proxy_caliber(fresh_db) -> None:
    await _create_conv("c1", "ws1", ["you", "alice"])
    await _seed_writing_row("ws1", method="lexical-proxy")
    res = await get_science_output(workspace_id="ws1")
    writing = [o for o in res["outputs"] if o["source_kind"] == "writing"]
    assert len(writing) == 1
    o = writing[0]
    assert o["source_id"] == "set1/v1/default"
    align = next(m for m in o["metrics"] if m["key"] == "claim_evidence_alignment")
    assert align["severity"] == "warning"  # uncalibrated proxy, never judged
    assert align["method"] == "lexical-proxy"
    truth = next(m for m in o["metrics"] if m["key"] == "citation_truth_rate")
    assert truth["value"] == 1.0 and truth["unit"] == "%"


async def test_writing_gold_label_is_ok_caliber(fresh_db) -> None:
    await _create_conv("c1", "ws1", ["you", "alice"])
    await _seed_writing_row("ws1", method="gold-label")
    res = await get_science_output(workspace_id="ws1")
    writing = next(o for o in res["outputs"] if o["source_kind"] == "writing")
    align = next(m for m in writing["metrics"] if m["key"] == "claim_evidence_alignment")
    assert align["severity"] == "ok" and align["method"] == "gold-label"


async def test_scopes_are_isolated(fresh_db) -> None:
    await _create_conv("c1", "ws1", ["you", "alice"])
    await _create_conv("c2", "ws2", ["you", "bob"])
    await _record("c1", "alice", {"run_id": "r1", "source": "experiment", "label": "ws1", "metrics": {"rmse": 0.1}})
    await _record("c2", "bob", {"run_id": "r1", "source": "experiment", "label": "ws2", "metrics": {"rmse": 0.2}})
    o1 = [o for o in (await get_science_output(workspace_id="ws1"))["outputs"] if o["source_kind"] == "run"]
    o2 = [o for o in (await get_science_output(workspace_id="ws2"))["outputs"] if o["source_kind"] == "run"]
    assert [o["label"] for o in o1] == ["ws1"]
    assert [o["label"] for o in o2] == ["ws2"]


async def test_workspace_less_conv_scopes_by_conv(fresh_db) -> None:
    await _create_conv("solo", None, ["you", "alice"])
    await _record("solo", "alice", {"run_id": "r1", "source": "experiment", "label": "solo", "metrics": {"rmse": 0.3}})
    res = await get_science_output(conv_id="solo")
    assert any(o["source_id"] == "r1" for o in res["outputs"])
    assert (await get_science_output(workspace_id="ws-other"))["outputs"] == []


async def test_english_labels(fresh_db) -> None:
    await _create_conv("c1", "ws1", ["you", "alice"])
    await _seed_writing_row("ws1")
    res = await get_science_output(workspace_id="ws1", lang="en")
    writing = next(o for o in res["outputs"] if o["source_kind"] == "writing")
    truth = next(m for m in writing["metrics"] if m["key"] == "citation_truth_rate")
    assert truth["label"] == "Citation truth"


async def test_recording_archives_science_output_fact(fresh_db) -> None:
    await _create_conv("c1", "ws1", ["you", "alice"])
    await _record("c1", "alice", {"run_id": "r1", "source": "experiment", "label": "fit", "metrics": {"rmse": 0.5}})
    async with SessionLocal() as db:
        rows = list(
            await db.scalars(
                select(RuntimeEventRow).where(
                    RuntimeEventRow.conv_id == "c1",
                    RuntimeEventRow.event_type == "runtime.science_output_observed",
                )
            )
        )
    assert len(rows) == 1
    payload = rows[0].payload
    assert payload["source_kind"] == "run" and payload["source_id"] == "r1"
    assert payload["conv_id"] == "c1"
    assert {m["key"] for m in payload["metrics"]} == {"rmse"}


async def test_rerecord_same_result_is_idempotent_fact(fresh_db) -> None:
    await _create_conv("c1", "ws1", ["you", "alice"])
    payload = {"run_id": "r1", "source": "experiment", "label": "fit", "metrics": {"rmse": 0.5}}
    await _record("c1", "alice", payload)
    await _record("c1", "alice", payload)  # same numbers -> same hash -> one fact
    async with SessionLocal() as db:
        rows = list(
            await db.scalars(
                select(RuntimeEventRow).where(
                    RuntimeEventRow.conv_id == "c1",
                    RuntimeEventRow.event_type == "runtime.science_output_observed",
                )
            )
        )
    assert len(rows) == 1