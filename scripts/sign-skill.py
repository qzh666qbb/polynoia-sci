#!/usr/bin/env python3
"""Sign / verify a Polynoia skill manifest with Ed25519 (ErgalicsStudio P0-4).

The signing payload is the canonical ``skill.json`` MINUS its signature plus the
entry bytes, so this CLI and the server's verify gate agree byte-for-byte. A valid
signature proves ORIGIN (who signed these exact bytes), never behavior safety, and
never grants a permission (signature ⊥ permission). Keep the secret key private;
a published demo key is structurally barred from trust by the server.

    # generate a keypair (writes <prefix>.sk private / <prefix>.pk public, hex)
    python3 scripts/sign-skill.py --keygen ~/.polynoia/skill-key

    # sign a skill folder's skill.json in place
    python3 scripts/sign-skill.py path/to/skill --key ~/.polynoia/skill-key.sk

    # verify (optionally against trusted fingerprints)
    python3 scripts/sign-skill.py path/to/skill --verify --trusted ed25519:…

Self-bootstraps into apps/server's uv env when run under a bare interpreter.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from pathlib import Path

_SERVER = Path(__file__).resolve().parent.parent / "apps" / "server"


def _ensure_server_env() -> None:
    """The governance cores import ``polynoia.runtime.events`` (needs ``ulid``).
    Re-exec under apps/server's uv env when a bare interpreter lacks it."""
    try:
        import ulid  # noqa: F401

        return
    except ModuleNotFoundError:
        if os.environ.get("_POLYNOIA_SIGN_REEXEC"):
            raise
        os.environ["_POLYNOIA_SIGN_REEXEC"] = "1"
        os.chdir(_SERVER)
        os.execvp("uv", ["uv", "run", "python", str(Path(__file__).resolve()), *sys.argv[1:]])


def _keygen(prefix: str) -> int:
    from polynoia.governance import ed25519
    from polynoia.governance import skill_signature as ss

    seed = secrets.token_bytes(32)
    pub = ed25519.publickey(seed)
    sk_path = Path(f"{prefix}.sk").expanduser()
    pk_path = Path(f"{prefix}.pk").expanduser()
    sk_path.parent.mkdir(parents=True, exist_ok=True)
    sk_path.write_text(seed.hex() + "\n", "utf-8")
    os.chmod(sk_path, 0o600)  # private key: owner-only
    pk_path.write_text(pub.hex() + "\n", "utf-8")
    print(f"private key: {sk_path} (keep secret, 0600)")
    print(f"public key:  {pk_path}")
    print(f"fingerprint: {ss.fingerprint(pub)}")
    return 0


def _load_manifest(folder: Path):
    from polynoia.governance import skill_manifest as sm

    path = folder / sm.MANIFEST_FILENAME
    if not path.is_file():
        raise SystemExit(f"no {sm.MANIFEST_FILENAME} in {folder}")
    obj = json.loads(path.read_text("utf-8"))
    manifest = sm.parse_manifest(obj)
    if manifest is None:
        issues = sm.validate_manifest(obj)
        raise SystemExit("invalid manifest:\n  - " + "\n  - ".join(issues))
    return obj, manifest, path


def _sign(folder: Path, key_file: str) -> int:
    from polynoia.governance import skill_signature as ss

    obj, manifest, path = _load_manifest(folder)
    seed = bytes.fromhex(Path(key_file).expanduser().read_text("utf-8").strip())
    entry_path = folder / manifest.entry
    if not entry_path.is_file():
        raise SystemExit(f"entry file missing: {entry_path}")
    block = ss.sign_manifest(manifest, seed, entry_path.read_bytes())
    obj["signature"] = block
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", "utf-8")
    print(f"signed {path}")
    print(f"fingerprint: {block['fingerprint']}")
    print("note: a signature proves origin, not behavior safety; it grants no permission.")
    return 0


def _verify(folder: Path, trusted: list[str]) -> int:
    from polynoia.governance import skill_signature as ss

    _obj, manifest, _path = _load_manifest(folder)
    entry_path = folder / manifest.entry
    entry_bytes = entry_path.read_bytes() if entry_path.is_file() else b""
    result = ss.verify_manifest(manifest, entry_bytes, trusted_keys=trusted)
    print(json.dumps(result.as_dict(), ensure_ascii=False, indent=2))
    return 0 if result.valid else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sign / verify a Polynoia skill manifest (Ed25519).")
    parser.add_argument("folder", nargs="?", help="skill folder containing skill.json")
    parser.add_argument("--keygen", metavar="PREFIX", help="generate <prefix>.sk / <prefix>.pk")
    parser.add_argument("--key", metavar="FILE", help="private key file (hex seed) for signing")
    parser.add_argument("--verify", action="store_true", help="verify instead of sign")
    parser.add_argument("--trusted", action="append", default=[], metavar="FP", help="trusted fingerprint (repeatable)")
    args = parser.parse_args(argv)

    _ensure_server_env()
    sys.path.insert(0, str(_SERVER))

    if args.keygen:
        return _keygen(args.keygen)
    if not args.folder:
        parser.error("a skill folder is required (or use --keygen)")
    folder = Path(args.folder).expanduser()
    if args.verify:
        return _verify(folder, args.trusted)
    if not args.key:
        parser.error("--key FILE is required to sign (or use --verify)")
    return _sign(folder, args.key)


if __name__ == "__main__":
    sys.exit(main())