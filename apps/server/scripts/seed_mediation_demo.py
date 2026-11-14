#!/usr/bin/env python3
"""Seed a self-contained mediation demo conversation for the UI golden path.

Drives the REAL mediation services (Coordinator / Sessions / Projector / Guidance)
so the right-rail MediationPanel renders genuine service-produced state — not
mocked rows. It creates one conversation with a live Run, an assist MediatorSession,
frozen evidence (so progress Q&A returns a released answer) and N presented
critical checkpoints (so answering queues real Interventions).

Isolation: point POLYNOIA_DB_URL at a scratch DB before running, e.g.
    export POLYNOIA_DB_URL=sqlite+aiosqlite:///$PWD/.demo/mediation.db
    python3 scripts/seed_mediation_demo.py --checkpoints 2
The dev backend started with the SAME env var serves this conv. Nothing here
touches the user's real ~/.polynoia/polynoia.db unless you let it default.

Usage:
    python3 scripts/seed_mediation_demo.py [--conv mediation-demo] [--checkpoints 2]
"""
from __future__ import annotations

import argparse
import asyncio


async def _seed(conv: str, n_checkpoints: int, reuse: bool = False) -> None:
    # Lazy imports: the engine is built from settings.db_url at import time, so the
    # caller's POLYNOIA_DB_URL must already be set (it is, via the environment).
    from sqlalchemy import select

    from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
    from polynoia.governance.types import Role, ScopeType
    from polynoia.mediation.guidance import GUIDANCE
    from polynoia.mediation.projector import LEVEL_GOVERNED_DETAIL, PROJECTOR
    from polynoia.mediation.session import SESSIONS
    from polynoia.runtime.coordinator import COORDINATOR as C
    from polynoia.runtime.events import new_id, new_ulid
    from polynoia.storage import db as db_module
    from polynoia.storage.bootstrap import bootstrap_db
    from polynoia.storage.models import (
        ConversationRow,
        InteractionCheckpointRow,
        RuntimeBranchRow,
    )

    await bootstrap_db()
    human = DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID

    if reuse:
        # Attach fresh checkpoints to the conv's EXISTING latest run/session so the
        # already-demonstrated cards stay visible (the conv endpoint resolves the
        # latest run; creating a new run would hide them).
        runs = await C.list_runs(conv)
        if not runs:
            raise SystemExit(f"no run for conv {conv!r}; seed without --reuse first")
        latest = runs[-1]
        rid = latest.id
        lineage = latest.root_run_id or rid
        sess = await SESSIONS.open(
            conv_id=conv, root_run_lineage_id=lineage, active_run_id=rid, mode="assist"
        )
    else:
        async with db_module.SessionLocal() as s:
            if await s.get(ConversationRow, conv) is None:
                s.add(ConversationRow(id=conv, title="中介演示", members=["orch", "w1"]))
                await s.commit()

        turn = f"turn-{new_ulid()[-8:]}"
        rid = await C.create_root_run(conv_id=conv, root_turn_id=turn, trigger_message_id="m1")
        bid = await C.create_branch(run_id=rid, conv_id=conv, agent_id="orch", lane_key=turn)
        wturn = f"{turn}-w1"
        wbid = await C.create_branch(
            run_id=rid, conv_id=conv, agent_id="w1", lane_key=wturn, task_id="t1", parent_branch_id=bid
        )
        await C.start_attempt(run_id=rid, branch_id=wbid, conv_id=conv, turn_id=wturn, agent_id="w1")

        sess = await SESSIONS.open(
            conv_id=conv, root_run_lineage_id=rid, active_run_id=rid, mode="assist"
        )
        if sess is None:
            raise SystemExit("mediation is disabled (POLYNOIA_MEDIATOR_SHADOW_ENABLED=0)")

        # Freeze evidence so progress Q&A has grounded claims to answer from.
        roles = [Role(principal_id=human, scope_type=ScopeType.CONVERSATION, scope_id=conv, role="owner")]
        await PROJECTOR.project_run(sess.id, rid, roles=roles, requested_level=LEVEL_GOVERNED_DETAIL)

    if sess is None:
        raise SystemExit("mediation is disabled (POLYNOIA_MEDIATOR_SHADOW_ENABLED=0)")

    async with db_module.SessionLocal() as s:
        wbranch = await s.scalar(
            select(RuntimeBranchRow).where(
                RuntimeBranchRow.run_id == rid, RuntimeBranchRow.agent_id == "w1"
            )
        )
    cids: list[str] = []
    for _ in range(n_checkpoints):
        cid = new_id("interaction_checkpoint")
        async with db_module.SessionLocal() as s:
            s.add(
                InteractionCheckpointRow(
                    id=cid, session_id=sess.id, run_id=rid, branch_id=wbranch.id,
                    trigger_kind="policy_requires_human_consent",
                    trigger_signature=f"policy_requires_human_consent:{cid}",
                    severity="critical", score=1.0, status="detected", active_generation=0,
                )
            )
            await s.commit()
        await GUIDANCE.present_checkpoint(sess.id, cid)
        cids.append(cid)

    print(f"conv={conv}")
    print(f"run={rid}")
    print(f"session={sess.id}")
    for cid in cids:
        print(f"checkpoint={cid}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--conv", default="mediation-demo")
    ap.add_argument("--checkpoints", type=int, default=2)
    ap.add_argument(
        "--reuse", action="store_true",
        help="attach checkpoints to the existing latest run/session (keep prior cards)",
    )
    args = ap.parse_args(argv)
    asyncio.run(_seed(args.conv, max(1, args.checkpoints), reuse=args.reuse))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())