"""U8 Benchmark reproduction provenance + durable artifact (系统总体设计 §34.3).

Every benchmark result must be reproducible. This module captures the full §34.3
reproduction checklist and writes a durable artifact bundle:

* ``manifest.json``     — provenance + per-file SHA-256 (integrity anchor)
* ``predictions.jsonl`` — raw per-case predictions (canonical JSON, one per line)
* ``report.json``       — aggregated metrics + thresholds

Honest boundaries (never faked):
* ``container_image_digest`` is ``"unknown"`` — there is no container runtime here;
* git provenance is best-effort — ``"unknown"`` when not a git repo / git fails;
* secrets are redacted from the config hash (INV-20: an artifact never carries
  recoverable sensitive material);
* ``metric_impl_sha256`` hashes the metric source *content* (name-labelled), so it
  is stable across machines regardless of absolute checkout path.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from polynoia.domain.entities import new_ulid
from polynoia.runtime.events import canonical_json
from polynoia.settings import settings

UNKNOWN = "unknown"
_SECRET_HINTS = ("key", "secret", "token", "password", "credential")


def _sha256_bytes(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


def _hash_obj(obj: Any) -> str:
    return _sha256_bytes(canonical_json(obj).encode("utf-8"))


def default_artifact_root() -> Path:
    """Platform-data home for benchmark artifacts (``~/.polynoia/benchmarks``)."""
    return Path(settings.polynoia_home) / "benchmarks"


def git_provenance(repo_root: Path | None = None) -> tuple[str, str]:
    """Best-effort ``(code_commit_sha, dirty_diff_hash)``.

    The dirty fingerprint covers tracked modifications (``git diff HEAD``) plus the
    porcelain status (so untracked files are at least *counted*). Untracked file
    *content* is not hashed here — the metric-impl and dataset SHAs carry the actual
    code/data used. ``("unknown", "unknown")`` when git is unavailable.
    """
    cwd = str(repo_root) if repo_root is not None else None

    def _git(*args: str) -> str | None:
        try:
            r = subprocess.run(
                ["git", *args],
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return r.stdout if r.returncode == 0 else None

    commit = _git("rev-parse", "HEAD")
    if commit is None:
        return UNKNOWN, UNKNOWN
    diff = _git("diff", "HEAD") or ""
    status = _git("status", "--porcelain") or ""
    return commit.strip(), _sha256_bytes((diff + "\n" + status).encode("utf-8"))


def config_sha256() -> str:
    """SHA-256 over the JSON config with secret fields redacted (INV-20)."""
    dump = settings.model_dump(mode="json")
    redacted: dict[str, Any] = {}
    for k, v in dump.items():
        if any(h in k.lower() for h in _SECRET_HINTS):
            redacted[k] = "[redacted]" if v else None
        else:
            redacted[k] = v
    return _hash_obj(redacted)


def metric_impl_sha256(paths: list[Path]) -> str:
    """SHA-256 over the metric implementation source content (name-labelled)."""
    parts = [
        {"path": p.name, "sha256": _sha256_bytes(p.read_bytes() if p.is_file() else b"")}
        for p in sorted(paths, key=lambda x: str(x))
    ]
    return _hash_obj(parts)


@dataclass(frozen=True)
class Provenance:
    code_commit_sha: str
    dirty_diff_hash: str
    container_image_digest: str
    model_provider: str
    model_version: str
    prompt_template_hash: str
    policy_version: str
    event_schema_version: int
    dataset_sha256: str
    config_sha256: str
    random_seed: str
    raw_prediction_sha256: str
    metric_impl_sha256: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "code_commit_sha": self.code_commit_sha,
            "dirty_diff_hash": self.dirty_diff_hash,
            "container_image_digest": self.container_image_digest,
            "model_provider": self.model_provider,
            "model_version": self.model_version,
            "prompt_template_hash": self.prompt_template_hash,
            "policy_version": self.policy_version,
            "event_schema_version": self.event_schema_version,
            "dataset_sha256": self.dataset_sha256,
            "config_sha256": self.config_sha256,
            "random_seed": self.random_seed,
            "raw_prediction_sha256": self.raw_prediction_sha256,
            "metric_impl_sha256": self.metric_impl_sha256,
        }


def _predictions_text(predictions: list[dict[str, Any]]) -> str:
    return "".join(canonical_json(p) + "\n" for p in predictions)


def build_provenance(
    *,
    dataset: Any,
    predictions: list[dict[str, Any]],
    metric_impl_paths: list[Path],
    model_provider: str = "deterministic",
    model_version: str = "offline",
    prompt_template_hash: str = UNKNOWN,
    policy_version: str = "u1",
    event_schema_version: int = 1,
    random_seed: str = "deterministic",
    repo_root: Path | None = None,
) -> Provenance:
    commit, dirty = git_provenance(repo_root)
    return Provenance(
        code_commit_sha=commit,
        dirty_diff_hash=dirty,
        container_image_digest=UNKNOWN,
        model_provider=model_provider,
        model_version=model_version,
        prompt_template_hash=prompt_template_hash,
        policy_version=policy_version,
        event_schema_version=event_schema_version,
        dataset_sha256=_hash_obj(dataset),
        config_sha256=config_sha256(),
        random_seed=random_seed,
        raw_prediction_sha256=_sha256_bytes(_predictions_text(predictions).encode("utf-8")),
        metric_impl_sha256=metric_impl_sha256(metric_impl_paths),
    )


@dataclass(frozen=True)
class Artifact:
    run_id: str
    dir: Path
    manifest_path: Path
    predictions_path: Path
    report_path: Path
    manifest_sha256: str
    predictions_sha256: str
    report_sha256: str


def emit_artifact(
    out_dir: Path | None,
    *,
    suite: str,
    report: dict[str, Any],
    predictions: list[dict[str, Any]],
    metric_impl_paths: list[Path],
    dataset: Any = None,
    run_id: str | None = None,
    repo_root: Path | None = None,
    provenance: Provenance | None = None,
    **prov_kwargs: Any,
) -> Artifact:
    """Build provenance and write the bundle atomically-consistent in one call.

    The raw-prediction SHA in the manifest is computed from the *same* text that is
    written to ``predictions.jsonl``, so the integrity anchor always matches. A
    pre-built ``provenance`` may be supplied to avoid recomputing git/config hashes.
    """
    root = Path(out_dir) if out_dir is not None else default_artifact_root()
    rid = run_id or str(new_ulid())
    d = root / suite / rid
    d.mkdir(parents=True, exist_ok=True)

    prov = provenance or build_provenance(
        dataset=dataset if dataset is not None else predictions,
        predictions=predictions,
        metric_impl_paths=metric_impl_paths,
        repo_root=repo_root,
        **prov_kwargs,
    )

    pred_text = _predictions_text(predictions)
    pred_path = d / "predictions.jsonl"
    pred_path.write_text(pred_text, encoding="utf-8")

    report_text = json.dumps(report, sort_keys=True, indent=2, ensure_ascii=False)
    report_path = d / "report.json"
    report_path.write_text(report_text, encoding="utf-8")

    manifest = {
        "suite": suite,
        "run_id": rid,
        "provenance": prov.as_dict(),
        "predictions_sha256": prov.raw_prediction_sha256,
        "report_sha256": _sha256_bytes(report_text.encode("utf-8")),
    }
    manifest_text = json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=False)
    manifest_path = d / "manifest.json"
    manifest_path.write_text(manifest_text, encoding="utf-8")

    return Artifact(
        run_id=rid,
        dir=d,
        manifest_path=manifest_path,
        predictions_path=pred_path,
        report_path=report_path,
        manifest_sha256=_sha256_bytes(manifest_text.encode("utf-8")),
        predictions_sha256=_sha256_bytes(pred_text.encode("utf-8")),
        report_sha256=_sha256_bytes(report_text.encode("utf-8")),
    )


def verify_artifact(artifact_dir: Path) -> dict[str, bool]:
    """Re-hash the bundle files and check them against the manifest anchors."""
    d = Path(artifact_dir)
    manifest = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    pred_ok = (
        _sha256_bytes((d / "predictions.jsonl").read_bytes())
        == manifest["predictions_sha256"]
    )
    report_ok = (
        _sha256_bytes((d / "report.json").read_bytes()) == manifest["report_sha256"]
    )
    prov_ok = (
        manifest["provenance"]["raw_prediction_sha256"] == manifest["predictions_sha256"]
    )
    return {"predictions": pred_ok, "report": report_ok, "provenance": prov_ok}