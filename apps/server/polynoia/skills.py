"""Skill packages — the real "code-agent skill" model (à la Claude Code Agent
Skills), not an inline prompt string.

A skill is a FOLDER:
    <skills_dir>/<name>/
        SKILL.md          ← YAML frontmatter (name + description) + body
        <scripts/resources…>

Discovery is convention-based: scan ``settings.skills_dir``, read each
SKILL.md's frontmatter (progressive disclosure — only name+description are cheap
to surface). Installing from an address fetches the source then EXTRACTS the
skill(s) inside it — a source can be:
  · a single skill   (root SKILL.md)                     → 1 skill
  · a collection      (a `skills/<name>/SKILL.md` layout) → N skills
                       (this is how plugins like obra/superpowers ship)
  · top-level skill dirs (`<name>/SKILL.md`)             → N skills
Sources: a git URL (``git clone``, via settings.git_proxy / the ambient proxy
env) or a local directory (copied).

At agent spawn the bound skill folders are placed into the sandbox's
adapter-native skills dir so the underlying CLI discovers them.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from polynoia.governance import skill_manifest as _sm
from polynoia.governance import skill_signature as _ss
from polynoia.governance.skill_trust import session_has_untrusted_skill, source_trusted
from polynoia.runtime.events import payload_hash
from polynoia.settings import settings

_NAME_RE = re.compile(r"^[a-zA-Z0-9._-]+$")
_NATIVE_SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
BUILTIN_SKILLS_DIR = Path(__file__).resolve().parent / "builtin_skills"
# LingFrame P0-1: immutable version snapshots live under the skill folder so the
# live <name>/ path (what every existing resolver returns) is unchanged. A dotfile
# dir is excluded from native delivery copies and never mistaken for a skill.
VERSIONS_DIRNAME = ".versions"
VERSION_INDEX_FILENAME = "index.json"
# Sidecar registry of installed-skill provenance (origin + source). A dotfile so
# it is never mistaken for a skill folder by _iter_skill_dirs. Trust is always
# re-derived from the current whitelist, so revoking trust takes effect without
# reinstalling; the stored ``trusted`` flag is an informational snapshot.
_PROVENANCE_FILENAME = ".provenance.json"

# Adapter id -> (base scope, native path below that scope). Keeping discovery
# declarative means a future adapter adds one layout instead of another branch
# throughout context and sandbox code.
NATIVE_SKILL_LAYOUTS: dict[str, tuple[str, Path]] = {
    "claudeCode": ("credentials", Path(".claude") / "skills"),
    "codex": ("runtime", Path(".agents") / "skills"),
    "opencoder": ("runtime", Path(".config") / "opencode" / "skills"),
}


def supports_native_skills(adapter_id: str | None) -> bool:
    return bool(adapter_id and adapter_id in NATIVE_SKILL_LAYOUTS)


def native_skill_layout(adapter_id: str) -> tuple[str, Path]:
    try:
        return NATIVE_SKILL_LAYOUTS[adapter_id]
    except KeyError:
        raise ValueError(f"adapter does not support native skills: {adapter_id}") from None


def _safe_name(name: str) -> str:
    n = (name or "").strip().strip("/").split("/")[-1]
    n = n[:-4] if n.endswith(".git") else n
    n = re.sub(r"[^A-Za-z0-9._-]+", "-", n).strip("-")
    # Reject dot-only components: skills_dir/".." would resolve to the PARENT and
    # remove_skill's rmtree would delete outside the skills root (mirrors _safe_version).
    return n if n and n not in (".", "..") and _NAME_RE.match(n) else ""


def _parse_skill_md(folder: Path) -> dict:
    """Extract name + description from SKILL.md YAML frontmatter (best-effort,
    no yaml dep — frontmatter is simple key: value lines)."""
    md = folder / "SKILL.md"
    meta: dict = {"name": folder.name, "description": ""}
    if not md.exists():
        return meta
    text = md.read_text("utf-8", errors="replace")
    if text.startswith("---"):
        end = text.find("\n---", 3)
        front = text[3:end] if end != -1 else ""
        for line in front.splitlines():
            if ":" in line:
                k, _, v = line.partition(":")
                k = k.strip().lower()
                v = v.strip().strip("\"'")
                if k in ("name", "description") and v:
                    meta[k] = v
    return meta


def _safe_version(version: str) -> str:
    """Sanitize a version path component (rejects traversal / empty / dot-only)."""
    v = (version or "").strip()
    if not v or v in (".", "..") or not _NAME_RE.match(v):
        return ""
    return v


def _skill_content(folder: Path) -> dict | None:
    """Read a skill folder's SKILL.md into {name, description, instructions, path}."""
    md = folder / "SKILL.md"
    if not md.is_file():
        return None
    text = md.read_text("utf-8", errors="replace")
    body = text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            body = text[end + 4 :].lstrip()
    return {**_parse_skill_md(folder), "instructions": body.strip(), "path": str(folder)}


def read_skill_instructions(name: str, version: str | None = None) -> dict | None:
    """Load a bound skill's metadata and body from its SKILL.md.

    This is the inline-prompt fallback for adapters or sessions that do not
    expose native skill discovery to the model. ``version`` selects an immutable
    snapshot under ``.versions/`` (LingFrame P0-1); None serves the live folder.
    """
    folder = find_skill_dir(name, version)
    if folder is None:
        return None
    return _skill_content(folder)


def _manifest_governance(folder: Path, *, lang: str = "zh") -> dict:
    """SDK v1 governance for one skill folder (ErgalicsStudio P0-4).

    Additive + honest: a folder with no ``skill.json`` is UNRATED (no badge, no
    signature) and stays governed by source-trust alone. When a manifest exists,
    the four-level badge is decided from DECLARED structure (not verified science)
    and the Ed25519 signature is verified over the manifest + entry bytes. The
    signature ``trusted`` flag is a PROVENANCE display signal — it never loosens a
    permission (signature ⊥ permission); declared ``permissions`` are intent, not
    grants.
    """
    manifest = _sm.load_skill_manifest(folder)
    if manifest is None:
        return {"version": None, "tier": _sm.UNRATED, "badge": None, "signature": None}
    tier, _reason = _sm.effective_tier(manifest)
    entry_path = folder / manifest.entry
    entry_bytes = entry_path.read_bytes() if entry_path.is_file() else b""
    verify = _ss.verify_manifest(
        manifest, entry_bytes, trusted_keys=settings.trusted_skill_signing_keys
    )
    return {
        "version": manifest.version,
        "tier": tier,
        "badge": _sm.badge(manifest, lang=lang),
        "signature": verify.as_dict(),
        "permissions": list(manifest.permissions),
    }


def list_skills(lang: str = "zh") -> list[dict]:
    """Available skills: built-ins plus installed packages.

    User-installed skills with the same name override bundled ones. Each entry
    carries ``origin`` (builtin/local/git/unknown) and ``trusted`` so the UI can
    show source provenance. Trust proves origin, not content safety. Each entry
    also carries a nested ``governance`` block (SDK v1 badge + signature status);
    a skill with no manifest is unrated (no badge).
    """
    lang = lang if lang in ("zh", "en") else "zh"
    out: dict[str, dict] = {}
    for d in _iter_skill_dirs(BUILTIN_SKILLS_DIR):
        m = _parse_skill_md(d)
        out[m["name"]] = {
            **m, "path": str(d), "builtin": True, "origin": "builtin", "trusted": True,
            "governance": _manifest_governance(d, lang=lang),
        }
    prov = _load_provenance()
    wl = settings.trusted_skill_sources
    for d in _iter_skill_dirs(settings.skills_dir):
        if d.is_dir() and not d.name.startswith("."):
            m = _parse_skill_md(d)
            rec = prov.get(d.name) or {}
            origin = rec.get("origin", "unknown")
            out[m["name"]] = {
                **m, "path": str(d), "builtin": False, "origin": origin,
                "source": rec.get("source"),
                "trusted": source_trusted(origin, rec.get("source"), wl),
                "governance": _manifest_governance(d, lang=lang),
            }
    return sorted(out.values(), key=lambda s: s["name"])


def _iter_skill_dirs(root: Path) -> list[Path]:
    if not root.exists():
        return []
    return [
        d
        for d in sorted(root.iterdir())
        if d.is_dir() and not d.name.startswith(".") and (d / "SKILL.md").is_file()
    ]


def _provenance_path() -> Path:
    return settings.skills_dir / _PROVENANCE_FILENAME


def _load_provenance() -> dict[str, dict]:
    """Read the installed-skill provenance registry. Missing/corrupt → {} (an
    installed skill with no record is then conservatively untrusted)."""
    path = _provenance_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def record_skill_provenance(name: str, *, origin: str, source: str | None) -> None:
    """Record where an installed skill came from. ``trusted`` is a snapshot for
    display; resolution always re-derives from the live whitelist."""
    safe = _safe_name(name)
    if not safe:
        return
    prov = _load_provenance()
    prov[safe] = {
        "origin": origin,
        "source": source,
        "trusted": source_trusted(origin, source, settings.trusted_skill_sources),
    }
    settings.skills_dir.mkdir(parents=True, exist_ok=True)
    _provenance_path().write_text(
        json.dumps(prov, ensure_ascii=False, indent=2, sort_keys=True), "utf-8"
    )


def builtin_skill_names() -> set[str]:
    return {d.name for d in _iter_skill_dirs(BUILTIN_SKILLS_DIR)}


def untrusted_installed_names() -> set[str]:
    """Installed skill folder names that resolve untrusted under the current
    whitelist. Empty when only builtin/local/whitelisted skills are installed —
    the fast path that keeps approval preparation free of extra DB reads."""
    prov = _load_provenance()
    wl = settings.trusted_skill_sources
    return {
        d.name
        for d in _iter_skill_dirs(settings.skills_dir)
        if not source_trusted(
            (prov.get(d.name) or {}).get("origin", "unknown"),
            (prov.get(d.name) or {}).get("source"),
            wl,
        )
    }


def session_has_untrusted_bound_skill(bound_names: Iterable[str]) -> bool:
    """Conservative session attribution: any untrusted skill bound among the
    conversation's agents tightens the session. Builtins are always trusted."""
    return session_has_untrusted_skill(
        (_safe_name(n) for n in bound_names if n),
        builtin_names=builtin_skill_names(),
        provenance=_load_provenance(),
        whitelist=settings.trusted_skill_sources,
    )


def find_skill_dir(name: str, version: str | None = None) -> Path | None:
    """Resolve an available skill folder by safe name.

    ``version`` (LingFrame P0-1) resolves the immutable ``.versions/<version>/``
    snapshot, or None when that exact version is absent — a requested version is
    never silently downgraded to the live folder. None serves the live folder.
    """
    safe = _safe_name(name)
    if not safe:
        return None
    installed = settings.skills_dir / safe
    base = installed if installed.is_dir() else BUILTIN_SKILLS_DIR / safe
    if not base.is_dir():
        return None
    if version is None:
        return base
    sv = _safe_version(version)
    if not sv:
        return None
    vdir = base / VERSIONS_DIRNAME / sv
    return vdir if vdir.is_dir() else None


def native_skill_package_name(name: str, version: str | None = None) -> str | None:
    """Return the portable Agent Skills name when a package is native-safe.

    Claude Code, Codex, and OpenCode all consume Agent Skills-style packages.
    OpenCode enforces the strictest common name/description contract, so use
    that as the portability gate. Packages outside the contract stay usable
    through Polynoia's inline fallback instead of silently disappearing.
    ``version`` gates the selected snapshot (LingFrame P0-1), None the live folder.
    """
    folder = find_skill_dir(name, version)
    if folder is None:
        return None
    meta = _parse_skill_md(folder)
    native_name = str(meta.get("name") or "")
    description = str(meta.get("description") or "")
    # Compare against the skill's CANONICAL name, not the resolved folder basename:
    # a version snapshot lives in .versions/<v>/ (basename = version) but its package
    # name is still the skill name, so it stays natively deliverable under that name.
    if (
        native_name != _safe_name(name)
        or len(native_name) > 64
        or not _NATIVE_SKILL_NAME_RE.fullmatch(native_name)
        or not 1 <= len(description) <= 1024
    ):
        return None
    return native_name


def _validate_skill_package(source: Path) -> None:
    for entry in source.rglob("*"):
        if entry.is_symlink():
            relative = entry.relative_to(source)
            raise ValueError(f"skill package contains unsupported symlink: {relative}")


def _copy_validated_skill_package(source: Path, destination: Path) -> None:
    # Exclude the version archive: native delivery copies ONE resolved folder (the
    # live folder or a single .versions/<v>/ snapshot), never the nested archive.
    shutil.copytree(
        source, destination, ignore=shutil.ignore_patterns(".git", VERSIONS_DIRNAME)
    )


def copy_skill_package(source: Path, destination: Path) -> None:
    """Copy a Skill package without allowing symlink escapes.

    Skill packages can originate from third-party repositories. Dereferencing
    a symlink during installation/delivery could copy files outside the package
    (for example host credentials) into an agent-visible runtime directory.
    Reject the package instead of producing a partial or unsafe copy.
    """
    _validate_skill_package(source)
    _copy_validated_skill_package(source, destination)


def _find_skill_dirs(root: Path) -> list[Path]:
    """Locate the skill folder(s) inside a fetched source, most-specific first:
    a root skill, a ``skills/`` collection, top-level ``<name>/SKILL.md`` dirs,
    else any SKILL.md anywhere."""
    if (root / "SKILL.md").is_file():
        return [root]
    coll = root / "skills"
    if coll.is_dir():
        dirs = [d for d in sorted(coll.iterdir()) if d.is_dir() and (d / "SKILL.md").is_file()]
        if dirs:
            return dirs
    dirs = [
        d
        for d in sorted(root.iterdir())
        if d.is_dir() and not d.name.startswith(".") and (d / "SKILL.md").is_file()
    ]
    if dirs:
        return dirs
    return sorted({p.parent for p in root.rglob("SKILL.md")})


def _install_one(skill_dir: Path, *, fallback_name: str) -> dict:
    """Copy a single skill folder into skills_dir under a sanitized name (from
    SKILL.md frontmatter, else the folder name, else fallback). De-dups names."""
    meta = _parse_skill_md(skill_dir)
    name = (
        _safe_name(meta.get("name") or "")
        or _safe_name(skill_dir.name)
        or _safe_name(fallback_name)
        or "skill"
    )
    dest = settings.skills_dir / name
    # Validate the source before replacing an existing installed package.
    _validate_skill_package(skill_dir)
    # LingFrame P0-2 (ApiOverrideVerifier analog): reject a package whose manifest
    # declares a platform-reserved payload kind — install-time contract forgery.
    # Additive: a manifest with no ``kinds`` claim (every existing skill) passes.
    from polynoia import contracts

    manifest = _sm.load_skill_manifest(skill_dir)
    if manifest is not None:
        reserved = contracts.reserved_kind_violations(manifest.kinds)
        if reserved:
            raise ValueError(
                f"skill declares platform-reserved payload kind(s): {', '.join(reserved)}"
            )
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    _copy_validated_skill_package(skill_dir, dest)
    return {**_parse_skill_md(dest), "name": name, "path": str(dest)}


async def install_skill(source: str, name: str | None = None) -> list[dict]:
    """Install the skill(s) found at ``source`` (git URL, local dir, or local
    ``.zip``) into skills_dir. Returns the list of installed skills
    [{name, description, path}]. A ``.zip`` is prescanned for traversal / symlink /
    zip-bomb / size before extraction. Raises ValueError on bad input / no skill
    found / fetch failure / unsafe archive."""
    source = (source or "").strip()
    if not source:
        raise ValueError("source required")
    settings.skills_dir.mkdir(parents=True, exist_ok=True)

    is_git = (
        source.endswith(".git")
        or bool(re.match(r"^(https?|git|ssh)://", source))
        or source.startswith("git@")
    )
    repo_name = name or _safe_name(source.rstrip("/").split("/")[-1]) or "skill"
    fetched: Path | None = None
    tmp: Path | None = None
    try:
        if is_git:
            tmp = settings.skills_dir / f".clone-{uuid.uuid4().hex[:10]}"
            argv = ["git"]
            # Proxy for the clone: explicit setting, else the ambient env the
            # backend was launched with (how it reaches the net behind a GFW).
            if settings.git_proxy:
                argv += [
                    "-c",
                    f"http.proxy={settings.git_proxy}",
                    "-c",
                    f"https.proxy={settings.git_proxy}",
                ]
            argv += ["clone", "--depth", "1", source, str(tmp)]
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            try:
                out, _ = await asyncio.wait_for(proc.communicate(), timeout=180)
            except TimeoutError:
                proc.kill()
                raise ValueError("git clone timed out (180s)") from None
            if proc.returncode != 0:
                raise ValueError(f"git clone failed: {out.decode('utf-8', 'replace')[-400:]}")
            fetched = tmp
        else:
            local = Path(source).expanduser()
            if local.suffix.lower() == ".zip" and local.is_file():
                # Third-party archive: prescan the central directory (traversal /
                # symlink / zip-bomb / size) BEFORE inflating, then extract into a
                # temp dir cleaned up in finally. A local .zip is user-controlled
                # → "local" origin; the manifest signature is the extra provenance
                # layer, never a permission grant.
                from polynoia.governance import skill_package as _sp

                if local.stat().st_size > _sp.MAX_PACKAGE_BYTES:
                    raise ValueError(f"skill .zip exceeds {_sp.MAX_PACKAGE_BYTES} bytes")
                tmp = settings.skills_dir / f".unzip-{uuid.uuid4().hex[:10]}"
                _sp.safe_extract_zip(local.read_bytes(), tmp)
                fetched = tmp
            elif local.is_dir():
                fetched = local
            else:
                raise ValueError(f"local skill path is not a directory or .zip: {local}")

        skill_dirs = _find_skill_dirs(fetched)
        if not skill_dirs:
            raise ValueError(f"no SKILL.md found in {source!r} — not a skill or skill collection")
        installed = [_install_one(d, fallback_name=repo_name) for d in skill_dirs]
        # de-dup by name (keep last) while preserving order
        seen: dict[str, dict] = {}
        for s in installed:
            seen[s["name"]] = s
        # Record source provenance: git clones are untrusted unless whitelisted;
        # local installs are user-controlled (trusted). Fail-closed source gov.
        origin = "git" if is_git else "local"
        for s in seen.values():
            record_skill_provenance(s["name"], origin=origin, source=source)
        return list(seen.values())
    finally:
        if tmp is not None and tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)


def remove_skill(name: str) -> bool:
    safe = _safe_name(name)
    if not safe:
        return False
    dest = settings.skills_dir / safe
    if dest.is_dir():
        shutil.rmtree(dest, ignore_errors=True)
        # Drop the provenance record so a removed skill leaves no stale trust
        # state. Builtins live elsewhere and are never removable here.
        prov = _load_provenance()
        if safe in prov:
            prov.pop(safe, None)
            _provenance_path().write_text(
                json.dumps(prov, ensure_ascii=False, indent=2, sort_keys=True), "utf-8"
            )
        return True
    return False


# ── Version snapshots (LingFrame P0-1) ─────────────────────────────────
#
# Additive to the single-folder model: the live <name>/ folder is unchanged and
# every existing resolver still returns it by default. Immutable snapshots live
# under <name>/.versions/<version>/ with an index.json manifest (id/version/hash).
# Gray-release SELECTION is skill_routing.py's job; this section only stores and
# deletes the version FILES. remove_skill_version is the deletion step that follows
# a successful router.retire drain — it does not itself drain in-flight references.


def _version_index_path(base: Path) -> Path:
    return base / VERSIONS_DIRNAME / VERSION_INDEX_FILENAME


def _load_version_index(base: Path) -> dict[str, dict]:
    path = _version_index_path(base)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_version_index(base: Path, index: dict[str, dict]) -> None:
    path = _version_index_path(base)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(index, ensure_ascii=False, indent=2, sort_keys=True), "utf-8"
    )


def _version_hash(skill_id: str, version: str, folder: Path) -> str:
    """Content fingerprint of a version's PROMPT (SKILL.md name/description/body).

    Reuses the platform's one hashing convention (runtime.events.payload_hash, same
    as contracts / provenance). Honest scope: this fingerprints the prompt text, not
    arbitrary binary resources — a skill is a prompt package, not a compiled artifact.
    """
    content = _skill_content(folder) or {}
    return payload_hash(
        {
            "skill_id": skill_id,
            "version": version,
            "name": content.get("name"),
            "description": content.get("description"),
            "instructions": content.get("instructions", ""),
        }
    )


def skill_versions(name: str) -> list[dict]:
    """List a skill's stored version snapshots [{version, hash, created_at, path}].

    Derived from the on-disk ``.versions/<v>/`` folders (so a manually placed folder
    is still listed) enriched with the index manifest. Empty when no versions exist —
    the default for every single-version skill, which keeps routing off its hot path.
    """
    base = find_skill_dir(name)
    if base is None:
        return []
    vroot = base / VERSIONS_DIRNAME
    if not vroot.is_dir():
        return []
    index = _load_version_index(base)
    out: list[dict] = []
    for d in sorted(vroot.iterdir()):
        if d.is_dir() and (d / "SKILL.md").is_file() and _safe_version(d.name):
            rec = index.get(d.name) or {}
            out.append(
                {
                    "version": d.name,
                    "hash": rec.get("hash"),
                    "created_at": rec.get("created_at"),
                    "path": str(d),
                }
            )
    return out


def install_skill_version(name: str, version: str, source: str | Path) -> dict:
    """Snapshot a skill folder as an immutable ``.versions/<version>/`` of an already
    installed skill. Records {skill_id, version, hash, created_at} in the index. The
    live folder is untouched; publishing weight / routing is a separate explicit step
    (skill_routing.publish_version, new versions default to weight 0)."""
    safe = _safe_name(name)
    sv = _safe_version(version)
    if not safe or not sv:
        raise ValueError("valid skill name and version required")
    base = find_skill_dir(safe)
    if base is None:
        raise ValueError(f"skill not installed: {safe}")
    src = Path(source).expanduser()
    if not src.is_dir() or not (src / "SKILL.md").is_file():
        raise ValueError(f"version source is not a skill folder: {src}")
    _validate_skill_package(src)
    dest = base / VERSIONS_DIRNAME / sv
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    _copy_validated_skill_package(src, dest)
    digest = _version_hash(safe, sv, dest)
    index = _load_version_index(base)
    index[sv] = {
        "skill_id": safe,
        "version": sv,
        "hash": digest,
        "created_at": datetime.now(UTC).isoformat(),
    }
    _write_version_index(base, index)
    return {"skill_id": safe, "version": sv, "hash": digest, "path": str(dest)}


def remove_skill_version(name: str, version: str) -> bool:
    """Delete ONE precise version snapshot + its index entry. The live folder and
    sibling versions are untouched (so retiring ``v1`` never removes ``v10``). Call
    ``skill_routing.SKILL_ROUTER.retire`` first to prove no in-flight reference remains;
    this function is the file-deletion step, not the drain proof."""
    safe = _safe_name(name)
    sv = _safe_version(version)
    if not safe or not sv:
        return False
    base = find_skill_dir(safe)
    if base is None:
        return False
    dest = base / VERSIONS_DIRNAME / sv
    if not dest.is_dir():
        return False
    shutil.rmtree(dest, ignore_errors=True)
    index = _load_version_index(base)
    if sv in index:
        index.pop(sv, None)
        _write_version_index(base, index)
    return True


# ── Provable two-phase retirement (LingFrame P1-1) ─────────────────────
#
# remove_skill / remove_skill_version above are the file-deletion PRIMITIVES.
# These async orchestrators add the two phases the doc requires: (1) stop
# admission + drain in-flight references via the P0-1 router, (2) delete then
# PROVE the folder is gone before announcing retirement. The retired signal is
# evidence-gated (probe_path_absent), never "rmtree returned". On an unforced
# drain failure the files are left intact — we never delete out from under a
# live session. Skill retirement is global (not conv-scoped), so its durable
# audit fact uses conv_id="" (the ledger keys conv_id as a plain string, no FK).


async def retire_skill_version(
    name: str,
    version: str,
    *,
    timeout: float = 5.0,
    force_on_timeout: bool = True,
    conv_id: str = "",
    emit_event: bool = True,
) -> dict:
    """Drain → delete → prove ONE version snapshot retired. Returns the verdict
    dict (``retired`` is True only on an all-pass manifest)."""
    from polynoia.runtime import retirement
    from polynoia.skill_routing import SKILL_ROUTER

    safe = _safe_name(name)
    sv = _safe_version(version)
    resource_id = f"skill:{safe}:{sv}"
    if not safe or not sv:
        return retirement.RetirementVerdict(
            resource_id, False, False, (), "invalid_id"
        ).to_dict()
    drain = await SKILL_ROUTER.retire(
        safe, sv, timeout=timeout, force_on_timeout=force_on_timeout
    )
    if not drain.retired:
        verdict = retirement.verify_retirement(resource_id, drain_ok=False, checks=())
    else:
        base = find_skill_dir(safe)
        if base is None:
            check = retirement.ResourceCheck(
                retirement.ResourceKind.PATH,
                resource_id,
                retirement.ResourceOutcome.RECLAIMED,
                "not installed",
            )
        else:
            dest = base / VERSIONS_DIRNAME / sv
            remove_skill_version(safe, sv)
            check = retirement.probe_path_absent(dest, resource_id)
        verdict = retirement.verify_retirement(
            resource_id, drain_ok=True, checks=[check], forced=drain.forced
        )
    if emit_event:
        await retirement.record_retirement_event(
            verdict,
            aggregate_type="skill",
            aggregate_id=safe,
            conv_id=conv_id,
            idempotency_suffix=f"{sv}:{uuid.uuid4().hex[:16]}",
        )
    return verdict.to_dict()


async def retire_skill(
    name: str,
    *,
    timeout: float = 5.0,
    force_on_timeout: bool = True,
    conv_id: str = "",
    emit_event: bool = True,
) -> dict:
    """Drain every routed version → delete the whole skill folder → prove it gone.
    The live folder has no router entry; only published versions carry in-flight
    references, so an unrouted skill drains trivially and deletes as before."""
    from polynoia.runtime import retirement
    from polynoia.skill_routing import SKILL_ROUTER

    safe = _safe_name(name)
    resource_id = f"skill:{safe}"
    if not safe:
        return retirement.RetirementVerdict(
            resource_id, False, False, (), "invalid_id"
        ).to_dict()
    drain_ok = True
    forced = False
    if SKILL_ROUTER.has_routing(safe):
        for v in skill_versions(safe):
            res = await SKILL_ROUTER.retire(
                safe, v["version"], timeout=timeout, force_on_timeout=force_on_timeout
            )
            drain_ok = drain_ok and res.retired
            forced = forced or res.forced
    if not drain_ok and not force_on_timeout:
        verdict = retirement.verify_retirement(resource_id, drain_ok=False, checks=())
    else:
        dest = settings.skills_dir / safe
        remove_skill(safe)
        check = retirement.probe_path_absent(dest, resource_id)
        verdict = retirement.verify_retirement(
            resource_id, drain_ok=drain_ok, checks=[check], forced=forced
        )
    if emit_event:
        await retirement.record_retirement_event(
            verdict,
            aggregate_type="skill",
            aggregate_id=safe,
            conv_id=conv_id,
            idempotency_suffix=uuid.uuid4().hex[:16],
        )
    return verdict.to_dict()
