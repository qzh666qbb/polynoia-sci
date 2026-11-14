"""BenchStore-style task catalog: discovery / validation / zh replacement /
recommendation filters / sha256 verification."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from polynoia.research.bench_catalog import (
    default_catalog_dirs,
    load_catalog,
    parse_time_band,
    recommend,
    resource_fit,
    verify_sha256,
)


def _write(directory: Path, name: str, text: str) -> Path:
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_minimal_entry_id_derives_from_stem(tmp_path):
    _write(tmp_path, "my.bench.yaml", "name: My Bench\n")
    cat = load_catalog([tmp_path])
    assert cat["invalid"] == []
    assert [e["id"] for e in cat["entries"]] == ["my.bench"]
    assert cat["entries"][0]["schema_version"] == 1


@pytest.mark.parametrize(
    "text,needle",
    [
        ("- a\n- b\n", "根必须是对象"),
        ("just a string\n", "根必须是对象"),
        ("one_line: no name\n", "name"),
        ("name: X\ncapability_tags: oops\n", "capability_tags"),
        ("name: X\nresources:\n  minimum: 5\n", "resources.minimum"),
        ("name: X\npaper: nope\n", "paper"),
        ("name: X\nenvironment:\n  notes: hi\n", "environment.notes"),
        ("name: X\nlaunch_profiles:\n  - 3\n", "launch_profiles"),
        ("name: X\nid: 'bad id!'\n", "非法字符"),
    ],
)
def test_invalid_entries_are_reported_not_loaded(tmp_path, text, needle):
    _write(tmp_path, "bad.yaml", text)
    cat = load_catalog([tmp_path])
    assert cat["entries"] == []
    assert len(cat["invalid"]) == 1
    assert needle in cat["invalid"][0]["error"]


def test_broken_yaml_is_reported(tmp_path):
    _write(tmp_path, "broken.yaml", "name: [unclosed\n")
    cat = load_catalog([tmp_path])
    assert cat["entries"] == []
    assert "YAML 解析失败" in cat["invalid"][0]["error"]


def test_duplicate_ids_mark_later_file_invalid(tmp_path):
    _write(tmp_path, "a.yaml", "name: A\nid: dup\n")
    _write(tmp_path, "b.yaml", "name: B\nid: dup\n")
    cat = load_catalog([tmp_path])
    assert [e["name"] for e in cat["entries"]] == ["A"]
    assert len(cat["invalid"]) == 1
    assert "重复" in cat["invalid"][0]["error"]


def test_zh_variant_fully_replaces_not_merges(tmp_path):
    _write(
        tmp_path,
        "t.yaml",
        "name: English\ndifficulty: easy\none_line: en line\n",
    )
    # The zh file only carries name — every other field must REALLY be gone
    # (full-replacement semantics, not a merge).
    _write(tmp_path, "t.zh.yaml", "name: 中文\n")
    zh = load_catalog([tmp_path], locale="zh")
    assert len(zh["entries"]) == 1
    entry = zh["entries"][0]
    assert entry["name"] == "中文"
    assert "difficulty" not in entry
    assert "one_line" not in entry
    en = load_catalog([tmp_path], locale="en")
    assert en["entries"][0]["name"] == "English"
    assert en["entries"][0]["difficulty"] == "easy"


def test_recursive_scan_and_missing_dir(tmp_path):
    _write(tmp_path, "sub/deep/nested.bench.yaml", "name: Nested\n")
    cat = load_catalog([tmp_path, tmp_path / "does-not-exist"])
    assert [e["id"] for e in cat["entries"]] == ["nested.bench"]


@pytest.mark.parametrize(
    "band,expected",
    [
        ("30m", (30, 30)),
        ("2h", (120, 120)),
        ("3d", (4320, 4320)),
        ("30-60m", (30, 60)),
        ("1-2h", (60, 120)),
        ("6h+", (360, None)),
        ("1d+", (1440, None)),
        (" 2h ", (120, 120)),
        ("about a day", None),
        ("2-1h", None),
        ("", None),
        (None, None),
        (5, None),
    ],
)
def test_parse_time_band(band, expected):
    assert parse_time_band(band) == expected


def _entry(entry_id: str, **kw) -> dict:
    return {"id": entry_id, "name": entry_id, **kw}


SPECS = {"cpu_cores": 4, "ram_gb": 8, "gpu_count": 0}


def test_risky_entries_never_recommended():
    entries = [
        _entry("clean", time_band="1h"),
        _entry("flagged", risk_flags=["license"]),
        _entry("noted", risk_notes=["flaky on mac"]),
    ]
    rec = recommend(entries, specs=SPECS)
    assert [r["id"] for r in rec["results"]] == ["clean"]
    assert rec["excluded_risky"] == 2


def test_time_and_difficulty_filters():
    entries = [
        _entry("quick", time_band="30m", difficulty="easy"),
        _entry("long", time_band="2-4d", difficulty="easy"),
        _entry("unknown-time", difficulty="easy"),
        _entry("hard-one", time_band="1h", difficulty="expert"),
    ]
    rec = recommend(entries, max_minutes=120, specs=SPECS)
    ids = [r["id"] for r in rec["results"]]
    assert "quick" in ids and "unknown-time" in ids
    assert "long" not in ids  # 下界 2d 超预算
    rec2 = recommend(entries, difficulty="expert", specs=SPECS)
    assert [r["id"] for r in rec2["results"]] == ["hard-one"]


def test_resource_fit_blocks_gpu_and_ram_shortfalls():
    gpu_entry = _entry("gpu", resources={"minimum": {"gpu_count": 1}})
    ram_entry = _entry("ram", resources={"minimum": {"ram_gb": 64}})
    ok_entry = _entry("ok", resources={"minimum": {"cpu_cores": 2, "ram_gb": 4}})
    bare = _entry("bare")
    fits, shortfalls = resource_fit(gpu_entry, SPECS)
    assert not fits and any("gpu_count" in s for s in shortfalls)
    rec = recommend([gpu_entry, ram_entry, ok_entry, bare], specs=SPECS)
    assert [r["id"] for r in rec["results"]] == ["bare", "ok"] or [
        r["id"] for r in rec["results"]
    ] == ["ok", "bare"]
    # 显式声明有卡 → GPU 条目可推荐
    rec_gpu = recommend([gpu_entry], specs={**SPECS, "gpu_count": 1})
    assert [r["id"] for r in rec_gpu["results"]] == ["gpu"]


def test_query_matches_name_description_tags():
    entries = [
        _entry("a", one_line="text classification benchmark", capability_tags=["nlp"]),
        _entry("b", one_line="image segmentation"),
    ]
    assert [r["id"] for r in recommend(entries, query="TEXT", specs=SPECS)["results"]] == ["a"]
    assert [r["id"] for r in recommend(entries, query="nlp", specs=SPECS)["results"]] == ["a"]
    assert recommend(entries, query="nonexistent", specs=SPECS)["results"] == []


def test_ranking_prefers_runnable_turnkey_and_in_budget():
    entries = [
        _entry("partial", time_band="1h", snapshot_status="partial", support_level="turnkey"),
        _entry("over", time_band="1-5h", snapshot_status="runnable", support_level="turnkey"),
        _entry("best", time_band="1h", snapshot_status="runnable", support_level="turnkey"),
        _entry("advanced", time_band="1h", snapshot_status="runnable", support_level="advanced"),
    ]
    rec = recommend(entries, max_minutes=120, specs=SPECS)
    assert [r["id"] for r in rec["results"]] == ["best", "advanced", "over", "partial"]


def test_verify_sha256(tmp_path):
    payload = b"benchmark bundle bytes"
    path = tmp_path / "bundle.zip"
    path.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    assert verify_sha256(path, digest)["verified"] is True
    assert verify_sha256(path, digest.upper())["verified"] is True
    bad = verify_sha256(path, "0" * 64)
    assert bad["verified"] is False and bad["sha256"] == digest
    none = verify_sha256(path, "")
    assert none["verified"] is False and none["reason"] == "no_expectation"


def test_seed_catalog_loads_clean_and_localized():
    seed_dir = default_catalog_dirs()[0]
    cat = load_catalog([seed_dir], locale="zh")
    assert cat["invalid"] == []
    ids = {e["id"] for e in cat["entries"]}
    assert ids == {"tabular.iris", "tabular.wine", "text.20newsgroups"}
    by_id = {e["id"]: e for e in cat["entries"]}
    assert by_id["tabular.iris"]["name"] == "UCI 鸢尾花分类"
    en = load_catalog([seed_dir], locale="en")
    assert {e["id"]: e["name"] for e in en["entries"]}["tabular.iris"] == "UCI Iris Classification"
    # Seeds all target CPU-only competition machines: recommendable with no GPU.
    rec = recommend(cat["entries"], specs={"cpu_cores": 4, "ram_gb": 16, "gpu_count": 0})
    assert rec["total_matched"] == 3