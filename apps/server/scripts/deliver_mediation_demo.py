#!/usr/bin/env python3
"""Simulate a worker receiving queued guidance at a safe point (U7 next_turn).

The live delivery path runs inside the WS turn loop (ws_conv.py); this helper
drives the SAME InterventionManager methods directly so the UI golden path can
show the 已回答 → 已应用 flip without spinning up a real agent adapter. It injects
every still-queued intervention for the conv's worker agent and acknowledges it
(two-phase receipt: injected → acknowledged). Canceled/expired rows are skipped.

Isolation: use the SAME POLYNOIA_DB_URL as the dev backend / seed script.

Usage:
    python3 scripts/deliver_mediation_demo.py [--conv mediation-demo] [--agent w1]
"""
from __future__ import annotations

import argparse
import asyncio


async def _deliver(conv: str, agent: str) -> None:
    from polynoia.mediation.intervention import INTERVENTIONS
    from polynoia.runtime.events import new_ulid
    from polynoia.storage.bootstrap import bootstrap_db

    await bootstrap_db()
    turn = f"turn-deliver-{new_ulid()[-8:]}"
    delivered = await INTERVENTIONS.deliver_next_turn(conv, agent, turn)
    if not delivered:
        print("delivered=0 (nothing queued for this agent)")
        return
    for d in delivered:
        ack = await INTERVENTIONS.acknowledge(d.intervention_id, turn_id=turn)
        print(f"injected={d.intervention_id} acknowledged={ack}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--conv", default="mediation-demo")
    ap.add_argument("--agent", default="w1")
    args = ap.parse_args(argv)
    asyncio.run(_deliver(args.conv, args.agent))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())