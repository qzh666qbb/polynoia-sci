"""LingFrame P1-1: two-phase provable skill retirement (skills.py orchestrators).

Phase 1 drains in-flight references via the P0-1 router; phase 2 deletes then
PROVES the folder is gone. An unforced drain failure leaves the files intact — we
never delete out from under a live session. The retired signal is evidence-gated.
"""

from __future__ import annotations

import random
from pathlib import Path

import pytest
from sqlalchemy import select

from polynoia import skills
from polynoia.skill_routing import SkillRouter
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, SessionLocal, engine
from polynoia.storage.models import RuntimeEventRow


@pytest.fixture
def installed(tmp_path, monkeypatch) -> Path:
    skills_dir = tmp_path / "skills"
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", skills_dir)
    pkg = skills_dir / "demo-skill"
    pkg.mkdir(parents=True)
    (pkg / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: live desc\n---\nLIVE BODY\n", encoding="utf-8"
    )
    return skills_dir


@pytest.fixture
def router(monkeypatch) -> SkillRouter:
    r = SkillRouter(rng=random.Random(7))
    monkeypatch.setattr("polynoia.skill_routing.SKILL_ROUTER", r)
    return r


@pytest.fixture
async def fresh_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


def _src(tmp_path: Path, version: str) -> Path:
    src = tmp_path / f"src-{version}"
    src.mkdir(parents=True, exist_ok=True)
    (src / "SKILL.md").write_text(
        f"---\nname: demo-skill\ndescription: {version} desc\n---\n{version} BODY\n",
        encoding="utf-8",
    )
    return src


def _vdir(installed: Path, version: str) -> Path:
    return installed / "demo-skill" / ".versions" / version


# ── Version retirement ────────────────────────────────────────────────


async def test_retire_version_unrouted_deletes_and_proves(installed, tmp_path) -> None:
    skills.install_skill_version("demo-skill", "v1", _src(tmp_path, "v1"))
    skills.install_skill_version("demo-skill", "v2", _src(tmp_path, "v2"))
    verdict = await skills.retire_skill_version("demo-skill", "v1", emit_event=False)
    assert verdict["retired"] is True
    assert verdict["reason"] == "reclaimed"
    assert not _vdir(installed, "v1").exists()
    # Precise: sibling version + live folder untouched.
    assert _vdir(installed, "v2").is_dir()
    assert (installed / "demo-skill" / "SKILL.md").is_file()


async def test_retire_version_absent_is_idempotent_reclaimed(installed) -> None:
    verdict = await skills.retire_skill_version("demo-skill", "nope", emit_event=False)
    assert verdict["retired"] is True  # nothing to delete → path already absent


async def test_retire_version_in_flight_not_deleted(installed, tmp_path, router) -> None:
    skills.install_skill_version("demo-skill", "v1", _src(tmp_path, "v1"))
    router.publish_version("demo-skill", "v1", expected_revision=router.snapshot.revision, weight=1)
    assert router.acquire("demo-skill", "v1", "live-session")
    verdict = await skills.retire_skill_version(
        "demo-skill", "v1", timeout=0.05, force_on_timeout=False, emit_event=False
    )
    assert verdict["retired"] is False
    assert verdict["reason"] == "drain_in_flight"
    # Files left intact — never delete out from under a live reference.
    assert _vdir(installed, "v1").is_dir()


async def test_retire_version_force_drains_then_deletes(installed, tmp_path, router) -> None:
    skills.install_skill_version("demo-skill", "v1", _src(tmp_path, "v1"))
    router.publish_version("demo-skill", "v1", expected_revision=router.snapshot.revision, weight=1)
    router.acquire("demo-skill", "v1", "live-session")
    verdict = await skills.retire_skill_version(
        "demo-skill", "v1", timeout=0.05, force_on_timeout=True, emit_event=False
    )
    assert verdict["retired"] is True
    assert verdict["forced"] is True
    assert not _vdir(installed, "v1").exists()


async def test_retire_version_clean_drain(installed, tmp_path, router) -> None:
    skills.install_skill_version("demo-skill", "v1", _src(tmp_path, "v1"))
    router.publish_version("demo-skill", "v1", expected_revision=router.snapshot.revision, weight=1)
    router.acquire("demo-skill", "v1", "s")
    router.release("demo-skill", "v1", "s")
    verdict = await skills.retire_skill_version("demo-skill", "v1", timeout=0.2, emit_event=False)
    assert verdict["retired"] is True
    assert verdict["forced"] is False
    assert not _vdir(installed, "v1").exists()


async def test_retire_version_invalid_id(installed) -> None:
    # ".." is a traversal component, not a skill name: rejected before any delete.
    verdict = await skills.retire_skill_version("..", "v1", emit_event=False)
    assert verdict["retired"] is False
    assert verdict["reason"] == "invalid_id"
    # The skills root and its contents are untouched (no rmtree of the parent).
    assert installed.is_dir()
    assert (installed / "demo-skill").is_dir()


# ── Whole-skill retirement ────────────────────────────────────────────


async def test_retire_skill_unrouted_deletes_whole(installed) -> None:
    verdict = await skills.retire_skill("demo-skill", emit_event=False)
    assert verdict["retired"] is True
    assert not (installed / "demo-skill").exists()


async def test_retire_skill_drains_all_routed_versions(installed, tmp_path, router) -> None:
    skills.install_skill_version("demo-skill", "v1", _src(tmp_path, "v1"))
    skills.install_skill_version("demo-skill", "v2", _src(tmp_path, "v2"))
    rev = router.snapshot.revision
    router.publish_version("demo-skill", "v1", expected_revision=rev, weight=1)
    router.publish_version("demo-skill", "v2", expected_revision=router.snapshot.revision, weight=1)
    router.acquire("demo-skill", "v1", "h1")
    router.acquire("demo-skill", "v2", "h2")
    verdict = await skills.retire_skill(
        "demo-skill", timeout=0.05, force_on_timeout=False, emit_event=False
    )
    assert verdict["retired"] is False
    assert verdict["reason"] == "drain_in_flight"
    assert (installed / "demo-skill").is_dir()  # intact while in-flight


async def test_retire_skill_invalid_id(installed) -> None:
    verdict = await skills.retire_skill("..", emit_event=False)
    assert verdict["retired"] is False
    assert verdict["reason"] == "invalid_id"
    # Traversal id never reaches remove_skill's rmtree: root + contents intact.
    assert installed.is_dir()
    assert (installed / "demo-skill").is_dir()


async def test_retire_skill_emits_global_event(installed, fresh_db) -> None:
    verdict = await skills.retire_skill("demo-skill", emit_event=True)
    assert verdict["retired"] is True
    async with SessionLocal() as s:
        rows = (await s.execute(select(RuntimeEventRow))).scalars().all()
    ev = next(r for r in rows if r.event_type == "runtime.resource_retired")
    assert ev.aggregate_type == "skill"
    assert ev.conv_id == ""  # global scope, no FK
    assert ev.payload["resource_id"] == "skill:demo-skill"
