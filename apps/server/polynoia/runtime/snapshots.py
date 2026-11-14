"""U3 dirty-workspace snapshot (系统总体设计 §13.1, §25.3; OpenRath §13.4).

A Git SHA alone cannot restore uncommitted work. A snapshot captures:

* the tracked diff as a patch artifact (inline for U3; large patches externalize);
* a content-addressed untracked manifest (path / mode / size / hash per file),
  with file bytes kept in a content-addressed blob store OUTSIDE the worktree;
* an explicit ignore-rule version;
* Git base / head SHA;

all hashed canonically into ``manifest_hash``. Recovery MUST verify the base SHA
before applying the patch — never onto an arbitrary unknown worktree (§13.4), and
MUST re-verify the manifest hash (§13.5 integrity).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import stat
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from polynoia.domain.entities import new_ulid
from polynoia.runtime.events import payload_hash
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import WorkspaceSnapshotRow

logger = logging.getLogger(__name__)

# Bump when the ignore rules / manifest layout change so recovery can detect an
# incompatible snapshot (§13.5 schema-migrator concern).
IGNORE_RULE_VERSION = "u3.1"
_GIT_TIMEOUT = 60.0


class SnapshotBaseMismatchError(RuntimeError):
    """The target worktree HEAD is not the snapshot's base SHA (§13.4)."""


class SnapshotIntegrityError(RuntimeError):
    """The snapshot manifest hash does not match its contents (§13.5)."""


class SnapshotRestoreError(RuntimeError):
    """The patch / untracked restore could not be applied cleanly."""


def _git_env() -> dict[str, str]:
    # Reuse the sandbox git env (CLT fix, no prompts/locks) when available.
    try:
        from polynoia.sandbox._core import _git_env as _env

        return _env()
    except Exception:
        return {
            **os.environ,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_EDITOR": "true",
            "GIT_PAGER": "cat",
        }


async def _git(root: Path, *args: str) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        "git",
        *args,
        cwd=str(root),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.DEVNULL,
        env=_git_env(),
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=_GIT_TIMEOUT)
    except TimeoutError:
        with suppress(ProcessLookupError):
            proc.kill()
        return 124, "", f"git timed out ({_GIT_TIMEOUT}s)"
    return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


async def _git_apply(root: Path, patch: str) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        "git",
        "apply",
        "--whitespace=nowarn",
        "--binary",
        "-",
        cwd=str(root),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.PIPE,
        env=_git_env(),
    )
    try:
        out, err = await asyncio.wait_for(
            proc.communicate(input=patch.encode("utf-8")), timeout=_GIT_TIMEOUT
        )
    except TimeoutError:
        with suppress(ProcessLookupError):
            proc.kill()
        return 124, "", "git apply timed out"
    return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def _text_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _blob_dir() -> Path:
    # Content-addressed store OUTSIDE the worktree so it never becomes untracked
    # noise itself. Read at call time so tests can redirect settings.files_dir.
    return Path(settings.files_dir) / "workspace_snapshots"


def _store_blob(content: bytes) -> str:
    digest = hashlib.sha256(content).hexdigest()
    path = _blob_dir() / digest
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return digest


def _read_blob(digest: str) -> bytes:
    return (_blob_dir() / digest).read_bytes()


async def _head_sha(root: Path) -> str | None:
    rc, out, _ = await _git(root, "rev-parse", "HEAD")
    return out.strip() if rc == 0 and out.strip() else None


async def _tracked_diff(root: Path) -> str:
    # Working tree (staged + unstaged) vs HEAD. Empty repo / no HEAD → no patch.
    rc, out, _ = await _git(root, "diff", "--binary", "HEAD")
    return out if rc == 0 else ""


async def _untracked_manifest(root: Path) -> list[dict[str, Any]]:
    rc, out, _ = await _git(root, "ls-files", "--others", "--exclude-standard", "-z")
    if rc != 0:
        return []
    entries: list[dict[str, Any]] = []
    for rel in out.split("\0"):
        if not rel:
            continue
        path = root / rel
        try:
            st = path.stat()
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue  # U3 captures regular files only
        content = path.read_bytes()
        digest = _store_blob(content)
        entries.append(
            {
                "path": rel,
                "mode": format(stat.S_IMODE(st.st_mode), "o"),
                "size": st.st_size,
                "hash": digest,
                "blob_ref": digest,
            }
        )
    entries.sort(key=lambda e: e["path"])
    return entries


def _manifest_body(
    *,
    git_base_sha: str | None,
    git_head_sha: str | None,
    tracked_patch: str,
    untracked: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "git_base_sha": git_base_sha,
        "git_head_sha": git_head_sha,
        "tracked_patch_hash": _text_hash(tracked_patch),
        "untracked": untracked,
        "ignore_rule_version": IGNORE_RULE_VERSION,
    }


@dataclass(frozen=True)
class SnapshotResult:
    snapshot_id: str
    git_base_sha: str | None
    git_head_sha: str | None
    manifest_hash: str
    tracked_patch: str
    untracked_manifest: list[dict[str, Any]]


async def capture_workspace_snapshot(
    *,
    conv_id: str,
    workspace_id: str,
    root: Path | str,
    run_id: str | None = None,
    branch_id: str | None = None,
    base_sha: str | None = None,
) -> SnapshotResult:
    """Freeze the dirty worktree into a durable, hash-verified snapshot (§13.4)."""
    root = Path(root)
    head_sha = await _head_sha(root)
    base = base_sha or head_sha
    tracked_patch = await _tracked_diff(root)
    untracked = await _untracked_manifest(root)
    manifest_hash = payload_hash(
        _manifest_body(
            git_base_sha=base,
            git_head_sha=head_sha,
            tracked_patch=tracked_patch,
            untracked=untracked,
        )
    )
    sid = new_ulid()
    async with db_module.SessionLocal() as session:
        session.add(
            WorkspaceSnapshotRow(
                id=sid,
                conv_id=conv_id,
                workspace_id=workspace_id,
                run_id=run_id,
                branch_id=branch_id,
                git_base_sha=base,
                git_head_sha=head_sha,
                tracked_patch=tracked_patch or None,
                untracked_manifest=untracked,
                ignore_rule_version=IGNORE_RULE_VERSION,
                manifest_hash=manifest_hash,
            )
        )
        await session.commit()
    return SnapshotResult(sid, base, head_sha, manifest_hash, tracked_patch, untracked)


async def get_snapshot(snapshot_id: str) -> WorkspaceSnapshotRow | None:
    async with db_module.SessionLocal() as session:
        return await session.get(WorkspaceSnapshotRow, snapshot_id)


def _row_manifest_hash(row: WorkspaceSnapshotRow) -> str:
    return payload_hash(
        _manifest_body(
            git_base_sha=row.git_base_sha,
            git_head_sha=row.git_head_sha,
            tracked_patch=row.tracked_patch or "",
            untracked=row.untracked_manifest,
        )
    )


async def verify_snapshot(snapshot_id: str, root: Path | str) -> bool:
    """Check base SHA + manifest integrity WITHOUT applying anything (§13.4/§13.5).

    Returns True when the snapshot is restorable onto ``root``; raises the specific
    failure otherwise so recovery can report an explicit reason (never guess).
    """
    row = await get_snapshot(snapshot_id)
    if row is None:
        raise ValueError(f"unknown snapshot {snapshot_id!r}")
    if row.manifest_hash and _row_manifest_hash(row) != row.manifest_hash:
        raise SnapshotIntegrityError(f"snapshot {snapshot_id!r} manifest hash mismatch")
    head = await _head_sha(Path(root))
    if row.git_base_sha and head != row.git_base_sha:
        raise SnapshotBaseMismatchError(
            f"worktree HEAD {head!r} != snapshot base {row.git_base_sha!r}; refusing to apply"
        )
    return True


@dataclass(frozen=True)
class RestoreResult:
    snapshot_id: str
    applied_patch: bool
    restored_files: int


async def restore_workspace_snapshot(
    *, snapshot_id: str, root: Path | str, verify_base: bool = True
) -> RestoreResult:
    """Verify base SHA + integrity, then apply the patch and untracked files.

    Never applies a patch to an arbitrary unknown worktree: the target HEAD must
    equal the snapshot base (§13.4). ``verify_base=False`` is an explicit escape
    hatch for tests / forced restores and skips ONLY the base check.
    """
    row = await get_snapshot(snapshot_id)
    if row is None:
        raise ValueError(f"unknown snapshot {snapshot_id!r}")
    if row.manifest_hash and _row_manifest_hash(row) != row.manifest_hash:
        raise SnapshotIntegrityError(f"snapshot {snapshot_id!r} manifest hash mismatch")
    root = Path(root)
    if verify_base:
        head = await _head_sha(root)
        if row.git_base_sha and head != row.git_base_sha:
            raise SnapshotBaseMismatchError(
                f"worktree HEAD {head!r} != snapshot base {row.git_base_sha!r}; refusing to apply"
            )
    applied = False
    if row.tracked_patch:
        rc, _out, err = await _git_apply(root, row.tracked_patch)
        if rc != 0:
            raise SnapshotRestoreError(f"git apply failed: {err.strip()[:200]}")
        applied = True
    restored = 0
    for entry in row.untracked_manifest:
        content = _read_blob(entry["hash"])
        if hashlib.sha256(content).hexdigest() != entry["hash"]:
            raise SnapshotIntegrityError(f"blob hash mismatch for {entry['path']!r}")
        dest = root / entry["path"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
        with suppress(OSError):
            os.chmod(dest, int(entry["mode"], 8))
        restored += 1
    return RestoreResult(snapshot_id, applied, restored)