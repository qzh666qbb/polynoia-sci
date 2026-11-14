"""U1 Governance control plane (系统总体设计 §9-10, GateMem).

Public surface:
    from polynoia.governance import (
        Principal, RequestEnvelope, PolicyDecision, MemoryClaim,
        resolve_principal, evaluate, claim_resource,
        build_memory_projection,
    )

* ``types``      — domain model (Principal/Role/Relation/Grant/Claim/Envelope)
* ``principals`` — ``"you"`` migration + sender→Principal resolution
* ``policy``     — the unified Policy Decision Point (evaluate)
* ``projection`` — authorized MemoryProjection + monotonic narrowing + staleness
"""

from polynoia.governance.deletion import DELETIONS, DeletionService
from polynoia.governance.fingerprint import (
    governance_fingerprint_fields,
    membership_version,
)
from polynoia.governance.memory import (
    PURPOSE_INSPECT,
    PURPOSE_WORK,
    authorize_conv_memory,
    authorize_memory_rows,
    claim_from_conv_memory_row,
    conv_membership_roles,
)
from polynoia.governance.policy import Resource, claim_resource, evaluate
from polynoia.governance.principals import (
    DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
    agent_principal,
    agent_principal_id,
    default_local_human_principal,
    resolve_principal,
)
from polynoia.governance.projection import (
    MemoryProjection,
    build_memory_projection,
    projection_is_stale,
)
from polynoia.governance.release import (
    ACTION_UI,
    CHANNELS,
    DELETION_EPOCH,
    RELEASE_GATE,
    ChannelSpec,
    DeletionEpochAuthority,
    DeletionEpochSnapshot,
    ReleaseDecision,
    ReleaseGate,
)
from polynoia.governance.types import (
    Action,
    ClaimStatus,
    Effect,
    Grant,
    MemoryClaim,
    PolicyDecision,
    PolicyEvaluation,
    Principal,
    PrincipalKind,
    PrincipalStatus,
    Relation,
    RequestEnvelope,
    Role,
    ScopeType,
    Sensitivity,
)

__all__ = [
    "ACTION_UI",
    "CHANNELS",
    "DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID",
    "DELETIONS",
    "DELETION_EPOCH",
    "PURPOSE_INSPECT",
    "PURPOSE_WORK",
    "RELEASE_GATE",
    "Action",
    "ChannelSpec",
    "ClaimStatus",
    "DeletionEpochAuthority",
    "DeletionEpochSnapshot",
    "DeletionService",
    "Effect",
    "Grant",
    "MemoryClaim",
    "MemoryProjection",
    "PolicyDecision",
    "PolicyEvaluation",
    "Principal",
    "PrincipalKind",
    "PrincipalStatus",
    "Relation",
    "ReleaseDecision",
    "ReleaseGate",
    "RequestEnvelope",
    "Resource",
    "Role",
    "ScopeType",
    "Sensitivity",
    "agent_principal",
    "agent_principal_id",
    "authorize_conv_memory",
    "authorize_memory_rows",
    "build_memory_projection",
    "claim_from_conv_memory_row",
    "claim_resource",
    "conv_membership_roles",
    "default_local_human_principal",
    "evaluate",
    "governance_fingerprint_fields",
    "membership_version",
    "projection_is_stale",
    "resolve_principal",
]