"""U3 Run Inspector HTTP API tests (系统总体设计 §20.3, §21, INV-07/08).

Exercise the observe-only U3 endpoints over a real ASGI app: Effect Ledger,
two-phase checkpoints, the committed-only recovery point (INV-07), durable
WaitStates, and the commit-owner lease — which must NEVER expose its fencing_token
(a read API leaking the commit capability would break INV-08).
"""

from __future__ import annotations

import httpx
import pytest

from polynoia.runtime.checkpoints import CHECKPOINTS
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.effects import EFFECTS
from polynoia.runtime.leases import LEASES
from polynoia.runtime.wait_states import WAITS
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine


@pytest.fixture
async def fresh_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


@pytest.fixture
async def client():
    from polynoia.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def _run(conv: str = "c1", lane: str = "t-root") -> str:
    return await C.create_root_run(conv_id=conv, root_turn_id=lane)


async def _effect(rid: str, key: str = "k1"):
    return await EFFECTS.prepare(
        run_id=rid,
        conv_id="c1",
        effect_kind="tool",
        target_system="mcp",
        operation="bash",
        idempotency_key=key,
    )


async def test_effects_endpoint(fresh_db, client) -> None:
    rid = await _run()
    eff = await _effect(rid)
    await EFFECTS.dispatch(eff.effect_id)
    await EFFECTS.complete(eff.effect_id, response_hash="sha256:r")
    resp = await client.get(f"/api/runtime/runs/{rid}/effects")
    assert resp.status_code == 200
    effects = resp.json()["effects"]
    assert len(effects) == 1
    assert effects[0]["status"] == "completed" and effects[0]["operation"] == "bash"
    assert effects[0]["response_hash"] == "sha256:r"
    # status filter
    assert len((await client.get(f"/api/runtime/runs/{rid}/effects?status=completed")).json()["effects"]) == 1
    assert (await client.get(f"/api/runtime/runs/{rid}/effects?status=unknown")).json()["effects"] == []


async def test_checkpoints_endpoint(fresh_db, client) -> None:
    rid = await _run()
    h = await CHECKPOINTS.prepare(run_id=rid, conv_id="c1", git_head_sha="head")
    await CHECKPOINTS.commit(h.checkpoint_id)
    resp = await client.get(f"/api/runtime/runs/{rid}/checkpoints")
    assert resp.status_code == 200
    ckpts = resp.json()["checkpoints"]
    assert len(ckpts) == 1 and ckpts[0]["status"] == "committed"
    assert ckpts[0]["manifest_hash"].startswith("sha256:")
    assert "manifest_json" not in ckpts[0]  # bulky manifest omitted from the summary


async def test_recovery_point_only_committed(fresh_db, client) -> None:
    """INV-07: the recovery-point endpoint returns ONLY a committed checkpoint."""
    rid = await _run()
    h = await CHECKPOINTS.prepare(run_id=rid, conv_id="c1")
    assert (await client.get(f"/api/runtime/runs/{rid}/recovery-point")).json()["checkpoint"] is None
    await CHECKPOINTS.commit(h.checkpoint_id)
    point = (await client.get(f"/api/runtime/runs/{rid}/recovery-point")).json()["checkpoint"]
    assert point is not None and point["id"] == h.checkpoint_id


async def test_waits_endpoint(fresh_db, client) -> None:
    rid = await _run()
    await WAITS.create(
        run_id=rid,
        conv_id="c1",
        wait_kind="ask_user",
        source_object_type="ask_form",
        source_object_id="ask1",
    )
    resp = await client.get(f"/api/runtime/runs/{rid}/waits")
    assert resp.status_code == 200
    waits = resp.json()["waits"]
    assert len(waits) == 1 and waits[0]["status"] == "pending"
    assert waits[0]["wait_kind"] == "ask_user"
    assert len((await client.get(f"/api/runtime/runs/{rid}/waits?status=pending")).json()["waits"]) == 1


async def test_lease_endpoint_never_exposes_fencing_token(fresh_db, client) -> None:
    """INV-08: a read API must not leak the commit capability token."""
    rid = await _run()
    grant = await LEASES.acquire(run_id=rid, conv_id="c1", worker_id="w1")
    resp = await client.get(f"/api/runtime/runs/{rid}/lease")
    assert resp.status_code == 200
    lease = resp.json()["lease"]
    assert lease["epoch"] == grant.epoch and lease["worker_id"] == "w1"
    assert lease["status"] == "active"
    assert "fencing_token" not in lease  # never exposed


async def test_unknown_run_returns_empty(fresh_db, client) -> None:
    rid = "run_does_not_exist"
    assert (await client.get(f"/api/runtime/runs/{rid}/effects")).json()["effects"] == []
    assert (await client.get(f"/api/runtime/runs/{rid}/checkpoints")).json()["checkpoints"] == []
    assert (await client.get(f"/api/runtime/runs/{rid}/waits")).json()["waits"] == []
    assert (await client.get(f"/api/runtime/runs/{rid}/lease")).json()["lease"] is None
    assert (await client.get(f"/api/runtime/runs/{rid}/recovery-point")).json()["checkpoint"] is None