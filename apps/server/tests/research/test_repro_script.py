"""Repro-script generation (NodeVerdict P1-2) — trace → runnable Python scaffold.

Pins the load-bearing honest boundaries AND the two NodeVerdict §3.11 defects fixed
by construction:
* ONE valid Python module format (stdlib only) — compile_check + a REAL subprocess
  run prove runnability, not just "looks like code" (NodeVerdict shipped untested).
* offsets are RELATIVE to the first selected event (t - origin), never raw epoch ms
  (NodeVerdict fed epoch ms to setTimeout → overflow clamp → timing replay broke).
* slowest-first + tail-fill selection caps at DEFAULT_MAX, keeps the temporal tail,
  and reports dropped/truncated as a NAMED lossy cut (never silent).
* context truncation 12 keys / 500 chars / 2000 chars bounds a pathological trace.
* classify: deterministic compute re-runs; LLM / non-deterministic steps replay
  recorded output and are NEVER re-executed (even under --execute); pure lifecycle
  is context replay. Non-finite floats render as exec-safe string markers.
* the generated artifact is DRY by default; --execute is the user's explicit choice.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from polynoia.domain.errors import ErrorCode
from polynoia.mcp.tools import TOOL_REGISTRY, ToolContext
from polynoia.research import repro_script as rs


def ev(kind: str, payload: dict | None = None, **kw) -> dict:
    e = {"kind": kind, "payload": payload or {}}
    e.update(kw)
    return e


def _lines(stdout: str) -> set[str]:
    return {ln.strip() for ln in stdout.splitlines() if ln.strip()}


# ── event_time_ms / duration_of: observed, never fabricated ───────────────────
def test_event_time_from_t_ms_and_iso():
    assert rs.event_time_ms(ev("a", t_ms=1710000000000)) == 1710000000000.0
    assert rs.event_time_ms(ev("a", {"t_ms": 5})) == 5.0
    iso = rs.event_time_ms(ev("a", occurred_at="1970-01-01T00:00:01Z"))
    assert iso == 1000.0


def test_event_time_absent_is_none_not_zero():
    assert rs.event_time_ms(ev("a")) is None
    assert rs.event_time_ms(ev("a", occurred_at="not-a-date")) is None
    # bool is not a number; NaN/inf are not usable times.
    assert rs.event_time_ms(ev("a", t_ms=True)) is None
    assert rs.event_time_ms(ev("a", t_ms=float("nan"))) is None


def test_duration_from_field_or_pair_else_none():
    assert rs.duration_of(ev("a", duration_ms=120)) == 120.0
    assert rs.duration_of(ev("a", {"duration_ms": 30})) == 30.0
    assert rs.duration_of(ev("a", start_ms=100, end_ms=175)) == 75.0
    assert rs.duration_of(ev("a")) is None  # unknown ranks last, never faked 0
    assert rs.duration_of(ev("a", start_ms=200, end_ms=100)) is None  # inverted


# ── classify_step: compute / replay / context ─────────────────────────────────
def test_classify_compute_when_executable_and_deterministic():
    assert rs.classify_step(ev("tool.bash", {"command": "echo hi"})) == ("compute", False)
    assert rs.classify_step(ev("tool.python", {"code": "print(1)"})) == ("compute", False)


def test_classify_context_when_no_executable_payload():
    assert rs.classify_step(ev("runtime.heartbeat", {"note": "tick"})) == ("context", False)
    assert rs.classify_step(ev("tool.bash", {"command": "   "})) == ("context", False)


def test_classify_llm_is_replay_even_with_command():
    # LLM markers take precedence: an LLM step is NEVER re-run even if it carries a
    # command string. This is the core honesty guarantee.
    assert rs.classify_step(ev("llm.completion", {"command": "rm x", "output": "a"})) == (
        "replay",
        True,
    )
    assert rs.classify_step(ev("tool.bash", {"llm": True, "command": "echo x"})) == (
        "replay",
        True,
    )


def test_classify_explicit_non_deterministic_is_replay():
    assert rs.classify_step(ev("tool.bash", {"command": "echo x", "non_deterministic": True})) == (
        "replay",
        True,
    )


# ── selection: slowest-first + tail-fill (named lossy) ────────────────────────
def test_selection_small_keeps_all_untruncated():
    events = [ev("a", t_ms=i) for i in range(10)]
    sel = rs.select_repro_events(events, max_events=2000)
    assert sel.indices == tuple(range(10))
    assert sel.truncated is False
    assert sel.dropped == 0


def test_selection_caps_and_preserves_temporal_tail():
    # 3000 events, cap 2000, tail 20. The last 20 MUST survive; the cut is named.
    events = [ev("a", t_ms=i, duration_ms=1) for i in range(3000)]
    sel = rs.select_repro_events(events, max_events=2000, tail_reserve=20)
    assert len(sel.indices) == 2000
    assert sel.dropped == 1000
    assert sel.truncated is True
    assert set(range(2980, 3000)) <= set(sel.indices)  # temporal tail intact
    assert list(sel.indices) == sorted(sel.indices)  # re-sorted into time order


def test_selection_prefers_slowest_of_the_rest():
    # 5 events, cap 3, tail 1 (index 4). Budget 2 from indices 0..3 → the two
    # slowest (idx 2 dur 900, idx 0 dur 500) win; the fast ones are dropped.
    events = [
        ev("a", t_ms=0, duration_ms=500),
        ev("a", t_ms=1, duration_ms=10),
        ev("a", t_ms=2, duration_ms=900),
        ev("a", t_ms=3, duration_ms=20),
        ev("a", t_ms=4, duration_ms=5),
    ]
    sel = rs.select_repro_events(events, max_events=3, tail_reserve=1)
    assert set(sel.indices) == {0, 2, 4}
    assert sel.dropped == 2


def test_selection_unknown_duration_ranks_last():
    events = [
        ev("a", t_ms=0),  # unknown duration
        ev("a", t_ms=1, duration_ms=100),
        ev("a", t_ms=2, duration_ms=50),
    ]
    sel = rs.select_repro_events(events, max_events=2, tail_reserve=0)
    # budget 2, no tail → the two with known duration win over the unknown.
    assert set(sel.indices) == {1, 2}


# ── context truncation: 12 / 500 / 2000 ───────────────────────────────────────
def test_truncate_context_caps_keys_at_12():
    payload = {f"k{i:02d}": i for i in range(30)}
    ctx = rs.truncate_context(payload)
    assert len(ctx) == rs.CONTEXT_MAX_KEYS == 12
    assert list(ctx) == sorted(payload)[:12]  # deterministic sorted head


def test_truncate_context_caps_string_value_at_500():
    ctx = rs.truncate_context({"s": "x" * 1000})
    assert len(ctx["s"]) == rs.CONTEXT_VALUE_MAX_CHARS + 1  # +1 for the ellipsis
    assert ctx["s"].endswith("…")


def test_truncate_context_caps_object_at_2000():
    big = {"nested": list(range(1000))}
    ctx = rs.truncate_context(big)
    assert isinstance(ctx["nested"], str)  # over-budget object → truncated JSON string
    assert len(ctx["nested"]) == rs.CONTEXT_OBJECT_MAX_CHARS + 1
    small = {"nested": [1, 2, 3]}
    assert rs.truncate_context(small)["nested"] == [1, 2, 3]  # under budget kept as-is


def test_truncate_context_non_mapping_is_empty():
    assert rs.truncate_context(None) == {}
    assert rs.truncate_context([1, 2]) == {}


# ── non-finite literal safety (the "crashes on run" defect class) ─────────────
def test_safe_literal_non_finite_is_exec_safe_string():
    for bad in (float("nan"), float("inf"), float("-inf")):
        lit = rs._safe_literal(bad)
        # A bare nan/inf would compile but NameError at run; the marker must not.
        assert "non-finite" in lit
        ns: dict = {}
        exec(f"v = {lit}", ns)  # proving the literal is run-safe
        assert isinstance(ns["v"], str)


def test_safe_literal_nested_structures_roundtrip():
    value = {"a": [1, 2.5, True, None], "b": {"c": "x"}, "nan": float("nan")}
    lit = rs._safe_literal(value)
    ns: dict = {}
    exec(f"v = {lit}", ns)
    assert ns["v"]["a"] == [1, 2.5, True, None]
    assert ns["v"]["b"] == {"c": "x"}
    assert isinstance(ns["v"]["nan"], str)


# ── compile_check: in-process syntax smoke ────────────────────────────────────
def test_compile_check_valid_passes():
    assert rs.compile_check("x = 1\nprint(x)\n").is_ok


def test_compile_check_syntax_error_is_einvalid():
    res = rs.compile_check("def (:\n")
    assert res.is_err
    assert res.error.code == ErrorCode.EINVALID


# ── relative-time fix: rel_ms == t - origin, first == 0, never epoch ──────────
def test_relative_offsets_from_first_event_never_epoch():
    events = [
        ev("tool.bash", {"command": "echo a"}, t_ms=1710000000000),
        ev("tool.python", {"code": "print(1)"}, t_ms=1710000000050),
        ev("runtime.tick", {"n": 1}, t_ms=1710000000200),
    ]
    res = rs.generate_repro_script(events, run_id="r1")
    assert res.is_ok
    steps = res.unwrap().steps
    assert steps[0].rel_ms == 0.0  # first selected event is the origin
    assert steps[1].rel_ms == 50.0
    assert steps[2].rel_ms == 200.0
    # No offset is anywhere near epoch scale (the NodeVerdict overflow defect).
    assert all(s.rel_ms is not None and s.rel_ms < 1000 for s in steps)


def test_unknown_time_yields_none_offset_not_fake_zero():
    events = [ev("tool.bash", {"command": "echo a"}), ev("runtime.tick", {"n": 1})]
    steps = rs.generate_repro_script(events).unwrap().steps
    assert all(s.rel_ms is None for s in steps)


# ── generate: boundary validation ─────────────────────────────────────────────
def test_generate_rejects_non_list():
    res = rs.generate_repro_script({"kind": "a"})
    assert res.is_err and res.error.code == ErrorCode.EINVALID


def test_generate_rejects_non_mapping_element():
    res = rs.generate_repro_script([ev("a"), "not-an-event"])
    assert res.is_err and res.error.code == ErrorCode.EINVALID


def test_generate_rejects_bad_max_events():
    for bad in (0, -1, True, 2.5, "10"):
        res = rs.generate_repro_script([ev("a")], max_events=bad)
        assert res.is_err and res.error.code == ErrorCode.EINVALID


def test_generate_overflow_is_named_not_silent():
    events = [ev("a")] * (rs.MAX_INPUT_EVENTS + 1)
    res = rs.generate_repro_script(events)
    assert res.is_err and res.error.code == ErrorCode.EOVERFLOW


def test_generate_empty_trace_is_valid_empty_script():
    res = rs.generate_repro_script([], run_id="empty")
    assert res.is_ok
    r = res.unwrap()
    assert r.steps == ()
    assert r.compile_ok is True
    assert r.counts == {"compute": 0, "replay": 0, "context": 0}


def test_generate_labels_and_smoke_command_are_honest():
    r = rs.generate_repro_script([ev("a")], run_id="r9").unwrap()
    assert r.smoke_command == "python analysis/repro-r9.py --check"
    assert r.rules_version == rs.SCRIPT_RULES_VERSION
    joined = " ".join(r.labels)
    assert "non-deterministic" in joined
    assert "非位级复现" in joined  # never claims bit-level reproduction
    assert "repro_lock" in joined  # metric verdict delegated, not claimed here


def test_generate_custom_script_path_shapes_smoke_command():
    r = rs.generate_repro_script([ev("a")], script_path="out/repro.py").unwrap()
    assert r.smoke_command == "python out/repro.py --check"


def test_replay_step_strips_executable_payload():
    # Even if an LLM event carries a command, the built step must NOT carry it —
    # the artifact itself cannot re-run it (defense in depth beyond classify).
    events = [ev("llm.completion", {"llm": True, "command": "touch pwned", "output": "ans"})]
    step = rs.generate_repro_script(events).unwrap().steps[0]
    assert step.step_class == "replay"
    assert step.command is None and step.code is None
    assert step.output == "ans"


# ── REAL subprocess smoke: the honesty fix over NodeVerdict's untested scripts ─
def _smoke_events(sentinel: Path) -> list[dict]:
    return [
        ev("tool.bash", {"command": "echo hello-from-repro"}, t_ms=1000),
        ev("tool.python", {"code": "print(6*7)"}, t_ms=1050),
        # LLM step carrying a command that would create a sentinel if ever run.
        ev("llm.completion", {"llm": True, "command": f"touch {sentinel}", "output": "recorded"},
           t_ms=1100),
        ev("runtime.heartbeat", {"note": "tick"}, t_ms=1200),
    ]


def _write_script(tmp_path: Path, events: list[dict]) -> Path:
    r = rs.generate_repro_script(events, run_id="smoke").unwrap()
    assert r.compile_ok, r.compile_error
    p = tmp_path / "repro.py"
    p.write_text(r.script, encoding="utf-8")
    return p


def _run(script: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(script), *args],
        capture_output=True, text=True, timeout=30,
    )


def test_smoke_check_and_dry_execute_nothing(tmp_path):
    sentinel = tmp_path / "pwned"
    script = _write_script(tmp_path, _smoke_events(sentinel))
    for args in (("--check",), ()):  # --check and bare dry both execute nothing
        cp = _run(script, *args)
        assert cp.returncode == 0, cp.stderr
        lines = _lines(cp.stdout)
        # compute output appears only as rendered repr in dry, never as a real line.
        assert "hello-from-repro" not in lines
        assert "42" not in lines
        assert not sentinel.exists()  # LLM command never ran
        assert "[dry] compute" in cp.stdout


def test_smoke_execute_reruns_deterministic_compute_only(tmp_path):
    sentinel = tmp_path / "pwned"
    script = _write_script(tmp_path, _smoke_events(sentinel))
    cp = _run(script, "--execute")
    assert cp.returncode == 0, cp.stderr
    lines = _lines(cp.stdout)
    assert "hello-from-repro" in lines  # echo compute re-ran
    assert "42" in lines  # python compute re-ran (6*7)
    assert not sentinel.exists()  # LLM step NEVER re-executed, even under --execute
    assert "recorded" in cp.stdout  # LLM output replayed
    assert "replay/non-deterministic" in cp.stdout


def test_smoke_check_overrides_execute(tmp_path):
    # --check wins over --execute: structure smoke must never run compute.
    sentinel = tmp_path / "pwned"
    script = _write_script(tmp_path, _smoke_events(sentinel))
    cp = _run(script, "--execute", "--check")
    assert cp.returncode == 0, cp.stderr
    assert "42" not in _lines(cp.stdout)
    assert not sentinel.exists()


def test_generated_script_is_single_valid_python_module(tmp_path):
    # The NodeVerdict require-in-ESM defect class: the artifact must be ONE valid
    # Python module — no foreign require/import syntax. A real run proves it.
    script = _write_script(tmp_path, _smoke_events(tmp_path / "pwned"))
    text = script.read_text(encoding="utf-8")
    assert "require(" not in text
    assert text.startswith("#!/usr/bin/env python3")
    cp = _run(script, "--check")
    assert cp.returncode == 0, cp.stderr


# ── MCP tool surface ──────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_tool_generates_script_read_only():
    tool = TOOL_REGISTRY["generate_repro_script"]
    assert tool.is_concurrent_safe is True
    ctx = ToolContext(conv_id="conv_test", agent_id="test-agent")
    out = await tool.execute(
        ctx, {"events": [ev("tool.bash", {"command": "echo hi"}, t_ms=1)], "run_id": "r1"}
    )
    assert out["kind"] == "repro_script"
    assert out["compile_ok"] is True
    assert out["counts"]["compute"] == 1
    assert out["smoke_command"] == "python analysis/repro-r1.py --check"


@pytest.mark.asyncio
async def test_tool_bad_events_returns_error_value():
    tool = TOOL_REGISTRY["generate_repro_script"]
    ctx = ToolContext(conv_id="conv_test", agent_id="test-agent")
    out = await tool.execute(ctx, {"events": "not-a-list"})
    assert out["kind"] == "error"
    assert "list" in out["error"].lower()