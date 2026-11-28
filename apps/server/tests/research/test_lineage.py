"""Scientific-data lineage (ErgalicsStudio P0-1) — pure DAG derivation pins.

Load-bearing: everything derives from one ledger; file→run→file chains make
impact a traversal; failures stay recorded; hashes are SHA-256 (not FNV); the
honest no-backfill coverage label ships with every graph/impact result.
"""

from __future__ import annotations

from polynoia.research.lineage import (
    LINEAGE_LABEL,
    FileRef,
    RunRecord,
    build_lineage,
    export_graphml,
    hash_files,
    impact,
    layers,
    run_record_from_dict,
)

F1 = FileRef("f1", "uploads/data.csv", "sha256:aaa")
F2 = FileRef("f2", "runs/model.pkl", "sha256:bbb")
F3 = FileRef("f3", "analysis/results.csv", "sha256:ccc")
F4 = FileRef("f4", "analysis/fig1.png", "sha256:ddd")

R1 = RunRecord("r1", "experiment", "train", inputs=(F1,), outputs=(F2,), seed="42")
R2 = RunRecord("r2", "analysis", "evaluate", inputs=(F2,), outputs=(F3,))
R3 = RunRecord("r3", "figure", "plot", inputs=(F3,), outputs=(F4,))
LEDGER = [R1, R2, R3]


# ── boundary normalization ────────────────────────────────────────────────────
def test_run_record_from_dict_valid() -> None:
    rec = run_record_from_dict({
        "run_id": "r1", "source": "experiment", "label": "train",
        "inputs": [{"file_id": "f1", "path": "data.csv", "sha256": "sha256:aaa"}],
        "params": {"lr": 0.01}, "metrics": {"acc": 0.9}, "seed": "42",
    })
    assert rec is not None
    assert rec.inputs == (FileRef("f1", "data.csv", "sha256:aaa"),)
    assert rec.params == {"lr": 0.01}


def test_failed_run_is_recorded_not_dropped() -> None:
    rec = run_record_from_dict({
        "run_id": "rx", "source": "experiment", "label": "boom",
        "status": "failed", "error": "diverged",
    })
    assert rec is not None
    assert rec.status == "failed" and rec.error == "diverged"
    graph = build_lineage([rec])
    node = next(n for n in graph.nodes if n.id == "rx")
    assert node.attrs["status"] == "failed"


def test_invalid_payload_returns_none() -> None:
    for bad in (
        {}, [], {"run_id": "r", "source": "experiment"},  # missing label
        {"run_id": "r", "source": "nope", "label": "x"},   # unknown source
        {"run_id": "r", "source": "experiment", "label": "x", "status": "weird"},
    ):
        assert run_record_from_dict(bad) is None


def test_unknown_sha_defaults_to_unknown() -> None:
    rec = run_record_from_dict({
        "run_id": "r", "source": "manual", "label": "x",
        "inputs": [{"file_id": "f", "path": "p"}],
    })
    assert rec is not None
    assert rec.inputs[0].sha256 == "unknown"


# ── hashing ───────────────────────────────────────────────────────────────────
def test_hash_files_is_order_independent_sha256() -> None:
    h1 = hash_files([F1, F2])
    h2 = hash_files([F2, F1])
    assert h1 == h2
    assert h1.startswith("sha256:")
    assert hash_files([F1]) != h1


def test_run_input_output_hashes_are_stable() -> None:
    assert R1.input_hash == hash_files([F1])
    assert R1.output_hash == hash_files([F2])
    assert R1.as_dict()["input_hash"] == R1.input_hash


# ── DAG derivation ────────────────────────────────────────────────────────────
def test_build_lineage_file_run_file_edges() -> None:
    g = build_lineage(LEDGER)
    assert {(e.src, e.dst, e.kind) for e in g.edges} >= {
        ("f1", "r1", "input"), ("r1", "f2", "output"),
        ("f2", "r2", "input"), ("r2", "f3", "output"),
        ("f3", "r3", "input"), ("r3", "f4", "output"),
    }
    kinds = {n.id: n.kind for n in g.nodes}
    assert kinds["f1"] == "file" and kinds["r1"] == "run"


def test_shared_file_is_one_node() -> None:
    other = RunRecord("r4", "analysis", "reuse", inputs=(F2,), outputs=())
    g = build_lineage([*LEDGER, other])
    assert sum(1 for n in g.nodes if n.id == "f2") == 1
    assert set(g.downstream["f2"]) == {"r2", "r4"}


def test_graph_carries_honest_coverage_label() -> None:
    assert build_lineage(LEDGER).as_dict()["label"] == LINEAGE_LABEL


# ── impact traversal ──────────────────────────────────────────────────────────
def test_downstream_impact_walks_the_whole_chain() -> None:
    res = impact(build_lineage(LEDGER), "f1", direction="downstream")
    assert res["found"] is True
    assert set(res["reachable"]) == {"r1", "f2", "r2", "f3", "r3", "f4"}
    assert res["depths"]["f4"] == 6
    assert res["label"] == LINEAGE_LABEL
    assert {(e["src"], e["dst"]) for e in res["edges"]} == {
        ("f1", "r1"), ("r1", "f2"), ("f2", "r2"),
        ("r2", "f3"), ("f3", "r3"), ("r3", "f4"),
    }


def test_upstream_impact_reverses() -> None:
    res = impact(build_lineage(LEDGER), "f4", direction="upstream")
    assert set(res["reachable"]) == {"r3", "f3", "r2", "f2", "r1", "f1"}
    # Edges keep their original src→dst flow even when walked upstream.
    assert {(e["src"], e["dst"]) for e in res["edges"]} == {
        ("f1", "r1"), ("r1", "f2"), ("f2", "r2"),
        ("r2", "f3"), ("f3", "r3"), ("r3", "f4"),
    }


def test_max_depth_truncates_honestly() -> None:
    res = impact(build_lineage(LEDGER), "r1", direction="downstream", max_depth=2)
    assert set(res["reachable"]) == {"f2", "r2"}
    assert res["truncated"] is True


def test_impact_unknown_node_not_found() -> None:
    res = impact(build_lineage(LEDGER), "nope")
    assert res["found"] is False
    assert res["reachable"] == []


# ── layout + export ───────────────────────────────────────────────────────────
def test_layers_longest_path() -> None:
    lay = layers(build_lineage(LEDGER))
    assert lay["f1"] == 0 and lay["r1"] == 1 and lay["f2"] == 2
    assert lay["f4"] == 6


def test_graphml_export_is_escaped_xml() -> None:
    nasty = RunRecord("r<x>", "experiment", 'a & b "q"', inputs=(F1,))
    xml = export_graphml(build_lineage([nasty]))
    assert xml.startswith('<?xml version="1.0"')
    assert "<graphml" in xml and "</graphml>" in xml
    assert "&lt;" in xml and "&amp;" in xml  # label/ids escaped, not raw
    assert 'a & b "q"' not in xml


# ── skill 落点 pin ────────────────────────────────────────────────────────────
def test_experiment_run_skill_calls_record_run() -> None:
    """P0-1 落点: the experiment-run skill must register runs through the
    structured recording endpoint (record_run) instead of runs/ledger.csv, and
    carry the honest boundaries (failures recorded, unhashed refs stay unknown,
    lineage covers only recorded runs — no CSV backfill)."""
    from polynoia import skills

    loaded = skills.read_skill_instructions("experiment-run")
    assert loaded is not None
    body = loaded["instructions"]
    assert "record_run" in body
    assert "scientific_runs" in body
    assert "失败也留档" in body       # failed runs are recorded, not dropped
    assert "unknown" in body          # never fabricate a file hash
    assert "不回填" in body           # honest no-backfill coverage
    assert "永不 gate" in body        # recording never blocks the experiment


def test_data_analyst_skill_records_figure_runs() -> None:
    """P0-1 落点: data-analyst's chart/analysis outputs enter the same ledger so
    'which run, on which data version, produced this chart' is answerable."""
    from polynoia import skills

    loaded = skills.read_skill_instructions("data-analyst")
    assert loaded is not None
    assert "record_run" in loaded["instructions"]