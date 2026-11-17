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
from pathlib import Path

from polynoia.governance import skill_manifest as _sm
from polynoia.governance import skill_signature as _ss
from polynoia.governance.skill_trust import session_has_untrusted_skill, source_trusted
from polynoia.settings import settings

_NAME_RE = re.compile(r"^[a-zA-Z0-9._-]+$")
_NATIVE_SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
BUILTIN_SKILLS_DIR = Path(__file__).resolve().parent / "builtin_skills"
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
    return n if n and _NAME_RE.match(n) else ""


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


def read_skill_instructions(name: str) -> dict | None:
    """Load a bound skill's metadata and body from its SKILL.md.

    This is the inline-prompt fallback for adapters or sessions that do not
    expose native skill discovery to the model.
    """
    folder = find_skill_dir(name)
    if folder is None:
        return None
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


def find_skill_dir(name: str) -> Path | None:
    """Resolve an available skill folder by safe name."""
    safe = _safe_name(name)
    if not safe:
        return None
    installed = settings.skills_dir / safe
    if installed.is_dir():
        return installed
    builtin = BUILTIN_SKILLS_DIR / safe
    if builtin.is_dir():
        return builtin
    return None


def native_skill_package_name(name: str) -> str | None:
    """Return the portable Agent Skills name when a package is native-safe.

    Claude Code, Codex, and OpenCode all consume Agent Skills-style packages.
    OpenCode enforces the strictest common name/description contract, so use
    that as the portability gate. Packages outside the contract stay usable
    through Polynoia's inline fallback instead of silently disappearing.
    """
    folder = find_skill_dir(name)
    if folder is None:
        return None
    meta = _parse_skill_md(folder)
    native_name = str(meta.get("name") or "")
    description = str(meta.get("description") or "")
    if (
        native_name != folder.name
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
    shutil.copytree(source, destination, ignore=shutil.ignore_patterns(".git"))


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
