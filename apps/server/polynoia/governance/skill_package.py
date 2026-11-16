"""Skill ZIP import defense — central-directory prescan (ErgalicsStudio P0-4).

Borrowed PATTERN from ErgalicsStudio's cspkg.ts (MIT): before a third-party package
is ever extracted, prescan the ZIP CENTRAL DIRECTORY (metadata only, no inflation)
and reject path traversal, symlink escapes, zip bombs (size / count / ratio), and
oversized packages. Extraction then re-validates every resolved target stays inside
the destination (defense in depth — the prescan is not the only gate).

The "null-prototype equivalent" defense for a Python consumer is path/symlink
escape (Python dicts cannot be prototype-polluted; the manifest's dangerous-key
rejection lives in :mod:`polynoia.governance.skill_manifest`). A ZIP is just another
untrusted source: this module proves the ARCHIVE is structurally safe to unpack,
never that the skill's behavior is safe (worktree is not an OS sandbox).

Pure stdlib (zipfile / io / stat / pathlib). ``safe_extract_zip`` is the one thin
filesystem boundary, kept at the bottom.
"""

from __future__ import annotations

import io
import stat
import zipfile
from pathlib import Path, PurePosixPath

# Conservative caps for a skill package (a SKILL.md folder + scripts/resources).
MAX_PACKAGE_BYTES = 16 * 1024 * 1024  # 16 MB compressed archive
MAX_UNCOMPRESSED_BYTES = 64 * 1024 * 1024  # 64 MB total inflated
MAX_FILES = 512  # central-directory entry count
MAX_RATIO = 200  # per-entry inflation ratio (zip-bomb heuristic)
MAX_RATIO_FLOOR = 1024 * 1024  # only flag a high ratio above 1 MB inflated


def _unsafe_arcname(name: str) -> bool:
    """Absolute / traversal / drive / backslash escape (the cspkg entry rule)."""
    if not name or "\\" in name:
        return True
    p = PurePosixPath(name)
    if p.is_absolute() or name.startswith("/"):
        return True
    parts = p.parts
    if ".." in parts:
        return True
    return any(len(part) >= 2 and part[1] == ":" and part[0].isalpha() for part in parts)


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    return stat.S_ISLNK(mode)


def scan_zip_central_directory(data: bytes) -> list[str]:
    """Prescan a ZIP's central directory WITHOUT inflating any member. Returns
    structural issues (empty == safe to extract). Never raises on a malformed
    archive — a bad ZIP is reported as an issue, so the caller fails closed."""
    if len(data) > MAX_PACKAGE_BYTES:
        return [f"package exceeds {MAX_PACKAGE_BYTES} bytes ({len(data)})"]
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError, ValueError):
        return ["not a readable ZIP archive"]
    issues: list[str] = []
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_FILES:
            issues.append(f"too many entries ({len(infos)} > {MAX_FILES})")
        total = 0
        for info in infos:
            name = info.filename
            if _unsafe_arcname(name):
                issues.append(f"unsafe path in archive: {name!r}")
            if _is_symlink(info):
                issues.append(f"symlink entry rejected: {name!r}")
            total += info.file_size
            if (
                info.file_size > MAX_RATIO_FLOOR
                and info.compress_size > 0
                and info.file_size / info.compress_size > MAX_RATIO
            ):
                issues.append(f"zip-bomb ratio for {name!r} ({info.file_size}/{info.compress_size})")
        if total > MAX_UNCOMPRESSED_BYTES:
            issues.append(f"uncompressed total exceeds {MAX_UNCOMPRESSED_BYTES} bytes ({total})")
    return issues


def safe_extract_zip(data: bytes, dest: Path) -> Path:
    """Prescan then extract a skill ZIP into ``dest`` (created if absent). Raises
    ValueError on any structural issue or a resolved target escaping ``dest``.
    Returns ``dest``. Symlinks are never created (rejected in the prescan)."""
    issues = scan_zip_central_directory(data)
    if issues:
        raise ValueError("unsafe skill package: " + "; ".join(issues))
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for info in zf.infolist():
            target = (dest / info.filename).resolve()
            # Defense in depth: even after the prescan, refuse any target that
            # resolves outside the destination (a gap between arcname and disk).
            if target != root and root not in target.parents:
                raise ValueError(f"extracted path escapes destination: {info.filename!r}")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, target.open("wb") as out:
                out.write(src.read())
    return dest