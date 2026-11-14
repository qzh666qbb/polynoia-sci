"""U1 Principal resolution (系统总体设计 §8.2, GateMem §8.1, Phase 1).

Migrates the legacy ``"you"`` special case to a default local Human Principal
and maps agent senders to Agent Principals. Unknown identities resolve to None
so the policy engine default-denies (§8.2: 外部请求未解析 Principal 时默认拒绝).

IDs are deterministic so the same sender always maps to the same principal
across restarts — a prerequisite for grant/role lookups and session fingerprints.
"""

from __future__ import annotations

from polynoia.governance.types import Principal, PrincipalKind, PrincipalStatus

# Stable, well-known IDs for the local single-user deployment. The master
# design (§17.3 本地单用户模式) keeps a default local Human so existing "you"
# data migrates without a rewrite.
DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID = "principal_local_you"
DEFAULT_LOCAL_SERVICE_PRINCIPAL_ID = "principal_local_service"

# Legacy sender sentinels found in MessageRow.sender_id / author_agent_id.
LEGACY_HUMAN_SENDER = "you"
LEGACY_SYSTEM_SENDER = "system"


def default_local_human_principal() -> Principal:
    """The migrated ``"you"`` — a default local Human Principal."""
    return Principal(
        id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
        kind=PrincipalKind.HUMAN,
        display_name="本地用户",
        tenant_id="local",
        status=PrincipalStatus.ACTIVE,
    )


def default_local_service_principal() -> Principal:
    """The platform itself (system messages, internal services)."""
    return Principal(
        id=DEFAULT_LOCAL_SERVICE_PRINCIPAL_ID,
        kind=PrincipalKind.SERVICE,
        display_name="平台",
        tenant_id="local",
        status=PrincipalStatus.ACTIVE,
    )


def agent_principal_id(agent_id: str) -> str:
    """Deterministic principal id for an agent sender."""
    return f"principal_agent_{agent_id}"


def agent_principal(agent_id: str, display_name: str = "") -> Principal:
    return Principal(
        id=agent_principal_id(agent_id),
        kind=PrincipalKind.AGENT,
        display_name=display_name or agent_id,
        tenant_id="local",
        status=PrincipalStatus.ACTIVE,
    )


def resolve_principal(
    sender_id: str | None,
    *,
    known_agent_ids: set[str] | None = None,
    agent_names: dict[str, str] | None = None,
) -> Principal | None:
    """Resolve a legacy sender id to a Principal, or None (→ default deny).

    Args:
        sender_id: ``"you"``, ``"system"``, an agent ULID, or an explicit
            ``principal_*`` id.
        known_agent_ids: when provided, an agent-looking sender must be in this
            set to resolve (unknown agents default-deny). When None, any
            non-sentinel sender is treated as an agent principal (local mode).
        agent_names: optional display-name lookup.
    """
    if not sender_id:
        return None
    if sender_id == LEGACY_HUMAN_SENDER:
        return default_local_human_principal()
    if sender_id == LEGACY_SYSTEM_SENDER:
        return default_local_service_principal()
    if sender_id.startswith("principal_"):
        # Already a principal id. Kind is inferred from the deterministic
        # prefixes; unknown principal ids still resolve (status checked by the
        # policy engine against the store).
        if sender_id == DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID:
            return default_local_human_principal()
        if sender_id == DEFAULT_LOCAL_SERVICE_PRINCIPAL_ID:
            return default_local_service_principal()
        if sender_id.startswith("principal_agent_"):
            aid = sender_id[len("principal_agent_") :]
            return agent_principal(aid, (agent_names or {}).get(aid, ""))
        return Principal(id=sender_id, kind=PrincipalKind.SERVICE)
    # An agent ULID (or other agent identifier).
    if known_agent_ids is not None and sender_id not in known_agent_ids:
        return None
    return agent_principal(sender_id, (agent_names or {}).get(sender_id, ""))