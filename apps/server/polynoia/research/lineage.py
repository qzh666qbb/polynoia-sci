"""Scientific-data lineage — the experiment ledger as a queryable file→run→file DAG.

Pattern borrowed from ErgalicsStudio's RunRecord / buildLineage / impact (MIT) —
REWRITTEN for Python, not copied. Everything derives from ONE ledger: a run
consumes input files and produces output files, so "which experiment, on which
data version, produced this figure" becomes a graph traversal instead of a prose
promise in a CSV.

Pure module: zero SQLAlchemy / zero I/O. Reuses the platform's existing
canonical-JSON SHA-256 (``runtime.events`` is deliberately storage-free) rather
than Ergalics's FNV-1a (a browser performance choice the server does not need).

Honest boundaries:
* Lineage covers ONLY recorded runs. Historical CSV ledgers from skills that
  never called the recording endpoint are NOT backfilled (``LINEAGE_LABEL``).
* A failed run is recorded too (``status="failed"`` + error) — failures are part
  of the audit trail, not silently dropped.
* ``FileRef.sha256`` is ``"unknown"`` when content was not hashed; the input/output
  hash then fingerprints the file SET identity, not verified content (labelled).
* ``layers`` is a simple longest-path layered layout, NOT full Sugiyama
  crossing-minimization — the web view owns final drawing.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from polynoia.runtime.events import canonical_json, payload_hash

SOURCE_KINDS = frozenset({"experiment", "analysis", "figure", "etl", "import", "manual"})
RUN_STATUSES = frozenset({"ok", "failed", "killed", "superseded"})
LINEAGE_LABEL = "血缘只覆盖已记录运行,未接技能的历史 CSV 不回填"
UNKNOWN = "unknown"


@dataclass(frozen=True)
class FileRef:
    file_id: str
    path: str
    sha256: str = UNKNOWN

    def as_dict(self) -> dict[str, Any]:
        return {"file_id": self.file_id, "path": self.path, "sha256": self.sha256}


def hash_files(refs: Iterable[FileRef]) -> str:
    """SHA-256 over the canonical, order-independent file-set identity."""
    canon = sorted(
        ({"file_id": r.file_id, "path": r.path, "sha256": r.sha256} for r in refs),
        key=lambda d: canonical_json(d),
    )
    return payload_hash({"files": canon})


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    source: str
    label: str
    status: str = "ok"
    inputs: tuple[FileRef, ...] = ()
    outputs: tuple[FileRef, ...] = ()
    params: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    seed: str | None = None
    error: str | None = None
    created_at: str = ""
    parent_run: str | None = None
    code_commit: str | None = None
    note: str | None = None

    @property
    def input_hash(self) -> str:
        return hash_files(self.inputs)

    @property
    def output_hash(self) -> str:
        return hash_files(self.outputs)

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "source": self.source,
            "label": self.label,
            "status": self.status,
            "inputs": [f.as_dict() for f in self.inputs],
            "outputs": [f.as_dict() for f in self.outputs],
            "params": dict(self.params),
            "metrics": dict(self.metrics),
            "seed": self.seed,
            "error": self.error,
            "created_at": self.created_at,
            "parent_run": self.parent_run,
            "code_commit": self.code_commit,
            "note": self.note,
            "input_hash": self.input_hash,
            "output_hash": self.output_hash,
        }


def _file_refs(raw: Any) -> tuple[FileRef, ...]:
    if not isinstance(raw, list):
        return ()
    out: list[FileRef] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        fid, path = item.get("file_id"), item.get("path")
        if isinstance(fid, str) and fid.strip() and isinstance(path, str):
            sha = item.get("sha256")
            out.append(FileRef(fid, path, sha if isinstance(sha, str) and sha else UNKNOWN))
    return tuple(out)


def run_record_from_dict(obj: Any) -> RunRecord | None:
    """Normalize a recording-endpoint payload into a RunRecord, or None if invalid.

    Structured validation at the boundary (the anti-garbage piece): run_id /
    source / label are required, source and status must be known kinds. A failed
    run is accepted (status="failed" + error) — failures stay in the ledger.
    Invalid input returns None so the caller records an error, never a coerced run.
    """
    if not isinstance(obj, dict):
        return None
    run_id, source, label = obj.get("run_id"), obj.get("source"), obj.get("label")
    if not isinstance(run_id, str) or not run_id.strip():
        return None
    if not isinstance(source, str) or source not in SOURCE_KINDS:
        return None
    if not isinstance(label, str) or not label.strip():
        return None
    status = obj.get("status", "ok")
    if status not in RUN_STATUSES:
        return None
    params = obj.get("params")
    metrics = obj.get("metrics")
    seed = obj.get("seed")
    error = obj.get("error")
    created_at = obj.get("created_at")
    parent_run = obj.get("parent_run")
    code_commit = obj.get("code_commit")
    note = obj.get("note")
    return RunRecord(
        run_id=run_id.strip(),
        source=source,
        label=label.strip(),
        status=status,
        inputs=_file_refs(obj.get("inputs")),
        outputs=_file_refs(obj.get("outputs")),
        params=dict(params) if isinstance(params, dict) else {},
        metrics=dict(metrics) if isinstance(metrics, dict) else {},
        seed=seed if isinstance(seed, str) else None,
        error=error if isinstance(error, str) else None,
        created_at=created_at if isinstance(created_at, str) else "",
        parent_run=parent_run if isinstance(parent_run, str) else None,
        code_commit=code_commit if isinstance(code_commit, str) else None,
        note=note if isinstance(note, str) else None,
    )


# ── The file→run→file DAG ─────────────────────────────────────────────────────
@dataclass(frozen=True)
class Node:
    id: str
    kind: str  # "file" | "run"
    label: str
    attrs: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "label": self.label, "attrs": dict(self.attrs)}


@dataclass(frozen=True)
class Edge:
    src: str
    dst: str
    kind: str  # "input" (file→run) | "output" (run→file)

    def as_dict(self) -> dict[str, Any]:
        return {"src": self.src, "dst": self.dst, "kind": self.kind}


@dataclass(frozen=True)
class LineageGraph:
    nodes: tuple[Node, ...]
    edges: tuple[Edge, ...]
    downstream: dict[str, tuple[str, ...]]
    upstream: dict[str, tuple[str, ...]]

    def as_dict(self) -> dict[str, Any]:
        return {
            "nodes": [n.as_dict() for n in self.nodes],
            "edges": [e.as_dict() for e in self.edges],
            "label": LINEAGE_LABEL,
        }


def build_lineage(runs: Iterable[RunRecord]) -> LineageGraph:
    """Derive the bipartite file→run→file DAG from the single ledger.

    A file produced by run A and consumed by run B yields A→file→B, so upstream /
    downstream impact is a traversal. Nodes de-dup by id (first seen wins, in run
    order) so a shared file is one node regardless of how many runs touch it.
    """
    nodes: dict[str, Node] = {}
    edges: list[Edge] = []
    down: dict[str, list[str]] = {}
    up: dict[str, list[str]] = {}

    def _add_node(node: Node) -> None:
        nodes.setdefault(node.id, node)
        down.setdefault(node.id, [])
        up.setdefault(node.id, [])

    def _add_edge(src: str, dst: str, kind: str) -> None:
        edges.append(Edge(src, dst, kind))
        down[src].append(dst)
        up[dst].append(src)

    for run in runs:
        _add_node(Node(run.run_id, "run", run.label, {
            "source": run.source,
            "status": run.status,
            "seed": run.seed,
            "error": run.error,
            "metrics": dict(run.metrics),
            "created_at": run.created_at,
            "parent_run": run.parent_run,
            "code_commit": run.code_commit,
        }))
        for f in run.inputs:
            _add_node(Node(f.file_id, "file", f.path, {"path": f.path, "sha256": f.sha256}))
            _add_edge(f.file_id, run.run_id, "input")
        for f in run.outputs:
            _add_node(Node(f.file_id, "file", f.path, {"path": f.path, "sha256": f.sha256}))
            _add_edge(run.run_id, f.file_id, "output")

    return LineageGraph(
        tuple(nodes.values()),
        tuple(edges),
        {k: tuple(v) for k, v in down.items()},
        {k: tuple(v) for k, v in up.items()},
    )


def impact(
    graph: LineageGraph,
    node_id: str,
    *,
    direction: str = "downstream",
    max_depth: int | None = None,
) -> dict[str, Any]:
    """BFS upstream/downstream impact from a node. ``direction`` picks the
    adjacency; ``max_depth`` optionally bounds the walk (``truncated`` flags a
    cut). Only recorded runs are reachable — the honest-coverage label ships."""
    adj = graph.downstream if direction == "downstream" else graph.upstream
    if node_id not in adj:
        return {
            "root": node_id, "direction": direction, "found": False,
            "reachable": [], "edges": [], "depths": {}, "truncated": False,
            "label": LINEAGE_LABEL,
        }
    depths: dict[str, int] = {node_id: 0}
    order: deque[str] = deque([node_id])
    reached_edges: list[Edge] = []
    truncated = False
    edge_index = {(e.src, e.dst): e for e in graph.edges}
    while order:
        cur = order.popleft()
        d = depths[cur]
        for nxt in adj.get(cur, ()):
            if max_depth is not None and d + 1 > max_depth:
                truncated = True
                continue
            if nxt not in depths:
                depths[nxt] = d + 1
                order.append(nxt)
                # Upstream BFS walks edges against their src→dst flow, so the
                # (cur, nxt) pair is reversed there; try both orientations.
                e = edge_index.get((cur, nxt)) or edge_index.get((nxt, cur))
                if e is not None:
                    reached_edges.append(e)
    reachable = [n for n in depths if n != node_id]
    return {
        "root": node_id,
        "direction": direction,
        "found": True,
        "reachable": reachable,
        "edges": [e.as_dict() for e in reached_edges],
        "depths": depths,
        "truncated": truncated,
        "label": LINEAGE_LABEL,
    }


def layers(graph: LineageGraph) -> dict[str, int]:
    """Simple longest-path layering (Kahn topological order). A node sits one
    layer past its deepest predecessor. NOT full Sugiyama — cycles (which a clean
    ledger should not have) are broken defensively so layout never hangs."""
    indeg = {n.id: len(graph.upstream.get(n.id, ())) for n in graph.nodes}
    layer = {n.id: 0 for n in graph.nodes}
    ready = deque(sorted(nid for nid, d in indeg.items() if d == 0))
    seen = 0
    while ready:
        cur = ready.popleft()
        seen += 1
        for nxt in graph.downstream.get(cur, ()):
            layer[nxt] = max(layer[nxt], layer[cur] + 1)
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                ready.append(nxt)
    if seen < len(graph.nodes):  # cycle fallback: layer the remainder by BFS
        for nid in sorted(n for n, d in indeg.items() if d > 0):
            preds = graph.upstream.get(nid, ())
            layer[nid] = max((layer.get(p, 0) for p in preds), default=0) + 1
    return layer


def export_graphml(graph: LineageGraph) -> str:
    """GraphML XML export (escaped). Nodes carry kind/label; edges carry kind."""
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<graphml xmlns="http://graphml.graphdrawing.org/xmlns">',
        '  <key id="kind" for="node" attr.name="kind" attr.type="string"/>',
        '  <key id="label" for="node" attr.name="label" attr.type="string"/>',
        '  <key id="ekind" for="edge" attr.name="kind" attr.type="string"/>',
        '  <graph id="lineage" edgedefault="directed">',
    ]
    for n in graph.nodes:
        lines.append(f'    <node id={quoteattr(n.id)}>')
        lines.append(f'      <data key="kind">{escape(n.kind)}</data>')
        lines.append(f'      <data key="label">{escape(n.label)}</data>')
        lines.append("    </node>")
    for i, e in enumerate(graph.edges):
        lines.append(f'    <edge id="e{i}" source={quoteattr(e.src)} target={quoteattr(e.dst)}>')
        lines.append(f'      <data key="ekind">{escape(e.kind)}</data>')
        lines.append("    </edge>")
    lines += ["  </graph>", "</graphml>"]
    return "\n".join(lines)