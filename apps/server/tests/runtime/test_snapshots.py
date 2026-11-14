"""U3 dirty-workspace snapshot tests (系统总体设计 §13.4-13.5, §25.3).

Freeze the snapshot contract: a Git SHA alone cannot restore uncommitted work, so
capture freezes the tracked diff + a content-addressed untracked manifest into a
canonical ``manifest_hash``; verify/restore MUST refuse a worktree whose HEAD is
not the snapshot base (§13.4) and MUST re-check integrity (§13.5); blobs live
OUTSIDE the worktree so they never become untracked noise themselves.
"""

from __future__ import annotations

import stat
import subprocess
from pathlib import Path

import pytest

from polynoia.runtime import snapshots as snaps
from polynoia.storage import db as db_module
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine
from polynoia.storage.models import WorkspaceSnapshotRow


@pytest.fixture
async def fresh_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


@pytest.fixture
def snap_env(monkeypatch, tmp_path: Path) -> Path:
    """Redirect the content-addressed blob store to a temp dir (sibling of the
    repos, never inside them) so captures leave no untracked noise."""
    monkeypatch.setattr("polynoia.settings.settings.files_dir", tmp_path / "files")
    return tmp_path


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _init_repo(root: Path) -> str:
    """Create a repo with one base commit; return the base HEAD SHA."""
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "T")
    (root / "README.md").write_text("base\n", encoding="utf-8")
    _git(root, "add", "README.md")
    _git(root, "commit", "-q", "-m", "base")
    return _git(root, "rev-parse", "HEAD").strip()


def _dirty(root: Path) -> None:
    """A tracked modification + untracked files (nested dir, executable)."""
    (root / "README.md").write_text("base\nchanged\n", encoding="utf-8")
    (root / "notes").mkdir(exist_ok=True)
    (root / "notes" / "todo.txt").write_text("untracked note\n", encoding="utf-8")
    script = root / "run.sh"
    script.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    script.chmod(0o755)


async def _capture(root: Path, **kw) -> snaps.SnapshotResult:
    return await snaps.capture_workspace_snapshot(
        conv_id="c1", workspace_id="ws1", root=root, **kw
    )


async def test_capture_tracked_and_untracked(fresh_db, snap_env) -> None:
    repo = snap_env / "A"
    base = _init_repo(repo)
    _dirty(repo)
    snap = await _capture(repo)
    assert snap.git_base_sha == base and snap.git_head_sha == base
    assert snap.tracked_patch and "changed" in snap.tracked_patch
    paths = {e["path"] for e in snap.untracked_manifest}
    assert paths == {"notes/todo.txt", "run.sh"}
    for e in snap.untracked_manifest:
        assert set(e) == {"path", "mode", "size", "hash", "blob_ref"}
        assert e["hash"] == e["blob_ref"]
    assert snap.manifest_hash.startswith("sha256:")
    row = await snaps.get_snapshot(snap.snapshot_id)
    assert row is not None and row.manifest_hash == snap.manifest_hash
    assert row.ignore_rule_version == snaps.IGNORE_RULE_VERSION


async def test_executable_mode_preserved_in_manifest(fresh_db, snap_env) -> None:
    repo = snap_env / "A"
    _init_repo(repo)
    _dirty(repo)
    snap = await _capture(repo)
    modes = {e["path"]: e["mode"] for e in snap.untracked_manifest}
    assert int(modes["run.sh"], 8) & stat.S_IXUSR


async def test_manifest_hash_deterministic(fresh_db, snap_env) -> None:
    repo = snap_env / "A"
    _init_repo(repo)
    _dirty(repo)
    a = await _capture(repo)
    b = await _capture(repo)
    assert a.snapshot_id != b.snapshot_id  # distinct rows
    assert a.manifest_hash == b.manifest_hash  # identical frozen state


async def test_manifest_hash_changes_with_content(fresh_db, snap_env) -> None:
    repo = snap_env / "A"
    _init_repo(repo)
    _dirty(repo)
    a = await _capture(repo)
    (repo / "notes" / "todo.txt").write_text("different\n", encoding="utf-8")
    b = await _capture(repo)
    assert a.manifest_hash != b.manifest_hash


async def test_blobs_live_outside_worktree(fresh_db, snap_env) -> None:
    repo = snap_env / "A"
    _init_repo(repo)
    _dirty(repo)
    snap = await _capture(repo)
    blob_dir = snap_env / "files" / "workspace_snapshots"
    assert blob_dir.is_dir()
    for e in snap.untracked_manifest:
        assert (blob_dir / e["blob_ref"]).is_file()
    # Capturing again must not surface the blob store as untracked repo content.
    again = await _capture(repo)
    assert {e["path"] for e in again.untracked_manifest} == {"notes/todo.txt", "run.sh"}


async def test_verify_snapshot_ok(fresh_db, snap_env) -> None:
    repo = snap_env / "A"
    _init_repo(repo)
    _dirty(repo)
    snap = await _capture(repo)
    assert await snaps.verify_snapshot(snap.snapshot_id, repo) is True


async def test_verify_base_mismatch_raises(fresh_db, snap_env) -> None:
    repo = snap_env / "A"
    _init_repo(repo)
    _dirty(repo)
    snap = await _capture(repo)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "advance")  # HEAD moves past base
    with pytest.raises(snaps.SnapshotBaseMismatchError):
        await snaps.verify_snapshot(snap.snapshot_id, repo)


async def test_verify_integrity_tamper_raises(fresh_db, snap_env) -> None:
    repo = snap_env / "A"
    _init_repo(repo)
    _dirty(repo)
    snap = await _capture(repo)
    async with db_module.SessionLocal() as session:
        row = await session.get(WorkspaceSnapshotRow, snap.snapshot_id)
        row.untracked_manifest = [
            *row.untracked_manifest,
            {"path": "evil", "mode": "644", "size": 0, "hash": "x", "blob_ref": "x"},
        ]
        await session.commit()
    with pytest.raises(snaps.SnapshotIntegrityError):
        await snaps.verify_snapshot(snap.snapshot_id, repo)


async def test_verify_unknown_snapshot_raises(fresh_db, snap_env) -> None:
    repo = snap_env / "A"
    _init_repo(repo)
    with pytest.raises(ValueError):
        await snaps.verify_snapshot("snap_missing", repo)


async def test_restore_round_trip(fresh_db, snap_env) -> None:
    a = snap_env / "A"
    _init_repo(a)
    _dirty(a)
    snap = await _capture(a)
    b = snap_env / "B"
    _git(snap_env, "clone", "-q", str(a), str(b))  # clean at base SHA
    result = await snaps.restore_workspace_snapshot(snapshot_id=snap.snapshot_id, root=b)
    assert result.applied_patch is True and result.restored_files == 2
    assert (b / "README.md").read_text(encoding="utf-8") == "base\nchanged\n"
    assert (b / "notes" / "todo.txt").read_text(encoding="utf-8") == "untracked note\n"
    assert stat.S_IMODE((b / "run.sh").stat().st_mode) == 0o755


async def test_restore_refuses_base_mismatch(fresh_db, snap_env) -> None:
    a = snap_env / "A"
    _init_repo(a)
    _dirty(a)
    snap = await _capture(a)
    b = snap_env / "B"
    _git(snap_env, "clone", "-q", str(a), str(b))
    (b / "README.md").write_text("diverged\n", encoding="utf-8")
    _git(b, "add", "-A")
    _git(b, "commit", "-q", "-m", "diverge")  # B HEAD != base
    with pytest.raises(snaps.SnapshotBaseMismatchError):
        await snaps.restore_workspace_snapshot(snapshot_id=snap.snapshot_id, root=b)
    assert (b / "README.md").read_text(encoding="utf-8") == "diverged\n"  # untouched
    assert not (b / "notes").exists()


async def test_restore_still_checks_integrity_without_base(fresh_db, snap_env) -> None:
    """verify_base=False skips ONLY the base check, never integrity (§13.5)."""
    a = snap_env / "A"
    _init_repo(a)
    _dirty(a)
    snap = await _capture(a)
    async with db_module.SessionLocal() as session:
        row = await session.get(WorkspaceSnapshotRow, snap.snapshot_id)
        row.tracked_patch = (row.tracked_patch or "") + "\n# tampered\n"
        await session.commit()
    with pytest.raises(snaps.SnapshotIntegrityError):
        await snaps.restore_workspace_snapshot(
            snapshot_id=snap.snapshot_id, root=a, verify_base=False
        )


async def test_restore_rejects_corrupted_blob(fresh_db, snap_env) -> None:
    a = snap_env / "A"
    _init_repo(a)
    _dirty(a)
    snap = await _capture(a)
    b = snap_env / "B"
    _git(snap_env, "clone", "-q", str(a), str(b))
    entry = snap.untracked_manifest[0]
    (snap_env / "files" / "workspace_snapshots" / entry["blob_ref"]).write_bytes(b"corrupt")
    with pytest.raises(snaps.SnapshotIntegrityError):
        await snaps.restore_workspace_snapshot(snapshot_id=snap.snapshot_id, root=b)


async def test_empty_repo_without_head(fresh_db, snap_env) -> None:
    """A repo with no commit yet: no base/head, untracked files still captured."""
    repo = snap_env / "A"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "T")
    (repo / "draft.txt").write_text("wip\n", encoding="utf-8")
    snap = await _capture(repo)
    assert snap.git_base_sha is None and snap.git_head_sha is None
    assert snap.tracked_patch == ""
    assert {e["path"] for e in snap.untracked_manifest} == {"draft.txt"}
    # No base to verify against → verify passes on integrity alone.
    assert await snaps.verify_snapshot(snap.snapshot_id, repo) is True