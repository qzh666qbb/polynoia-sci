"""Dev fixture: drive the REAL runtime/mediation services to ledger one complete
Run on the existing govbench fixture conv gb-hand, so the read-only inspector
and mediation lifecycle UI can be exercised against genuine ledger data.
Run once: uv run python scripts/dev_seed_runtime_run.py
"""

import asyncio

from polynoia.mediation.session import SESSIONS
from polynoia.runtime.checkpoints import CHECKPOINTS
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.effects import EFFECTS
from polynoia.runtime.leases import LEASES
from polynoia.runtime.wait_states import WAITS

CONV = "gb-hand"


async def main() -> None:
    rid = await C.create_root_run(
        conv_id=CONV, root_turn_id="ui-test-turn", trigger_message_id="ui-test-m1"
    )
    grant = await LEASES.acquire(run_id=rid, conv_id=CONV, worker_id="ui-test-worker")
    bid = await C.create_branch(
        run_id=rid, conv_id=CONV, agent_id="analyst-fixture", lane_key="ui-test-turn"
    )
    await C.start_attempt(
        run_id=rid,
        branch_id=bid,
        conv_id=CONV,
        turn_id="ui-test-turn",
        agent_id="analyst-fixture",
        fencing_token=grant.fencing_token,
    )
    eff = await EFFECTS.prepare(
        run_id=rid,
        conv_id=CONV,
        branch_id=bid,
        effect_kind="external_call",
        target_system="literature",
        operation="search",
        idempotency_key="ui-test-effect-1",
        risk_level="low",
    )
    await EFFECTS.dispatch(eff.effect_id, fencing_token=grant.fencing_token)
    await EFFECTS.complete(
        eff.effect_id, result_summary={"hits": 3}, provider_operation_id="op-ui-test-1"
    )
    ck = await CHECKPOINTS.prepare(
        run_id=rid,
        conv_id=CONV,
        branch_id=bid,
        git_head_sha="a" * 40,
        deletion_epoch="2",
    )
    await CHECKPOINTS.commit(ck.checkpoint_id, fencing_token=grant.fencing_token)
    await WAITS.create(
        run_id=rid,
        conv_id=CONV,
        branch_id=bid,
        wait_kind="ask_user",
        source_object_type="ask_form",
        source_object_id="ui-test-ask-1",
        payload={"question": "ui-test pending question"},
        resume_strategy="same_attempt",
    )
    sess = await SESSIONS.open(
        conv_id=CONV, root_run_lineage_id=rid, active_run_id=rid, mode="assist"
    )
    print(
        f"run={rid} branch={bid} lease_epoch={grant.epoch} "
        f"checkpoint={ck.checkpoint_id} effect={eff.effect_id} "
        f"session={sess.id if sess else None}"
    )


if __name__ == "__main__":
    asyncio.run(main())