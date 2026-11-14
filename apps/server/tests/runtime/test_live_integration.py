"""Runtime live-integration tests (§13.4 integration, §28 resident sweep).

Freeze the three live wirings that close the U3 bypass boundary:

* resident sweep — one pass runs BOTH expired-lease recovery and intervention
  receipt upkeep, each exception-isolated; cadence default meets §28 (<=30s).
* real Harness resume — the injected ResumeHook abandons the fenced-out
  worker's attempts, leaves a durable intent (never on a live turn / pending
  wait), and the intent is claimed exactly once; the scanner end-to-end leaves
  a recoverable, re-drivable Run.
* SandboxBinding lifecycle — turn start binds Run/Branch → worktree (active),
  turn end freezes, conv delete releases; superseded lane bindings release.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from polynoia.runtime import bindings, resume
from polynoia.runtime.checkpoints import CHECKPOINTS
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.leases import LEASES
from polynoia.runtime.recovery import RECOVERY, RecoveryScanner, recovery_sweep_once
from polynoia.runtime.wait_states import WAITS
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage import repo as storage_repo
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine
from polynoia.storage.models import (
    PolynoiaTurnRow,
    RuntimeAttemptRow,
    RuntimeRunRow,
    SandboxBindingRow,
)


@pytest.fixture
async def fresh_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


def _future() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None) + timedelta(seconds=10)


async def _seeded_run(
    conv: str = "c1", *, turn_status: str = "failed", turn_text: str = "do the work"
) -> tuple[str, str, str]:
    """A root Run + branch + running Attempt whose legacy turn is terminal.

    create_polynoia_turn's U2 bypass ledgers the attempt as running; the legacy
    turn is then terminalized with a RAW update — exactly what the startup
    reaper (_reset_stuck_polynoia_turns) does after a crash, leaving the
    orphaned attempt running in the ledger.
    """
    turn_id = f"turn-{conv}-root"
    await storage_repo.create_polynoia_turn(
        turn_id=turn_id,
        conv_id=conv,
        agent_id="w1",
        input_json={"text": turn_text},
    )
    if turn_status != "running":
        async with db_module.SessionLocal() as session:
            row = await session.get(PolynoiaTurnRow, turn_id)
            row.status = turn_status
            await session.commit()
    rid = await C.create_root_run(conv_id=conv, root_turn_id=turn_id)
    bid = await C.create_branch(run_id=rid, conv_id=conv, agent_id="w1", lane_key=turn_id)
    await C.start_attempt(
        run_id=rid, branch_id=bid, conv_id=conv, turn_id=turn_id, agent_id="w1"
    )
    return rid, bid, turn_id


async def _checkpoint(rid: str, conv: str = "c1") -> str:
    h = await CHECKPOINTS.prepare(run_id=rid, conv_id=conv)
    await CHECKPOINTS.commit(h.checkpoint_id)
    return h.checkpoint_id


async def _get_run(rid: str) -> RuntimeRunRow:
    async with db_module.SessionLocal() as session:
        run = await session.get(RuntimeRunRow, rid)
        assert run is not None
        return run


async def _attempts(rid: str) -> list[RuntimeAttemptRow]:
    async with db_module.SessionLocal() as session:
        return list(
            (
                await session.scalars(
                    select(RuntimeAttemptRow).where(RuntimeAttemptRow.run_id == rid)
                )
            ).all()
        )


async def _bindings(conv: str = "c1") -> list[SandboxBindingRow]:
    async with db_module.SessionLocal() as session:
        return list(
            (
                await session.scalars(
                    select(SandboxBindingRow).where(SandboxBindingRow.conv_id == conv)
                )
            ).all()
        )


# ── Resident sweep (§28) ─────────────────────────────────────────────


async def test_scan_interval_default_meets_spec() -> None:
    assert 1 <= settings.runtime_recovery_scan_interval_seconds <= 30


async def test_sweep_once_runs_both_halves(fresh_db, monkeypatch) -> None:
    calls: list[str] = []

    async def fake_scan(**_kw):
        calls.append("scan")
        return []

    async def fake_iv_recover():
        calls.append("iv")
        return {"expired": [], "failed": []}

    monkeypatch.setattr(RECOVERY, "scan_once", fake_scan)
    monkeypatch.setattr(
        "polynoia.mediation.intervention.INTERVENTIONS.recover", fake_iv_recover
    )
    await recovery_sweep_once()
    assert calls == ["scan", "iv"]


async def test_sweep_once_isolates_each_half(fresh_db, monkeypatch) -> None:
    calls: list[str] = []

    async def broken_scan(**_kw):
        raise RuntimeError("scan exploded")

    async def fake_iv_recover():
        calls.append("iv")
        return {"expired": [], "failed": []}

    monkeypatch.setattr(RECOVERY, "scan_once", broken_scan)
    monkeypatch.setattr(
        "polynoia.mediation.intervention.INTERVENTIONS.recover", fake_iv_recover
    )
    await recovery_sweep_once()  # must not raise
    assert calls == ["iv"]

    async def broken_iv():
        raise RuntimeError("iv exploded")

    monkeypatch.setattr(
        "polynoia.mediation.intervention.INTERVENTIONS.recover", broken_iv
    )
    await recovery_sweep_once()  # must not raise either


# ── Resume hook ──────────────────────────────────────────────────────


async def test_request_resume_sets_intent_and_abandons_attempts(fresh_db) -> None:
    rid, _bid, turn_id = await _seeded_run()
    ckpt = await _checkpoint(rid)
    run = await _get_run(rid)
    await resume.request_resume(run, await _ckpt_row(ckpt), new_epoch=2)

    fresh = await _get_run(rid)
    assert fresh.resume_requested_at is not None
    # The dead worker's attempt is abandoned, but recovery still owns the Run:
    # it stays running (advance_run=False), awaiting the real re-drive.
    assert fresh.status == "running"
    atts = await _attempts(rid)
    assert [a.status for a in atts] == ["failed"]
    events = await C.list_events(conv_id="c1")
    requested = [e for e in events if e.event_type == "runtime.run_resume_requested"]
    assert len(requested) == 1
    assert requested[0].payload["turn_id"] == turn_id
    assert requested[0].payload["new_epoch"] == 2


async def _ckpt_row(ckpt_id: str):
    async with db_module.SessionLocal() as session:
        from polynoia.storage.models import RuntimeCheckpointRow

        row = await session.get(RuntimeCheckpointRow, ckpt_id)
        assert row is not None
        return row


async def test_request_resume_skips_pending_wait(fresh_db) -> None:
    rid, bid, _turn = await _seeded_run()
    ckpt = await _checkpoint(rid)
    await WAITS.create(
        run_id=rid,
        conv_id="c1",
        branch_id=bid,
        wait_kind="ask_user",
        source_object_type="ask_form",
        source_object_id="ask-1",
    )
    await resume.request_resume(await _get_run(rid), await _ckpt_row(ckpt), 2)
    assert (await _get_run(rid)).resume_requested_at is None
    assert [a.status for a in await _attempts(rid)] == ["running"]


async def test_request_resume_skips_live_turn(fresh_db) -> None:
    rid, _bid, _turn = await _seeded_run(turn_status="running")
    ckpt = await _checkpoint(rid)
    await resume.request_resume(await _get_run(rid), await _ckpt_row(ckpt), 2)
    assert (await _get_run(rid)).resume_requested_at is None
    assert [a.status for a in await _attempts(rid)] == ["running"]


async def test_request_resume_idempotent(fresh_db) -> None:
    rid, _bid, _turn = await _seeded_run()
    ckpt = await _checkpoint(rid)
    await resume.request_resume(await _get_run(rid), await _ckpt_row(ckpt), 2)
    first = (await _get_run(rid)).resume_requested_at
    await resume.request_resume(await _get_run(rid), await _ckpt_row(ckpt), 3)
    assert (await _get_run(rid)).resume_requested_at == first
    events = await C.list_events(conv_id="c1")
    assert (
        len([e for e in events if e.event_type == "runtime.run_resume_requested"]) == 1
    )


async def test_request_resume_kill_switch(fresh_db, monkeypatch) -> None:
    monkeypatch.setattr(settings, "runtime_resume_enabled", False)
    rid, _bid, _turn = await _seeded_run()
    ckpt = await _checkpoint(rid)
    await resume.request_resume(await _get_run(rid), await _ckpt_row(ckpt), 2)
    assert (await _get_run(rid)).resume_requested_at is None


async def test_request_resume_skips_terminal_run(fresh_db) -> None:
    rid, _bid, _turn = await _seeded_run()
    ckpt = await _checkpoint(rid)
    async with db_module.SessionLocal() as session:
        run = await session.get(RuntimeRunRow, rid)
        run.status = "completed"
        await session.commit()
    await resume.request_resume(await _get_run(rid), await _ckpt_row(ckpt), 2)
    assert (await _get_run(rid)).resume_requested_at is None


async def test_request_resume_isolated_on_failure(fresh_db, monkeypatch) -> None:
    rid, _bid, _turn = await _seeded_run()
    ckpt = await _checkpoint(rid)

    async def broken(*_a, **_kw):
        raise RuntimeError("ledger down")

    monkeypatch.setattr(C, "list_attempts", broken)
    # Must not raise — the scanner already committed the recovery decision.
    await resume.request_resume(await _get_run(rid), await _ckpt_row(ckpt), 2)
    assert (await _get_run(rid)).resume_requested_at is None


# ── Intent claim + target resolution ─────────────────────────────────


async def test_claim_resume_exactly_once(fresh_db) -> None:
    rid, _bid, _turn = await _seeded_run()
    ckpt = await _checkpoint(rid)
    await resume.request_resume(await _get_run(rid), await _ckpt_row(ckpt), 2)
    results = await asyncio.gather(resume.claim_resume(rid), resume.claim_resume(rid))
    assert sorted(results) == [False, True]
    assert (await _get_run(rid)).resume_requested_at is None
    assert await resume.claim_resume(rid) is False


async def test_pending_resumes_scoped_to_conv(fresh_db) -> None:
    rid1, _b1, _t1 = await _seeded_run(conv="c1")
    rid2, _b2, _t2 = await _seeded_run(conv="c2")
    for rid in (rid1, rid2):
        ckpt = await _checkpoint(rid, conv=(await _get_run(rid)).conv_id)
        await resume.request_resume(await _get_run(rid), await _ckpt_row(ckpt), 2)
    pending = await resume.pending_resumes("c1")
    assert [r.id for r in pending] == [rid1]
    assert await resume.pending_resumes("c-none") == []


async def test_resume_target_turn_is_latest_attempt(fresh_db) -> None:
    rid, bid, turn_id = await _seeded_run()
    retry_turn = "turn-c1-retry"
    await storage_repo.create_polynoia_turn(
        turn_id=retry_turn,
        conv_id="c1",
        agent_id="w1",
        retry_of_turn_id=turn_id,
        input_json={"text": "do the work"},
    )
    await C.start_attempt(
        run_id=rid,
        branch_id=bid,
        conv_id="c1",
        turn_id=retry_turn,
        agent_id="w1",
        attempt_no=2,
        retry_of_turn_id=turn_id,
    )
    target = await resume.resume_target_turn(rid)
    assert target is not None and target.id == retry_turn


async def test_scanner_end_to_end_leaves_redrivable_run(fresh_db) -> None:
    """Expired lease → fenced recovery → durable resume intent, one scan."""
    rid, _bid, turn_id = await _seeded_run()
    await _checkpoint(rid)
    await LEASES.acquire(run_id=rid, conv_id="c1", worker_id="dead", ttl_seconds=0)
    scanner = RecoveryScanner(resume=resume.request_resume)
    decisions = await scanner.scan_once(now=_future())
    assert len(decisions) == 1 and decisions[0].outcome == "recovered"
    run = await _get_run(rid)
    assert run.status == "running" and run.resume_requested_at is not None
    assert [a.status for a in await _attempts(rid)] == ["failed"]
    target = await resume.resume_target_turn(rid)
    assert target is not None and target.id == turn_id
    assert target.status == "failed"  # terminal → replayable by the driver


# ── advance_run=False ────────────────────────────────────────────────


async def test_finish_attempt_advance_run_false_keeps_run_running(fresh_db) -> None:
    rid, bid, turn_id = await _seeded_run()
    await C.finish_attempt(turn_id=turn_id, status="failed", advance_run=False)
    assert (await _get_run(rid)).status == "running"
    assert [a.status for a in await _attempts(rid)] == ["failed"]
    # A later attempt finishing via the DEFAULT path still terminalizes the Run
    # (failed — the abandoned attempt counts as a failure).
    retry_turn = "turn-c1-retry"
    await storage_repo.create_polynoia_turn(
        turn_id=retry_turn,
        conv_id="c1",
        agent_id="w1",
        retry_of_turn_id=turn_id,
        input_json={"text": "do the work"},
    )
    await C.start_attempt(
        run_id=rid,
        branch_id=bid,
        conv_id="c1",
        turn_id=retry_turn,
        agent_id="w1",
        attempt_no=2,
        retry_of_turn_id=turn_id,
    )
    await C.finish_attempt(turn_id=retry_turn, status="completed")
    assert (await _get_run(rid)).status == "failed"


# ── SandboxBinding lifecycle ─────────────────────────────────────────


async def test_observe_turn_binding_creates_active_row(fresh_db, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "sandbox_root", tmp_path)
    rid, bid, turn_id = await _seeded_run()
    await bindings.observe_turn_binding(
        "c1", "w1", turn_id, workspace_id="ws1", base_commit_sha="base-sha"
    )
    rows = await _bindings()
    assert len(rows) == 1
    row = rows[0]
    assert row.run_id == rid and row.branch_id == bid
    assert row.state == "active" and row.sandbox_kind == "worktree"
    assert row.git_branch == "agent/w1/conv-c1"
    assert row.base_commit_sha == "base-sha"
    assert row.worktree_path and row.root_path
    assert row.released_at is None


async def test_observe_turn_binding_releases_superseded_lane(
    fresh_db, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "sandbox_root", tmp_path)
    rid1, _b1, turn1 = await _seeded_run()
    await bindings.observe_turn_binding("c1", "w1", turn1, workspace_id="ws1")
    # A second user message → new root Run/branch on the SAME lane.
    turn2 = "turn-c1-second"
    await storage_repo.create_polynoia_turn(
        turn_id=turn2, conv_id="c1", agent_id="w1", input_json={"text": "more"}
    )
    rid2 = await C.create_root_run(conv_id="c1", root_turn_id=turn2)
    bid2 = await C.create_branch(run_id=rid2, conv_id="c1", agent_id="w1", lane_key=turn2)
    await C.start_attempt(
        run_id=rid2, branch_id=bid2, conv_id="c1", turn_id=turn2, agent_id="w1"
    )
    await bindings.observe_turn_binding("c1", "w1", turn2, workspace_id="ws1")
    rows = {r.run_id: r for r in await _bindings()}
    assert rows[rid1].state == "released" and rows[rid1].released_at is not None
    assert rows[rid2].state == "active"


async def test_freeze_and_release_lifecycle(fresh_db, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "sandbox_root", tmp_path)
    _rid, _bid, turn_id = await _seeded_run()
    await bindings.observe_turn_binding("c1", "w1", turn_id, workspace_id="ws1")
    await bindings.freeze_turn_binding(turn_id)
    assert [r.state for r in await _bindings()] == ["frozen"]
    await bindings.release_conv_bindings("c1")
    rows = await _bindings()
    assert [r.state for r in rows] == ["released"]
    assert rows[0].released_at is not None


async def test_binding_requires_ledgered_attempt(fresh_db, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "sandbox_root", tmp_path)
    # A turn id with no ledger Attempt (never created / bypass failed) binds
    # nothing — the binding must never guess a Run/Branch.
    await bindings.observe_turn_binding("c1", "w1", "turn-never-created", workspace_id="ws1")
    assert await _bindings() == []


async def test_binding_kill_switch(fresh_db, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "sandbox_root", tmp_path)
    monkeypatch.setattr(settings, "runtime_u3_enabled", False)
    _rid, _bid, turn_id = await _seeded_run()
    await bindings.observe_turn_binding("c1", "w1", turn_id, workspace_id="ws1")
    assert await _bindings() == []


async def test_binding_isolated_on_failure(fresh_db, monkeypatch) -> None:
    _rid, _bid, turn_id = await _seeded_run()

    async def broken(*_a, **_kw):
        raise RuntimeError("ledger down")

    monkeypatch.setattr(C, "get_attempt_by_turn", broken)
    await bindings.observe_turn_binding("c1", "w1", turn_id, workspace_id="ws1")
    await bindings.freeze_turn_binding(turn_id)
    await bindings.release_conv_bindings("c1")  # none may raise