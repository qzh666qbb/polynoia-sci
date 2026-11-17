"""LingFrame P0-1: skill version gray-release routing + drain retirement.

Pure in-memory router tests (no DB / no filesystem). Weighted picks use a seeded
RNG so distribution assertions are deterministic. Drain tests use real asyncio
timing with short timeouts.
"""

from __future__ import annotations

import asyncio
import random

import pytest

from polynoia.skill_routing import (
    ROUTING_SCHEMA,
    InFlightRef,
    SkillRouter,
    VersionWeight,
    WeightConflictError,
    build_snapshot,
)


def _router(seed: int = 1234) -> SkillRouter:
    return SkillRouter(rng=random.Random(seed))


# ── Immutable weight snapshot ──────────────────────────────────────────


def test_snapshot_sorted_dedup_and_stable_hash() -> None:
    a = build_snapshot(
        1,
        [
            VersionWeight("s", "v2", 5),
            VersionWeight("s", "v1", 3),
            VersionWeight("s", "v1", 9),  # last wins
        ],
    )
    b = build_snapshot(1, [VersionWeight("s", "v1", 9), VersionWeight("s", "v2", 5)])
    assert [w.version for w in a.weights] == ["v1", "v2"]
    assert a.weights[0].weight == 9
    assert a.sha256 == b.sha256
    assert a.sha256.startswith("sha256:")
    assert a.to_dict()["schema"] == ROUTING_SCHEMA


def test_negative_weight_rejected() -> None:
    with pytest.raises(ValueError, match="weight must be >= 0"):
        VersionWeight("s", "v1", -1)


def test_for_skill_filters_candidates() -> None:
    snap = build_snapshot(
        0, [VersionWeight("a", "v1", 1), VersionWeight("b", "v1", 1)]
    )
    assert [w.skill_id for w in snap.for_skill("a")] == ["a"]
    assert snap.for_skill("missing") == ()


# ── Revision optimistic concurrency (conflict NOT auto-retried) ─────────


def test_set_weights_bumps_revision_on_match() -> None:
    r = _router()
    assert r.snapshot.revision == 0
    snap = r.set_weights([VersionWeight("s", "v1", 10)], expected_revision=0)
    assert snap.revision == 1
    assert r.snapshot.revision == 1


def test_set_weights_stale_revision_raises_and_leaves_state() -> None:
    r = _router()
    r.set_weights([VersionWeight("s", "v1", 10)], expected_revision=0)
    before = r.snapshot
    with pytest.raises(WeightConflictError, match="revision conflict"):
        r.set_weights([VersionWeight("s", "v1", 99)], expected_revision=0)
    # No auto-retry, no partial mutation: the snapshot is exactly what it was.
    assert r.snapshot is before
    assert r.snapshot.weights[0].weight == 10


def test_publish_version_defaults_to_zero_and_preserves_others() -> None:
    r = _router()
    r.publish_version("s", "v1", expected_revision=0, weight=10)
    snap = r.publish_version("s", "v2", expected_revision=1)  # default weight 0
    assert snap.revision == 2
    weights = {w.version: w.weight for w in snap.for_skill("s")}
    assert weights == {"v1": 10, "v2": 0}


def test_publish_version_conflict_raises() -> None:
    r = _router()
    r.publish_version("s", "v1", expected_revision=0)
    with pytest.raises(WeightConflictError):
        r.publish_version("s", "v2", expected_revision=0)


def test_has_routing_guard() -> None:
    r = _router()
    assert r.has_routing("s") is False
    r.publish_version("s", "v1", expected_revision=0)
    assert r.has_routing("s") is True
    assert r.has_routing("other") is False


# ── Session-sticky selection ───────────────────────────────────────────


def test_select_none_when_unrouted() -> None:
    r = _router()
    assert r.select_version("s", session_key="c1", available=["v1"]) is None


def test_select_none_when_no_candidate_available() -> None:
    r = _router()
    r.publish_version("s", "v1", expected_revision=0, weight=10)
    # v1 published but not present on disk → no routing, serve live folder.
    assert r.select_version("s", session_key="c1", available=[]) is None


def test_new_session_picks_by_weight() -> None:
    r = _router(seed=7)
    r.publish_version("s", "v1", expected_revision=0, weight=100)
    r.publish_version("s", "v2", expected_revision=1, weight=0)
    # v2 has weight 0 → a NEW session always lands on v1.
    for i in range(20):
        assert r.select_version("s", session_key=f"c{i}", available=["v1", "v2"]) == "v1"


def test_session_is_sticky_across_weight_drop_and_admission_stop() -> None:
    r = _router(seed=7)
    r.publish_version("s", "v1", expected_revision=0, weight=100)
    r.publish_version("s", "v2", expected_revision=1, weight=0)
    first = r.select_version("s", session_key="c1", available=["v1", "v2"])
    assert first == "v1"
    # Ramp v2 fully, drop v1 to zero, and stop v1 admission. The pinned session
    # MUST keep v1 or its prompt would contradict itself turn to turn.
    r.set_weights(
        [VersionWeight("s", "v1", 0), VersionWeight("s", "v2", 100)], expected_revision=2
    )
    r.stop_admission("s", "v1")
    for _ in range(5):
        assert r.select_version("s", session_key="c1", available=["v1", "v2"]) == "v1"
    # A different (new) session now picks v2.
    assert r.select_version("s", session_key="c2", available=["v1", "v2"]) == "v2"


def test_all_zero_weight_falls_back_to_first_candidate() -> None:
    r = _router()
    r.publish_version("s", "v2", expected_revision=0, weight=0)
    r.publish_version("s", "v1", expected_revision=1, weight=0)
    # No silent empty spin: the first sorted candidate is served.
    assert r.select_version("s", session_key="c1", available=["v1", "v2"]) == "v1"


def test_stopped_admission_excludes_new_sessions_but_not_pinned() -> None:
    r = _router(seed=3)
    r.publish_version("s", "v1", expected_revision=0, weight=10)
    r.publish_version("s", "v2", expected_revision=1, weight=10)
    r.stop_admission("s", "v1")
    # New sessions only land on the admitted v2.
    for i in range(15):
        assert r.select_version("s", session_key=f"n{i}", available=["v1", "v2"]) == "v2"


def test_weighted_distribution_respects_weights() -> None:
    r = _router(seed=42)
    r.publish_version("s", "v1", expected_revision=0, weight=75)
    r.publish_version("s", "v2", expected_revision=1, weight=25)
    counts = {"v1": 0, "v2": 0}
    for i in range(2000):
        v = r.select_version("s", session_key=f"c{i}", available=["v1", "v2"])
        counts[v] += 1
    # ~3:1 split; generous bounds keep the seeded assertion stable.
    assert counts["v1"] > counts["v2"] * 2
    assert counts["v2"] > 200


def test_stateless_selection_without_session_key() -> None:
    r = _router(seed=1)
    r.publish_version("s", "v1", expected_revision=0, weight=10)
    assert r.select_version("s", session_key=None, available=["v1"]) == "v1"
    # No session key → nothing pinned.
    assert r.to_state()["pins"] == {}


# ── Admission + in-flight registry ─────────────────────────────────────


def test_acquire_refused_when_admission_stopped_for_new_holder() -> None:
    r = _router()
    r.publish_version("s", "v1", expected_revision=0, weight=10)
    r.stop_admission("s", "v1")
    assert r.acquire("s", "v1", "turn-new") is False
    assert r.active_count("s", "v1") == 0


def test_existing_holder_survives_admission_stop() -> None:
    r = _router()
    r.publish_version("s", "v1", expected_revision=0, weight=10)
    assert r.acquire("s", "v1", "turn-1") is True
    r.stop_admission("s", "v1")
    # 停流只挡新请求,不打断在途: an already-registered holder re-acquires fine.
    assert r.acquire("s", "v1", "turn-1") is True
    assert r.active_count("s", "v1") == 1


def test_release_signals_idle_and_clears_pin() -> None:
    r = _router()
    r.publish_version("s", "v1", expected_revision=0, weight=10)
    r.select_version("s", session_key="c1", available=["v1"])
    assert r.pinned_version("c1", "s") == "v1"
    assert r.active_count("s", "v1") == 1
    r.release("s", "v1", "c1")
    assert r.active_count("s", "v1") == 0
    assert r.pinned_version("c1", "s") is None


def test_active_refs_summary_sorted() -> None:
    r = _router()
    r.publish_version("s", "v1", expected_revision=0, weight=10)
    r.acquire("s", "v1", "turn-b")
    r.acquire("s", "v1", "turn-a")
    refs = r.active_refs("s", "v1")
    assert [x.holder for x in refs] == ["turn-a", "turn-b"]
    assert all(isinstance(x, InFlightRef) for x in refs)


# ── Drain retirement (awaitIdle) ───────────────────────────────────────


async def test_retire_clean_drain_no_refs() -> None:
    r = _router()
    r.publish_version("s", "v1", expected_revision=0, weight=10)
    res = await r.retire("s", "v1", timeout=0.05)
    assert res.retired and not res.forced and not res.timed_out
    assert res.reason == "drained"
    assert res.in_flight == ()
    assert r.has_routing("s") is False  # candidate removed from snapshot


async def test_retire_drains_when_reference_released() -> None:
    r = _router()
    r.publish_version("s", "v1", expected_revision=0, weight=10)
    r.acquire("s", "v1", "turn-1")
    task = asyncio.create_task(r.retire("s", "v1", timeout=1.0))
    await asyncio.sleep(0.02)  # let retire stop admission + begin waiting
    assert r.is_admitted("s", "v1") is False
    assert r.active_count("s", "v1") == 1
    r.release("s", "v1", "turn-1")
    res = await task
    assert res.retired and not res.timed_out
    assert res.reason == "drained"
    assert res.in_flight == ()


async def test_retire_force_on_timeout_summarizes_in_flight() -> None:
    r = _router()
    r.publish_version("s", "v1", expected_revision=0, weight=10)
    r.acquire("s", "v1", "turn-stuck")
    res = await r.retire("s", "v1", timeout=0.02, force_on_timeout=True)
    assert res.retired and res.forced and res.timed_out
    assert res.reason == "force_drain_timeout"
    assert [x.holder for x in res.in_flight] == ["turn-stuck"]
    # Forced retire forgets the version (proceeds despite the abandoned holder).
    assert r.active_count("s", "v1") == 0
    assert r.has_routing("s") is False


async def test_retire_abort_on_timeout_restores_admission() -> None:
    r = _router()
    r.publish_version("s", "v1", expected_revision=0, weight=10)
    r.acquire("s", "v1", "turn-stuck")
    res = await r.retire("s", "v1", timeout=0.02, force_on_timeout=False)
    assert not res.retired and res.timed_out and not res.forced
    assert res.reason == "aborted_timeout_in_flight"
    assert [x.holder for x in res.in_flight] == ["turn-stuck"]
    # Abort is a rollback: admission restored, reference + candidate intact.
    assert r.is_admitted("s", "v1") is True
    assert r.active_count("s", "v1") == 1
    assert r.has_routing("s") is True


async def test_retire_is_precise_not_prefix() -> None:
    r = _router()
    r.publish_version("user-ling", "v1", expected_revision=0, weight=5)
    r.publish_version("user-ling", "v10", expected_revision=1, weight=5)
    r.publish_version("other", "v1", expected_revision=2, weight=5)
    r.acquire("user-ling", "v10", "t")
    r.acquire("other", "v1", "t")
    res = await r.retire("user-ling", "v1", timeout=0.05)
    assert res.retired
    # Retiring user-ling:v1 must NOT clear user-ling:v10 or other:v1.
    assert r.active_count("user-ling", "v10") == 1
    assert r.active_count("other", "v1") == 1
    assert {w.version for w in r.snapshot.for_skill("user-ling")} == {"v10"}
    assert r.has_routing("other") is True


async def test_retire_clears_sticky_pin() -> None:
    r = _router(seed=5)
    r.publish_version("s", "v1", expected_revision=0, weight=10)
    r.select_version("s", session_key="c1", available=["v1"])
    assert r.pinned_version("c1", "s") == "v1"
    r.release("s", "v1", "c1")  # drain to zero so retire is clean
    await r.retire("s", "v1", timeout=0.05)
    assert r.pinned_version("c1", "s") is None


# ── Control-plane snapshot pull / restore ──────────────────────────────


def test_to_state_restore_state_round_trip() -> None:
    r = _router(seed=9)
    r.publish_version("s", "v1", expected_revision=0, weight=10)
    r.publish_version("s", "v2", expected_revision=1, weight=0)
    r.select_version("s", session_key="c1", available=["v1", "v2"])
    r.stop_admission("s", "v2")
    state = r.to_state()

    restored = _router()
    restored.restore_state(state)
    assert restored.snapshot.sha256 == r.snapshot.sha256
    assert restored.snapshot.revision == r.snapshot.revision
    assert restored.pinned_version("c1", "s") == "v1"
    assert restored.is_admitted("s", "v2") is False
    assert restored.is_admitted("s", "v1") is True
    # In-flight refs are process-runtime, not serialized; a sticky select re-adds.
    assert restored.active_count("s", "v1") == 0
    assert restored.select_version("s", session_key="c1", available=["v1", "v2"]) == "v1"
    assert restored.active_count("s", "v1") == 1


def test_restore_state_empty_is_clean() -> None:
    r = _router()
    r.publish_version("s", "v1", expected_revision=0, weight=10)
    r.restore_state({})
    assert r.snapshot.revision == 0
    assert r.has_routing("s") is False
