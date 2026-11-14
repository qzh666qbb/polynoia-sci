"""U3 Checkpoint two-phase commit tests (系统总体设计 §13.1-13.2, INV-07/08).

Freeze the checkpoint contract: prepare writes ``preparing`` and validates every
referenced object; commit re-validates lease (fencing), refuses while any Effect
is an unreconcilable ``unknown`` (§13.5), re-checks the manifest hash and CAS-
advances the Run head; ONLY ``committed`` is a recovery start point (INV-07);
invalidation keeps the audit record but is never restorable.
"""

from __future__ import annotations

import pytest

from polynoia.runtime.checkpoints import CHECKPOINTS, CheckpointConflictError
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.effects import EFFECTS
from polynoia.runtime.leases import LEASES, StaleFencingError
from polynoia.storage import db as db_module
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine
from polynoia.storage.models import RuntimeCheckpointRow, RuntimeRunRow, WorkspaceSnapshotRow


@pytest.fixture
async def fresh_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


async def _run(conv: str = "c1", lane: str = "t-root") -> str:
    return await C.create_root_run(conv_id=conv, root_turn_id=lane)


async def _get_run(rid: str) -> RuntimeRunRow:
    async with db_module.SessionLocal() as session:
        run = await session.get(RuntimeRunRow, rid)
        assert run is not None
        return run


async def _prepare(rid: str, **kw):
    return await CHECKPOINTS.prepare(run_id=rid, conv_id="c1", **kw)


async def _snapshot_row(rid: str) -> str:
    """Insert a bare WorkspaceSnapshotRow so prepare can validate a real ref."""
    sid = "snap_" + rid[-8:]
    async with db_module.SessionLocal() as session:
        session.add(
            WorkspaceSnapshotRow(
                id=sid,
                conv_id="c1",
                workspace_id="ws1",
                run_id=rid,
                untracked_manifest=[],
            )
        )
        await session.commit()
    return sid


async def _tamper_manifest(ckpt_id: str) -> None:
    """Corrupt the frozen manifest so its recorded hash no longer matches."""
    async with db_module.SessionLocal() as session:
        row = await session.get(RuntimeCheckpointRow, ckpt_id)
        assert row is not None
        row.manifest_json = {**row.manifest_json, "git_head_sha": "tampered"}
        await session.commit()


async def test_prepare_writes_preparing(fresh_db) -> None:
    rid = await _run()
    h = await _prepare(rid, git_base_sha="base", git_head_sha="head")
    assert h.status == "preparing"
    assert h.manifest_hash and h.manifest_hash.startswith("sha256:")
    row = await CHECKPOINTS.get(h.checkpoint_id)
    assert row.status == "preparing" and row.prepared_at is not None
    assert row.committed_at is None


async def test_prepare_unknown_run_raises(fresh_db) -> None:
    with pytest.raises(ValueError):
        await _prepare("run_missing")


async def test_prepare_missing_snapshot_ref_raises(fresh_db) -> None:
    rid = await _run()
    with pytest.raises(ValueError):
        await _prepare(rid, workspace_snapshot_id="snap_missing")


async def test_prepare_accepts_real_snapshot_ref(fresh_db) -> None:
    rid = await _run()
    sid = await _snapshot_row(rid)
    h = await _prepare(rid, workspace_snapshot_id=sid)
    assert (await CHECKPOINTS.get(h.checkpoint_id)).workspace_snapshot_id == sid


async def test_commit_advances_run_head(fresh_db) -> None:
    rid = await _run()
    before = (await _get_run(rid)).version
    h = await _prepare(rid, git_head_sha="head")
    committed = await CHECKPOINTS.commit(h.checkpoint_id)
    assert committed.status == "committed"
    row = await CHECKPOINTS.get(h.checkpoint_id)
    assert row.committed_at is not None
    run = await _get_run(rid)
    assert run.last_checkpoint_id == h.checkpoint_id
    assert run.version == before + 1


async def test_only_committed_is_recoverable(fresh_db) -> None:
    """INV-07: a preparing (or invalidated) checkpoint is never a start point."""
    rid = await _run()
    assert await CHECKPOINTS.get_latest_committed(rid) is None
    h = await _prepare(rid)
    assert await CHECKPOINTS.get_latest_committed(rid) is None  # still preparing
    await CHECKPOINTS.commit(h.checkpoint_id)
    latest = await CHECKPOINTS.get_latest_committed(rid)
    assert latest is not None and latest.id == h.checkpoint_id
    # A newer preparing checkpoint must NOT shadow the committed recovery point.
    await _prepare(rid)
    assert (await CHECKPOINTS.get_latest_committed(rid)).id == h.checkpoint_id


async def test_latest_committed_orders_by_commit_time(fresh_db) -> None:
    rid = await _run()
    first = await _prepare(rid, git_head_sha="h1")
    await CHECKPOINTS.commit(first.checkpoint_id)
    second = await _prepare(rid, git_head_sha="h2")
    await CHECKPOINTS.commit(second.checkpoint_id)
    assert (await CHECKPOINTS.get_latest_committed(rid)).id == second.checkpoint_id


async def test_commit_is_idempotent(fresh_db) -> None:
    rid = await _run()
    h = await _prepare(rid)
    await CHECKPOINTS.commit(h.checkpoint_id)
    version_after_first = (await _get_run(rid)).version
    again = await CHECKPOINTS.commit(h.checkpoint_id)
    assert again.status == "committed"
    assert (await _get_run(rid)).version == version_after_first  # no second bump
    committed = [
        e
        for e in await C.list_events(conv_id="c1")
        if e.event_type == "runtime.checkpoint_committed"
    ]
    assert len(committed) == 1


async def test_commit_stale_fencing_rejected(fresh_db) -> None:
    """INV-08: an old owner's token can never commit a checkpoint."""
    rid = await _run()
    ga = await LEASES.acquire(run_id=rid, conv_id="c1", worker_id="A")
    gb = await LEASES.acquire(run_id=rid, conv_id="c1", worker_id="B")
    h = await _prepare(rid)
    with pytest.raises(StaleFencingError):
        await CHECKPOINTS.commit(h.checkpoint_id, fencing_token=ga.fencing_token)
    assert (await CHECKPOINTS.get(h.checkpoint_id)).status == "preparing"  # atomic
    assert (await _get_run(rid)).last_checkpoint_id is None
    assert await CHECKPOINTS.commit(h.checkpoint_id, fencing_token=gb.fencing_token)
    assert (await CHECKPOINTS.get(h.checkpoint_id)).status == "committed"


async def test_unknown_effect_blocks_commit(fresh_db) -> None:
    """§13.5: an unreconcilable unknown Effect makes a checkpoint unsafe."""
    rid = await _run()
    eff = await EFFECTS.prepare(
        run_id=rid,
        conv_id="c1",
        effect_kind="tool",
        target_system="mcp",
        operation="bash",
        idempotency_key="k1",
    )
    await EFFECTS.dispatch(eff.effect_id)
    await EFFECTS.mark_unknown(eff.effect_id)
    h = await _prepare(rid)
    with pytest.raises(CheckpointConflictError):
        await CHECKPOINTS.commit(h.checkpoint_id)
    assert (await CHECKPOINTS.get(h.checkpoint_id)).status == "preparing"
    # Once reconciled to a known terminal state the checkpoint may commit.
    await EFFECTS.reconcile(eff.effect_id, status="completed", response_hash="r")
    assert (await CHECKPOINTS.commit(h.checkpoint_id)).status == "committed"


async def test_manifest_hash_mismatch_blocks_commit(fresh_db) -> None:
    rid = await _run()
    h = await _prepare(rid, git_head_sha="head")
    await _tamper_manifest(h.checkpoint_id)
    with pytest.raises(CheckpointConflictError):
        await CHECKPOINTS.commit(h.checkpoint_id)
    assert (await CHECKPOINTS.get(h.checkpoint_id)).status == "preparing"


async def test_invalidate_keeps_audit(fresh_db) -> None:
    rid = await _run()
    h = await _prepare(rid)
    await CHECKPOINTS.commit(h.checkpoint_id)
    assert await CHECKPOINTS.invalidate(h.checkpoint_id, reason="base moved") is True
    row = await CHECKPOINTS.get(h.checkpoint_id)
    assert row is not None  # audit kept, not deleted
    assert row.status == "invalidated"
    assert row.invalidation_reason == "base moved"
    assert row.invalidated_at is not None
    assert await CHECKPOINTS.get_latest_committed(rid) is None  # no longer recoverable


async def test_invalidate_is_idempotent(fresh_db) -> None:
    rid = await _run()
    h = await _prepare(rid)
    assert await CHECKPOINTS.invalidate(h.checkpoint_id, reason="r") is True
    assert await CHECKPOINTS.invalidate(h.checkpoint_id, reason="r") is False


async def test_cannot_commit_invalidated(fresh_db) -> None:
    rid = await _run()
    h = await _prepare(rid)
    await CHECKPOINTS.invalidate(h.checkpoint_id, reason="superseded")
    with pytest.raises(CheckpointConflictError):
        await CHECKPOINTS.commit(h.checkpoint_id)


async def test_checkpoint_events_emitted(fresh_db) -> None:
    rid = await _run()
    h = await _prepare(rid)
    await CHECKPOINTS.commit(h.checkpoint_id)
    other = await _prepare(rid)
    await CHECKPOINTS.invalidate(other.checkpoint_id, reason="r")
    types = [e.event_type for e in await C.list_events(conv_id="c1")]
    assert "runtime.checkpoint_prepared" in types
    assert "runtime.checkpoint_committed" in types
    assert "runtime.checkpoint_invalidated" in types