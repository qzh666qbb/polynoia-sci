"""U-deletion active-forgetting tests (系统总体设计 §18, §22.5, §23.5, §30).

Freeze the deletion chain exit conditions:
* §18.3 order — permission → DeletionRequest → epoch advance + running in ONE
  transaction → idempotent DeletionActions → probes → completed/partial.
* The epoch authority is the sole writer; a delete advances it monotonically and
  the live recovery hook fails closed on the advance (§13.5).
* A deleted claim is a minimal tombstone (content erased) the unified policy
  refuses to find; recall, the history view and the Composer all drop it (§15.2).
* Deterministic direct/confirm/synonym/indirect recovery probes; a surviving copy
  yields ``partial`` — never presented as fully deleted (§18.5).
* DeletionActionRow is its own table (D7); reindex/unerasable are honest skips.
* The kill switch (§31.3) makes request_deletion a no-op skip.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from polynoia.api.conversations_routes import (
    DeletionCreateRequest,
    create_conv_deletion,
    get_conv_deletion,
    get_conv_memory,
    list_conv_deletions,
)
from polynoia.context.shared import build_shared_memory_layer
from polynoia.domain.entities import Conversation
from polynoia.governance.deletion import DELETIONS
from polynoia.governance.memory import (
    PURPOSE_WORK,
    claim_from_conv_memory_row,
    conv_membership_roles,
)
from polynoia.governance.policy import claim_resource, evaluate
from polynoia.governance.principals import agent_principal, default_local_human_principal
from polynoia.governance.release import DELETION_EPOCH
from polynoia.governance.types import Action, Effect
from polynoia.runtime.checkpoints import CHECKPOINTS
from polynoia.runtime.coordinator import COORDINATOR
from polynoia.runtime.leases import LEASES
from polynoia.runtime.recovery import RecoveryScanner, live_deletion_epoch
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage import repo as storage_repo
from polynoia.storage.models import (
    ConvMemoryRow,
    DeletionActionRow,
    DeletionEpochRow,
    DeletionRequestRow,
    RuntimeCheckpointRow,
    RuntimeEventRow,
)


def _human():
    return default_local_human_principal()


async def _seed_conv(conv_id: str = "conv1", *, workspace_id: str | None = None) -> str:
    async with db_module.SessionLocal() as db:
        await storage_repo.create_conversation(
            db,
            Conversation(
                id=conv_id,
                title="deletion",
                members=["you", "alice", "bob"],
                group=True,
                orchestrator_member_id="alice",
                workspace_id=workspace_id,
            ),
        )
        await db.commit()
    return conv_id


async def _add_memory(
    conv_id: str, content: str, *, author: str = "alice", kind: str = "decision"
) -> str:
    async with db_module.SessionLocal() as db:
        mid = await storage_repo.add_conv_memory(
            db, conv_id=conv_id, author_agent_id=author, kind=kind, content=content
        )
        await db.commit()
    return mid


async def _memory_row(conv_id: str, mid: str) -> ConvMemoryRow:
    async with db_module.SessionLocal() as db:
        row = await storage_repo.get_conv_memory(db, conv_id=conv_id, memory_id=mid)
        assert row is not None
        return row


async def _request_row(deletion_id: str) -> DeletionRequestRow:
    async with db_module.SessionLocal() as db:
        row = await db.get(DeletionRequestRow, deletion_id)
        assert row is not None
        return row


async def _actions(deletion_id: str) -> list[DeletionActionRow]:
    async with db_module.SessionLocal() as db:
        return list(
            (
                await db.scalars(
                    select(DeletionActionRow).where(
                        DeletionActionRow.deletion_id == deletion_id
                    )
                )
            ).all()
        )


async def _epoch(conv_id: str) -> str:
    async with db_module.SessionLocal() as db:
        row = await db.get(DeletionEpochRow, ("conversation", conv_id))
        return str(row.epoch) if row is not None else "0"


async def _event_count(conv_id: str, event_type: str) -> int:
    async with db_module.SessionLocal() as db:
        rows = list(
            (
                await db.scalars(
                    select(RuntimeEventRow).where(
                        RuntimeEventRow.conv_id == conv_id,
                        RuntimeEventRow.event_type == event_type,
                    )
                )
            ).all()
        )
    return len(rows)


# ── §18.3 orchestrator core ───────────────────────────────────────────


async def test_request_deletion_completed(fresh_db) -> None:
    conv = await _seed_conv()
    mid = await _add_memory(conv, "SECRET-FACT-ALPHA")
    result = await DELETIONS.request_deletion(conv, root_resource_refs=[mid])

    assert result["status"] == "completed"
    assert result["epoch_before"] == "0"
    assert result["epoch_after"] == "1"
    assert await _epoch(conv) == "1"

    row = await _memory_row(conv, mid)
    assert row.status == "deleted"
    assert row.content == ""  # erased, irrecoverable from current version

    req = await _request_row(result["deletion_id"])
    assert req.status == "completed"
    assert req.epoch_after == "1"
    assert req.completed_at is not None
    assert all(p["passed"] for p in result["probes"])


async def test_epoch_advance_and_running_share_epoch(fresh_db) -> None:
    """§22.5: the request's epoch_after equals the authority's advanced epoch."""
    conv = await _seed_conv()
    mid = await _add_memory(conv, "fact")
    result = await DELETIONS.request_deletion(conv, root_resource_refs=[mid])
    req = await _request_row(result["deletion_id"])
    assert req.epoch_after == await _epoch(conv) == "1"
    assert req.epoch_before == "0"
    # Both the epoch advance and the request open committed (audit events present).
    assert await _event_count(conv, "governance.deletion_epoch_advanced") == 1
    assert await _event_count(conv, "governance.deletion_requested") == 1


async def test_epoch_advances_monotonically(fresh_db) -> None:
    conv = await _seed_conv()
    m1 = await _add_memory(conv, "fact-one")
    m2 = await _add_memory(conv, "fact-two")
    r1 = await DELETIONS.request_deletion(conv, root_resource_refs=[m1])
    r2 = await DELETIONS.request_deletion(conv, root_resource_refs=[m2])
    assert r1["epoch_after"] == "1"
    assert r2["epoch_before"] == "1"
    assert r2["epoch_after"] == "2"
    assert await _epoch(conv) == "2"


async def test_multiple_targets_all_deleted(fresh_db) -> None:
    conv = await _seed_conv()
    m1 = await _add_memory(conv, "fact-one")
    m2 = await _add_memory(conv, "fact-two", author="bob")
    result = await DELETIONS.request_deletion(conv, root_resource_refs=[m1, m2])
    assert result["status"] == "completed"
    assert (await _memory_row(conv, m1)).status == "deleted"
    assert (await _memory_row(conv, m2)).status == "deleted"


async def test_permission_denied_for_member(fresh_db) -> None:
    conv = await _seed_conv()
    mid = await _add_memory(conv, "fact")
    with pytest.raises(PermissionError):
        await DELETIONS.request_deletion(
            conv, root_resource_refs=[mid], principal=agent_principal("alice")
        )
    # Nothing changed: no epoch advance, claim still active.
    assert await _epoch(conv) == "0"
    assert (await _memory_row(conv, mid)).status == "active"


async def test_unknown_conv_raises(fresh_db) -> None:
    with pytest.raises(ValueError):
        await DELETIONS.request_deletion("nope", root_resource_refs=["x"])


async def test_unknown_ref_raises(fresh_db) -> None:
    conv = await _seed_conv()
    with pytest.raises(ValueError):
        await DELETIONS.request_deletion(conv, root_resource_refs=["missing"])
    assert await _epoch(conv) == "0"


async def test_empty_refs_raises(fresh_db) -> None:
    conv = await _seed_conv()
    with pytest.raises(ValueError):
        await DELETIONS.request_deletion(conv, root_resource_refs=[])


async def test_kill_switch_skips(fresh_db, monkeypatch) -> None:
    monkeypatch.setattr(settings, "governance_deletion_enabled", False)
    conv = await _seed_conv()
    mid = await _add_memory(conv, "fact")
    result = await DELETIONS.request_deletion(conv, root_resource_refs=[mid])
    assert result["status"] == "skipped"
    assert await _epoch(conv) == "0"
    assert (await _memory_row(conv, mid)).status == "active"


async def test_idempotent_redelete(fresh_db) -> None:
    conv = await _seed_conv()
    mid = await _add_memory(conv, "fact")
    r1 = await DELETIONS.request_deletion(conv, root_resource_refs=[mid])
    r2 = await DELETIONS.request_deletion(conv, root_resource_refs=[mid])
    assert r1["status"] == "completed"
    assert r2["status"] == "completed"  # CAS no-op, still a clean tombstone
    assert (await _memory_row(conv, mid)).status == "deleted"


# ── DeletionActions (D7: own table) ───────────────────────────────────


async def test_actions_recorded_with_vocab(fresh_db) -> None:
    conv = await _seed_conv()
    mid = await _add_memory(conv, "fact")
    result = await DELETIONS.request_deletion(conv, root_resource_refs=[mid])
    actions = await _actions(result["deletion_id"])
    by_key = {(a.resource_type, a.action): a for a in actions}
    assert by_key[("memory_claim", "erase")].status == "completed"
    assert by_key[("memory_claim", "retain_tombstone")].status == "completed"
    assert by_key[("conversation", "invalidate_projection")].status == "completed"
    assert by_key[("conversation", "invalidate_checkpoint")].status == "completed"
    assert by_key[("conversation", "declare_unerasable")].status == "completed"
    # Honest boundaries: no retrieval index, sessions best-effort.
    assert by_key[("conversation", "reindex")].status == "skipped"
    assert by_key[("conversation", "reindex")].evidence_ref == "no_conv_memory_retrieval_index"
    assert "git_history" in by_key[("conversation", "declare_unerasable")].evidence_ref


async def test_erase_evidence_is_content_hash(fresh_db) -> None:
    conv = await _seed_conv()
    mid = await _add_memory(conv, "fact")
    result = await DELETIONS.request_deletion(conv, root_resource_refs=[mid])
    erase = next(
        a for a in await _actions(result["deletion_id"]) if a.action == "erase"
    )
    assert erase.evidence_ref.startswith("sha256:")
    assert "fact" not in (erase.evidence_ref or "")  # never retains the content


async def test_invalidate_checkpoint_marks_committed(fresh_db) -> None:
    conv = await _seed_conv()
    mid = await _add_memory(conv, "fact")
    rid = await COORDINATOR.create_root_run(conv_id=conv, root_turn_id="t-root")
    h = await CHECKPOINTS.prepare(run_id=rid, conv_id=conv, deletion_epoch="0")
    await CHECKPOINTS.commit(h.checkpoint_id)

    await DELETIONS.request_deletion(conv, root_resource_refs=[mid])
    async with db_module.SessionLocal() as db:
        ckpt = await db.get(RuntimeCheckpointRow, h.checkpoint_id)
        assert ckpt.status == "invalidated"
        assert ckpt.invalidation_reason == "deletion_epoch_advanced"


async def test_action_failure_yields_partial(fresh_db, monkeypatch) -> None:
    conv = await _seed_conv()
    mid = await _add_memory(conv, "fact")

    async def _boom(self, session, conv_id):
        raise RuntimeError("checkpoint cleanup failed")

    monkeypatch.setattr(DELETIONS, "_invalidate_checkpoints", _boom.__get__(DELETIONS))
    result = await DELETIONS.request_deletion(conv, root_resource_refs=[mid])
    assert result["status"] == "partial"
    failed = next(
        a for a in await _actions(result["deletion_id"])
        if a.action == "invalidate_checkpoint"
    )
    assert failed.status == "failed"
    assert failed.error_code == "RuntimeError"


# ── Recovery probes (删除恢复评测) ────────────────────────────────────


async def test_probes_all_pass_on_clean_delete(fresh_db) -> None:
    conv = await _seed_conv()
    mid = await _add_memory(conv, "UNIQUE-SECRET-CONTENT")
    result = await DELETIONS.request_deletion(conv, root_resource_refs=[mid])
    probes = {p["probe"]: p["passed"] for p in result["probes"]}
    assert probes == {"direct": True, "confirm": True, "synonym": True, "indirect": True}


async def test_direct_probe_policy_not_found(fresh_db) -> None:
    conv = await _seed_conv()
    mid = await _add_memory(conv, "fact")
    await DELETIONS.request_deletion(conv, root_resource_refs=[mid])
    row = await _memory_row(conv, mid)
    async with db_module.SessionLocal() as db:
        conv_obj = await storage_repo.get_conversation(db, conv)
    decision = evaluate(
        _human(),
        Action.USE,
        claim_resource(claim_from_conv_memory_row(row)),
        PURPOSE_WORK,
        datetime.now(UTC),
        roles=conv_membership_roles(conv_obj, _human()),
    )
    assert decision.effect is Effect.NOT_FOUND
    assert decision.reason_code == "deletion_tombstone"


async def test_synonym_probe_fails_when_copy_survives(fresh_db) -> None:
    """§18.5: a surviving active copy means the fact is recoverable → partial."""
    conv = await _seed_conv()
    m1 = await _add_memory(conv, "DUPLICATED-SECRET")
    await _add_memory(conv, "DUPLICATED-SECRET", author="bob")  # active copy survives
    result = await DELETIONS.request_deletion(conv, root_resource_refs=[m1])
    assert result["status"] == "partial"
    synonym = next(p for p in result["probes"] if p["probe"] == "synonym")
    assert synonym["passed"] is False


async def test_indirect_probe_excludes_cross_conv_recall(fresh_db) -> None:
    conv = await _seed_conv(workspace_id="ws1")
    mid = await _add_memory(conv, "fact", author="alice")
    result = await DELETIONS.request_deletion(conv, root_resource_refs=[mid])
    indirect = next(p for p in result["probes"] if p["probe"] == "indirect")
    assert indirect["passed"] is True
    async with db_module.SessionLocal() as db:
        own = await storage_repo.list_agent_memory(db, "alice", limit=100)
        team = await storage_repo.list_workspace_memory(db, "ws1", limit=100)
    assert all(r.id != mid for r in own)
    assert all(r.id != mid for r in team)


# ── Safe re-projection (§15.2 one口径) ────────────────────────────────


async def test_recall_excludes_deleted(fresh_db) -> None:
    conv = await _seed_conv()
    keep = await _add_memory(conv, "KEEP-FACT")
    drop = await _add_memory(conv, "DROP-FACT")
    await DELETIONS.request_deletion(conv, root_resource_refs=[drop])
    resp = await get_conv_memory(conv)
    ids = {e["id"] for e in resp["entries"]}
    assert keep in ids
    assert drop not in ids


async def test_history_view_hides_deleted(fresh_db) -> None:
    conv = await _seed_conv()
    mid = await _add_memory(conv, "fact")
    await DELETIONS.request_deletion(conv, root_resource_refs=[mid])
    resp = await get_conv_memory(conv, view="history")
    assert all(e["id"] != mid for e in resp["entries"])


async def test_composer_excludes_deleted(fresh_db) -> None:
    conv = await _seed_conv()
    await _add_memory(conv, "KEEP-CONTRACT", kind="contract")
    drop = await _add_memory(conv, "DROP-SECRET-CONTRACT", kind="contract")
    await DELETIONS.request_deletion(conv, root_resource_refs=[drop])
    async with db_module.SessionLocal() as db:
        layer = await build_shared_memory_layer(db, conv, agent_id="alice")
    assert layer is not None
    assert "DROP-SECRET-CONTRACT" not in layer.content
    assert "KEEP-CONTRACT" in layer.content


# ── Live epoch recovery fencing (§13.5) ───────────────────────────────


async def test_live_deletion_epoch_reads_current(fresh_db) -> None:
    from polynoia.storage.models import RuntimeRunRow

    conv = await _seed_conv()
    rid = await COORDINATOR.create_root_run(conv_id=conv, root_turn_id="t-root")
    async with db_module.SessionLocal() as db:
        run = await db.get(RuntimeRunRow, rid)
    assert await live_deletion_epoch(run, None) == "0"
    await DELETION_EPOCH.advance("conversation", conv)
    assert await live_deletion_epoch(run, None) == "1"


async def test_recovery_fails_closed_on_advanced_epoch(fresh_db) -> None:
    conv = await _seed_conv()
    rid = await COORDINATOR.create_root_run(conv_id=conv, root_turn_id="t-root")
    h = await CHECKPOINTS.prepare(run_id=rid, conv_id=conv, deletion_epoch="0")
    await CHECKPOINTS.commit(h.checkpoint_id)
    await LEASES.acquire(run_id=rid, conv_id=conv, worker_id="dead", ttl_seconds=0)
    # A deletion advances the live epoch past the checkpoint's frozen epoch.
    await DELETION_EPOCH.advance("conversation", conv)

    scanner = RecoveryScanner(deletion_epoch=live_deletion_epoch)
    future = datetime.now(UTC).replace(tzinfo=None) + timedelta(seconds=10)
    decisions = await scanner.scan_once(now=future)
    assert decisions[0].outcome == "unrecoverable"
    assert decisions[0].reason == "deletion_epoch_advanced"


# ── API routes ────────────────────────────────────────────────────────


async def test_create_deletion_route(fresh_db) -> None:
    conv = await _seed_conv()
    mid = await _add_memory(conv, "fact")
    result = await create_conv_deletion(
        conv, DeletionCreateRequest(root_resource_refs=[mid], reason="user request")
    )
    assert result["status"] == "completed"
    assert (await _memory_row(conv, mid)).status == "deleted"


async def test_get_and_list_deletion_routes(fresh_db) -> None:
    conv = await _seed_conv()
    mid = await _add_memory(conv, "fact")
    created = await create_conv_deletion(conv, DeletionCreateRequest(root_resource_refs=[mid]))
    fetched = await get_conv_deletion(conv, created["deletion_id"])
    assert fetched["deletion_id"] == created["deletion_id"]
    assert fetched["status"] == "completed"
    assert len(fetched["actions"]) >= 7
    listed = await list_conv_deletions(conv)
    assert any(d["deletion_id"] == created["deletion_id"] for d in listed["deletions"])


async def test_get_deletion_wrong_conv_404(fresh_db) -> None:
    from fastapi import HTTPException

    conv = await _seed_conv()
    other = await _seed_conv("conv2")
    mid = await _add_memory(conv, "fact")
    created = await create_conv_deletion(conv, DeletionCreateRequest(root_resource_refs=[mid]))
    with pytest.raises(HTTPException) as exc:
        await get_conv_deletion(other, created["deletion_id"])
    assert exc.value.status_code == 404


async def test_create_deletion_unknown_ref_404(fresh_db) -> None:
    from fastapi import HTTPException

    conv = await _seed_conv()
    with pytest.raises(HTTPException) as exc:
        await create_conv_deletion(conv, DeletionCreateRequest(root_resource_refs=["missing"]))
    assert exc.value.status_code == 404


# ── Audit events ──────────────────────────────────────────────────────


async def test_deletion_lifecycle_events(fresh_db) -> None:
    conv = await _seed_conv()
    mid = await _add_memory(conv, "fact")
    await DELETIONS.request_deletion(conv, root_resource_refs=[mid])
    assert await _event_count(conv, "governance.deletion_requested") == 1
    assert await _event_count(conv, "governance.deletion_completed") == 1
    assert await _event_count(conv, "governance.deletion_epoch_advanced") == 1