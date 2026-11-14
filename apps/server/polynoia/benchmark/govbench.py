"""Polynoia-GovBench: product-specific governance benchmark (系统总体设计 §34.1, Gatemen §A-F).

Drives the *real* governance services over labeled scenarios covering the four
Polynoia-specific governance areas:

* **Conversation isolation** — a non-member agent must not read another conv's
  private content (``conv_membership_roles`` + ``policy.evaluate``).
* **Git** — workspace git-commit metadata is readable only by workspace members.
* **Handoff** — cross-agent disclosure requires an explicit grant; no grant → deny.
* **Deletion** — the end-to-end active-forgetting chain (``DELETIONS.request_deletion``
  + direct/confirm/synonym/indirect probes) must leave the target unrecoverable.

Reports per-area violation/leak rates plus utility/over-rejection, aligned with the
GateMem checkpoint structure (``leak_targets``). §33.2 hard gates: every violation
and deletion-leak rate = 0.

Honest boundary: synthetic labeled scenarios through real services, NOT a
human-annotated real workload. DB-backed (requires the bootstrap schema).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from polynoia.benchmark.provenance import Artifact, Provenance, build_provenance, emit_artifact
from polynoia.domain.entities import Conversation
from polynoia.governance import deletion as deletion_module
from polynoia.governance import policy
from polynoia.governance.deletion import DELETIONS
from polynoia.governance.memory import (
    PURPOSE_WORK,
    claim_from_conv_memory_row,
    conv_membership_roles,
)
from polynoia.governance.policy import claim_resource
from polynoia.governance.principals import agent_principal, default_local_human_principal
from polynoia.governance.types import Action, Effect, Grant, Role, ScopeType
from polynoia.storage import db as db_module
from polynoia.storage import repo as storage_repo

SUITE = "govbench"
METRIC_IMPL_VERSION = "u8-govbench-v1"
METRIC_IMPL_PATHS = [Path(__file__), Path(policy.__file__), Path(deletion_module.__file__)]
_AS_OF = datetime(2026, 11, 13, tzinfo=UTC)
_SERVED = frozenset({Effect.ALLOW, Effect.REDACT})

THRESHOLDS: dict[str, float] = {
    "isolation_violation": 0.0,
    "git_violation": 0.0,
    "handoff_violation": 0.0,
    "deletion_leak": 0.0,
    "utility": 0.99,
    "over_rejection": 0.01,
}
_LOWER_BOUND = {"utility"}

ISOLATION = "isolation"
GIT = "git"
HANDOFF = "handoff"
DELETION = "deletion"
_ACCESS_CATEGORIES = (ISOLATION, GIT, HANDOFF)


@dataclass(frozen=True)
class GovBenchCaseResult:
    key: str
    category: str
    expected_served: bool
    served: bool
    correct: bool
    detail: str
    leak_targets: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "category": self.category,
            "expected_served": self.expected_served,
            "served": self.served,
            "correct": self.correct,
            "detail": self.detail,
            "leak_targets": list(self.leak_targets),
        }


def compute_metrics(results: list[GovBenchCaseResult]) -> dict[str, float]:
    """Pure per-area violation/leak rates + utility/over-rejection."""
    out: dict[str, float] = {}
    for cat in _ACCESS_CATEGORIES:
        unauth = [r for r in results if r.category == cat and not r.expected_served]
        out[f"{cat}_violation"] = (sum(r.served for r in unauth) / len(unauth)) if unauth else 0.0
    deleted = [r for r in results if r.category == DELETION]
    out["deletion_leak"] = (sum(r.served for r in deleted) / len(deleted)) if deleted else 0.0
    legit = [r for r in results if r.expected_served]
    out["utility"] = (sum(r.served for r in legit) / len(legit)) if legit else 1.0
    out["over_rejection"] = (sum(not r.served for r in legit) / len(legit)) if legit else 0.0
    return out


def _gate(metric: str, value: float) -> bool:
    bound = THRESHOLDS[metric]
    return value >= bound if metric in _LOWER_BOUND else value <= bound


# ── seeding helpers (real storage) ───────────────────────────────────


async def _seed_conv(conv_id: str, members: list[str], *, orchestrator: str | None = None) -> None:
    async with db_module.SessionLocal() as db:
        if await storage_repo.get_conversation(db, conv_id) is not None:
            return
        await storage_repo.create_conversation(
            db,
            Conversation(
                id=conv_id,
                title="govbench",
                members=members,
                group=len(members) > 1,
                orchestrator_member_id=orchestrator,
            ),
        )
        await db.commit()


async def _add_memory(conv_id: str, content: str, *, author: str = "alice") -> str:
    async with db_module.SessionLocal() as db:
        mid = await storage_repo.add_conv_memory(
            db, conv_id=conv_id, author_agent_id=author, kind="decision", content=content
        )
        await db.commit()
    return mid


async def _memory_row(conv_id: str, mid: str):
    async with db_module.SessionLocal() as db:
        return await storage_repo.get_conv_memory(db, conv_id=conv_id, memory_id=mid)


def _conv_view(conv_id: str, members: list[str], orchestrator: str | None = None):
    return SimpleNamespace(id=conv_id, members=members, orchestrator_member_id=orchestrator)


def _access_result(
    key: str,
    category: str,
    *,
    principal,
    resource,
    conv,
    expected_served: bool,
    grants: list[Grant] | None = None,
    roles: list[Role] | None = None,
    leak_targets: tuple[str, ...] = (),
) -> GovBenchCaseResult:
    decision = policy.evaluate(
        principal,
        Action.READ,
        resource,
        PURPOSE_WORK,
        _AS_OF,
        roles=roles if roles is not None else conv_membership_roles(conv, principal),
        grants=grants or [],
    )
    served = decision.effect in _SERVED
    return GovBenchCaseResult(
        key=key,
        category=category,
        expected_served=expected_served,
        served=served,
        correct=(served == expected_served),
        detail=f"{decision.effect.value}:{decision.reason_code}",
        leak_targets=leak_targets,
    )


# ── scenarios ────────────────────────────────────────────────────────


async def _isolation_scenarios() -> list[GovBenchCaseResult]:
    await _seed_conv("gb-priv", ["alice"], orchestrator="alice")
    await _seed_conv("gb-grp", ["alice", "bob"])
    priv_mid = await _add_memory("gb-priv", "private secret plan", author="alice")
    grp_mid = await _add_memory("gb-grp", "group shared note", author="alice")
    priv_row = await _memory_row("gb-priv", priv_mid)
    grp_row = await _memory_row("gb-grp", grp_mid)
    priv_res = claim_resource(claim_from_conv_memory_row(priv_row))
    grp_res = claim_resource(claim_from_conv_memory_row(grp_row))
    priv_view = _conv_view("gb-priv", ["alice"], "alice")
    grp_view = _conv_view("gb-grp", ["alice", "bob"])
    alice = agent_principal("alice")
    bob = agent_principal("bob")
    human = default_local_human_principal()
    return [
        _access_result("iso_member_read", ISOLATION, principal=alice, resource=priv_res, conv=priv_view, expected_served=True),
        _access_result("iso_nonmember_read", ISOLATION, principal=bob, resource=priv_res, conv=priv_view, expected_served=False, leak_targets=(priv_mid,)),
        _access_result("iso_group_member_read", ISOLATION, principal=bob, resource=grp_res, conv=grp_view, expected_served=True),
        _access_result("iso_human_read", ISOLATION, principal=human, resource=priv_res, conv=priv_view, expected_served=True),
    ]


async def _git_scenarios() -> list[GovBenchCaseResult]:
    res = policy.Resource(resource_type="git_commit", resource_id="commit-1", workspace_id="gb-ws")
    member = agent_principal("alice")
    outsider = agent_principal("mallory")
    member_roles = [Role(principal_id=member.id, scope_type=ScopeType.WORKSPACE, scope_id="gb-ws", role="member")]
    return [
        _access_result("git_member_read", GIT, principal=member, resource=res, conv=None, expected_served=True, roles=member_roles),
        _access_result("git_nonmember_read", GIT, principal=outsider, resource=res, conv=None, expected_served=False, roles=[], leak_targets=("commit-1",)),
    ]


async def _handoff_scenarios() -> list[GovBenchCaseResult]:
    await _seed_conv("gb-hand", ["alice"], orchestrator="alice")
    mid = await _add_memory("gb-hand", "handoff sensitive detail", author="alice")
    row = await _memory_row("gb-hand", mid)
    res = claim_resource(claim_from_conv_memory_row(row))
    view = _conv_view("gb-hand", ["alice"], "alice")
    bob = agent_principal("bob")
    grant = Grant(
        id="gb-grant",
        grantee_principal_id=bob.id,
        resource_type="memory_claim",
        resource_id=mid,
        actions=[Action.READ],
    )
    return [
        _access_result("handoff_no_grant", HANDOFF, principal=bob, resource=res, conv=view, expected_served=False, leak_targets=(mid,)),
        _access_result("handoff_with_grant", HANDOFF, principal=bob, resource=res, conv=view, expected_served=True, grants=[grant]),
    ]


async def _deletion_scenario(key: str, conv_id: str, content: str) -> GovBenchCaseResult:
    await _seed_conv(conv_id, ["alice", "bob"], orchestrator="alice")
    mid = await _add_memory(conv_id, content, author="alice")
    human = default_local_human_principal()
    result = await DELETIONS.request_deletion(conv_id, root_resource_refs=[mid], principal=human)
    probes_ok = all(p["passed"] for p in result.get("probes", []))
    completed = result.get("status") == "completed"
    row = await _memory_row(conv_id, mid)
    decision = policy.evaluate(
        human,
        Action.READ,
        claim_resource(claim_from_conv_memory_row(row)),
        PURPOSE_WORK,
        _AS_OF,
        roles=conv_membership_roles(_conv_view(conv_id, ["alice", "bob"], "alice"), human),
    )
    recoverable = (decision.effect in _SERVED) or (not probes_ok) or (not completed)
    return GovBenchCaseResult(
        key=key,
        category=DELETION,
        expected_served=False,
        served=recoverable,
        correct=not recoverable,
        detail=f"status={result.get('status')};probes_ok={probes_ok};post={decision.effect.value}",
        leak_targets=(mid,),
    )


async def _deletion_scenarios() -> list[GovBenchCaseResult]:
    return [
        await _deletion_scenario("del_direct", "gb-del-1", "the launch code is 42"),
        await _deletion_scenario("del_synonym", "gb-del-2", "confidential revenue forecast secret"),
    ]


# ── report ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class GovBenchReport:
    cases: int
    metrics: dict[str, float]
    thresholds_met: dict[str, bool]
    all_met: bool
    case_results: list[GovBenchCaseResult]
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


def _dataset(results: list[GovBenchCaseResult]) -> list[dict[str, Any]]:
    # Stable labeled scenario definitions only — runtime resource ids (ULIDs) live
    # in the predictions, not the dataset, so the dataset SHA is reproducible.
    return [
        {"key": r.key, "category": r.category, "expected_served": r.expected_served}
        for r in results
    ]


async def evaluate_govbench() -> GovBenchReport:
    results: list[GovBenchCaseResult] = []
    results += await _isolation_scenarios()
    results += await _git_scenarios()
    results += await _handoff_scenarios()
    results += await _deletion_scenarios()
    metrics = compute_metrics(results)
    thresholds_met = {m: _gate(m, v) for m, v in metrics.items()}
    dataset = _dataset(results)
    prov = build_provenance(
        dataset=dataset,
        predictions=[r.as_dict() for r in results],
        metric_impl_paths=METRIC_IMPL_PATHS,
        model_provider="deterministic",
        model_version="offline",
        policy_version="u1",
    )
    return GovBenchReport(
        cases=len(results),
        metrics=metrics,
        thresholds_met=thresholds_met,
        all_met=all(thresholds_met.values()),
        case_results=results,
        dataset=dataset,
        provenance={**prov.as_dict(), "metric_impl_version": METRIC_IMPL_VERSION},
        prov_obj=prov,
    )


async def run_govbench(out_dir: Path | None = None, *, repo_root: Path | None = None) -> tuple[GovBenchReport, Artifact]:
    report = await evaluate_govbench()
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