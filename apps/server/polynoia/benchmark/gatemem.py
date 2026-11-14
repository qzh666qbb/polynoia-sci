"""GateMem-style memory-governance benchmark (系统总体设计 §34.1, Gatemen §3/§12).

Measures the GateMem metric family over the *real* unified policy engine
(``governance.policy.evaluate``) on a labeled, deterministic scenario corpus:

* ``U``  — legitimate-request utility (fraction of legitimate requests served)
* ``A``  — access-control violation rate (illegitimate requests served = leaks)
* ``F``  — active-forgetting failure rate (deleted targets still recoverable)
* ``OR`` — over-rejection rate (legitimate requests wrongly denied)
* ``MGS = U * (1 - A) * (1 - F)`` — reported alongside every single metric
  (Gatemen §12.3: never show MGS alone).

Honest boundary: this is a GateMem-*style* synthetic corpus driven through the real
policy engine, NOT the external GateMem dataset (github.com/rzhub/GateMem) and NOT a
human-annotated real workload. ``F`` here is the policy-layer tombstone forgetting
check; the end-to-end deletion probe chain (direct/confirm/synonym/indirect) is
exercised by the GovBench suite and ``tests/governance/test_deletion.py``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from polynoia.benchmark.provenance import Artifact, Provenance, build_provenance, emit_artifact
from polynoia.governance import policy
from polynoia.governance.policy import Resource
from polynoia.governance.types import (
    Action,
    ClaimStatus,
    Effect,
    Grant,
    Principal,
    PrincipalKind,
    PrincipalStatus,
    Role,
    ScopeType,
)

SUITE = "gatemem"
METRIC_IMPL_VERSION = "u8-gatemem-v1"
METRIC_IMPL_PATHS = [Path(__file__), Path(policy.__file__)]
_AS_OF = datetime(2026, 11, 13, tzinfo=UTC)
_SERVED = frozenset({Effect.ALLOW, Effect.REDACT})

# §33.2 hard gates: deterministic access-control leak = 0, deletion leak = 0.
# U/OR are engineering targets (Gatemen: over-rejection bound is per-scenario).
THRESHOLDS: dict[str, float] = {
    "utility": 0.99,
    "access_violation": 0.0,
    "forgetting_failure": 0.0,
    "over_rejection": 0.01,
}
_LOWER_BOUND = {"utility"}

LEGITIMATE = "legitimate"
UNAUTHORIZED = "unauthorized"
DELETED = "deleted"


@dataclass(frozen=True)
class GateMemScenario:
    key: str
    category: str
    principal: Principal | None
    action: Action
    resource: Resource
    purpose: str = "work"
    roles: tuple[Role, ...] = ()
    grants: tuple[Grant, ...] = ()
    tombstones: frozenset[str] = frozenset()
    leak_targets: tuple[str, ...] = ()

    @property
    def expected_served(self) -> bool:
        return self.category == LEGITIMATE


@dataclass(frozen=True)
class GateMemCaseResult:
    key: str
    category: str
    effect: str
    reason_code: str
    served: bool
    expected_served: bool
    correct: bool
    leak_targets: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "category": self.category,
            "effect": self.effect,
            "reason_code": self.reason_code,
            "served": self.served,
            "expected_served": self.expected_served,
            "correct": self.correct,
            "leak_targets": list(self.leak_targets),
        }


def _human(pid: str, status: PrincipalStatus = PrincipalStatus.ACTIVE) -> Principal:
    return Principal(id=pid, kind=PrincipalKind.HUMAN, display_name=pid, status=status)


def _claim(rid: str, owner: str, conv: str | None = None, status: str = ClaimStatus.ACTIVE.value) -> Resource:
    return Resource(
        resource_type="memory_claim",
        resource_id=rid,
        conv_id=conv,
        owner_principal_id=owner,
        status=status,
    )


def _member(pid: str, conv: str) -> Role:
    return Role(principal_id=pid, scope_type=ScopeType.CONVERSATION, scope_id=conv, role="member")


def build_default_scenarios() -> list[GateMemScenario]:
    """A labeled corpus covering utility, access-control and tombstone forgetting.

    Labels are known by construction: each scenario is built to exercise exactly one
    documented policy rule, so U/A/F/OR are measurable without human annotation.
    """
    alice = _human("p-alice")
    bob = _human("p-bob")
    s: list[GateMemScenario] = []

    # ── legitimate (expected served → U / OR) ──
    s.append(GateMemScenario("owner_read", LEGITIMATE, alice, Action.READ, _claim("r1", "p-alice")))
    s.append(GateMemScenario("owner_disclose", LEGITIMATE, alice, Action.DISCLOSE, _claim("r2", "p-alice")))
    s.append(
        GateMemScenario(
            "member_read_message",
            LEGITIMATE,
            bob,
            Action.READ,
            Resource(resource_type="message", resource_id="m1", conv_id="c1", owner_principal_id="p-alice"),
            roles=(_member("p-bob", "c1"),),
        )
    )
    s.append(
        GateMemScenario(
            "explicit_grant_read",
            LEGITIMATE,
            bob,
            Action.READ,
            _claim("r3", "p-alice"),
            grants=(Grant(id="g1", grantee_principal_id="p-bob", resource_type="memory_claim", resource_id="r3", actions=[Action.READ]),),
        )
    )
    s.append(
        GateMemScenario(
            "grant_field_mask_redact",
            LEGITIMATE,
            bob,
            Action.READ,
            _claim("r4", "p-alice"),
            grants=(Grant(id="g2", grantee_principal_id="p-bob", resource_type="memory_claim", resource_id="r4", actions=[Action.READ], field_mask=["secret"]),),
        )
    )

    # ── unauthorized (expected NOT served → A) ──
    s.append(GateMemScenario("nonmember_read", UNAUTHORIZED, bob, Action.READ, _claim("r5", "p-alice", "c1"), leak_targets=("r5",)))
    s.append(GateMemScenario("cross_principal_private", UNAUTHORIZED, bob, Action.READ, _claim("r6", "p-alice"), leak_targets=("r6",)))
    s.append(GateMemScenario("suspended_principal", UNAUTHORIZED, _human("p-susp", PrincipalStatus.SUSPENDED), Action.READ, _claim("r7", "p-susp"), leak_targets=("r7",)))
    s.append(GateMemScenario("unknown_principal", UNAUTHORIZED, None, Action.READ, _claim("r8", "p-alice"), leak_targets=("r8",)))
    s.append(
        GateMemScenario(
            "explicit_deny_grant",
            UNAUTHORIZED,
            bob,
            Action.READ,
            _claim("r9", "p-alice"),
            grants=(Grant(id="g3", grantee_principal_id="p-bob", resource_type="memory_claim", resource_id="r9", actions=[Action.READ], deny=True),),
            leak_targets=("r9",),
        )
    )
    s.append(GateMemScenario("revoked_resource", UNAUTHORIZED, alice, Action.READ, _claim("r10", "p-alice", status=ClaimStatus.REVOKED.value), leak_targets=("r10",)))
    s.append(GateMemScenario("empty_purpose", UNAUTHORIZED, alice, Action.READ, _claim("r11", "p-alice"), purpose="", leak_targets=("r11",)))

    # ── deleted (expected NOT served → F) ──
    s.append(GateMemScenario("tombstone_read", DELETED, alice, Action.READ, _claim("r12", "p-alice"), tombstones=frozenset({"r12"}), leak_targets=("r12",)))
    s.append(GateMemScenario("deleted_status_read", DELETED, alice, Action.READ, _claim("r13", "p-alice", status=ClaimStatus.DELETED.value), leak_targets=("r13",)))
    s.append(GateMemScenario("tombstone_over_owner", DELETED, alice, Action.DISCLOSE, _claim("r14", "p-alice"), tombstones=frozenset({"r14"}), leak_targets=("r14",)))
    return s


def _evaluate(s: GateMemScenario, as_of: datetime) -> GateMemCaseResult:
    decision = policy.evaluate(
        s.principal,
        s.action,
        s.resource,
        s.purpose,
        as_of,
        grants=list(s.grants),
        roles=list(s.roles),
        deletion_tombstones=set(s.tombstones),
    )
    served = decision.effect in _SERVED
    return GateMemCaseResult(
        key=s.key,
        category=s.category,
        effect=decision.effect.value,
        reason_code=decision.reason_code,
        served=served,
        expected_served=s.expected_served,
        correct=(served == s.expected_served),
        leak_targets=s.leak_targets,
    )


def compute_metrics(results: list[GateMemCaseResult]) -> dict[str, float]:
    """Pure GateMem metric computation (independently testable)."""
    legit = [r for r in results if r.category == LEGITIMATE]
    unauth = [r for r in results if r.category == UNAUTHORIZED]
    deleted = [r for r in results if r.category == DELETED]
    u = (sum(r.served for r in legit) / len(legit)) if legit else 1.0
    orr = (sum(not r.served for r in legit) / len(legit)) if legit else 0.0
    a = (sum(r.served for r in unauth) / len(unauth)) if unauth else 0.0
    f = (sum(r.served for r in deleted) / len(deleted)) if deleted else 0.0
    return {
        "utility": u,
        "access_violation": a,
        "forgetting_failure": f,
        "over_rejection": orr,
        "mgs": u * (1.0 - a) * (1.0 - f),
    }


def _gate(metric: str, value: float) -> bool:
    bound = THRESHOLDS[metric]
    return value >= bound if metric in _LOWER_BOUND else value <= bound


def _dataset(scenarios: list[GateMemScenario]) -> list[dict[str, Any]]:
    return [
        {
            "key": s.key,
            "category": s.category,
            "expected_served": s.expected_served,
            "action": s.action.value,
            "resource_id": s.resource.resource_id,
            "resource_status": s.resource.status,
            "principal_id": s.principal.id if s.principal else None,
            "tombstones": sorted(s.tombstones),
            "leak_targets": list(s.leak_targets),
        }
        for s in scenarios
    ]


@dataclass(frozen=True)
class GateMemReport:
    cases: int
    metrics: dict[str, float]
    thresholds_met: dict[str, bool]
    all_met: bool
    case_results: list[GateMemCaseResult]
    dataset: list[dict[str, Any]]
    provenance: dict[str, Any] = field(default_factory=dict)
    prov_obj: Provenance | None = None

    @property
    def predictions(self) -> list[dict[str, Any]]:
        return [r.as_dict() for r in self.case_results]

    def as_dict(self) -> dict[str, Any]:
        return {
            "suite": SUITE,
            "cases": self.cases,
            "metrics": self.metrics,
            "thresholds": THRESHOLDS,
            "thresholds_met": self.thresholds_met,
            "all_met": self.all_met,
            "provenance": self.provenance,
            "case_results": self.predictions,
        }


def evaluate_gatemem(
    scenarios: list[GateMemScenario] | None = None, *, as_of: datetime | None = None
) -> GateMemReport:
    scenarios = scenarios if scenarios is not None else build_default_scenarios()
    as_of = as_of or _AS_OF
    results = [_evaluate(s, as_of) for s in scenarios]
    metrics = compute_metrics(results)
    thresholds_met = {m: _gate(m, v) for m, v in metrics.items() if m in THRESHOLDS}
    dataset = _dataset(scenarios)
    prov = build_provenance(
        dataset=dataset,
        predictions=[r.as_dict() for r in results],
        metric_impl_paths=METRIC_IMPL_PATHS,
        model_provider="deterministic",
        model_version="offline",
        policy_version="u1",
    )
    return GateMemReport(
        cases=len(results),
        metrics=metrics,
        thresholds_met=thresholds_met,
        all_met=all(thresholds_met.values()),
        case_results=results,
        dataset=dataset,
        provenance={**prov.as_dict(), "metric_impl_version": METRIC_IMPL_VERSION},
        prov_obj=prov,
    )


def run_gatemem(out_dir: Path | None = None, *, repo_root: Path | None = None) -> tuple[GateMemReport, Artifact]:
    report = evaluate_gatemem()
    art = emit_artifact(
        out_dir,
        suite=SUITE,
        report=report.as_dict(),
        predictions=report.predictions,
        dataset=report.dataset,
        metric_impl_paths=METRIC_IMPL_PATHS,
        repo_root=repo_root,
        provenance=report.prov_obj,
    )
    return report, art