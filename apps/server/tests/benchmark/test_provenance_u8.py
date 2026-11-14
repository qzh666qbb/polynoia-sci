"""U8 Benchmark provenance/artifact tests (§34.3 reproduction checklist)."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

from polynoia.benchmark import provenance as prov
from polynoia.settings import settings


def _sha(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


def _init_repo(path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=path, check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "bench@test.local")
    git("config", "user.name", "Bench")
    (path / "metric.py").write_text("VALUE = 1\n", encoding="utf-8")
    git("add", "metric.py")
    git("commit", "-qm", "init")


# ── git provenance ───────────────────────────────────────────────────


def test_git_provenance_unknown_outside_repo(tmp_path) -> None:
    assert prov.git_provenance(tmp_path) == (prov.UNKNOWN, prov.UNKNOWN)


def test_git_provenance_commit_and_dirty(tmp_path) -> None:
    _init_repo(tmp_path)
    commit, dirty = prov.git_provenance(tmp_path)
    assert len(commit) == 40 and all(c in "0123456789abcdef" for c in commit)
    assert dirty.startswith("sha256:")
    # A tracked modification changes the dirty fingerprint, not the commit.
    (tmp_path / "metric.py").write_text("VALUE = 2\n", encoding="utf-8")
    commit2, dirty2 = prov.git_provenance(tmp_path)
    assert commit2 == commit
    assert dirty2 != dirty


# ── config hash redacts secrets (INV-20) ─────────────────────────────


def test_config_hash_stable_and_secret_agnostic(monkeypatch) -> None:
    monkeypatch.setattr(settings, "openai_api_key", "sk-aaa")
    h1 = prov.config_sha256()
    monkeypatch.setattr(settings, "openai_api_key", "sk-bbb")
    h2 = prov.config_sha256()
    assert h1 == h2  # different secret values must not change the config hash
    assert h1.startswith("sha256:")
    assert prov.config_sha256() == h1  # stable across calls


def test_config_hash_redacts_all_secret_fields(monkeypatch) -> None:
    monkeypatch.setattr(settings, "anthropic_api_key", "sk-ant-secret")
    monkeypatch.setattr(settings, "opencode_api_key", "sk-oc-secret")
    # The redacted dump must never carry the raw secret material.
    dump = settings.model_dump(mode="json")
    redacted = {
        k: ("[redacted]" if v else None)
        if any(h in k.lower() for h in prov._SECRET_HINTS)
        else v
        for k, v in dump.items()
    }
    blob = json.dumps(redacted)
    assert "sk-ant-secret" not in blob
    assert "sk-oc-secret" not in blob


# ── metric implementation hash ───────────────────────────────────────


def test_metric_impl_hash_content_addressed_and_order_free(tmp_path) -> None:
    a = tmp_path / "a.py"
    b = tmp_path / "b.py"
    a.write_text("x = 1\n", encoding="utf-8")
    b.write_text("y = 2\n", encoding="utf-8")
    h = prov.metric_impl_sha256([a, b])
    assert h == prov.metric_impl_sha256([b, a])  # order-independent
    b.write_text("y = 3\n", encoding="utf-8")
    assert prov.metric_impl_sha256([a, b]) != h  # content change → new hash


def test_metric_impl_hash_path_independent(tmp_path) -> None:
    d1 = tmp_path / "one"
    d2 = tmp_path / "two"
    d1.mkdir()
    d2.mkdir()
    (d1 / "m.py").write_text("z = 9\n", encoding="utf-8")
    (d2 / "m.py").write_text("z = 9\n", encoding="utf-8")
    # Same name + content under different absolute paths → identical hash.
    assert prov.metric_impl_sha256([d1 / "m.py"]) == prov.metric_impl_sha256([d2 / "m.py"])


# ── build_provenance ─────────────────────────────────────────────────


def test_build_provenance_full_checklist(tmp_path) -> None:
    metric = tmp_path / "metric.py"
    metric.write_text("M = 1\n", encoding="utf-8")
    result = prov.build_provenance(
        dataset=[{"case": "a"}],
        predictions=[{"case": "a", "ok": True}],
        metric_impl_paths=[metric],
        repo_root=tmp_path,
    )
    d = result.as_dict()
    expected_keys = {
        "code_commit_sha",
        "dirty_diff_hash",
        "container_image_digest",
        "model_provider",
        "model_version",
        "prompt_template_hash",
        "policy_version",
        "event_schema_version",
        "dataset_sha256",
        "config_sha256",
        "random_seed",
        "raw_prediction_sha256",
        "metric_impl_sha256",
    }
    assert set(d) == expected_keys
    assert d["container_image_digest"] == prov.UNKNOWN  # honest: no container runtime
    assert d["random_seed"] == "deterministic"
    assert d["dataset_sha256"].startswith("sha256:")
    assert d["raw_prediction_sha256"].startswith("sha256:")


def test_provenance_dataset_and_prediction_sensitive(tmp_path) -> None:
    metric = tmp_path / "m.py"
    metric.write_text("M = 1\n", encoding="utf-8")
    base = prov.build_provenance(
        dataset=[{"c": 1}], predictions=[{"p": 1}], metric_impl_paths=[metric], repo_root=tmp_path
    )
    other_ds = prov.build_provenance(
        dataset=[{"c": 2}], predictions=[{"p": 1}], metric_impl_paths=[metric], repo_root=tmp_path
    )
    other_pred = prov.build_provenance(
        dataset=[{"c": 1}], predictions=[{"p": 2}], metric_impl_paths=[metric], repo_root=tmp_path
    )
    assert base.dataset_sha256 != other_ds.dataset_sha256
    assert base.raw_prediction_sha256 != other_pred.raw_prediction_sha256


# ── emit + verify artifact ───────────────────────────────────────────


def test_emit_artifact_writes_bundle_and_verifies(tmp_path) -> None:
    metric = tmp_path / "m.py"
    metric.write_text("M = 1\n", encoding="utf-8")
    preds = [{"case": "a", "ok": True}, {"case": "b", "ok": False}]
    art = prov.emit_artifact(
        tmp_path / "out",
        suite="gatemem",
        report={"metrics": {"MGS": 1.0}},
        predictions=preds,
        metric_impl_paths=[metric],
        dataset=[{"case": "a"}, {"case": "b"}],
        run_id="run-fixed",
        repo_root=tmp_path,
    )
    assert art.dir == tmp_path / "out" / "gatemem" / "run-fixed"
    assert art.manifest_path.is_file()
    assert art.predictions_path.is_file()
    assert art.report_path.is_file()
    # predictions.jsonl is canonical, one object per line.
    lines = art.predictions_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0]) == preds[0]
    # The manifest anchor matches the actual file bytes.
    assert art.predictions_sha256 == _sha(art.predictions_path.read_bytes())
    assert art.report_sha256 == _sha(art.report_path.read_bytes())
    manifest = json.loads(art.manifest_path.read_text(encoding="utf-8"))
    assert manifest["provenance"]["raw_prediction_sha256"] == art.predictions_sha256
    assert prov.verify_artifact(art.dir) == {
        "predictions": True,
        "report": True,
        "provenance": True,
    }


def test_verify_detects_tampered_predictions(tmp_path) -> None:
    metric = tmp_path / "m.py"
    metric.write_text("M = 1\n", encoding="utf-8")
    art = prov.emit_artifact(
        tmp_path / "out",
        suite="s",
        report={"m": 1},
        predictions=[{"a": 1}],
        metric_impl_paths=[metric],
        run_id="r",
        repo_root=tmp_path,
    )
    art.predictions_path.write_text('{"a":2}\n', encoding="utf-8")
    verdict = prov.verify_artifact(art.dir)
    assert verdict["predictions"] is False
    assert verdict["report"] is True


def test_verify_detects_tampered_report(tmp_path) -> None:
    metric = tmp_path / "m.py"
    metric.write_text("M = 1\n", encoding="utf-8")
    art = prov.emit_artifact(
        tmp_path / "out",
        suite="s",
        report={"m": 1},
        predictions=[{"a": 1}],
        metric_impl_paths=[metric],
        run_id="r",
        repo_root=tmp_path,
    )
    art.report_path.write_text('{"m":999}', encoding="utf-8")
    assert prov.verify_artifact(art.dir)["report"] is False


def test_emit_artifact_default_run_id_unique(tmp_path) -> None:
    metric = tmp_path / "m.py"
    metric.write_text("M = 1\n", encoding="utf-8")
    a = prov.emit_artifact(
        tmp_path, suite="s", report={}, predictions=[], metric_impl_paths=[metric], repo_root=tmp_path
    )
    b = prov.emit_artifact(
        tmp_path, suite="s", report={}, predictions=[], metric_impl_paths=[metric], repo_root=tmp_path
    )
    assert a.run_id != b.run_id


def test_default_artifact_root_under_home() -> None:
    root = prov.default_artifact_root()
    assert root == Path(settings.polynoia_home) / "benchmarks"