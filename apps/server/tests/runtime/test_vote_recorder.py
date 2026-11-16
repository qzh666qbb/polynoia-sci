"""Vote-tally ledger bypass (CogitoAgent P0-2, 系统总体设计 §30 U2).

Freeze the honesty + bypass invariants for findings-review consensus:
* The full tally (counts, minority reasons, abstentions, missing, label) is
  archived verbatim into the Runtime Ledger.
* Idempotent per (conv, vote_id): re-settling never duplicates the fact.
* The kill switch no-ops it; a ledger failure never escapes into business.
* A tie / abstain-dominant vote is archived just as faithfully (no forced majority).
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from polynoia.research.voting import Ballot, tally
from polynoia.runtime import recorder
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine
from polynoia.storage.models import RuntimeEventRow


@pytest.fixture
async def fresh_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


def _result(question: str = "证据是否充分?") -> dict:
    return tally(
        [
            Ballot("a", "support", "官方验证集下可复现", 0.9),
            Ballot("b", "support", "指标达标", 0.8),
            Ballot("c", "oppose", "baseline 未对齐", 0.6),
        ],
        question=question,
        panel_voters=["a", "b", "c", "d"],
    )


async def _vote_events(conv: str) -> list[RuntimeEventRow]:
    async with db_module.SessionLocal() as session:
        rows = await session.scalars(
            select(RuntimeEventRow).where(
                RuntimeEventRow.conv_id == conv,
                RuntimeEventRow.event_type == "runtime.vote_tallied",
            )
        )
        return list(rows)


async def test_vote_tally_archived_verbatim(fresh_db) -> None:
    res = _result()
    await recorder.observe_vote_tallied(conv_id="c1", vote_id="v1", result=res)
    events = await _vote_events("c1")
    assert len(events) == 1
    payload = events[0].payload
    assert payload["conv_id"] == "c1" and payload["vote_id"] == "v1"
    assert payload["majority"] == "support" and payload["decided"] is True
    assert payload["counts"] == {"support": 2, "oppose": 1, "abstain": 0}
    # Minority reason + missing voter archived (not dropped).
    assert payload["minority"][0]["reason"] == "baseline 未对齐"
    assert payload["missing"] == ["d"]
    assert payload["consensus_label"]


async def test_vote_tally_idempotent_per_vote(fresh_db) -> None:
    res = _result()
    await recorder.observe_vote_tallied(conv_id="c1", vote_id="v1", result=res)
    await recorder.observe_vote_tallied(conv_id="c1", vote_id="v1", result=res)
    assert len(await _vote_events("c1")) == 1
    # A different vote_id in the same conv is a distinct fact.
    await recorder.observe_vote_tallied(conv_id="c1", vote_id="v2", result=res)
    assert len(await _vote_events("c1")) == 2


async def test_vote_tie_archived_without_forced_majority(fresh_db) -> None:
    tie = tally(
        [Ballot("a", "support", "x", None), Ballot("b", "oppose", "y", None)],
        question="q",
        panel_voters=["a", "b"],
    )
    await recorder.observe_vote_tallied(conv_id="c2", vote_id="vt", result=tie)
    events = await _vote_events("c2")
    assert len(events) == 1
    assert events[0].payload["majority"] is None
    assert events[0].payload["decided"] is False
    assert events[0].payload["tie"] is True


async def test_vote_kill_switch_noops(fresh_db, monkeypatch) -> None:
    monkeypatch.setattr(settings, "runtime_ledger_enabled", False)
    await recorder.observe_vote_tallied(conv_id="c3", vote_id="v1", result=_result())
    assert len(await _vote_events("c3")) == 0


async def test_vote_ledger_failure_never_escapes(fresh_db, monkeypatch) -> None:
    # The bypass must swallow its own errors: a broken ledger never breaks the
    # vote settlement the user is waiting on. observe_vote_tallied imports
    # EventStore lazily from coordinator, so patch it there.
    import polynoia.runtime.coordinator as coord

    def boom(*args, **kwargs):
        raise RuntimeError("ledger exploded")

    monkeypatch.setattr(coord, "EventStore", boom)
    # Must not raise.
    await recorder.observe_vote_tallied(conv_id="c4", vote_id="v1", result=_result())
    assert len(await _vote_events("c4")) == 0