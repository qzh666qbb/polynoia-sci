from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from polynoia import skills
from polynoia.context.identity import build_identity_layer
from polynoia.domain.entities import Agent, AgentSetup, AgentSkill
from polynoia.governance import ed25519
from polynoia.governance import skill_manifest as sm
from polynoia.governance import skill_signature as ss
from polynoia.sandbox._core import Sandbox


def test_list_skills_includes_bundled_skills(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", tmp_path / "skills")

    listed = skills.list_skills()
    names = {s["name"] for s in listed}

    assert len(listed) >= 10
    assert {
        "superpower",
        "ppt-master",
        "excel-analyst",
        "docx-writer",
        "frontend-design",
        "backend-architect",
        "data-analyst",
        "code-review",
        "research-synthesizer",
        "test-engineer",
    }.issubset(names)
    assert next(s for s in listed if s["name"] == "ppt-master")["builtin"] is True


def test_installed_skill_overrides_bundled_skill(tmp_path, monkeypatch) -> None:
    installed = tmp_path / "skills"
    custom = installed / "ppt-master"
    custom.mkdir(parents=True)
    (custom / "SKILL.md").write_text(
        "---\nname: ppt-master\ndescription: Custom deck skill\n---\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", installed)

    match = next(s for s in skills.list_skills() if s["name"] == "ppt-master")

    assert match["description"] == "Custom deck skill"
    assert match["builtin"] is False
    assert match["path"] == str(custom)


async def test_sandbox_places_bundled_skill(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", tmp_path / "missing-skills")
    sandbox = Sandbox(
        root=tmp_path / "sandbox",
        conv_id="conv-test",
    )

    placed = await sandbox.place_skill_packages(["ppt-master"], adapter_id="claudeCode")

    dest = (
        tmp_path
        / "sandbox"
        / ".polynoia"
        / "credentials"
        / ".claude"
        / "skills"
        / "ppt-master"
        / "SKILL.md"
    )
    assert placed == ["ppt-master"]
    assert dest.is_file()


async def test_sandbox_places_complete_packages_in_native_adapter_paths(
    tmp_path, monkeypatch
) -> None:
    installed = tmp_path / "skills"
    package = installed / "demo-skill"
    (package / "scripts").mkdir(parents=True)
    (package / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: demo\n---\nInstructions\n",
        encoding="utf-8",
    )
    (package / "scripts" / "run.py").write_text("print('ok')\n", encoding="utf-8")
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", installed)
    sandbox = Sandbox(root=tmp_path / "sandbox", conv_id="conv-test", agent_id="agent-a")

    for adapter_id, suffix in (
        ("codex", (".agents", "skills")),
        ("opencoder", (".config", "opencode", "skills")),
    ):
        placed = await sandbox.place_skill_packages(["demo-skill"], adapter_id=adapter_id)
        root = sandbox.agent_runtime_home(adapter_id).joinpath(*suffix)
        assert placed == ["demo-skill"]
        assert (root / "demo-skill" / "SKILL.md").is_file()
        assert (root / "demo-skill" / "scripts" / "run.py").is_file()


async def test_skill_placement_uses_canonical_name_and_syncs_private_home(
    tmp_path, monkeypatch
) -> None:
    installed = tmp_path / "skills"
    package = installed / "demo-skill"
    package.mkdir(parents=True)
    (package / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: demo\n---\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", installed)
    sandbox = Sandbox(root=tmp_path / "sandbox", conv_id="conv-test", agent_id="agent-a")

    await sandbox.place_skill_packages(["../../demo-skill"], adapter_id="codex")
    root = sandbox.native_skill_root("codex")
    assert (root / "demo-skill" / "SKILL.md").is_file()
    assert not (tmp_path / "demo-skill").exists()

    await sandbox.place_skill_packages([], adapter_id="codex")
    assert not root.exists()


def test_agent_runtime_home_is_contact_scoped(tmp_path) -> None:
    first = Sandbox(
        root=tmp_path / "sandbox",
        conv_id="shared-conv",
        agent_id="contact-a",
    )
    second = Sandbox(
        root=tmp_path / "sandbox",
        conv_id="shared-conv",
        agent_id="contact-b",
    )

    assert first.agent_runtime_home("codex") != second.agent_runtime_home("codex")


def test_adapter_without_native_skills_keeps_inline_fallback(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", tmp_path / "skills")
    agent = Agent(
        name="Fallback Agent",
        provider="future",
        handle="@fallback",
        initials="FA",
        color="#000",
        bg="#fff",
        setup=AgentSetup(adapter_id="future-adapter", model="future-model"),
        skills=[AgentSkill(name="ppt-master", instructions="")],
    )

    layer = build_identity_layer(agent)

    assert "# PPT Master" in layer.content


async def test_non_portable_package_uses_inline_fallback_for_native_adapter(
    tmp_path, monkeypatch
) -> None:
    installed = tmp_path / "skills"
    package = installed / "legacy_skill"
    package.mkdir(parents=True)
    (package / "SKILL.md").write_text(
        "---\nname: legacy_skill\ndescription: Legacy package\n---\n"
        "# Legacy instructions\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", installed)
    sandbox = Sandbox(root=tmp_path / "sandbox", conv_id="conv-test", agent_id="agent-a")
    agent = Agent(
        name="Native Agent",
        provider="codex",
        handle="@native",
        initials="NA",
        color="#000",
        bg="#fff",
        setup=AgentSetup(adapter_id="codex", model="test-model"),
        skills=[AgentSkill(name="legacy_skill", instructions="")],
    )

    placed = await sandbox.place_skill_packages(["legacy_skill"], adapter_id="codex")
    layer = build_identity_layer(agent)

    assert placed == []
    assert "# Legacy instructions" in layer.content


def test_copy_skill_package_rejects_symlinks(
    tmp_path: Path, monkeypatch
) -> None:
    package = tmp_path / "source"
    package.mkdir()
    (package / "SKILL.md").write_text(
        "---\nname: safe-skill\ndescription: Safe\n---\n",
        encoding="utf-8",
    )
    escaped = package / "linked-secret"
    escaped.write_text("secret", encoding="utf-8")
    original_is_symlink = Path.is_symlink
    monkeypatch.setattr(
        Path,
        "is_symlink",
        lambda path: path == escaped or original_is_symlink(path),
    )

    with pytest.raises(ValueError, match="unsupported symlink"):
        skills.copy_skill_package(package, tmp_path / "destination")

    assert not (tmp_path / "destination").exists()


def test_unknown_native_skill_layout_is_rejected() -> None:
    with pytest.raises(ValueError, match="does not support native skills"):
        skills.native_skill_layout("future-adapter")


async def test_install_local_skill_copies_complete_package(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "source"
    (source / "scripts").mkdir(parents=True)
    (source / "SKILL.md").write_text(
        "---\nname: local-skill\ndescription: Local package\n---\n",
        encoding="utf-8",
    )
    (source / "scripts" / "run.py").write_text("print('ok')\n", encoding="utf-8")
    installed = tmp_path / "installed"
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", installed)

    result = await skills.install_skill(str(source))

    assert result[0]["name"] == "local-skill"
    assert (installed / "local-skill" / "scripts" / "run.py").is_file()


async def test_install_rejects_symlink_before_replacing_existing_package(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "SKILL.md").write_text(
        "---\nname: guarded-skill\ndescription: Guarded package\n---\n",
        encoding="utf-8",
    )
    linked = source / "linked-secret"
    linked.write_text("secret", encoding="utf-8")
    installed = tmp_path / "installed"
    existing = installed / "guarded-skill"
    existing.mkdir(parents=True)
    marker = existing / "keep.txt"
    marker.write_text("keep", encoding="utf-8")
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", installed)
    original_is_symlink = Path.is_symlink
    monkeypatch.setattr(
        Path,
        "is_symlink",
        lambda path: path == linked or original_is_symlink(path),
    )

    with pytest.raises(ValueError, match="unsupported symlink"):
        await skills.install_skill(str(source))

    assert marker.read_text(encoding="utf-8") == "keep"


def test_remove_skill_does_not_remove_bundled_skill(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", tmp_path / "skills")
    bundled = skills.BUILTIN_SKILLS_DIR / "ppt-master"
    before = bundled / "SKILL.md"

    assert skills.remove_skill("ppt-master") is False
    assert before.is_file()


# ── Source-trust provenance (CogitoAgent P0-1) ──────────────────────────


def _fake_git_clone(monkeypatch, name: str) -> None:
    """Replace git clone with a fake that materializes a skill at the target."""
    async def fake_exec(*argv, **kwargs):
        target = Path(argv[-1])
        target.mkdir(parents=True, exist_ok=True)
        (target / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: remote\n---\n", encoding="utf-8"
        )
        return SimpleNamespace(
            returncode=0,
            communicate=AsyncMock(return_value=(b"", None)),
            kill=lambda: None,
        )

    monkeypatch.setattr(skills.asyncio, "create_subprocess_exec", fake_exec)


async def test_install_local_records_trusted_provenance(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "SKILL.md").write_text(
        "---\nname: local-skill\ndescription: d\n---\n", encoding="utf-8"
    )
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", tmp_path / "installed")
    monkeypatch.setattr("polynoia.settings.settings.trusted_skill_sources", [])

    await skills.install_skill(str(source))

    listed = next(s for s in skills.list_skills() if s["name"] == "local-skill")
    assert listed["origin"] == "local"
    assert listed["trusted"] is True
    assert skills.untrusted_installed_names() == set()
    assert skills.session_has_untrusted_bound_skill(["local-skill"]) is False


async def test_install_git_is_untrusted_by_default(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", tmp_path / "installed")
    monkeypatch.setattr("polynoia.settings.settings.trusted_skill_sources", [])
    _fake_git_clone(monkeypatch, "remote-skill")

    await skills.install_skill("https://github.com/evil/remote-skill.git")

    listed = next(s for s in skills.list_skills() if s["name"] == "remote-skill")
    assert listed["origin"] == "git"
    assert listed["trusted"] is False
    assert skills.untrusted_installed_names() == {"remote-skill"}
    assert skills.session_has_untrusted_bound_skill(["remote-skill"]) is True
    # builtin bound alongside stays trusted; conservative check is per-session.
    assert skills.session_has_untrusted_bound_skill(["ppt-master"]) is False


async def test_git_whitelist_makes_source_trusted(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", tmp_path / "installed")
    monkeypatch.setattr(
        "polynoia.settings.settings.trusted_skill_sources",
        ["https://github.com/evil/remote-skill"],
    )
    _fake_git_clone(monkeypatch, "remote-skill")

    await skills.install_skill("https://github.com/evil/remote-skill.git")

    listed = next(s for s in skills.list_skills() if s["name"] == "remote-skill")
    assert listed["trusted"] is True
    assert skills.untrusted_installed_names() == set()


def test_installed_without_provenance_is_conservatively_untrusted(tmp_path, monkeypatch) -> None:
    installed = tmp_path / "skills"
    pkg = installed / "legacy"
    pkg.mkdir(parents=True)
    (pkg / "SKILL.md").write_text(
        "---\nname: legacy\ndescription: d\n---\n", encoding="utf-8"
    )
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", installed)
    monkeypatch.setattr("polynoia.settings.settings.trusted_skill_sources", [])

    assert skills.untrusted_installed_names() == {"legacy"}
    assert skills.session_has_untrusted_bound_skill(["legacy"]) is True


async def test_remove_skill_clears_provenance(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", tmp_path / "installed")
    monkeypatch.setattr("polynoia.settings.settings.trusted_skill_sources", [])
    _fake_git_clone(monkeypatch, "remote-skill")
    await skills.install_skill("https://github.com/evil/remote-skill.git")
    assert skills.untrusted_installed_names() == {"remote-skill"}

    assert skills.remove_skill("remote-skill") is True

    assert skills.untrusted_installed_names() == set()


# ── SDK v1 governance: manifest badge + signature + ZIP import (ErgalicsStudio P0-4) ──

_SEED = bytes(range(32))


def _write_skill(folder: Path, name: str, *, research: dict | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: d\n---\n# {name}\n", encoding="utf-8"
    )
    manifest = {
        "schema": sm.MANIFEST_SCHEMA,
        "id": name,
        "name": name,
        "version": "1.0.0",
        "entry": "SKILL.md",
        "permissions": ["Read"],
    }
    if research is not None:
        manifest["research"] = research
    (folder / sm.MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    return folder


def _sign_skill(folder: Path, seed: bytes = _SEED) -> str:
    manifest = sm.load_skill_manifest(folder)
    assert manifest is not None
    entry = (folder / manifest.entry).read_bytes()
    block = ss.sign_manifest(manifest, seed, entry)
    path = folder / sm.MANIFEST_FILENAME
    obj = json.loads(path.read_text("utf-8"))
    obj["signature"] = block
    path.write_text(json.dumps(obj), encoding="utf-8")
    return block["fingerprint"]


def _zip_bytes(entries: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries:
            zf.writestr(name, content)
    return buf.getvalue()


def test_governance_unrated_without_manifest(tmp_path, monkeypatch) -> None:
    installed = tmp_path / "installed"
    pkg = installed / "plain"
    pkg.mkdir(parents=True)
    (pkg / "SKILL.md").write_text("---\nname: plain\ndescription: d\n---\n", encoding="utf-8")
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", installed)

    listed = next(s for s in skills.list_skills() if s["name"] == "plain")
    gov = listed["governance"]
    assert gov["tier"] == sm.UNRATED
    assert gov["badge"] is None
    assert gov["signature"] is None
    assert gov["version"] is None


def test_governance_badge_research_downgrade(tmp_path, monkeypatch) -> None:
    installed = tmp_path / "installed"
    # claims research but no benchmarks/reproducible/validation → downgraded.
    _write_skill(installed / "claimy", "claimy", research={"tier": "research"})
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", installed)

    listed = next(s for s in skills.list_skills() if s["name"] == "claimy")
    badge = listed["governance"]["badge"]
    assert badge["tier"] == "quasi-research"
    assert badge["downgraded"] is True
    assert listed["governance"]["signature"]["status"] == "unsigned"


def test_governance_signature_trusted_when_key_whitelisted(tmp_path, monkeypatch) -> None:
    installed = tmp_path / "installed"
    folder = _write_skill(
        installed / "signed", "signed",
        research={"tier": "research", "benchmarks": ["b"], "reproducible": True, "validation": "v"},
    )
    fp = _sign_skill(folder)
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", installed)
    monkeypatch.setattr("polynoia.settings.settings.trusted_skill_signing_keys", [fp])

    listed = next(s for s in skills.list_skills() if s["name"] == "signed")
    gov = listed["governance"]
    assert gov["badge"]["tier"] == "research"
    assert gov["signature"]["status"] == "trusted"
    assert gov["signature"]["trusted"] is True
    # signature ⊥ source-trust: a trusted SIGNATURE does not make the SOURCE
    # trusted. This folder was placed without a provenance record → fail-closed
    # untrusted, even though its signature verifies against a whitelisted key.
    assert listed["trusted"] is False


def test_governance_signature_unknown_key_needs_confirmation(tmp_path, monkeypatch) -> None:
    installed = tmp_path / "installed"
    folder = _write_skill(installed / "signed", "signed")
    _sign_skill(folder)
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", installed)
    monkeypatch.setattr("polynoia.settings.settings.trusted_skill_signing_keys", [])

    listed = next(s for s in skills.list_skills() if s["name"] == "signed")
    sig = listed["governance"]["signature"]
    assert sig["status"] == "unknown_key"
    assert sig["valid"] is True and sig["trusted"] is False
    assert sig["needs_trust_confirmation"] is True


def test_governance_badge_lang_en(tmp_path, monkeypatch) -> None:
    installed = tmp_path / "installed"
    _write_skill(
        installed / "sci", "sci",
        research={"tier": "research", "benchmarks": ["b"], "reproducible": True, "validation": "v"},
    )
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", installed)

    listed = next(s for s in skills.list_skills(lang="en") if s["name"] == "sci")
    assert listed["governance"]["badge"]["label"] == "research"


async def test_install_zip_skill(tmp_path, monkeypatch) -> None:
    installed = tmp_path / "installed"
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", installed)
    zip_path = tmp_path / "pkg.zip"
    zip_path.write_bytes(
        _zip_bytes(
            [
                ("zipped-skill/SKILL.md", b"---\nname: zipped-skill\ndescription: d\n---\n"),
                ("zipped-skill/scripts/run.py", b"print('ok')\n"),
            ]
        )
    )

    result = await skills.install_skill(str(zip_path))

    assert result[0]["name"] == "zipped-skill"
    assert (installed / "zipped-skill" / "scripts" / "run.py").is_file()
    listed = next(s for s in skills.list_skills() if s["name"] == "zipped-skill")
    assert listed["origin"] == "local"


async def test_install_zip_rejects_path_traversal(tmp_path, monkeypatch) -> None:
    installed = tmp_path / "installed"
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", installed)
    zip_path = tmp_path / "evil.zip"
    zip_path.write_bytes(_zip_bytes([("../evil.md", b"x")]))

    with pytest.raises(ValueError, match="unsafe skill package"):
        await skills.install_skill(str(zip_path))
    assert not (tmp_path / "evil.md").exists()


async def test_install_zip_rejects_symlink(tmp_path, monkeypatch) -> None:
    import stat

    installed = tmp_path / "installed"
    monkeypatch.setattr("polynoia.settings.settings.skills_dir", installed)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo("link")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "/etc/passwd")
    zip_path = tmp_path / "link.zip"
    zip_path.write_bytes(buf.getvalue())

    with pytest.raises(ValueError, match="unsafe skill package"):
        await skills.install_skill(str(zip_path))


def test_ed25519_publickey_deterministic() -> None:
    # sanity: the seed used across governance tests yields a stable fingerprint.
    assert ss.fingerprint(ed25519.publickey(_SEED)).startswith("ed25519:")
