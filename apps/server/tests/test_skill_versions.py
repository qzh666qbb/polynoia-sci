"""LingFrame P0-1: skill version snapshots (skills.py) + the two consumption hooks
(identity layer inline fallback + sandbox native delivery), both session-sticky.
"""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from polynoia import skills
from polynoia.context.identity import build_identity_layer
from polynoia.domain.entities import Agent, AgentSetup, AgentSkill
from polynoia.sandbox._core import Sandbox
from polynoia.skill_routing import SkillRouter, VersionWeight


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
    """Fresh process-wide router per test (identity + sandbox import it lazily)."""
    r = SkillRouter(rng=random.Random(2024))
    monkeypatch.setattr("polynoia.skill_routing.SKILL_ROUTER", r)
    return r


def _src(tmp_path: Path, version: str, body: str) -> Path:
    src = tmp_path / f"src-{version}"
    src.mkdir(parents=True, exist_ok=True)
    (src / "SKILL.md").write_text(
        f"---\nname: demo-skill\ndescription: {version} desc\n---\n{body}\n",
        encoding="utf-8",
    )
    return src


def _agent(adapter_id: str = "future-adapter") -> Agent:
    return Agent(
        name="Demo Agent",
        provider="p",
        handle="@demo",
        initials="DA",
        color="#000",
        bg="#fff",
        setup=AgentSetup(adapter_id=adapter_id, model="m"),
        skills=[AgentSkill(name="demo-skill", instructions="")],
    )


# ── Version storage ────────────────────────────────────────────────────


def test_install_version_snapshots_and_indexes(installed, tmp_path) -> None:
    rec = skills.install_skill_version("demo-skill", "v1", _src(tmp_path, "v1", "V1 BODY"))
    assert rec["skill_id"] == "demo-skill"
    assert rec["version"] == "v1"
    assert rec["hash"].startswith("sha256:")
    vdir = installed / "demo-skill" / ".versions" / "v1"
    assert (vdir / "SKILL.md").is_file()
    # Live folder untouched.
    assert "LIVE BODY" in (installed / "demo-skill" / "SKILL.md").read_text("utf-8")
    listed = skills.skill_versions("demo-skill")
    assert [v["version"] for v in listed] == ["v1"]
    assert listed[0]["hash"] == rec["hash"]
    assert listed[0]["created_at"]


def test_skill_versions_empty_for_single_version_skill(installed) -> None:
    assert skills.skill_versions("demo-skill") == []


def test_find_skill_dir_resolves_version_or_none(installed, tmp_path) -> None:
    skills.install_skill_version("demo-skill", "v1", _src(tmp_path, "v1", "V1 BODY"))
    live = skills.find_skill_dir("demo-skill")
    assert live == installed / "demo-skill"
    v1 = skills.find_skill_dir("demo-skill", "v1")
    assert v1 == installed / "demo-skill" / ".versions" / "v1"
    # A requested-but-absent version is None, never silently downgraded to live.
    assert skills.find_skill_dir("demo-skill", "v999") is None


def test_read_skill_instructions_version_body(installed, tmp_path) -> None:
    skills.install_skill_version("demo-skill", "v1", _src(tmp_path, "v1", "V1 BODY"))
    assert skills.read_skill_instructions("demo-skill")["instructions"] == "LIVE BODY"
    assert skills.read_skill_instructions("demo-skill", "v1")["instructions"] == "V1 BODY"


def test_native_name_gate_uses_canonical_name_for_version(installed, tmp_path) -> None:
    skills.install_skill_version("demo-skill", "v1", _src(tmp_path, "v1", "V1 BODY"))
    # The version folder basename is "v1" but the package name stays "demo-skill".
    assert skills.native_skill_package_name("demo-skill", "v1") == "demo-skill"
    assert skills.native_skill_package_name("demo-skill") == "demo-skill"


def test_version_hash_stable_and_content_sensitive(installed, tmp_path) -> None:
    h1 = skills.install_skill_version("demo-skill", "v1", _src(tmp_path, "v1", "SAME"))["hash"]
    h2 = skills.install_skill_version("demo-skill", "v1", _src(tmp_path, "v1", "SAME"))["hash"]
    assert h1 == h2
    h3 = skills.install_skill_version("demo-skill", "v1", _src(tmp_path, "v1", "DIFF"))["hash"]
    assert h3 != h1


def test_remove_version_is_precise(installed, tmp_path) -> None:
    skills.install_skill_version("demo-skill", "v1", _src(tmp_path, "v1", "V1"))
    skills.install_skill_version("demo-skill", "v10", _src(tmp_path, "v10", "V10"))
    assert skills.remove_skill_version("demo-skill", "v1") is True
    # v10 and the live folder survive; retiring v1 never removes v10.
    assert skills.find_skill_dir("demo-skill", "v1") is None
    assert skills.find_skill_dir("demo-skill", "v10") is not None
    assert skills.find_skill_dir("demo-skill") is not None
    assert [v["version"] for v in skills.skill_versions("demo-skill")] == ["v10"]


def test_remove_version_absent_returns_false(installed) -> None:
    assert skills.remove_skill_version("demo-skill", "v1") is False


def test_install_version_rejects_traversal(installed, tmp_path) -> None:
    src = _src(tmp_path, "v1", "V1")
    with pytest.raises(ValueError, match="valid skill name and version"):
        skills.install_skill_version("demo-skill", "../evil", src)
    with pytest.raises(ValueError, match="valid skill name and version"):
        skills.install_skill_version("demo-skill", "..", src)
    assert not (installed / "evil").exists()


def test_install_version_requires_installed_skill(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", tmp_path / "skills")
    with pytest.raises(ValueError, match="skill not installed"):
        skills.install_skill_version("nope", "v1", _src(tmp_path, "v1", "V1"))


def test_install_version_rejects_non_skill_source(installed, tmp_path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ValueError, match="not a skill folder"):
        skills.install_skill_version("demo-skill", "v1", empty)


# ── Consumption hook 1: identity layer (inline fallback, session-sticky) ──


def test_identity_unrouted_serves_live(installed, tmp_path, router) -> None:
    skills.install_skill_version("demo-skill", "v1", _src(tmp_path, "v1", "V1 BODY"))
    # No weights published → routing off → live body, even with a session key.
    content = build_identity_layer(_agent(), session_id="c1").content
    assert "LIVE BODY" in content
    assert "V1 BODY" not in content


def test_identity_no_session_serves_live(installed, tmp_path, router) -> None:
    skills.install_skill_version("demo-skill", "v1", _src(tmp_path, "v1", "V1 BODY"))
    router.publish_version("demo-skill", "v1", expected_revision=0, weight=100)
    # Without a session key there is no stickiness; the live folder is served.
    content = build_identity_layer(_agent()).content
    assert "LIVE BODY" in content


def test_identity_reads_pinned_version(installed, tmp_path, router) -> None:
    skills.install_skill_version("demo-skill", "v1", _src(tmp_path, "v1", "V1 BODY"))
    skills.install_skill_version("demo-skill", "v2", _src(tmp_path, "v2", "V2 BODY"))
    router.publish_version("demo-skill", "v1", expected_revision=0, weight=100)
    router.publish_version("demo-skill", "v2", expected_revision=1, weight=0)
    content = build_identity_layer(_agent(), session_id="c1").content
    assert "V1 BODY" in content
    assert "V2 BODY" not in content
    assert "LIVE BODY" not in content


def test_identity_sticky_across_turns_after_ramp(installed, tmp_path, router) -> None:
    skills.install_skill_version("demo-skill", "v1", _src(tmp_path, "v1", "V1 BODY"))
    skills.install_skill_version("demo-skill", "v2", _src(tmp_path, "v2", "V2 BODY"))
    router.publish_version("demo-skill", "v1", expected_revision=0, weight=100)
    router.publish_version("demo-skill", "v2", expected_revision=1, weight=0)
    assert "V1 BODY" in build_identity_layer(_agent(), session_id="c1").content
    # Ramp v2 fully + drop v1: the SAME session keeps v1 turn after turn.
    router.set_weights(
        [
            VersionWeight("demo-skill", "v1", 0),
            VersionWeight("demo-skill", "v2", 100),
        ],
        expected_revision=2,
    )
    for _ in range(3):
        assert "V1 BODY" in build_identity_layer(_agent(), session_id="c1").content
    # A new session reads v2.
    assert "V2 BODY" in build_identity_layer(_agent(), session_id="c2").content


# ── Consumption hook 2: sandbox native delivery (conv-sticky) ───────────


async def test_native_delivery_excludes_version_archive(installed, tmp_path, router) -> None:
    skills.install_skill_version("demo-skill", "v1", _src(tmp_path, "v1", "V1 BODY"))
    sandbox = Sandbox(root=tmp_path / "sandbox", conv_id="conv-x", agent_id="agent-a")
    # Unrouted → live folder delivered, but the .versions archive is NOT copied.
    placed = await sandbox.place_skill_packages(["demo-skill"], adapter_id="codex")
    assert placed == ["demo-skill"]
    dest = sandbox.native_skill_root("codex") / "demo-skill"
    assert "LIVE BODY" in (dest / "SKILL.md").read_text("utf-8")
    assert not (dest / ".versions").exists()


async def test_native_delivery_places_pinned_version(installed, tmp_path, router) -> None:
    skills.install_skill_version("demo-skill", "v1", _src(tmp_path, "v1", "V1 BODY"))
    skills.install_skill_version("demo-skill", "v2", _src(tmp_path, "v2", "V2 BODY"))
    router.publish_version("demo-skill", "v1", expected_revision=0, weight=100)
    router.publish_version("demo-skill", "v2", expected_revision=1, weight=0)
    sandbox = Sandbox(root=tmp_path / "sandbox", conv_id="conv-x", agent_id="agent-a")
    placed = await sandbox.place_skill_packages(["demo-skill"], adapter_id="codex")
    assert placed == ["demo-skill"]
    dest = sandbox.native_skill_root("codex") / "demo-skill"
    assert "V1 BODY" in (dest / "SKILL.md").read_text("utf-8")
    assert not (dest / ".versions").exists()


async def test_native_delivery_per_conv_stickiness(installed, tmp_path, router) -> None:
    skills.install_skill_version("demo-skill", "v1", _src(tmp_path, "v1", "V1 BODY"))
    skills.install_skill_version("demo-skill", "v2", _src(tmp_path, "v2", "V2 BODY"))
    router.publish_version("demo-skill", "v1", expected_revision=0, weight=100)
    router.publish_version("demo-skill", "v2", expected_revision=1, weight=0)
    s1 = Sandbox(root=tmp_path / "sb1", conv_id="conv-1", agent_id="agent-a")
    await s1.place_skill_packages(["demo-skill"], adapter_id="codex")
    # Ramp v2; conv-1 stays pinned to v1, a new conv-2 reads v2.
    router.set_weights(
        [
            VersionWeight("demo-skill", "v1", 0),
            VersionWeight("demo-skill", "v2", 100),
        ],
        expected_revision=2,
    )
    s2 = Sandbox(root=tmp_path / "sb2", conv_id="conv-2", agent_id="agent-a")
    await s1.place_skill_packages(["demo-skill"], adapter_id="codex")
    await s2.place_skill_packages(["demo-skill"], adapter_id="codex")
    d1 = s1.native_skill_root("codex") / "demo-skill" / "SKILL.md"
    d2 = s2.native_skill_root("codex") / "demo-skill" / "SKILL.md"
    assert "V1 BODY" in d1.read_text("utf-8")
    assert "V2 BODY" in d2.read_text("utf-8")


async def test_identity_and_native_delivery_agree_on_version(
    installed, tmp_path, router
) -> None:
    skills.install_skill_version("demo-skill", "v1", _src(tmp_path, "v1", "V1 BODY"))
    router.publish_version("demo-skill", "v1", expected_revision=0, weight=100)
    conv = "conv-agree"
    # Native adapter: identity leaves instructions to native disclosure, sandbox
    # places the package. Both must resolve the SAME pinned version.
    content = build_identity_layer(_agent(adapter_id="codex"), session_id=conv).content
    assert "### demo-skill" in content
    sandbox = Sandbox(root=tmp_path / "sandbox", conv_id=conv, agent_id="agent-a")
    await sandbox.place_skill_packages(["demo-skill"], adapter_id="codex")
    dest = sandbox.native_skill_root("codex") / "demo-skill" / "SKILL.md"
    assert "V1 BODY" in dest.read_text("utf-8")
    assert router.pinned_version(conv, "demo-skill") == "v1"
