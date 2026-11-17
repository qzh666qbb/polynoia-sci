"""Repro-script generation — trace → runnable Python replay scaffold (NodeVerdict P1-2).

The IDEA is borrowed from NodeVerdict's ``repro-extractor.ts`` (MIT) — REWRITTEN for
Python, NOT copied. The source is demo-grade with two provable defects (doc §3.11)
that this module fixes by construction:

1. it emitted ``require('node:diagnostics_channel')`` into a ``.mjs`` ESM download →
   ``require`` undefined → the script crashes on run. Polynoia emits ONE module
   format: valid Python 3 (the host runtime), stdlib imports only.
2. ``delay = Math.round(ev.timestamp)`` with epoch-ms timestamps (~1.7e12) →
   ``setTimeout`` overflow clamps to 1ms → timing replay fails. Polynoia stores
   every offset RELATIVE to the first event's timestamp (``t - origin``), never a
   raw epoch value, and never feeds it to a timer.

What is borrowed (the idea + algorithms, not the source):
* ``select_repro_events`` — slowest-first + tail-fill selection, ``DEFAULT_MAX`` 2000;
* context truncation — 12 keys / 500 chars per value / 2000 chars per object, so a
  pathological trace cannot bloat the artifact.

Pure module: zero SQLAlchemy / zero I/O. The trace arrives as plain event dicts (the
caller parses the ledger at the boundary — the same shape ``trace_diff`` consumes).
``compile_check`` is an in-process ``compile()`` (pure, no subprocess): the automatic
syntax smoke. The deeper host smoke run (``python repro.py --check``) is orchestrated
by the experiment-run skill through the approval-governed ``bash`` tool — this module
never spawns a subprocess itself.

Honest boundaries (never overclaim):
* The script reproduces ONLY deterministic compute — a step whose payload carries an
  executable ``command``/``code`` AND is not marked non-deterministic. It is a
  same-input re-run scaffold, NOT bit-level replay (``REPRO_SCRIPT_LABEL``). Metric
  reproduction is ``repro_lock``'s tolerance compare, not this script's job.
* LLM steps are NEVER re-executed: they become recorded-output replay placeholders
  explicitly marked ``non_deterministic``.
* A step with no executable payload (pure lifecycle/timing) replays its recorded
  context only — honestly labelled "context replay, not compute re-execution".
* DRY by default (no flag / ``--check``): walks steps, renders context + relative
  timing, executes NOTHING. ``--execute`` re-runs deterministic compute via
  subprocess (the user's explicit choice); LLM/context steps still only replay.
* The smoke run validates RUNNABILITY (compile + ``--check`` structure), not that the
  experiment's numbers reproduce.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from polynoia.domain.errors import ErrorCode, Result, err, ok

# ── Borrowed parameters (doc §3.11) ───────────────────────────────────────────
DEFAULT_MAX_EVENTS = 2000  # NodeVerdict DEFAULT_MAX — hard selection cap
TAIL_RESERVE = 20  # temporal tail always kept (tail-fill) so the ending is never lost
CONTEXT_MAX_KEYS = 12  # context truncation: at most 12 keys
CONTEXT_VALUE_MAX_CHARS = 500  # ...each scalar string value ≤ 500 chars
CONTEXT_OBJECT_MAX_CHARS = 2000  # ...each dict/list object ≤ 2000 chars (rendered)
MAX_INPUT_EVENTS = 50_000  # hard input guard; overflow is named, never silent

SCRIPT_RULES_VERSION = "repro-script/v1"

# Event kinds / payload flags that mark a step as an LLM call (never re-executed).
LLM_KIND_PREFIXES = ("llm.", "model.", "completion.", "agent.generate")

REPRO_SCRIPT_LABEL = (
    "复现脚本只重跑确定性计算(command/code);LLM 步骤录制输出回放占位并标 non-deterministic;"
    "非位级复现;指标复现判定归 repro_lock 容差比对"
)
SMOKE_LABEL = (
    "smoke=可运行性校验(compile + --check 结构),不实际重跑计算;"
    "--execute 才重跑确定性 compute,默认 dry 不执行任何命令"
)
CONTEXT_LABEL = "context 步骤只回放录制上下文/时序,非计算重执行"


def _is_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _kind(event: Mapping[str, Any]) -> str:
    return str(event.get("kind") or event.get("event_type") or "")


def _payload(event: Mapping[str, Any]) -> Mapping[str, Any]:
    p = event.get("payload")
    if isinstance(p, Mapping):
        return p
    f = event.get("facts")
    return f if isinstance(f, Mapping) else {}


def event_time_ms(event: Mapping[str, Any]) -> float | None:
    """Epoch ms from ``t_ms`` or ISO ``occurred_at``; None when absent/unparseable.

    Never a fabricated 0 — an event with no usable time has an UNKNOWN offset.
    """
    t = event.get("t_ms")
    if _is_num(t):
        return float(t)
    p = _payload(event)
    if _is_num(p.get("t_ms")):
        return float(p["t_ms"])
    raw = event.get("occurred_at") or p.get("occurred_at")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.timestamp() * 1000.0


def duration_of(event: Mapping[str, Any]) -> float | None:
    """Operation duration for slowest-first ranking.

    From ``duration_ms`` (event or payload), else an explicit ``end_ms - start_ms``
    pair. Unknown → None (ranks last; never fabricated as 0). This mirrors the
    trace_view / long_run_observer discipline: duration is observed, not guessed.
    """
    p = _payload(event)
    for src in (event, p):
        d = src.get("duration_ms")
        if _is_num(d) and d >= 0:
            return float(d)
    start, end = event.get("start_ms"), event.get("end_ms")
    if not _is_num(start):
        start = p.get("start_ms")
    if not _is_num(end):
        end = p.get("end_ms")
    if _is_num(start) and _is_num(end) and end >= start:
        return float(end) - float(start)
    return None


# ── Step classification (deterministic compute vs replay vs context) ──────────
def classify_step(event: Mapping[str, Any]) -> tuple[str, bool]:
    """Return ``(step_class, non_deterministic)``.

    * ``compute`` — executable ``command``/``code`` AND deterministic → re-run.
    * ``replay``  — an LLM step OR any step marked non-deterministic → recorded-output
      placeholder, never re-executed (``non_deterministic=True``).
    * ``context`` — no executable payload, deterministic lifecycle → context replay.

    LLM markers take precedence over an executable payload: an LLM call is never
    re-run even if it somehow carries a command string.
    """
    p = _payload(event)
    kind = _kind(event)
    is_llm = kind.startswith(LLM_KIND_PREFIXES) or bool(p.get("llm"))
    non_det = is_llm or p.get("non_deterministic") is True
    command, code = p.get("command"), p.get("code")
    has_compute = (isinstance(command, str) and command.strip()) or (
        isinstance(code, str) and code.strip()
    )
    if has_compute and not non_det:
        return "compute", False
    if non_det:
        return "replay", True
    return "context", False


def _recorded_output(payload: Mapping[str, Any]) -> Any:
    for key in ("output", "result", "response", "text", "completion"):
        if key in payload:
            return payload[key]
    return None


# ── Context truncation + safe Python-literal rendering ────────────────────────
def _truncate_value(value: Any, value_chars: int, object_chars: int) -> Any:
    if isinstance(value, str):
        return value if len(value) <= value_chars else value[:value_chars] + "…"
    if isinstance(value, (dict, list)):
        rendered = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
        if len(rendered) <= object_chars:
            return value
        return rendered[:object_chars] + "…"
    if isinstance(value, bool) or value is None or _is_num(value):
        return value
    if isinstance(value, float):  # non-finite → an honest marker, never a bare nan
        return f"<non-finite:{value}>"
    return repr(value)[:value_chars]


def truncate_context(
    payload: Mapping[str, Any],
    *,
    max_keys: int = CONTEXT_MAX_KEYS,
    value_chars: int = CONTEXT_VALUE_MAX_CHARS,
    object_chars: int = CONTEXT_OBJECT_MAX_CHARS,
) -> dict[str, Any]:
    """At most ``max_keys`` keys (sorted for determinism), each value truncated.

    A dropped-key tail is a named lossy degradation, never a silent expansion. The
    result is renderable as a safe Python literal (see ``_safe_literal``).
    """
    if not isinstance(payload, Mapping):
        return {}
    keys = sorted(payload.keys(), key=str)[:max_keys]
    return {str(k): _truncate_value(payload[k], value_chars, object_chars) for k in keys}


def _safe_literal(value: Any) -> str:
    """Render a JSON-ish value as a VALID Python literal (compile + run safe).

    Non-finite floats become string markers (a bare ``nan``/``inf`` would compile
    but raise NameError at run time — the exact "crashes on run" defect class).
    """
    if isinstance(value, float) and not math.isfinite(value):
        return repr(f"<non-finite:{value}>")
    if isinstance(value, dict):
        items = ", ".join(f"{_safe_literal(k)}: {_safe_literal(v)}" for k, v in value.items())
        return "{" + items + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_safe_literal(v) for v in value) + "]"
    return repr(value)


# ── Selection: slowest-first + tail-fill (doc §3.11) ──────────────────────────
@dataclass(frozen=True)
class Selection:
    indices: tuple[int, ...]  # original event indices, in time order
    n_events: int
    dropped: int
    truncated: bool
    tail_reserve: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "n_events": self.n_events,
            "n_selected": len(self.indices),
            "dropped": self.dropped,
            "truncated": self.truncated,
            "tail_reserve": self.tail_reserve,
        }


def select_repro_events(
    events: Sequence[Mapping[str, Any]],
    max_events: int = DEFAULT_MAX_EVENTS,
    tail_reserve: int = TAIL_RESERVE,
) -> Selection:
    """Slowest-first + tail-fill, capped at ``max_events``.

    When the trace fits, keep everything. Otherwise reserve the temporal tail (the
    last ``tail_reserve`` events, so the ending is never lost) and fill the remaining
    budget with the SLOWEST of the rest (unknown duration ranks last). The selection
    is re-sorted into time order. ``dropped``/``truncated`` report the lossy cut
    honestly — never a silent truncation.
    """
    n = len(events)
    if max_events < 1:
        max_events = 1
    if n <= max_events:
        return Selection(tuple(range(n)), n, 0, False, 0)
    reserve = max(0, min(tail_reserve, max_events))
    tail = set(range(n - reserve, n)) if reserve else set()
    budget = max_events - len(tail)
    candidates = [i for i in range(n) if i not in tail]
    # known duration first (descending), unknown last; stable by original index
    candidates.sort(key=lambda i: (0 if duration_of(events[i]) is not None else 1,
                                   -(duration_of(events[i]) or 0.0), i))
    chosen = set(candidates[:budget]) | tail
    indices = tuple(sorted(chosen))
    return Selection(indices, n, n - len(indices), True, reserve)


# ── The repro step + script artifact ──────────────────────────────────────────
@dataclass(frozen=True)
class ReproStep:
    index: int
    kind: str
    step_class: str  # compute | replay | context
    non_deterministic: bool
    rel_ms: float | None  # RELATIVE to the first selected event (never epoch)
    duration_ms: float | None
    command: str | None
    code: str | None
    output: Any
    context: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "kind": self.kind,
            "step_class": self.step_class,
            "non_deterministic": self.non_deterministic,
            "rel_ms": self.rel_ms,
            "duration_ms": self.duration_ms,
            "command": self.command,
            "code": self.code,
            "output": self.output,
            "context": self.context,
        }


_SCRIPT_TEMPLATE = '''#!/usr/bin/env python3
"""Repro scaffold{run_suffix} — generated by Polynoia repro_script (NodeVerdict P1-2).

{label}
{smoke}
Rules version: {rules}
Steps: {n_steps} (compute={n_compute}, replay={n_replay}, context={n_context}); \
selected {n_selected}/{n_events} (truncated={truncated}).

DRY by default: walks steps, renders context + relative timing, executes NOTHING.
--execute re-runs DETERMINISTIC compute steps via subprocess (LLM steps are never
re-executed — they replay recorded output, marked non-deterministic).
--check is the structure/runnability smoke (same as dry; exit 0 when sound).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys

RULES_VERSION = {rules_lit}
RUN_ID = {run_lit}
LABEL = {label_lit}
STEPS = [
{steps_block}
]


def _run_compute(step, execute):
    cmd, code = step.get("command"), step.get("code")
    if not execute:
        print(f"[dry] compute {{step['kind']}} rel_ms={{step['rel_ms']}}: {{(cmd or code)!r}}")
        return
    if cmd is not None:
        subprocess.run(cmd, shell=True, check=False)
    elif code is not None:
        subprocess.run([sys.executable, "-c", code], check=False)


def _replay(step):
    tag = "replay/non-deterministic" if step["non_deterministic"] else "replay"
    print(f"[{{tag}}] {{step['kind']}} rel_ms={{step['rel_ms']}}")
    print(json.dumps(step.get("output"), ensure_ascii=False, default=str))


def _context(step):
    print(f"[context] {{step['kind']}} rel_ms={{step['rel_ms']}} ctx={{step['context']!r}}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Polynoia repro scaffold (dry by default).")
    ap.add_argument("--execute", action="store_true", help="re-run deterministic compute")
    ap.add_argument("--check", action="store_true", help="smoke: validate structure, execute nothing")
    args = ap.parse_args(argv)
    execute = args.execute and not args.check
    for step in STEPS:
        cls = step["step_class"]
        if cls == "compute":
            _run_compute(step, execute)
        elif cls == "replay":
            _replay(step)
        else:
            _context(step)
    print(f"[repro] {{len(STEPS)}} steps; execute={{execute}}; {{LABEL}}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _build_step(event: Mapping[str, Any], index: int, origin: float | None) -> ReproStep:
    p = _payload(event)
    step_class, non_det = classify_step(event)
    t = event_time_ms(event)
    rel = (t - origin) if (t is not None and origin is not None) else None
    command = p.get("command")
    code = p.get("code")
    command = command if isinstance(command, str) and command.strip() else None
    code = code if isinstance(code, str) and code.strip() else None
    if step_class != "compute":
        command, code = None, None  # a replay/context step never carries executable code
    output = _truncate_value(_recorded_output(p), CONTEXT_VALUE_MAX_CHARS, CONTEXT_OBJECT_MAX_CHARS)
    return ReproStep(
        index=index,
        kind=_kind(event),
        step_class=step_class,
        non_deterministic=non_det,
        rel_ms=rel,
        duration_ms=duration_of(event),
        command=command,
        code=code,
        output=output if step_class == "replay" else None,
        context=truncate_context(p),
    )


def render_script(
    steps: Sequence[ReproStep],
    *,
    run_id: str | None,
    selection: Selection,
) -> str:
    """Render the steps into a valid, self-contained Python 3 replay scaffold."""
    counts = {"compute": 0, "replay": 0, "context": 0}
    for s in steps:
        counts[s.step_class] = counts.get(s.step_class, 0) + 1
    lines = [_safe_literal(dict(sorted(s.to_dict().items()))) for s in steps]
    steps_block = "\n".join(f"    {line}," for line in lines)
    run_suffix = f" for run {run_id}" if run_id else ""
    return _SCRIPT_TEMPLATE.format(
        run_suffix=run_suffix,
        label=REPRO_SCRIPT_LABEL,
        smoke=SMOKE_LABEL,
        rules=SCRIPT_RULES_VERSION,
        n_steps=len(steps),
        n_compute=counts["compute"],
        n_replay=counts["replay"],
        n_context=counts["context"],
        n_selected=len(selection.indices),
        n_events=selection.n_events,
        truncated=selection.truncated,
        rules_lit=_safe_literal(SCRIPT_RULES_VERSION),
        run_lit=_safe_literal(run_id),
        label_lit=_safe_literal(REPRO_SCRIPT_LABEL),
        steps_block=steps_block,
    )


def compile_check(script: str) -> Result[None]:
    """In-process syntax smoke (pure, no subprocess, no side effects).

    Catches the module-format / syntax defect class (NodeVerdict's require-in-ESM
    crash) before the artifact is ever handed to a user. A pass means the script is
    valid Python; runtime soundness is the deeper ``--check`` host smoke.
    """
    try:
        compile(script, "<repro_script>", "exec")
    except SyntaxError as exc:
        return err(ErrorCode.EINVALID, f"generated script does not compile: {exc}")
    return ok(None)


@dataclass(frozen=True)
class ReproScript:
    script: str
    run_id: str | None
    steps: tuple[ReproStep, ...]
    selection: Selection
    counts: dict[str, int]
    compile_ok: bool
    compile_error: str | None
    smoke_command: str
    labels: tuple[str, ...] = field(
        default_factory=lambda: (REPRO_SCRIPT_LABEL, SMOKE_LABEL, CONTEXT_LABEL)
    )
    rules_version: str = SCRIPT_RULES_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "repro_script",
            "run_id": self.run_id,
            "script": self.script,
            "steps": [s.to_dict() for s in self.steps],
            "selection": self.selection.to_dict(),
            "counts": dict(self.counts),
            "compile_ok": self.compile_ok,
            "compile_error": self.compile_error,
            "smoke_command": self.smoke_command,
            "labels": list(self.labels),
            "rules_version": self.rules_version,
        }


def generate_repro_script(
    events: Any,
    *,
    run_id: str | None = None,
    max_events: int = DEFAULT_MAX_EVENTS,
    tail_reserve: int = TAIL_RESERVE,
    script_path: str | None = None,
) -> Result[ReproScript]:
    """Trace → a runnable Python repro scaffold (pure; validates at the edge).

    ``events`` is a list of event dicts (kind/event_type, payload/facts,
    occurred_at/t_ms, duration_ms, status). Selects slowest-first + tail-fill,
    classifies each step (compute/replay/context), renders relative offsets from the
    first selected event, truncates context, and runs the in-process compile smoke.
    ``script_path`` only shapes the suggested ``smoke_command`` (the caller saves the
    artifact and runs the approval-governed host smoke); nothing is written here.
    """
    if not isinstance(events, (list, tuple)):
        return err(ErrorCode.EINVALID, "events must be a list of event objects")
    if len(events) > MAX_INPUT_EVENTS:
        return err(
            ErrorCode.EOVERFLOW,
            f"trace exceeds {MAX_INPUT_EVENTS} events (got {len(events)})",
        )
    for idx, event in enumerate(events):
        if not isinstance(event, Mapping):
            return err(ErrorCode.EINVALID, f"events[{idx}] must be an event object")
    if not isinstance(max_events, int) or isinstance(max_events, bool) or max_events < 1:
        return err(ErrorCode.EINVALID, "max_events must be a positive integer")

    selection = select_repro_events(events, max_events, tail_reserve)
    selected = [(i, events[i]) for i in selection.indices]
    times = [event_time_ms(e) for _, e in selected]
    known = [t for t in times if t is not None]
    origin = min(known) if known else None
    steps = tuple(_build_step(e, i, origin) for i, e in selected)

    counts = {"compute": 0, "replay": 0, "context": 0}
    for s in steps:
        counts[s.step_class] = counts.get(s.step_class, 0) + 1

    script = render_script(steps, run_id=run_id, selection=selection)
    check = compile_check(script)
    path = script_path or (f"analysis/repro-{run_id}.py" if run_id else "analysis/repro.py")
    smoke_command = f"python {path} --check"
    return ok(
        ReproScript(
            script=script,
            run_id=run_id,
            steps=steps,
            selection=selection,
            counts=counts,
            compile_ok=check.is_ok,
            compile_error=None if check.is_ok else check.error.message,
            smoke_command=smoke_command,
        )
    )
