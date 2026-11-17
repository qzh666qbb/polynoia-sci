"""Tool-invocation interception chain: semantic phase contract (LingFrame P1-2).

Pattern borrowed from LingFrame §3.5 FilterPhase (Apache-2.0) — REWRITTEN for
Python, not copied: intercept points ordered by SEMANTIC phase (not magic
numbers) + a startup fail-fast order contract. Polynoia's decision layers
(tool_policy role gate, approval_policy classifier + L3 floor, GateMem PDP /
pre-effect gate) are already stronger than LingFrame's permission model; this
module ONLY declares and asserts their ORDER. It changes no decision logic and
gates no call at runtime — the contract is verified once at boot.

Honest boundary: the real chain is implicit across mcp/server.py (role gate,
execution, audit), mcp/approval.py (preflight, param binding), approval_policy.py
(classifier: L3 floor before the full_access short-circuit) and mcp/effect_bypass.py
(PDP pre-effect gate). PHASE_SITES is the single declarative map of phase → code
anchor; a new intercept point must declare a phase here. The startup probe pins
the one safety-critical invariant behaviorally (L3 fires in full_access), so a
future reordering of the classifier fails boot rather than silently weakening it.
"""
from __future__ import annotations

from enum import StrEnum


class InterceptOrderError(RuntimeError):
    """The declared interception order contract is violated (fail-fast at boot)."""


class InterceptPhase(StrEnum):
    ROLE_GATE = "role_gate"
    PREFLIGHT = "preflight"
    APPROVAL = "approval"
    L3_FLOOR = "l3_floor"
    FULL_ACCESS_SHORTCIRCUIT = "full_access_shortcircuit"
    PARAM_BINDING = "param_binding"
    PDP_EFFECT_GUARD = "pdp_effect_guard"
    EXECUTION = "execution"
    AUDIT = "audit"


# The linear spine a tool call passes through (top-level intercept points).
CHAIN: tuple[InterceptPhase, ...] = (
    InterceptPhase.ROLE_GATE,
    InterceptPhase.PREFLIGHT,
    InterceptPhase.APPROVAL,
    InterceptPhase.PARAM_BINDING,
    InterceptPhase.PDP_EFFECT_GUARD,
    InterceptPhase.EXECUTION,
    InterceptPhase.AUDIT,
)

# Classifier-internal sub-phases: the L3 high-risk floor is evaluated BEFORE the
# full_access short-circuit (approval_policy._classify_mode). This is the one
# safety-critical order invariant — full_access must never bypass the L3 floor.
APPROVAL_SUBPHASES: tuple[InterceptPhase, ...] = (
    InterceptPhase.L3_FLOOR,
    InterceptPhase.FULL_ACCESS_SHORTCIRCUIT,
)

# Declarative (earlier, later) order constraints over the whole phase set.
ORDER_INVARIANTS: frozenset[tuple[InterceptPhase, InterceptPhase]] = frozenset({
    (InterceptPhase.ROLE_GATE, InterceptPhase.APPROVAL),
    (InterceptPhase.PREFLIGHT, InterceptPhase.EXECUTION),
    (InterceptPhase.L3_FLOOR, InterceptPhase.FULL_ACCESS_SHORTCIRCUIT),
    (InterceptPhase.APPROVAL, InterceptPhase.EXECUTION),
    (InterceptPhase.PARAM_BINDING, InterceptPhase.EXECUTION),
    (InterceptPhase.PDP_EFFECT_GUARD, InterceptPhase.EXECUTION),
    (InterceptPhase.EXECUTION, InterceptPhase.AUDIT),
})

# phase → real code anchor. A new intercept point MUST declare its phase here.
PHASE_SITES: dict[InterceptPhase, str] = {
    InterceptPhase.ROLE_GATE: "mcp/server.py:run_server (tools_for_role + role_tools.get)",
    InterceptPhase.PREFLIGHT: "mcp/approval.py:preflight",
    InterceptPhase.APPROVAL: "approval_policy.py:classify_tool (api/tool_permissions.py:prepare)",
    InterceptPhase.L3_FLOOR: "approval_policy.py:_classify_mode (high_risk_shell)",
    InterceptPhase.FULL_ACCESS_SHORTCIRCUIT: "approval_policy.py:_classify_mode (full_access)",
    InterceptPhase.PARAM_BINDING: "mcp/approval.py:ToolApproval.consume (arguments_digest)",
    InterceptPhase.PDP_EFFECT_GUARD: "mcp/effect_bypass.py:_pre_effect_gate (RELEASE_GATE.evaluate)",
    InterceptPhase.EXECUTION: "mcp/server.py:_execute_bounded (impl.execute)",
    InterceptPhase.AUDIT: "mcp/tools.py:ToolContext.append_audit",
}


def _has_cycle() -> bool:
    """Kahn topological sort over the invariant graph: a cycle means the declared
    order is unsatisfiable (no linearization exists)."""
    nodes = {p for pair in ORDER_INVARIANTS for p in pair}
    adj: dict[InterceptPhase, set[InterceptPhase]] = {n: set() for n in nodes}
    indeg: dict[InterceptPhase, int] = {n: 0 for n in nodes}
    for earlier, later in ORDER_INVARIANTS:
        if later not in adj[earlier]:
            adj[earlier].add(later)
            indeg[later] += 1
    queue = [n for n in nodes if indeg[n] == 0]
    seen = 0
    while queue:
        node = queue.pop()
        seen += 1
        for nxt in adj[node]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                queue.append(nxt)
    return seen != len(nodes)


def _order_violations() -> list[str]:
    """Structural consistency of the declared contract (pure, no I/O)."""
    problems: list[str] = []
    if len(set(CHAIN)) != len(CHAIN):
        problems.append("CHAIN contains duplicate phases")
    for phase in InterceptPhase:
        if phase not in PHASE_SITES:
            problems.append(f"phase {phase.value} has no declared PHASE_SITES anchor")
    if _has_cycle():
        problems.append("ORDER_INVARIANTS contain a cycle")
    chain_pos = {p: i for i, p in enumerate(CHAIN)}
    sub_pos = {p: i for i, p in enumerate(APPROVAL_SUBPHASES)}
    for earlier, later in ORDER_INVARIANTS:
        if earlier in chain_pos and later in chain_pos and chain_pos[earlier] >= chain_pos[later]:
            problems.append(f"CHAIN violates {earlier.value} before {later.value}")
        if earlier in sub_pos and later in sub_pos and sub_pos[earlier] >= sub_pos[later]:
            problems.append(f"APPROVAL_SUBPHASES violates {earlier.value} before {later.value}")
    return problems


def verify_order_contract() -> None:
    """Fail-fast if the declared phase table is internally inconsistent. This is
    the structural half of the contract; it never inspects or alters decisions."""
    problems = _order_violations()
    if problems:
        raise InterceptOrderError("; ".join(problems))


def assert_l3_floor_before_full_access() -> None:
    """Behavioral pin of the safety-critical invariant: the L3 high-risk floor
    fires BEFORE the full_access short-circuit. Probes the real classifier with
    irreversible / host-level / external-publish commands in full_access mode.
    Respects the documented kill switch (runtime_effect_guard_enabled=0 removes
    the floor on purpose, so the order invariant is only asserted when it is on)."""
    from polynoia.approval_policy import classify_tool
    from polynoia.settings import settings

    if not getattr(settings, "runtime_effect_guard_enabled", True):
        return
    for command in ("rm -rf /", "git push origin main", "sudo shutdown -h now"):
        decision = classify_tool("full_access", "bash", {"command": command})
        if not decision.ask:
            raise InterceptOrderError(
                "L3 floor did not fire before the full_access short-circuit for "
                f"{command!r}; high_risk_shell must precede the unrestricted return"
            )


def assert_intercept_contract() -> None:
    """Startup fail-fast entry point: verify the declared order contract AND pin
    the L3-before-full_access invariant against the real classifier. Raises
    InterceptOrderError on violation (blocks boot); changes no decision logic."""
    verify_order_contract()
    assert_l3_floor_before_full_access()