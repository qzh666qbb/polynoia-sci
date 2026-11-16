"""Science-output ledger bypass (ErgalicsStudio P0-3, 系统总体设计 §30 U2).

Freeze the honesty + bypass invariants for the presentation fact:
* The normalized strip (with its provenance caliber) is archived verbatim.
* Idempotent per (conv, output hash): re-recording the same result never duplicates.
* The kill switch no-ops it; a ledger failure never escapes into the recording.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from polynoia.research.science_output import ScienceMetric, output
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


def _output(rmse: float = 0.5) -> dict:
    return output("run", "R1", "fit", [ScienceMetric("rmse", "RMSE", rmse)])


async def _events(conv: str) -> list[RuntimeEventRow]:
    async with db_module.SessionLocal() as session:
        rows = await session.scalars(
            select(RuntimeEventRow).where(
                RuntimeEventRow.conv_id == conv,
                RuntimeEventRow.event_type == "runtime.science_output_observed",
            )
        )
        return list(rows)


async def test_science_output_archived_verbatim(fresh_db) -> None:
    o = _output()
    await recorder.observe_science_output(conv_id="c1", output=o)
    events = await _events("c1")
    assert len(events) == 1
    payload = events[0].payload
    assert payload["conv_id"] == "c1"
    assert payload["source_kind"] == "run" and payload["source_id"] == "R1"
    assert payload["hash"] == o["hash"]
    assert payload["metrics"][0]["key"] == "rmse"


async def test_idempotent_per_hash(fresh_db) -> None:
    o = _output()
    await recorder.observe_science_output(conv_id="c1", output=o)
    await recorder.observe_science_output(conv_id="c1", output=o)
    assert len(await _events("c1")) == 1
    # A different value -> different hash -> a distinct fact.
    await recorder.observe_science_output(conv_id="c1", output=_output(0.6))
    assert len(await _events("c1")) == 2


async def test_kill_switch_noops(fresh_db, monkeypatch) -> None:
    monkeypatch.setattr(settings, "runtime_ledger_enabled", False)
    await recorder.observe_science_output(conv_id="c2", output=_output())
    assert len(await _events("c2")) == 0


async def test_ledger_failure_never_escapes(fresh_db, monkeypatch) -> None:
    import polynoia.runtime.coordinator as coord

    def boom(*args, **kwargs):
        raise RuntimeError("ledger exploded")

    monkeypatch.setattr(coord, "EventStore", boom)
    # Must not raise: the bypass never breaks the recording the user waits on.
    await recorder.observe_science_output(conv_id="c3", output=_output())
    assert len(await _events("c3")) == 0