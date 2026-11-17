"""Read-only long-run warning service (NodeVerdict P1-3, §3.5 / §7.2).

Freeze the honesty + bypass invariants:
* The boundary mapper keeps only this Run's Attempt/Wait lifecycle, computes
  duration from the event PAIR, and resolves parent linkage from real lineage
  (retry chain / branch hierarchy) — a wait stays parentless, never a fake edge.
* The service is read-only (writes NOTHING to the ledger), restart-safe (replayed
  from the authoritative ledger), kill-switched, and exception-isolated.
* Every warning is an INFERENCE (band=inferred), never a fact, and never gates.
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import func, select

from polynoia.mediation.run_warnings import _ms, map_lifecycle_events, observe_run_warnings
from polynoia.runtime.coordinator import COORDINATOR
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import RuntimeEventRow


@pytest.fixture
async def client():
    from polynoia.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _iso(ms: float) -> str:
    return datetime.fromtimestamp(ms / 1000.0, UTC).isoformat()


def _ev(etype: str, payload: dict, ms: float) -> dict:
    return {"event_type": etype, "payload": payload, "occurred_at": _iso(ms)}


# ── pure: ISO → ms ──────────────────────────────────────────────────


def test_ms_parses_aware_and_naive() -> None:
    aware = "2026-11-17T00:00:00+00:00"
    naive = "2026-11-17T00:00:00"
    assert _ms(aware) == _ms(naive)  # naive is treated as UTC, never local
    assert _ms(aware) == datetime(2026, 11, 17, tzinfo=UTC).timestamp() * 1000.0


def test_ms_absent_or_invalid_is_none() -> None:
    assert _ms(None) is None
    assert _ms("") is None
    assert _ms("not-a-date") is None


# ── pure: boundary mapper ───────────────────────────────────────────


def test_mapper_keeps_only_this_runs_lifecycle() -> None:
    events = [
        _ev("runtime.attempt_started", {"attempt_id": "a1", "run_id": "r1", "branch_id": "b1"}, 0),
        _ev("runtime.attempt_finished", {"attempt_id": "a1", "run_id": "r1", "status": "completed"}, 50),
        _ev("runtime.attempt_started", {"attempt_id": "a2", "run_id": "OTHER", "branch_id": "b2"}, 0),
        _ev("runtime.state_transition", {"run_id": "r1"}, 10),  # not lifecycle
        _ev("runtime.run_created", {"run_id": "r1"}, 0),  # not lifecycle
    ]
    out = map_lifecycle_events(events, run_id="r1")
    assert [e["op_id"] for e in out] == ["a1", "a1"]
    assert [e["phase"] for e in out] == ["start", "end"]
    assert out[1]["status"] == "completed"


def test_mapper_duration_from_pair_via_observer() -> None:
    from polynoia.runtime.long_run_observer import observe_events

    events = [
        _ev("runtime.attempt_started", {"attempt_id": "a1", "run_id": "r1", "branch_id": "b1"}, 1_000),
        _ev("runtime.attempt_finished", {"attempt_id": "a1", "run_id": "r1", "status": "completed"}, 1_250),
    ]
    report = observe_events(map_lifecycle_events(events, run_id="r1"))
    # 250ms from the PAIR; a lone closed op is its own baseline → ratio 1 → no warning.
    assert report["baseline_ms"] == 250.0
    assert report["closed_count"] == 1


def test_mapper_retry_chain_parent() -> None:
    attempts = [
        {"id": "a1", "turn_id": "t1", "branch_id": "b1"},
        {"id": "a2", "turn_id": "t2", "branch_id": "b1"},
    ]
    events = [
        _ev("runtime.attempt_started", {"attempt_id": "a1", "run_id": "r1", "branch_id": "b1", "turn_id": "t1"}, 0),
        _ev("runtime.attempt_started", {"attempt_id": "a2", "run_id": "r1", "branch_id": "b1", "turn_id": "t2", "retry_of_turn_id": "t1"}, 10),
    ]
    out = map_lifecycle_events(events, run_id="r1", attempts=attempts)
    by_id = {e["op_id"]: e for e in out}
    assert by_id["a2"]["parent_id"] == "a1"  # retry charges the attempt it retries
    assert "parent_id" not in by_id["a1"]


def test_mapper_branch_hierarchy_parent() -> None:
    attempts = [
        {"id": "a-root", "turn_id": "t-root", "branch_id": "b-root"},
        {"id": "a-worker", "turn_id": "t-worker", "branch_id": "b-worker"},
    ]
    branches = [
        {"id": "b-root", "parent_branch_id": None},
        {"id": "b-worker", "parent_branch_id": "b-root"},
    ]
    events = [
        _ev("runtime.attempt_started", {"attempt_id": "a-root", "run_id": "r1", "branch_id": "b-root"}, 0),
        _ev("runtime.attempt_started", {"attempt_id": "a-worker", "run_id": "r1", "branch_id": "b-worker"}, 10),
    ]
    out = map_lifecycle_events(events, run_id="r1", attempts=attempts, branches=branches)
    by_id = {e["op_id"]: e for e in out}
    assert by_id["a-worker"]["parent_id"] == "a-root"  # worker lane charges orchestrator
    assert "parent_id" not in by_id["a-root"]


def test_mapper_wait_is_parentless() -> None:
    events = [
        _ev("runtime.wait_created", {"wait_id": "w1", "run_id": "r1", "wait_kind": "ask_user"}, 0),
        _ev("runtime.wait_resolved", {"wait_id": "w1", "run_id": "r1", "status": "answered"}, 100),
    ]
    out = map_lifecycle_events(events, run_id="r1")
    assert [e["op_id"] for e in out] == ["w1", "w1"]
    assert all("parent_id" not in e for e in out)  # never a fabricated edge
    assert out[1]["status"] == "answered"


def test_mapper_skips_malformed() -> None:
    events = [
        _ev("runtime.attempt_started", {"run_id": "r1"}, 0),  # no attempt_id
        _ev("runtime.attempt_started", {"attempt_id": "a1", "run_id": "r1"}, 0),  # ok
        {"event_type": "runtime.attempt_finished", "payload": {"attempt_id": "a1", "run_id": "r1"}, "occurred_at": "bad"},
        _ev("runtime.attempt_started", "not-a-mapping", 0),  # type: ignore[arg-type]
    ]
    out = map_lifecycle_events(events, run_id="r1")
    assert len(out) == 1 and out[0]["op_id"] == "a1"


# ── service: read-only / never-gate / restart-safe ──────────────────


async def _seed_failed_worker(conv: str) -> str:
    run_id = await COORDINATOR.create_root_run(conv_id=conv, root_turn_id="t-root")
    root_branch = await COORDINATOR.create_branch(
        run_id=run_id, conv_id=conv, agent_id="orch", lane_key="t-root"
    )
    await COORDINATOR.start_attempt(
        run_id=run_id, branch_id=root_branch, conv_id=conv, turn_id="t-root", agent_id="orch"
    )
    worker_branch = await COORDINATOR.create_branch(
        run_id=run_id, conv_id=conv, agent_id="worker", lane_key="t-worker",
        parent_branch_id=root_branch,
    )
    await COORDINATOR.start_attempt(
        run_id=run_id, branch_id=worker_branch, conv_id=conv, turn_id="t-worker", agent_id="worker"
    )
    await COORDINATOR.finish_attempt(turn_id="t-worker", status="failed")
    return run_id


async def _event_count(conv: str) -> int:
    async with db_module.SessionLocal() as session:
        return await session.scalar(
            select(func.count()).select_from(RuntimeEventRow).where(RuntimeEventRow.conv_id == conv)
        )


async def test_service_reports_failed_attempt_as_inferred(fresh_db) -> None:
    run_id = await _seed_failed_worker("c1")
    report = await observe_run_warnings("c1")
    assert report is not None
    assert report["kind"] == "long_run_warnings"
    assert report["run_id"] == run_id and report["conv_id"] == "c1"
    failed = [w for w in report["warnings"] if w["error"]]
    assert failed, "a failed attempt must surface a warning"
    assert failed[0]["severity"] == "critical"
    # Every warning is an inference, never a fact (P0-4 ceiling).
    assert all(w["band"] == "inferred" and w["confidence"] <= 0.95 for w in report["warnings"])
    assert "blame_inference" in failed[0]["reason_codes"]


async def test_service_blame_charges_parent(fresh_db) -> None:
    await _seed_failed_worker("c-blame")
    report = await observe_run_warnings("c-blame")
    assert report is not None
    # The orchestrator (parent of the failed worker) accrues blame > 0.
    parents = [w for w in report["warnings"] if w["blame"] > 0 and not w["error"]]
    assert parents, "the failed worker's anomaly must charge its parent"


async def test_service_is_read_only_no_ledger_write(fresh_db) -> None:
    await _seed_failed_worker("c-ro")
    before = await _event_count("c-ro")
    await observe_run_warnings("c-ro")
    await observe_run_warnings("c-ro")
    assert await _event_count("c-ro") == before  # warnings are inferences, not archived facts


async def test_service_restart_safe_replay_identical(fresh_db) -> None:
    await _seed_failed_worker("c-replay")
    first = await observe_run_warnings("c-replay")
    second = await observe_run_warnings("c-replay")
    assert first == second  # replayed from the ledger, never an in-memory map


async def test_service_open_attempt_scores_open_penalty(fresh_db) -> None:
    run_id = await COORDINATOR.create_root_run(conv_id="c-open", root_turn_id="t-open")
    branch = await COORDINATOR.create_branch(
        run_id=run_id, conv_id="c-open", agent_id="orch", lane_key="t-open"
    )
    await COORDINATOR.start_attempt(
        run_id=run_id, branch_id=branch, conv_id="c-open", turn_id="t-open", agent_id="orch"
    )  # never finished → open
    report = await observe_run_warnings("c-open")
    assert report is not None and report["open_count"] == 1
    open_warnings = [w for w in report["warnings"] if w["open"]]
    assert open_warnings and open_warnings[0]["duration_ms"] is None  # never a fake 0ms
    assert open_warnings[0]["seed"] >= 0.6  # openPenalty


async def test_service_kill_switch_noops(fresh_db, monkeypatch) -> None:
    monkeypatch.setattr(settings, "mediator_shadow_enabled", False)
    await _seed_failed_worker("c-off")
    assert await observe_run_warnings("c-off") is None


async def test_service_no_run_noops(fresh_db) -> None:
    assert await observe_run_warnings("no-run") is None


async def test_service_exception_isolated(fresh_db, monkeypatch) -> None:
    async def boom(*args, **kwargs):
        raise RuntimeError("ledger exploded")

    monkeypatch.setattr(COORDINATOR, "list_runs", boom)
    # Must not raise — the bypass returns None instead of breaking the panel.
    assert await observe_run_warnings("c-boom") is None


# ── HTTP endpoint shape (mirrors cost-signal) ───────────────────────


async def test_endpoint_returns_report(fresh_db, client) -> None:
    run_id = await _seed_failed_worker("c-http")
    resp = await client.get("/api/conversations/c-http/run-warnings")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"report"}
    assert body["report"]["run_id"] == run_id
    assert body["report"]["kind"] == "long_run_warnings"
    assert isinstance(body["report"]["warnings"], list)
    assert isinstance(body["report"]["labels"], list) and body["report"]["labels"]


async def test_endpoint_null_when_no_run(fresh_db, client) -> None:
    resp = await client.get("/api/conversations/empty/run-warnings")
    assert resp.status_code == 200
    assert resp.json() == {"report": None}


async def test_endpoint_null_when_shadow_off(fresh_db, client, monkeypatch) -> None:
    monkeypatch.setattr(settings, "mediator_shadow_enabled", False)
    await _seed_failed_worker("c-http-off")
    resp = await client.get("/api/conversations/c-http-off/run-warnings")
    assert resp.status_code == 200
    assert resp.json() == {"report": None}