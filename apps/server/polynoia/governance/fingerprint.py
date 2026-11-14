"""U1 Harness binding governance fingerprint (系统总体设计 §36.2, GateMem).

Adds governance fields to the Harness session fingerprint so a binding cannot
resume across a governance change. The pool merges these into its existing
bootstrap fingerprint; any change bumps the hash → the pool rebuilds the
bootstrap with a fresh authorized projection instead of resuming a stale
provider context (the Harness-level analogue of §10.6 projection staleness).

Fields:
* ``principal_id``       — the resolved governance identity of the lane.
* ``policy_version``     — the unified policy engine version.
* ``grant_version``      — explicit-grant generation (local mode: "0").
* ``membership_version`` — hash of conv members + orchestrator; changes when
                           membership changes → no resume.
* ``deletion_epoch``     — deletion authority generation (U-deletion: "0" now).
"""

from __future__ import annotations

import hashlib
from typing import Any

from polynoia.governance.principals import agent_principal_id

# Bump when the unified policy semantics change. Distinct from the pool's legacy
# bootstrap-semantics "policy" key; both coexist in the fingerprint.
POLICY_VERSION = "u1"


def membership_version(conv: Any) -> str:
    """Stable hash of conversation membership + orchestrator designation."""
    members = sorted(getattr(conv, "members", None) or [])
    orch = getattr(conv, "orchestrator_member_id", None) or ""
    blob = f"{','.join(members)}|{orch}".encode()
    return hashlib.sha256(blob).hexdigest()[:16]


def governance_fingerprint_fields(
    *,
    agent_id: str,
    conv: Any,
    policy_version: str = POLICY_VERSION,
    grant_version: str = "0",
    deletion_epoch: str = "0",
) -> dict[str, str]:
    """Governance fields to merge into the Harness bootstrap fingerprint."""
    return {
        "principal_id": agent_principal_id(agent_id),
        "policy_version": policy_version,
        "grant_version": grant_version,
        "membership_version": membership_version(conv) if conv is not None else "0",
        "deletion_epoch": deletion_epoch,
    }