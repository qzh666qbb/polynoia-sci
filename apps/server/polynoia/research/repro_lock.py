"""Reproduction lock — generalize benchmark provenance to every experiment run.

Pattern borrowed from ErgalicsStudio's ``repro/lock.ts`` v2 (MIT) — REWRITTEN for
Python, not copied. A lock freezes the INPUTS + CONTRACT of a recorded run so a
later rerun can be checked for drift and tolerance-compared. This extends
``benchmark/provenance.py``'s canonical-JSON SHA-256 + honest-boundary discipline
from benchmark-only to the whole experiment ledger (``research/lineage.py``
RunRecord): "lock → deliver → check drift → one-click rerun" becomes a closed loop.

Six drift categories, four states each::

    data | code | params | seed | versions | dependency
    changed | missing | added | incompatible

Pure module: zero SQLAlchemy / zero I/O (hashing + base64 only). The environment
snapshot (dependency versions, skill hashes, model version) is gathered by the
caller and passed in, so this stays directly testable.

Honest boundaries (never faked):
* Reproduction is "same-input rerun + metric tolerance compare", NOT bit-level
  replay (``REPRO_LABEL``). The server never re-executes the experiment — the
  agent does that on the host; ``reproduce_with_lock`` only compares an
  already-recorded fresh run's metrics against the locked contract.
* ``container_image_digest`` stays ``"unknown"`` — there is no container runtime.
* LLM output is non-deterministic: a lock freezes inputs + contract only. Metrics
  flagged non-deterministic are reported with a relaxed tolerance but EXCLUDED
  from the reproduced verdict; deterministic metrics use the tight CPU tolerance.
* Version skew (``versions`` category) is warn-only — a different model/policy
  version does not by itself break reproducibility of deterministic compute.
* ``relative_metric_error = |a-b| / max(1, |b|)``; CPU tol 1e-9, GPU auto-relax
  1e-6.
* The single-file HTML export embeds the lock (base64 of canonical JSON) + a page
  validator, NEVER the raw input dataset — only hashes/params/metric contract.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from polynoia.research.lineage import UNKNOWN, RunRecord
from polynoia.runtime.events import canonical_json, payload_hash

LOCK_VERSION = 2
REPRO_LABEL = "复现=同输入重跑+指标容差比对,非位级回放;容器 digest 标 unknown"
LLM_LABEL = "LLM 指标非确定性,只锁输入与契约,容差放宽且不计入复现判定"

DRIFT_CATEGORIES = ("data", "code", "params", "seed", "versions", "dependency")
DRIFT_STATES = ("changed", "missing", "added", "incompatible")
_DICT_CATEGORIES = ("data", "code", "params", "versions", "dependency")

CPU_TOLERANCE = 1e-9
GPU_TOLERANCE = 1e-6
LLM_TOLERANCE = 0.1  # generous reporting tolerance for non-deterministic metrics
TOLERANCE_MODES = ("cpu", "gpu")


def relative_metric_error(a: float, b: float) -> float:
    """``|a-b| / max(1, |b|)`` — the dual-tolerance relative error (Ergalics口径).

    The ``max(1, |b|)`` floor keeps near-zero references from exploding the ratio
    (an absolute-error regime for small magnitudes), matching the borrowed contract.
    """
    return abs(a - b) / max(1.0, abs(b))


def _major(version: Any) -> int | None:
    """Leading integer major of a version-ish string ("1.26.4" → 1), else None."""
    if not isinstance(version, str):
        return None
    head = version.strip().lstrip("vV").split(".", 1)[0]
    digits = ""
    for ch in head:
        if ch.isdigit():
            digits += ch
        else:
            break
    return int(digits) if digits else None


def _incompatible(locked: Any, current: Any, category: str) -> bool:
    """Whether two present-but-different values are structurally incompatible.

    versions/dependency: a differing semver major (API break). Other categories: a
    container/scalar type flip (dict↔scalar, str↔number) — not a mere value edit.
    """
    if category in ("versions", "dependency"):
        lm, cm = _major(locked), _major(current)
        if lm is not None and cm is not None:
            return lm != cm
        return False
    l_complex = isinstance(locked, (dict, list))
    c_complex = isinstance(current, (dict, list))
    if l_complex != c_complex:
        return True
    l_num = isinstance(locked, (int, float)) and not isinstance(locked, bool)
    c_num = isinstance(current, (int, float)) and not isinstance(current, bool)
    if l_num != c_num:
        return True
    return isinstance(locked, str) != isinstance(current, str)


def _severity(category: str, state: str) -> str:
    """error | warning | info. Version skew is warn-only; dependency is env skew
    (warning); an added key never removes a locked input (warning/info); a changed
    /missing/incompatible data/code/params/seed breaks reproduction (error)."""
    if category == "versions":
        return "warning"
    if state == "added":
        return "info" if category == "dependency" else "warning"
    if category == "dependency":
        return "warning"
    return "error"


def _diff_dict(category: str, locked: Mapping[str, Any], current: Mapping[str, Any]) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for k in sorted(set(locked) | set(current)):
        if k in locked and k in current:
            lv, cv = locked[k], current[k]
            if lv == cv:
                continue
            state = "incompatible" if _incompatible(lv, cv, category) else "changed"
        elif k in locked:
            lv, cv, state = locked[k], None, "missing"
        else:
            lv, cv, state = None, current[k], "added"
        findings.append({
            "category": category, "state": state, "key": k,
            "locked": lv, "current": cv, "severity": _severity(category, state),
        })
    return findings


def _diff_seed(locked: Any, current: Any) -> list[dict[str, Any]]:
    if locked == current:
        return []
    if locked is not None and current is not None:
        state = "incompatible" if _incompatible(locked, current, "seed") else "changed"
    elif locked is not None:
        state = "missing"
    else:
        state = "added"
    return [{
        "category": "seed", "state": state, "key": "seed",
        "locked": locked, "current": current, "severity": _severity("seed", state),
    }]


def _extract_categories(
    record: RunRecord,
    *,
    code_commit: str | None,
    prompt_hash: str,
    skill_hashes: Mapping[str, str],
    model_provider: str,
    model_version: str,
    policy_version: str,
    event_schema_version: int,
    dependency_versions: Mapping[str, str],
) -> dict[str, Any]:
    """The six drift anchors derived from a run + its environment snapshot."""
    code: dict[str, str] = {
        "commit": code_commit or record.code_commit or UNKNOWN,
        "prompt": prompt_hash or UNKNOWN,
    }
    for sid, sh in sorted(skill_hashes.items()):
        code[f"skill:{sid}"] = sh
    return {
        "data": {f.file_id: f.sha256 for f in record.inputs},
        "code": code,
        "params": dict(record.params),
        "seed": record.seed,
        "versions": {
            "provider": model_provider,
            "model": model_version,
            "policy": policy_version,
            "event_schema": str(event_schema_version),
        },
        "dependency": dict(dependency_versions),
    }


@dataclass(frozen=True)
class ReproLock:
    run_id: str
    scope_id: str
    label: str
    source: str
    data: dict[str, str] = field(default_factory=dict)
    code: dict[str, str] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)
    seed: str | None = None
    versions: dict[str, str] = field(default_factory=dict)
    dependency: dict[str, str] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    metric_flags: dict[str, bool] = field(default_factory=dict)
    tolerance_mode: str = "cpu"
    container_digest: str = UNKNOWN
    created_at: str = ""
    lock_version: int = LOCK_VERSION

    def as_dict(self) -> dict[str, Any]:
        """Core lock fields (the integrity anchor hashes THIS, without lock_hash)."""
        return {
            "lock_version": self.lock_version,
            "run_id": self.run_id,
            "scope_id": self.scope_id,
            "label": self.label,
            "source": self.source,
            "data": dict(self.data),
            "code": dict(self.code),
            "params": dict(self.params),
            "seed": self.seed,
            "versions": dict(self.versions),
            "dependency": dict(self.dependency),
            "metrics": dict(self.metrics),
            "metric_flags": dict(self.metric_flags),
            "tolerance_mode": self.tolerance_mode,
            "container_digest": self.container_digest,
            "created_at": self.created_at,
        }

    @property
    def lock_hash(self) -> str:
        return payload_hash(self.as_dict())

    def to_export_dict(self) -> dict[str, Any]:
        return {**self.as_dict(), "lock_hash": self.lock_hash, "label_note": REPRO_LABEL}

    def categories(self) -> dict[str, Any]:
        return {
            "data": dict(self.data), "code": dict(self.code),
            "params": dict(self.params), "seed": self.seed,
            "versions": dict(self.versions), "dependency": dict(self.dependency),
        }


def build_lock(
    record: RunRecord,
    *,
    scope_id: str,
    code_commit: str | None = None,
    prompt_hash: str = UNKNOWN,
    skill_hashes: Mapping[str, str] | None = None,
    model_provider: str = "deterministic",
    model_version: str = "offline",
    policy_version: str = "u1",
    event_schema_version: int = 1,
    dependency_versions: Mapping[str, str] | None = None,
    llm_metrics: Iterable[str] = (),
    tolerance_mode: str = "cpu",
    created_at: str = "",
) -> ReproLock:
    """Freeze a recorded run's inputs + contract into a v2 lock.

    ``llm_metrics`` marks non-deterministic metric keys (excluded from the hard
    reproduced verdict). ``tolerance_mode`` picks CPU (1e-9) or GPU (1e-6). The
    container digest is always ``unknown`` — no container runtime exists here.
    """
    cats = _extract_categories(
        record,
        code_commit=code_commit, prompt_hash=prompt_hash,
        skill_hashes=skill_hashes or {}, model_provider=model_provider,
        model_version=model_version, policy_version=policy_version,
        event_schema_version=event_schema_version,
        dependency_versions=dependency_versions or {},
    )
    mode = tolerance_mode if tolerance_mode in TOLERANCE_MODES else "cpu"
    return ReproLock(
        run_id=record.run_id, scope_id=scope_id, label=record.label, source=record.source,
        data=cats["data"], code=cats["code"], params=cats["params"], seed=cats["seed"],
        versions=cats["versions"], dependency=cats["dependency"],
        metrics=dict(record.metrics),
        metric_flags={k: True for k in llm_metrics},
        tolerance_mode=mode, container_digest=UNKNOWN, created_at=created_at,
    )


def current_snapshot(
    record: RunRecord,
    *,
    code_commit: str | None = None,
    prompt_hash: str = UNKNOWN,
    skill_hashes: Mapping[str, str] | None = None,
    model_provider: str = "deterministic",
    model_version: str = "offline",
    policy_version: str = "u1",
    event_schema_version: int = 1,
    dependency_versions: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Re-derive the six drift anchors from a fresh run + current environment, to
    verify against a lock. Same extraction as ``build_lock`` (no contract)."""
    return _extract_categories(
        record,
        code_commit=code_commit, prompt_hash=prompt_hash,
        skill_hashes=skill_hashes or {}, model_provider=model_provider,
        model_version=model_version, policy_version=policy_version,
        event_schema_version=event_schema_version,
        dependency_versions=dependency_versions or {},
    )


def _str_dict(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v) for k, v in raw.items() if isinstance(v, (str, int, float))}


def lock_from_dict(obj: Any) -> ReproLock | None:
    """Normalize an imported lock payload, or None if invalid (boundary validation).

    run_id/scope_id/label/source are required; tolerance_mode must be known. The
    container digest is forced to ``unknown`` on import too — an imported lock
    cannot claim a container digest this runtime never produced.
    """
    if not isinstance(obj, dict):
        return None
    run_id, scope_id = obj.get("run_id"), obj.get("scope_id")
    label, source = obj.get("label"), obj.get("source")
    if not isinstance(run_id, str) or not run_id.strip():
        return None
    if not isinstance(scope_id, str) or not scope_id.strip():
        return None
    if not isinstance(label, str) or not label.strip():
        return None
    if not isinstance(source, str) or not source.strip():
        return None
    mode = obj.get("tolerance_mode", "cpu")
    if mode not in TOLERANCE_MODES:
        return None
    params = obj.get("params")
    metrics = obj.get("metrics")
    flags = obj.get("metric_flags")
    seed = obj.get("seed")
    created_at = obj.get("created_at")
    lv = obj.get("lock_version", LOCK_VERSION)
    return ReproLock(
        run_id=run_id.strip(), scope_id=scope_id.strip(),
        label=label.strip(), source=source.strip(),
        data=_str_dict(obj.get("data")), code=_str_dict(obj.get("code")),
        params=dict(params) if isinstance(params, dict) else {},
        seed=seed if isinstance(seed, str) else None,
        versions=_str_dict(obj.get("versions")), dependency=_str_dict(obj.get("dependency")),
        metrics=dict(metrics) if isinstance(metrics, dict) else {},
        metric_flags={str(k): bool(v) for k, v in flags.items()} if isinstance(flags, dict) else {},
        tolerance_mode=mode, container_digest=UNKNOWN,
        created_at=created_at if isinstance(created_at, str) else "",
        lock_version=lv if isinstance(lv, int) else LOCK_VERSION,
    )


def verify_lock(lock: ReproLock, current: Mapping[str, Any]) -> dict[str, Any]:
    """Six-category four-state drift of a lock against a current snapshot.

    ``clean`` means no error-severity drift (warnings/info are reported but do not
    by themselves break reproduction). Version skew is always warn-only.
    """
    findings: list[dict[str, Any]] = []
    for cat in _DICT_CATEGORIES:
        locked = getattr(lock, cat)
        cur = current.get(cat)
        findings += _diff_dict(cat, locked, cur if isinstance(cur, dict) else {})
    findings += _diff_seed(lock.seed, current.get("seed"))
    findings.sort(key=lambda f: (DRIFT_CATEGORIES.index(f["category"]), f["key"]))
    by_category: dict[str, list[str]] = {c: [] for c in DRIFT_CATEGORIES}
    counts = {"error": 0, "warning": 0, "info": 0}
    for f in findings:
        by_category[f["category"]].append(f["state"])
        counts[f["severity"]] += 1
    return {
        "run_id": lock.run_id,
        "findings": findings,
        "by_category": by_category,
        "error_count": counts["error"],
        "warning_count": counts["warning"],
        "info_count": counts["info"],
        "clean": counts["error"] == 0,
        "label": REPRO_LABEL,
    }


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def compare_metrics(
    locked: Mapping[str, Any],
    fresh: Mapping[str, Any],
    *,
    metric_flags: Mapping[str, bool] | None = None,
    tolerance_mode: str = "cpu",
) -> dict[str, Any]:
    """Tolerance-compare a fresh run's metrics against the locked contract.

    Deterministic numeric metrics use CPU 1e-9 / GPU 1e-6 relative error; flagged
    non-deterministic (LLM) metrics are reported with a relaxed tolerance but
    excluded from the matched/total verdict. Non-numeric contract values compare
    by exact equality. Missing/added keys are reported, never coerced.
    """
    flags = metric_flags or {}
    tol = GPU_TOLERANCE if tolerance_mode == "gpu" else CPU_TOLERANCE
    comparisons: list[dict[str, Any]] = []
    det_total = det_matched = llm_count = 0
    for k in sorted(set(locked) | set(fresh)):
        lv, fv = locked.get(k), fresh.get(k)
        is_llm = bool(flags.get(k))
        if k not in fresh:
            comparisons.append({"key": k, "locked": lv, "fresh": None, "status": "missing", "non_deterministic": is_llm})
            if not is_llm:
                det_total += 1
            continue
        if k not in locked:
            comparisons.append({"key": k, "locked": None, "fresh": fv, "status": "added", "non_deterministic": is_llm})
            continue
        if _is_num(lv) and _is_num(fv):
            rel = relative_metric_error(float(fv), float(lv))
            if is_llm:
                llm_count += 1
                comparisons.append({
                    "key": k, "locked": lv, "fresh": fv, "rel_error": rel,
                    "tolerance": LLM_TOLERANCE, "within": rel <= LLM_TOLERANCE,
                    "status": "non_deterministic", "non_deterministic": True,
                })
            else:
                det_total += 1
                within = rel <= tol
                det_matched += int(within)
                comparisons.append({
                    "key": k, "locked": lv, "fresh": fv, "rel_error": rel,
                    "tolerance": tol, "within": within,
                    "status": "match" if within else "drift", "non_deterministic": False,
                })
        else:
            equal = lv == fv
            if not is_llm:
                det_total += 1
                det_matched += int(equal)
            else:
                llm_count += 1
            comparisons.append({
                "key": k, "locked": lv, "fresh": fv, "rel_error": None,
                "tolerance": None, "within": equal,
                "status": ("match" if equal else "drift") if not is_llm else "non_deterministic",
                "non_deterministic": is_llm,
            })
    return {
        "comparisons": comparisons,
        "tolerance": tol,
        "tolerance_mode": tolerance_mode if tolerance_mode in TOLERANCE_MODES else "cpu",
        "deterministic_total": det_total,
        "deterministic_matched": det_matched,
        "llm_count": llm_count,
        "all_deterministic_match": det_total == det_matched,
        "label": LLM_LABEL if llm_count else REPRO_LABEL,
    }


def reproduce_with_lock(
    lock: ReproLock,
    *,
    current: Mapping[str, Any],
    fresh_metrics: Mapping[str, Any],
    fresh_status: str = "ok",
    fresh_run_id: str | None = None,
) -> dict[str, Any]:
    """The honest "one-click reproduce" verdict: drift check + metric tolerance.

    This does NOT re-run anything — the agent already executed the fresh run on the
    host and recorded it. ``reproduced`` is true only when there is no error-severity
    drift, the fresh run succeeded, and every deterministic metric is within
    tolerance. Non-deterministic (LLM) metrics never gate the verdict (labelled).
    """
    drift = verify_lock(lock, current)
    metrics = compare_metrics(
        lock.metrics, fresh_metrics,
        metric_flags=lock.metric_flags, tolerance_mode=lock.tolerance_mode,
    )
    reproduced = (
        drift["clean"]
        and fresh_status == "ok"
        and metrics["all_deterministic_match"]
    )
    return {
        "run_id": lock.run_id,
        "fresh_run_id": fresh_run_id,
        "reproduced": reproduced,
        "fresh_status": fresh_status,
        "drift": drift,
        "metrics": metrics,
        "label": REPRO_LABEL,
    }


# ── Single-file HTML export (lock + page validator, NEVER raw data) ───────────

_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>repro.lock · __LABEL__</title>
<style>
  :root { color-scheme: light dark; }
  body { font: 14px/1.6 -apple-system, "Segoe UI", "PingFang SC", sans-serif;
         max-width: 860px; margin: 2rem auto; padding: 0 1rem; }
  h1 { font-size: 1.3rem; } h2 { font-size: 1rem; margin-top: 1.6rem; }
  .note { padding: .6rem .8rem; border-radius: 8px; background: rgba(180,140,40,.14);
          border: 1px solid rgba(180,140,40,.4); font-size: .85rem; }
  .kv { display: grid; grid-template-columns: 160px 1fr; gap: .2rem .8rem; }
  .kv dt { opacity: .65; } .kv dd { margin: 0; word-break: break-all; font-family: ui-monospace, monospace; }
  code, pre { font-family: ui-monospace, "SF Mono", monospace; }
  pre { background: rgba(127,127,127,.1); padding: .6rem; border-radius: 8px; overflow: auto; }
  textarea { width: 100%; min-height: 90px; font-family: ui-monospace, monospace; font-size: 12px; }
  button { padding: .4rem .9rem; border-radius: 8px; border: 1px solid rgba(127,127,127,.4);
           background: rgba(127,127,127,.12); cursor: pointer; }
  .badge { display: inline-block; padding: .1rem .5rem; border-radius: 999px; font-size: .75rem; margin: .1rem; }
  .error { background: rgba(200,60,60,.18); color: #c0392b; }
  .warning { background: rgba(200,150,40,.2); color: #b8860b; }
  .info { background: rgba(80,140,200,.18); color: #2c6faa; }
  .ok { background: rgba(60,160,90,.18); color: #2e7d4f; }
  table { border-collapse: collapse; width: 100%; font-size: .85rem; }
  th, td { border: 1px solid rgba(127,127,127,.3); padding: .3rem .5rem; text-align: left; }
  .hash { font-size: .75rem; word-break: break-all; opacity: .8; }
</style>
</head>
<body>
<h1>复现锁 · repro.lock <span class="badge ok">v__LOCK_VERSION__</span></h1>
<p class="note">__REPRO_LABEL__</p>
<dl class="kv" id="summary"></dl>
<p class="hash">lock_hash: <code id="lock-hash">__LOCK_HASH__</code> ·
   完整性: <span id="integrity">校验中…</span></p>

<h2>六类漂移锚点</h2>
<pre id="anchors"></pre>

<h2>页内验证器 · 漂移检测</h2>
<p>粘贴当前环境快照 JSON (data/code/params/seed/versions/dependency), 本地计算六类四态漂移。不上传、不嵌原始数据。</p>
<textarea id="current" placeholder='{"data":{...},"code":{...},"params":{...},"seed":"...","versions":{...},"dependency":{...}}'></textarea>
<p><button id="verify">验证漂移</button> <span id="drift-summary"></span></p>
<div id="drift"></div>

<h2>页内验证器 · 指标容差比对</h2>
<p>粘贴重跑运行的指标 JSON, 按 relativeMetricError=|a-b|/max(1,|b|) 与锁定契约比对 (CPU __CPU_TOL__ / GPU __GPU_TOL__)。</p>
<textarea id="fresh" placeholder='{"rmse":0.12,"r2":0.98}'></textarea>
<p><button id="compare">容差比对</button> <span id="metric-summary"></span></p>
<div id="metrics"></div>

<script id="repro-lock-b64" type="text/plain">__LOCK_B64__</script>
<script>
const LOCK_HASH = "__LOCK_HASH__";
const CPU_TOL = __CPU_TOL__, GPU_TOL = __GPU_TOL__, LLM_TOL = __LLM_TOL__;
const CATS = ["data","code","params","seed","versions","dependency"];
const b64 = document.getElementById("repro-lock-b64").textContent.trim();
const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
const text = new TextDecoder("utf-8").decode(bytes);
const lock = JSON.parse(text);

function canonical(v) {
  if (v === null || typeof v !== "object") return JSON.stringify(v);
  if (Array.isArray(v)) return "[" + v.map(canonical).join(",") + "]";
  return "{" + Object.keys(v).sort().map(k => JSON.stringify(k) + ":" + canonical(v[k])).join(",") + "}";
}
async function sha256(str) {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(str));
  return "sha256:" + [...new Uint8Array(buf)].map(b => b.toString(16).padStart(2,"0")).join("");
}
function esc(s) { return String(s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c])); }
function major(v) {
  if (typeof v !== "string") return null;
  const m = v.trim().replace(/^[vV]/,"").split(".")[0].match(/^\\d+/);
  return m ? parseInt(m[0],10) : null;
}
function incompatible(a, b, cat) {
  if (cat === "versions" || cat === "dependency") {
    const ma = major(a), mb = major(b);
    return (ma !== null && mb !== null) ? ma !== mb : false;
  }
  const ac = (a !== null && typeof a === "object"), bc = (b !== null && typeof b === "object");
  if (ac !== bc) return true;
  const an = typeof a === "number", bn = typeof b === "number";
  if (an !== bn) return true;
  return (typeof a === "string") !== (typeof b === "string");
}
function severity(cat, state) {
  if (cat === "versions") return "warning";
  if (state === "added") return cat === "dependency" ? "info" : "warning";
  if (cat === "dependency") return "warning";
  return "error";
}
function diffDict(cat, locked, current) {
  locked = locked || {}; current = current || {};
  const keys = [...new Set([...Object.keys(locked), ...Object.keys(current)])].sort();
  const out = [];
  for (const k of keys) {
    const inL = k in locked, inC = k in current;
    let state, lv, cv;
    if (inL && inC) {
      lv = locked[k]; cv = current[k];
      if (JSON.stringify(lv) === JSON.stringify(cv)) continue;
      state = incompatible(lv, cv, cat) ? "incompatible" : "changed";
    } else if (inL) { lv = locked[k]; cv = null; state = "missing"; }
    else { lv = null; cv = current[k]; state = "added"; }
    out.push({category: cat, state, key: k, locked: lv, current: cv, severity: severity(cat, state)});
  }
  return out;
}
function diffSeed(locked, current) {
  if (locked === current) return [];
  let state;
  if (locked != null && current != null) state = incompatible(locked, current, "seed") ? "incompatible" : "changed";
  else if (locked != null) state = "missing"; else state = "added";
  return [{category:"seed", state, key:"seed", locked, current, severity: severity("seed", state)}];
}
function verify(current) {
  let f = [];
  for (const cat of CATS) {
    if (cat === "seed") f = f.concat(diffSeed(lock.seed, current.seed));
    else f = f.concat(diffDict(cat, lock[cat], current[cat]));
  }
  f.sort((a,b) => CATS.indexOf(a.category) - CATS.indexOf(b.category) || (a.key < b.key ? -1 : 1));
  return f;
}
function relErr(a, b) { return Math.abs(a - b) / Math.max(1, Math.abs(b)); }
function isNum(v) { return typeof v === "number" && isFinite(v); }

// summary
const sum = document.getElementById("summary");
[["run_id",lock.run_id],["scope_id",lock.scope_id],["label",lock.label],["source",lock.source],
 ["tolerance_mode",lock.tolerance_mode],["container_digest",lock.container_digest],
 ["created_at",lock.created_at]].forEach(([k,v]) => {
  sum.insertAdjacentHTML("beforeend", `<dt>${esc(k)}</dt><dd>${esc(v ?? "—")}</dd>`);
});
document.getElementById("anchors").textContent = canonical({
  data: lock.data, code: lock.code, params: lock.params,
  seed: lock.seed, versions: lock.versions, dependency: lock.dependency
});

// integrity: hash the EXACT embedded canonical bytes (Python-produced)
sha256(text).then(h => {
  const el = document.getElementById("integrity");
  if (h === LOCK_HASH) { el.innerHTML = '<span class="badge ok">匹配</span>'; }
  else { el.innerHTML = '<span class="badge error">不匹配</span>'; }
});

document.getElementById("verify").addEventListener("click", () => {
  let current;
  try { current = JSON.parse(document.getElementById("current").value || "{}"); }
  catch (e) { document.getElementById("drift-summary").innerHTML = '<span class="badge error">JSON 解析失败</span>'; return; }
  const f = verify(current);
  const counts = {error:0, warning:0, info:0};
  f.forEach(x => counts[x.severity]++);
  document.getElementById("drift-summary").innerHTML =
    `<span class="badge error">error ${counts.error}</span>` +
    `<span class="badge warning">warning ${counts.warning}</span>` +
    `<span class="badge info">info ${counts.info}</span>` +
    (counts.error === 0 ? '<span class="badge ok">无阻断漂移</span>' : '<span class="badge error">复现被阻断</span>');
  const rows = f.map(x =>
    `<tr><td>${esc(x.category)}</td><td><span class="badge ${x.severity}">${esc(x.state)}</span></td>` +
    `<td>${esc(x.key)}</td><td><code>${esc(JSON.stringify(x.locked))}</code></td>` +
    `<td><code>${esc(JSON.stringify(x.current))}</code></td></tr>`).join("");
  document.getElementById("drift").innerHTML = f.length
    ? `<table><tr><th>类</th><th>态</th><th>键</th><th>锁定</th><th>当前</th></tr>${rows}</table>`
    : '<p class="badge ok">六类均无漂移</p>';
});

document.getElementById("compare").addEventListener("click", () => {
  let fresh;
  try { fresh = JSON.parse(document.getElementById("fresh").value || "{}"); }
  catch (e) { document.getElementById("metric-summary").innerHTML = '<span class="badge error">JSON 解析失败</span>'; return; }
  const tol = lock.tolerance_mode === "gpu" ? GPU_TOL : CPU_TOL;
  const flags = lock.metric_flags || {};
  const keys = [...new Set([...Object.keys(lock.metrics||{}), ...Object.keys(fresh)])].sort();
  let detTotal = 0, detMatch = 0, llm = 0;
  const rows = keys.map(k => {
    const lv = (lock.metrics||{})[k], fv = fresh[k], isLLM = !!flags[k];
    if (!(k in fresh)) { if (!isLLM) detTotal++; return `<tr><td>${esc(k)}</td><td><code>${esc(JSON.stringify(lv))}</code></td><td>—</td><td><span class="badge error">missing</span></td></tr>`; }
    if (!(k in (lock.metrics||{}))) return `<tr><td>${esc(k)}</td><td>—</td><td><code>${esc(JSON.stringify(fv))}</code></td><td><span class="badge info">added</span></td></tr>`;
    if (isNum(lv) && isNum(fv)) {
      const rel = relErr(fv, lv);
      if (isLLM) { llm++; return `<tr><td>${esc(k)}</td><td>${esc(lv)}</td><td>${esc(fv)}</td><td><span class="badge info">non-deterministic</span> rel=${rel.toExponential(2)}</td></tr>`; }
      detTotal++; const ok = rel <= tol; if (ok) detMatch++;
      return `<tr><td>${esc(k)}</td><td>${esc(lv)}</td><td>${esc(fv)}</td><td><span class="badge ${ok?"ok":"error"}">${ok?"match":"drift"}</span> rel=${rel.toExponential(2)}</td></tr>`;
    }
    const eq = JSON.stringify(lv) === JSON.stringify(fv);
    if (isLLM) llm++; else { detTotal++; if (eq) detMatch++; }
    return `<tr><td>${esc(k)}</td><td><code>${esc(JSON.stringify(lv))}</code></td><td><code>${esc(JSON.stringify(fv))}</code></td><td><span class="badge ${eq?"ok":"error"}">${eq?"match":"drift"}</span></td></tr>`;
  }).join("");
  const verdict = detTotal === detMatch;
  document.getElementById("metric-summary").innerHTML =
    `<span class="badge ${verdict?"ok":"error"}">确定性 ${detMatch}/${detTotal}</span>` +
    (llm ? `<span class="badge info">LLM ${llm} (不计入判定)</span>` : "");
  document.getElementById("metrics").innerHTML =
    `<table><tr><th>指标</th><th>锁定</th><th>重跑</th><th>判定 (tol=${tol})</th></tr>${rows}</table>`;
});
</script>
</body>
</html>
"""


def export_html(lock: ReproLock) -> str:
    """Single-file HTML embedding the lock (base64 of canonical JSON) + a page
    validator. The base64 form is byte-exact (no HTML breakout, no float-repr
    drift) so the in-page SHA-256 integrity check matches ``lock_hash``. NEVER
    embeds the raw input dataset — only hashes / params / metric contract.
    """
    core = canonical_json(lock.as_dict())
    b64 = base64.b64encode(core.encode("utf-8")).decode("ascii")
    label = lock.label.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return (
        _HTML_TEMPLATE
        .replace("__LOCK_B64__", b64)
        .replace("__LOCK_HASH__", lock.lock_hash)
        .replace("__LABEL__", label)
        .replace("__LOCK_VERSION__", str(lock.lock_version))
        .replace("__REPRO_LABEL__", REPRO_LABEL)
        .replace("__CPU_TOL__", repr(CPU_TOLERANCE))
        .replace("__GPU_TOL__", repr(GPU_TOLERANCE))
        .replace("__LLM_TOL__", repr(LLM_TOLERANCE))
    )


def export_json(lock: ReproLock) -> str:
    """Pretty JSON export of the lock + its integrity hash + honest label."""
    return json.dumps(lock.to_export_dict(), ensure_ascii=False, indent=2, sort_keys=True)