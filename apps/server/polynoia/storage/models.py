"""SQLAlchemy 2 declarative models for Polynoia core entities.

These mirror the Pydantic schemas in ``polynoia.domain.entities`` but with
SQL-specific concerns:

* ULID stored as ``String(26)`` PK
* List fields (members, caps, tools_whitelist, etc.) stored as JSON columns
* Foreign keys with cascade on delete
* ``Message.payload`` stored as JSON (the 12-card discriminated union;
  parsing back into ``MessagePayload`` happens at the application layer)

Naming convention: ``XxxRow`` (e.g. ``AgentRow``) to keep them distinct from
the Pydantic ``Xxx`` business models — converters live in ``polynoia.storage.repo``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from polynoia.storage.db import Base


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# ── Provider ─────────────────────────────────────────────────────────


class ProviderRow(Base):
    __tablename__ = "providers"

    # short id, e.g. "claude" / "codex" / "openai"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    vendor: Mapped[str] = mapped_column(String(128), nullable=False)
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    online: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    color: Mapped[str] = mapped_column(String(16), default="#7A5AE0", nullable=False)
    bg: Mapped[str] = mapped_column(String(16), default="#EFE9FB", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


# ── Agent ────────────────────────────────────────────────────────────


class AgentRow(Base):
    __tablename__ = "agents"

    id: Mapped[str] = mapped_column(String(26), primary_key=True)  # ULID
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    role: Mapped[str | None] = mapped_column(String(128), nullable=True)
    provider: Mapped[str] = mapped_column(
        String(64), ForeignKey("providers.id", ondelete="RESTRICT"), nullable=False
    )
    handle: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    initials: Mapped[str] = mapped_column(String(8), nullable=False)
    color: Mapped[str] = mapped_column(String(16), nullable=False)
    bg: Mapped[str] = mapped_column(String(16), nullable=False)
    tagline: Mapped[str | None] = mapped_column(String(256), nullable=True)
    caps: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    online: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    custom: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    system_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    tools_whitelist: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    # Contact-level skills: [{name, instructions, description?}] — injected into
    # the agent's identity/system prompt at turn time.
    skills: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    # Runtime MCP tool role. Kept for compatibility with existing contact rows;
    # the adapter resolves the effective role from conversation structure.
    # Values: orchestrator | group_member | generalist.
    tool_role: Mapped[str] = mapped_column(
        String(16),
        default="generalist",
        nullable=False,
    )
    # NOTE: network proxy is NOT a per-contact knob. Egress (HTTP_PROXY) follows
    # the adapter's LLM endpoint, which is host/adapter-level (~/.claude/settings
    # .json etc.) — so proxy lives on OnboardedAdapterRow, shared by all contacts
    # of that adapter. See the proxy columns there.
    setup: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    human: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    foreign_from: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


# ── Server ───────────────────────────────────────────────────────────


class ServerRow(Base):
    __tablename__ = "servers"

    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    endpoint: Mapped[str] = mapped_column(String(512), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # embedded|remote|tunnel
    online: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    auth_token: Mapped[str | None] = mapped_column(Text, nullable=True)  # encrypt at rest P1+
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


# ── Workspace ────────────────────────────────────────────────────────


class WorkspaceRow(Base):
    __tablename__ = "workspaces"

    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    server_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("servers.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    desc: Mapped[str | None] = mapped_column(Text, nullable=True)
    repo: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # Custom workspace: absolute path to a real dir on this server (None = auto sandbox).
    path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    # Integration branch sub-agents branch from + merge into (None until bootstrap resolves).
    integration_branch: Mapped[str | None] = mapped_column(String(128), nullable=True)
    color: Mapped[str] = mapped_column(String(16), default="#E07A3C", nullable=False)
    role: Mapped[str] = mapped_column(String(16), default="Owner", nullable=False)
    members: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    # Default merge mode inherited by new convs in this workspace.
    # "auto"   → orchestrator runs git_merge after sub-tasks finish
    # "manual" → every edit_file is gated by user approval (per-edit)
    default_merge_mode: Mapped[str] = mapped_column(String(16), default="auto", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)

    conversations: Mapped[list["ConversationRow"]] = relationship(
        "ConversationRow", cascade="all, delete-orphan", back_populates="workspace"
    )


# ── Conversation ─────────────────────────────────────────────────────


class ConversationRow(Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    workspace_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    members: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    direct: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    group: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    orchestrator_profile: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Per-conv role assignment for each member (agent_id → free-text role).
    member_roles: Mapped[dict[str, str]] = mapped_column(JSON, default=dict, nullable=False)
    # Designated orchestrator. Required for every GROUP conv (enforced at
    # creation); None only for direct (1:1) convs. Nullable here because directs
    # legitimately have none — the group invariant is enforced in the API/dispatch.
    orchestrator_member_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pinned: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    unread: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    draft_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    draft_attachments: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=list, nullable=False
    )
    # Merge gate. Manual is retained only for legacy rows; new conversations
    # are pinned to auto by the API.
    merge_mode: Mapped[str] = mapped_column(String(16), default="auto", nullable=False)
    # Tool approval is independent of branch merging and OS isolation.
    approval_mode: Mapped[str] = mapped_column(String(16), default="auto", nullable=False)
    # Research stage hint (literature/design/experiment/analysis/writing/delivery).
    # Set by the orchestrator at human-confirmed stage handoffs; biases which
    # memory kinds the context composer surfaces first. None = no bias.
    stage: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=_utcnow, onupdate=_utcnow, nullable=False
    )
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    workspace: Mapped[WorkspaceRow | None] = relationship(
        "WorkspaceRow", back_populates="conversations"
    )
    messages: Mapped[list["MessageRow"]] = relationship(
        "MessageRow", cascade="all, delete-orphan", back_populates="conversation"
    )
    pins: Mapped[list["PinRow"]] = relationship(
        "PinRow", cascade="all, delete-orphan", back_populates="conversation"
    )


class ToolApprovalRow(Base):
    """One immutable tool request and a single-use execution authorization.

    Kept separate from the legacy pending-edit/merge-conflict workflows.
    The callback capability digest scopes requests to the originating MCP turn.
    """

    __tablename__ = "tool_approvals"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    conv_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    capability_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(64), nullable=False)
    args_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    args_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# ── Pin ──────────────────────────────────────────────────────────────


class PinRow(Base):
    __tablename__ = "pins"

    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    conv_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # doc|color|user|ref
    label: Mapped[str] = mapped_column(String(256), nullable=False)
    ref: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)

    conversation: Mapped[ConversationRow] = relationship("ConversationRow", back_populates="pins")


# ── Message ──────────────────────────────────────────────────────────


MESSAGE_ID_MAX_LENGTH = 64


class MessageRow(Base):
    __tablename__ = "messages"

    # Server-generated ULIDs are 26 chars; client-preallocated user-message ids
    # currently use ``u-<UUID>`` (38 chars). Keep room for both identities.
    id: Mapped[str] = mapped_column(String(MESSAGE_ID_MAX_LENGTH), primary_key=True)
    conv_id: Mapped[str] = mapped_column(
        String(26),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sender_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)  # MessagePayload union
    # User can pin a single message ("important question / answer") to elevate
    # it in context recall + L3 ledger. Separate from PinRow (workspace-level
    # long-term context like docs / brand colors).
    pinned: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Reply-to threading: message id being replied to (no FK to keep
    # cascade-delete on the conv simple). Frontend renders a "回复 @X" header.
    in_reply_to: Mapped[str | None] = mapped_column(String(MESSAGE_ID_MAX_LENGTH), nullable=True)
    # Code checkpoint: the workspace main HEAD sha at the moment this message was
    # created (only stamped for workspace convs). Lets「回到这个对话」restore the
    # code to the state at this point (Cursor-checkpoint style). Null = DM / no
    # workspace / pre-feature message.
    code_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # Per-turn grouping id (one per run_adapter_turn) — ADR-024. First-class
    # indexed column so the renderer can keep a turn's parts contiguous and so we
    # can query by turn without re-scanning the payload JSON blob. Mirrors the id
    # also stamped into the payload (`_stamp_turn`); append_message lifts it here.
    # Indexed because pagination/anchor logic groups by it. Null for pre-turn_id
    # rows and for user-side / out-of-turn cards with no owning turn.
    turn_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=_utcnow, nullable=False, index=True
    )

    conversation: Mapped[ConversationRow] = relationship(
        "ConversationRow", back_populates="messages"
    )


class ProcessRunRow(Base):
    __tablename__ = "process_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    conv_id: Mapped[str] = mapped_column(
        String(26),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    message_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    command: Mapped[str] = mapped_column(Text, nullable=False)
    cwd: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    label: Mapped[str | None] = mapped_column(String(160), nullable=True)
    mode: Mapped[str] = mapped_column(String(16), default="blocking", nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="starting", nullable=False)
    pid: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pgid: Mapped[int | None] = mapped_column(Integer, nullable=True)
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tail: Mapped[str] = mapped_column(Text, default="", nullable=False)
    log_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# ── Canonical domain streams ────────────────────────────────────────


class PolynoiaTurnRow(Base):
    """One retryable Polynoia agent turn.

    Retries reference this row, never an arbitrary message/tool-card id.
    """

    __tablename__ = "polynoia_turns"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    conv_id: Mapped[str] = mapped_column(
        String(26),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    user_message_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    parent_turn_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    retry_of_turn_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(16), default="running", nullable=False, index=True)
    input_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    start_commit_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    end_commit_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class HarnessSessionRow(Base):
    """Durable binding between one Polynoia agent lane and provider session."""

    __tablename__ = "harness_sessions"

    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    conv_id: Mapped[str] = mapped_column(
        String(26),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    adapter_id: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str | None] = mapped_column(String(160), nullable=True)
    workspace_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    acp_session_id: Mapped[str] = mapped_column(String(256), nullable=False)
    generation: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    state: Mapped[str] = mapped_column(String(16), default="idle", nullable=False, index=True)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    delivered_through_seq: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    capabilities: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=_utcnow,
        onupdate=_utcnow,
        nullable=False,
    )

    __table_args__ = (
        Index("ux_harness_sessions_conv_agent", "conv_id", "agent_id", unique=True),
    )


class ConversationEventRow(Base):
    """Canonical, append-only Conversation Stream domain event."""

    __tablename__ = "conversation_events"

    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    conv_id: Mapped[str] = mapped_column(
        String(26),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    turn_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    actor_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    message_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    task_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    commit_sha: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)

    __table_args__ = (Index("ux_conversation_events_conv_seq", "conv_id", "seq", unique=True),)


class WorkspaceEventRow(Base):
    """Canonical, append-only Workspace Stream domain event."""

    __tablename__ = "workspace_events"

    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    conv_id: Mapped[str | None] = mapped_column(String(26), nullable=True, index=True)
    turn_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    actor_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    message_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    commit_sha: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)

    __table_args__ = (Index("ux_workspace_events_ws_seq", "workspace_id", "seq", unique=True),)


class BenchmarkRunRow(Base):
    """One benchmark execution: a testkit case driven end-to-end by ONE agent
    (contact + model) and scored by that case's acceptance script. Feeds the
    agent quality profile and the quality panel's case × model matrix."""

    __tablename__ = "benchmark_runs"

    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    case_key: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    adapter_id: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    conv_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    workspace_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="running", nullable=False)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)  # 0..1
    checks: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ConvMemoryRow(Base):
    """Shared, conv-scoped memory (ADR-014, inspired by RuFlo's shared context).

    A curated store of cross-agent facts — the locked handoff contract, key
    decisions, delivered artifacts — that the context assembler injects into
    EVERY turn's prompt so teammates don't re-derive or contradict each other.
    Distinct from MessageRow (the chat timeline) and PinRow (workspace-level
    long-term context). P1 keeps it simple text rows; no vector search yet.
    """

    __tablename__ = "conv_memory"
    __table_args__ = (
        Index("ix_conv_memory_conv_status_created", "conv_id", "status", "created_at"),
        Index(
            "ix_conv_memory_author_status_created",
            "author_agent_id",
            "status",
            "created_at",
        ),
        # A memory row can have at most one immutable successor. The conditional
        # UPDATE in the repo handles ordinary races; this is the final DB guard.
        Index("ux_conv_memory_supersedes_id", "supersedes_id", unique=True),
    )

    id: Mapped[str] = mapped_column(String(26), primary_key=True)  # ULID
    conv_id: Mapped[str] = mapped_column(
        String(26),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Who recorded it ("you" / an agent ULID). Indexed: shared.py's agent-level
    # memory read (list_agent_memory) filters by this across all convs.
    author_agent_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # contract | decision | artifact | finding | episode — drives rendering/grouping.
    kind: Mapped[str] = mapped_column(String(32), nullable=False, default="decision")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # Evidence metadata for research memory cards (finding/episode):
    # {confidence, evidence_paths, boundaries, retrieval_hints}. Null otherwise.
    evidence: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", index=True
    )
    origin: Mapped[str] = mapped_column(String(16), nullable=False, default="legacy")
    source_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    supersedes_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    status_changed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=_utcnow, nullable=False, index=True
    )


# ── Literature (科研文献库) ──────────────────────────────────────────
class LiteratureRow(Base):
    """One paper/reference in a workspace's literature library.

    Metadata lives here; the PDF bytes and extracted full text live on disk
    (pdf_path / text_path) so the DB stays small. workspace_id=None marks the
    global (personal) library outside any project.
    """

    __tablename__ = "literature"
    __table_args__ = (
        Index("ix_literature_ws_created", "workspace_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(26), primary_key=True)  # ULID
    workspace_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    authors: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    venue: Mapped[str | None] = mapped_column(String(256), nullable=True)
    doi: Mapped[str | None] = mapped_column(String(128), nullable=True)
    url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    abstract: Mapped[str | None] = mapped_column(Text, nullable=True)
    tags: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # unread | reading | read | included | excluded — included/excluded drive
    # systematic-review screening.
    status: Mapped[str] = mapped_column(String(16), default="unread", nullable=False, index=True)
    pdf_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    text_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    # {ocr_pages, figures, tables} from the last multimodal parse (spec 09 §9.5).
    parse_stats: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=_utcnow, onupdate=_utcnow, nullable=False
    )


# ── LiteratureChunk ──────────────────────────────────────────────────
#
# RAG retrieval units: the extracted full text of a literature item split
# into ~800-char passages. ``embedding`` is a float32 BLOB written by the
# index rebuild (NULL until indexed). ``page`` comes from the PDF ingest
# page markers so answers can cite page numbers.


class LiteratureChunkRow(Base):
    __tablename__ = "literature_chunks"
    __table_args__ = (Index("ix_lit_chunks_lit", "literature_id", "chunk_index"),)

    id: Mapped[str] = mapped_column(String(26), primary_key=True)  # ULID
    literature_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("literature.id", ondelete="CASCADE"), nullable=False
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # text | ocr | figure | table — provenance of the passage (spec 09 §9.4).
    # Old rows default to "text"; figure/table chunks point at an on-disk asset.
    kind: Mapped[str] = mapped_column(String(16), default="text", nullable=False)
    asset_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


# ── ResearchSetting ──────────────────────────────────────────────────
#
# Small KV store for research-module configuration (embedding mode/model,
# API credentials, index metadata). Values are JSON documents.


class ResearchSettingRow(Base):
    __tablename__ = "research_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=_utcnow, onupdate=_utcnow, nullable=False
    )


# ── VenueTemplate ────────────────────────────────────────────────────
#
# 刊物模版库 (spec 02 / 08). One row per template identity (venue + year
# edition); ``version`` tracks the current revision and the authoritative
# profile.md + original files live on disk under templates/<id>/v<n>/.
# workspace_id=None = user-level GLOBAL library (cross-project reuse).
# ``embedding`` is a float32 BLOB over venue name+aliases for semantic
# fallback matching (NULL until confirmed + indexed; rebuildable).


class VenueTemplateRow(Base):
    __tablename__ = "venue_templates"
    __table_args__ = (
        Index("ix_venue_templates_ws_status", "workspace_id", "status"),
        Index("ix_venue_templates_issn", "issn"),
    )

    id: Mapped[str] = mapped_column(String(26), primary_key=True)  # ULID
    workspace_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=True, index=True
    )
    venue_name: Mapped[str] = mapped_column(String(512), nullable=False)
    aliases: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    publisher: Mapped[str | None] = mapped_column(String(256), nullable=True)
    issn: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # latex | docx | pdf-guideline | sample-paper | csl
    template_type: Mapped[str] = mapped_column(String(16), default="pdf-guideline", nullable=False)
    year_edition: Mapped[str | None] = mapped_column(String(32), nullable=True)
    profile_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    profile_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    source_files: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    # draft | confirmed | archived — only confirmed profiles feed writing contracts.
    status: Mapped[str] = mapped_column(String(16), default="draft", nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=_utcnow, onupdate=_utcnow, nullable=False
    )


# ── OnboardedAdapter ─────────────────────────────────────────────────
#
# Tracks which adapters (claudeCode / codex / opencoder) the user has
# explicitly enabled in Polynoia. Decoupled from AgentRow so that "adapter
# is enabled" doesn't imply "a contact exists" — users create contacts
# manually via /api/contacts after enabling the underlying adapter.


class OnboardedAdapterRow(Base):
    __tablename__ = "onboarded_adapters"

    adapter_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    enabled_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    # Network egress for this adapter's spawned CLI subprocesses. Shared by all
    # contacts backed by this adapter (they hit the same endpoint).
    # proxy_kind: "system" (inherit host HTTP_PROXY), "direct" (strip all proxy
    # env), "custom" (use `proxy` as HTTP_PROXY/HTTPS_PROXY). See adapters/base.py.
    proxy: Mapped[str | None] = mapped_column(String(256), nullable=True)
    proxy_kind: Mapped[str] = mapped_column(String(16), default="system", nullable=False)


# ── PendingEdit ──────────────────────────────────────────────────────
#
# Legacy pending-edit table. Manual approval has been removed from the active
# product flow, but the schema stays so older conversations can still load.
class PendingEditRow(Base):
    __tablename__ = "pending_edits"

    id: Mapped[str] = mapped_column(String(26), primary_key=True)  # ULID
    conv_id: Mapped[str] = mapped_column(
        String(26),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # "edit" / "write" / "apply_patch" — matches MCP tool name
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    # Original MCP tool input args (JSON) — needed so we can re-execute on
    # accept (the actual file write is deferred until user approves).
    args_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    # "pending" / "accepted" / "rejected" / "timeout" / "abandoned"
    # "abandoned" = MCP process holding the long-poll died before the user
    # decided (e.g. idle-watchdog killed the turn). Distinct from "rejected"
    # so audit can tell a user 'no' apart from a turn that vanished mid-flight.
    status: Mapped[str] = mapped_column(
        String(16),
        default="pending",
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# ── PendingAccess (ADR-020: approval-gated project access from a private DM) ──
#
# An agent in a private 1:1 (no project) calls `request_project_access(reason)`.
# That creates a row in status="pending" + broadcasts a `data-pending-access`
# card. The user picks WHICH project to grant and clicks 批准/拒绝. On accept
# the chosen workspace_id is recorded; the AdapterPool then mounts that project
# (write-enabled) for this (agent, conv) on the next turn. Mirrors PendingEdit.
class PendingAccessRow(Base):
    __tablename__ = "pending_access"

    id: Mapped[str] = mapped_column(String(26), primary_key=True)  # ULID
    conv_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # Set on ACCEPT — which project the user chose to grant. Null while pending.
    workspace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # "pending" / "accepted" / "rejected" / "timeout"
    status: Mapped[str] = mapped_column(
        String(16),
        default="pending",
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# ── MergeConflict (multi-agent same-file conflict closed-loop, PR#4) ──
class ConflictRow(Base):
    __tablename__ = "merge_conflicts"

    id: Mapped[str] = mapped_column(String(26), primary_key=True)  # ULID
    conv_id: Mapped[str] = mapped_column(
        String(26),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    workspace_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    # The agent branch that failed to merge: agent/{agent_id}/conv-{conv_id}
    branch: Mapped[str] = mapped_column(Text, nullable=False)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    into: Mapped[str] = mapped_column(String(16), default="main", nullable=False)
    # open | resolving | resolved | abandoned
    status: Mapped[str] = mapped_column(
        String(16),
        default="open",
        nullable=False,
        index=True,
    )
    # Full ConflictFile dicts (per-file ctype + markers + :1:/:2:/:3: blobs).
    files_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    # agent_id(s) whose changes are ALREADY in main on the conflicting side.
    base_agents_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    resolved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resolved_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # Stable conflict-card message id → re-emitted with same id to flip state.
    card_msg_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# ── U2 Runtime Ledger (系统总体设计 §11, §19, §28.2, §30 U2) ──────────
#
# A BYPASS observation ledger. It records the execution structure (Run lineage →
# Branch lane → Attempt → immutable Envelope → typed Event + outbox) alongside
# the legacy ``polynoia_turns`` / ``conversation_events`` streams. The legacy
# tables remain the authoritative business facts; this ledger never gates or
# rewrites them (旁路记录不改变业务行为). It is keyed by ``conv_id`` as a plain
# indexed string (no enforced FK): the ledger is append-only observability, so
# synthetic/test conversations work and retention/cascade is a later concern
# (§18 主动遗忘 / §28.3 保留). IDs use the frozen prefixes from runtime.events
# (run_/br_/att_/evt_); envelope/outbox use bare ULIDs like the legacy event rows.


class RuntimeRunRow(Base):
    """One recoverable execution with a stable lineage (§11.1).

    A user trigger message creates a root Run (``root_run_id == id``); continue /
    retry-as-new / recovery-as-new create child Runs sharing ``root_run_id``.
    """

    __tablename__ = "runtime_runs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    conv_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    root_turn_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    trigger_message_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    root_run_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    parent_run_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    replay_of_run_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    continuation_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # created | queued | running | waiting | recovering | completed | failed
    # | cancelled | superseded  (§11.4)
    status: Mapped[str] = mapped_column(String(16), default="created", nullable=False, index=True)
    outcome: Mapped[str | None] = mapped_column(String(32), nullable=True)
    active_branch_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    head_envelope_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    last_checkpoint_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    lease_epoch: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    owner_worker_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    purpose: Mapped[str] = mapped_column(String(32), default="work", nullable=False)
    policy_subject_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Durable resume intent (§13.4 integration): set by the recovery resume hook,
    # atomically claimed+cleared by the conversation's WS resume driver.
    resume_requested_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        Index("ux_runtime_runs_conv_root_turn", "conv_id", "root_turn_id", unique=True),
    )


class RuntimeBranchRow(Base):
    """A parallel / isolated logical lane within a Run (§11.5).

    ``lane_key`` is the turn id that opened the lane (the root turn for the
    orchestrator/direct lane, the dispatched worker turn for a burst lane), so a
    lane is idempotent per Run and resolvable across restarts.
    """

    __tablename__ = "runtime_branches"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    root_run_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    conv_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    task_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    lane_key: Mapped[str] = mapped_column(String(64), nullable=False)
    parent_branch_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # active | waiting | completed | failed | cancelled | detached | merged
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False, index=True)
    head_envelope_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        Index("ux_runtime_branches_run_lane", "run_id", "lane_key", unique=True),
    )


class RuntimeAttemptRow(Base):
    """One worker execution attempt on a Branch (§7.1).

    ``turn_id`` is the legacy Polynoia turn id (unique): a retry creates a NEW
    Attempt on the SAME Branch, never overwriting the old one (§7.3.6).
    """

    __tablename__ = "runtime_attempts"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    branch_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    root_run_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    conv_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    turn_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    attempt_no: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    retry_of_turn_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # running | completed | failed | cancelled
    status: Mapped[str] = mapped_column(String(16), default="running", nullable=False, index=True)
    start_commit_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    end_commit_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    head_envelope_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (Index("ux_runtime_attempts_turn", "turn_id", unique=True),)


class RuntimeEnvelopeRow(Base):
    """Immutable, reference-only state snapshot (§11.2).

    ``body`` carries the identity/lineage/governance/context/workspace/execution/
    integrity reference structure — never large messages, files, tool output or
    credentials. ``envelope_hash`` is the canonical SHA-256 of ``body``.
    """

    __tablename__ = "runtime_envelopes"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    branch_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    attempt_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    root_run_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    conv_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    turn_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_envelope_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    envelope_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    body: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)

    __table_args__ = (
        Index("ux_runtime_envelopes_branch_seq", "branch_id", "seq", unique=True),
    )


class RuntimeEventRow(Base):
    """The durable EventEnvelope (§19.1) — append-only typed domain event.

    ``aggregate_seq`` is monotonic per aggregate; ``global_seq`` is a table-wide
    total order assigned by the EventStore so a timeline can be replayed without
    depending on WS arrival order (§19.4).
    """

    __tablename__ = "runtime_events"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    schema_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    aggregate_type: Mapped[str] = mapped_column(String(32), nullable=False)
    aggregate_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    aggregate_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    global_seq: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    conv_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    actor_principal_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    causation_event_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    payload_ref: Mapped[str | None] = mapped_column(String(256), nullable=True)
    payload_hash: Mapped[str | None] = mapped_column(String(80), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    occurred_at: Mapped[str] = mapped_column(String(40), nullable=False)
    recorded_at: Mapped[str] = mapped_column(String(40), nullable=False)

    __table_args__ = (
        Index("ux_runtime_events_aggregate_seq", "aggregate_id", "aggregate_seq", unique=True),
        Index("ux_runtime_events_idempotency", "idempotency_key", unique=True),
    )


class RuntimeOutboxRow(Base):
    """Transactional outbox (§22.1.7, §28.2).

    Written in the SAME transaction as the event append. A consumer may only
    read committed outbox rows; U2 records them as ``pending`` (the publisher /
    worker drain lands in U3+). One row per event (``event_id`` unique).
    """

    __tablename__ = "runtime_outbox"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    conv_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    aggregate_type: Mapped[str] = mapped_column(String(32), nullable=False)
    aggregate_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    # pending | published | failed
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False, index=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)

    __table_args__ = (Index("ux_runtime_outbox_event", "event_id", unique=True),)


# ── U3 Wait / Checkpoint / Lease / Effect / Sandbox / Snapshot ────────
# (系统总体设计 §12, §13, §14, §25.3; OpenRath §9.5-9.9, §13, §15)
#
# The durable transactional runtime layer. Like the U2 ledger these are keyed by
# ``conv_id`` as a plain indexed string (no enforced FK) so synthetic/test
# conversations work and retention/cascade stays a later concern (§18 / §28.3).
# IDs use the frozen prefixes from runtime.events (wait_/ckpt_/eff_/lease_);
# sandbox bindings and workspace snapshots use bare ULIDs (no prefix defined).
# Sensitive request/response bodies live in policy-controlled evidence storage;
# these tables keep references + hashes + summaries only (§14.3, INV-20).


class RuntimeLeaseRow(Base):
    """The single commit owner of an active Run (§13.3, OpenRath §9.7).

    One lease row per Run (``run_id`` unique). Re-acquiring bumps ``epoch`` and
    mints a fresh ``fencing_token``; every state commit / Effect dispatch /
    checkpoint commit must carry the current token, so a stale worker — even one
    resuming after a pause — can never overwrite the new owner (INV-08).
    """

    __tablename__ = "runtime_leases"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    conv_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    worker_id: Mapped[str] = mapped_column(String(64), nullable=False)
    epoch: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    fencing_token: Mapped[str] = mapped_column(String(120), nullable=False)
    # active | expired | released
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False, index=True)
    acquired_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    renewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    released_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        Index("ux_runtime_leases_run", "run_id", unique=True),
        Index("ux_runtime_leases_token", "fencing_token", unique=True),
    )


class RuntimeWaitStateRow(Base):
    """The唯一 durable blocking wait (§12.1, OpenRath §9.9).

    AskForm / Policy Approval / InteractionCheckpoint keep their domain extension
    objects, but blocking, answer idempotency, restart recovery and the resume
    command are authoritative ONLY here. The in-memory ask registry becomes a
    same-process wake-up optimization (§12.4). Terminal waits never re-answer
    (INV-13).
    """

    __tablename__ = "runtime_wait_states"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    branch_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    conv_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    # worker_ask | policy_approval | mediator_checkpoint
    wait_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    source_object_type: Mapped[str] = mapped_column(String(32), nullable=False)
    source_object_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # pending | answered | dismissed | expired | canceled | superseded
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False, index=True)
    wait_token_hash: Mapped[str | None] = mapped_column(String(80), nullable=True)
    requested_by_principal_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expected_run_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    expected_lease_epoch: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # same_attempt | new_attempt | child_run
    resume_strategy: Mapped[str] = mapped_column(String(16), default="same_attempt", nullable=False)
    policy_evaluation_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    deletion_epoch_snapshot_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    payload_ref: Mapped[str | None] = mapped_column(String(256), nullable=True)
    response_ref: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # Inline structured ask/response for U3 convenience (reference-only large
    # bodies still go to payload_ref/response_ref under policy).
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    response: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    __table_args__ = (
        Index("ux_runtime_wait_states_source", "source_object_type", "source_object_id", unique=True),
        Index("ix_runtime_wait_states_run_status", "run_id", "status"),
    )


class RuntimeCheckpointRow(Base):
    """A jointly-recoverable version manifest of multiple state channels (§13.1).

    Two-phase: ``preparing`` freezes cursors + collects the manifest + hashes it;
    ``committed`` re-validates lease / Effect / deletion epoch then CAS-updates
    Run/Branch ``last_checkpoint_id``. ONLY ``committed`` is a recovery start
    point (INV-07). ``invalidated`` keeps the audit record but states why it
    cannot be restored (§13.5).
    """

    __tablename__ = "runtime_checkpoints"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    branch_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    conv_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    parent_checkpoint_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # preparing | committed | invalidated | garbage_collected
    status: Mapped[str] = mapped_column(String(16), default="preparing", nullable=False, index=True)
    envelope_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    message_head_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    memory_projection_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    workspace_snapshot_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    git_base_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    git_head_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    dirty_snapshot_ref: Mapped[str | None] = mapped_column(String(256), nullable=True)
    effect_cursor: Mapped[str | None] = mapped_column(String(40), nullable=True)
    event_cursor: Mapped[str | None] = mapped_column(String(40), nullable=True)
    policy_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    deletion_epoch: Mapped[str | None] = mapped_column(String(32), nullable=True)
    manifest_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    manifest_hash: Mapped[str | None] = mapped_column(String(80), nullable=True)
    prepared_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    committed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    invalidated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    invalidation_reason: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)

    __table_args__ = (Index("ix_runtime_checkpoints_run_committed", "run_id", "committed_at"),)


class RuntimeEffectRow(Base):
    """One execution side-effect: tool / Shell / file / Git / API / notify (§14).

    Deletion cleanup uses DeletionActionRow, never this table (§14.1). The
    DB transaction only prepares + outboxes; the external call holds no DB
    transaction and its receipt commits independently (§22.2). A lost-contact
    window records ``unknown`` and is NEVER auto-retried before reconciliation
    (INV-09). Idempotency is keyed by (target_system, operation, idempotency_key).
    """

    __tablename__ = "runtime_effects"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    branch_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    conv_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    # tool | shell | file | git | api | notification
    effect_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    target_system: Mapped[str] = mapped_column(String(64), nullable=False)
    operation: Mapped[str] = mapped_column(String(128), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    request_ref: Mapped[str | None] = mapped_column(String(256), nullable=True)
    request_hash: Mapped[str | None] = mapped_column(String(80), nullable=True)
    # prepared | dispatched | completed | failed | unknown | compensating | compensated
    status: Mapped[str] = mapped_column(String(16), default="prepared", nullable=False, index=True)
    attempt: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    provider_operation_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    response_ref: Mapped[str | None] = mapped_column(String(256), nullable=True)
    response_hash: Mapped[str | None] = mapped_column(String(80), nullable=True)
    result_summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    # idempotent | conditional | compensable | manual | never
    retry_policy: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # L0 | L1 | L2 | L3  (§14.4 risk level)
    risk_level: Mapped[str | None] = mapped_column(String(8), nullable=True)
    prepared_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    reconciled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)

    __table_args__ = (
        Index(
            "ux_runtime_effects_idempotency",
            "target_system",
            "operation",
            "idempotency_key",
            unique=True,
        ),
        Index("ix_runtime_effects_status_target", "status", "target_system"),
    )


class SandboxBindingRow(Base):
    """The isolated execution target bound to a Run/Branch (OpenRath §9.8).

    Paths are stored for recovery but MUST be workspace-relativized in any
    display/log to avoid leaking host absolute paths. ``state`` tracks the
    allocate → active → frozen → released lifecycle recovery verifies (§13.4).
    """

    __tablename__ = "sandbox_bindings"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    branch_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    conv_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # worktree | process | remote
    sandbox_kind: Mapped[str] = mapped_column(String(32), default="worktree", nullable=False)
    root_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    worktree_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    git_branch: Mapped[str | None] = mapped_column(String(256), nullable=True)
    base_commit_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    path_policy_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # allocated | active | frozen | released
    state: Mapped[str] = mapped_column(String(16), default="allocated", nullable=False, index=True)
    allocated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    released_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class WorkspaceSnapshotRow(Base):
    """A dirty-workspace snapshot beyond Git SHA (§25.3, OpenRath §13.4).

    Captures the tracked diff patch + a content-addressed untracked manifest
    (mode/size/hash per file) + ignore-rule version + Git base/head, hashed
    canonically into ``manifest_hash``. Recovery verifies the base SHA before
    applying the patch — never onto an arbitrary unknown worktree.
    """

    __tablename__ = "workspace_snapshots"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    conv_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    run_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    branch_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    git_base_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    git_head_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    tracked_patch_ref: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # Inline tracked diff for U3 (large patches externalize to tracked_patch_ref).
    tracked_patch: Mapped[str | None] = mapped_column(Text, nullable=True)
    # [{path, mode, size, hash, blob_ref}] — content-addressed untracked files.
    untracked_manifest: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=list, nullable=False
    )
    ignore_rule_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    manifest_hash: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


# ── U4 Jarvis Observe Shadow (§15, §30 U4) ───────────────────────────
#
# Mediation-owned projections (§6.2 权威对象矩阵). Like the runtime_* tables
# these carry NO enforced FK: conv_id/run_id are string keys and the legacy
# facts stay authoritative. Trace is a rebuildable, non-user-visible shadow
# projection until the Output Gate lands (U5).


class MediatorSessionRow(Base):
    """A Principal's mediation session over one Run lineage (§15.2).

    ``mode`` gates capability (§15.5): U4 only ever opens ``shadow`` — progress
    answers and checkpoints are recorded for offline evaluation, never shown to
    the user. One active session per (principal, lineage) is enforced in code.
    """

    __tablename__ = "mediator_sessions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    conv_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    root_run_lineage_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    active_run_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    principal_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # off | shadow | observe | assist | voice  (§15.2)
    mode: Mapped[str] = mapped_column(String(16), default="shadow", nullable=False)
    # active | paused | degraded | closed  (§15.2)
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False, index=True)
    trace_cursor: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    dialogue_cursor: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    policy_evaluation_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    deletion_epoch_snapshot_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    mediator_profile_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # U6 (§21.6): per-session mute. When muted, proactive (soft) checkpoints are
    # suppressed (user_muted) but mandatory hard-governance gates still fire.
    muted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    paused_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        Index("ux_mediator_sessions_principal_lineage", "principal_id", "root_run_lineage_id"),
    )


class TraceProjectionRow(Base):
    """An authorized Trace projection over a runtime-seq window (§10.4, §11.5).

    ``source_manifest`` holds references + digests only, never copied tool
    output. ``projection_level`` is decided by the policy layer, not by any
    mediator prompt (§11.5). ``projection_hash`` makes replay deterministic.
    """

    __tablename__ = "trace_projections"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    run_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    branch_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    conv_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    from_runtime_seq: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    through_runtime_seq: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # status | summary | governed_detail  (§11.5)
    projection_level: Mapped[str] = mapped_column(String(20), default="summary", nullable=False)
    source_manifest: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    policy_evaluation_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    policy_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    deletion_epoch: Mapped[str | None] = mapped_column(String(64), nullable=True)
    projection_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


class TraceFrameRow(Base):
    """One normalized display unit of a Trace (§10.3, §11.2).

    ``trace_seq`` is monotonic per Run; ``frame_hash`` over the canonical body
    makes replay idempotent — the same source digest never regenerates the same
    kind of frame (§11.7). ``summary``/``facts`` carry only whitelisted,
    redacted fields: never raw reasoning, credentials or unauthorized bodies.
    """

    __tablename__ = "trace_frames"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    projection_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    trace_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    run_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    branch_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    conv_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    turn_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    actor_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    phase: Mapped[str | None] = mapped_column(String(20), nullable=True)
    summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    confidence: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    risk_tags: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    source_refs: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    facts: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    governance: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    frame_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    occurred_at: Mapped[str] = mapped_column(String(40), nullable=False)
    observed_at: Mapped[str] = mapped_column(String(40), nullable=False)
    expires_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)

    __table_args__ = (
        Index("ux_trace_frames_run_seq", "run_id", "trace_seq", unique=True),
        Index("ux_trace_frames_run_hash", "run_id", "frame_hash", unique=True),
    )


class EvidenceBundleRow(Base):
    """Frozen evidence visible at one answer/checkpoint (§10.4, §15.3).

    Pins ``trace_cursor`` so offline evaluation can never cite a future event.
    ``source_refs`` are references + digests; ``redaction_manifest`` records what
    was masked. ``bundle_hash`` makes the freeze reproducible.
    """

    __tablename__ = "evidence_bundles"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    run_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    conv_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    trace_cursor: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    source_refs: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    redaction_manifest: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    policy_evaluation_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    projection_hash: Mapped[str | None] = mapped_column(String(80), nullable=True)
    bundle_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


class InteractionCheckpointRow(Base):
    """A "is it worth asking the user now" decision point (§15.4, Jarvis §10.5).

    U4 shadow: status is only ``detected`` / ``suppressed`` — recorded for offline
    evaluation, NEVER presented and NEVER blocking. Blocking maps a
    ``RuntimeWaitState(wait_kind=mediator_checkpoint)`` in U6, not here. Hard
    governance/engineering triggers cannot be suppressed by ordinary budget; soft
    experience triggers are gated by score / cooldown / dedup (§14.3-14.4).
    """

    __tablename__ = "interaction_checkpoints"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    run_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    branch_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    target_turn_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    evidence_bundle_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    trigger_kind: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    trigger_signature: Mapped[str] = mapped_column(String(120), nullable=False)
    # info | warning | critical
    severity: Mapped[str] = mapped_column(String(16), default="info", nullable=False)
    score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    rationale_codes: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    # detected | suppressed | presented | answered | dismissed | expired | canceled
    status: Mapped[str] = mapped_column(String(16), default="detected", nullable=False, index=True)
    suppression_reason: Mapped[str | None] = mapped_column(String(40), nullable=True)
    policy_evaluation_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    active_generation: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    presented_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)

    __table_args__ = (
        Index(
            "ux_interaction_checkpoints_signature",
            "run_id",
            "branch_id",
            "trigger_signature",
            "active_generation",
            unique=True,
        ),
        Index("ix_interaction_checkpoints_run_sig", "run_id", "trigger_signature"),
    )


class MediatorUtteranceRow(Base):
    """A mediator statement (§15.3, Jarvis §10.8).

    U4 shadow: ``release_action`` is always ``shadow`` — recorded for offline
    evaluation, NEVER enters the user message stream. The ReleaseGate (U5) gates
    any user-visible release; ``content`` here is the deterministic, evidence-
    grounded candidate, not a released message. ``model_id`` marks the deterministic
    shadow engine (no live LLM in U4).
    """

    __tablename__ = "mediator_utterances"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    principal_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # progress_answer | topic_answer | proactive_update | checkpoint_prompt
    kind: Mapped[str] = mapped_column(String(24), default="progress_answer", nullable=False)
    user_utterance_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    evidence_bundle_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    content: Mapped[str] = mapped_column(Text, default="", nullable=False)
    release_action: Mapped[str] = mapped_column(String(16), default="shadow", nullable=False)
    confidence: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    model_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt_hash: Mapped[str | None] = mapped_column(String(80), nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


class GuidanceRequestRow(Base):
    """The structured question a presented checkpoint asks the user (§10.6, §14.5).

    U6: generated deterministically from the checkpoint trigger + frozen evidence
    (no live LLM). Carries the current situation, why we ask now, 2-3 mutually
    exclusive options (or an explicit free-text prompt), a recommendation, the
    default behavior and an expiry. ``checkpoint_id`` links the blocking
    InteractionCheckpoint; the durable block itself lives in RuntimeWaitState.
    """

    __tablename__ = "guidance_requests"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    checkpoint_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    session_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    run_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    conv_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(256), default="", nullable=False)
    situation_summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    question: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # single | multi | free_text | confirm
    response_kind: Mapped[str] = mapped_column(String(16), default="single", nullable=False)
    options: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    recommended_option: Mapped[str | None] = mapped_column(String(128), nullable=True)
    consequence_summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    required: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


class GuidanceResponseRow(Base):
    """The user's authenticated, structured answer to a GuidanceRequest (§10.6).

    U6: accepting a response resolves the checkpoint's RuntimeWaitState and moves
    the checkpoint presented -> answered. This is "已回答" (answered), NOT "已应用"
    (applied) — applying guidance to execution is a typed Intervention (U7), so a
    response here never claims the worker's current action changed (§16.3, §21.5).
    ``client_request_id`` + ``response_hash`` give idempotency: the same key with the
    same payload returns the first result; the same key with different content is a
    409 conflict (§23.6).
    """

    __tablename__ = "guidance_responses"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    request_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    checkpoint_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    conv_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    principal_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    response: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    response_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    client_request_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    # accepted | superseded | withdrawn | rejected
    status: Mapped[str] = mapped_column(String(16), default="accepted", nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)

    __table_args__ = (
        Index(
            "ux_guidance_responses_request_client",
            "request_id",
            "client_request_id",
            unique=True,
        ),
    )


class InterventionRow(Base):
    """A typed, targeted application of accepted guidance (§16, Jarvis §10.7).

    U7: the ONLY path from 已回答 (GuidanceResponse accepted) to 已应用 (the worker
    actually received the decision). Created in the SAME transaction as the
    response (§22.6), delivered at a declared safe point (first phase: next_turn),
    fenced by run/branch identity + lease epoch + deletion epoch, and receipted in
    two phases (injected → acknowledged) so a crash never silently loses or
    re-applies guidance (kill point 8). ``failed`` never auto-retries.

    INV-14: one response injects at most once per target runtime version —
    enforced by the unique (response, run, branch, expected_runtime_version) key.
    INV-15: never cross-Branch — delivery matches target_branch_id exactly.
    """

    __tablename__ = "interventions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    response_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    checkpoint_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    session_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    conv_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    root_run_lineage_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    target_run_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    target_branch_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    target_agent_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    target_turn_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    expected_runtime_version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    expected_lease_epoch: Mapped[int | None] = mapped_column(Integer, nullable=True)
    expected_deletion_epoch: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target_trace_cursor: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    guidance_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    guidance_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    evidence_bundle_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    policy_evaluation_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    release_decision_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # next_turn | safe_point | pre_effect  (§16.3 — first phase ships next_turn)
    injection_mode: Mapped[str] = mapped_column(String(16), default="next_turn", nullable=False)
    # proposed | authorized | queued | injected | acknowledged | expired | canceled | failed
    status: Mapped[str] = mapped_column(String(16), default="queued", nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    failure_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    queued_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    injected_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)

    __table_args__ = (
        Index("ux_interventions_idempotency", "idempotency_key", unique=True),
        Index(
            "ux_interventions_response_target_version",
            "response_id",
            "target_run_id",
            "target_branch_id",
            "expected_runtime_version",
            unique=True,
        ),
        Index("ix_interventions_delivery", "conv_id", "target_agent_id", "status"),
    )


class ReleaseDecisionRow(Base):
    """The unified Output ReleaseGate decision (§17.3, INV-18).

    EVERY user-visible release across all nine channels (§17.2) records one row.
    ``action`` is the governance outcome — allow | redact | deny | not_found —
    mapped to the UI as answer / answer_redacted / refuse / no_memory.
    ``insufficient_evidence`` / ``stale`` are candidate-generation states, NOT
    governance actions, so they never appear here. ``detector_versions`` records
    which deterministic detectors ran (no LLM judge is a sole defense, §17.4).
    ``deletion_epoch_snapshot_id`` pins the epoch the candidate was projected
    under so a concurrent deletion voids the release (§17.6).
    """

    __tablename__ = "release_decisions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    conv_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    channel: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    principal_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    purpose: Mapped[str] = mapped_column(String(64), nullable=False)
    candidate_ref: Mapped[str] = mapped_column(String(120), nullable=False)
    candidate_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    evidence_refs: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    # allow | redact | deny | not_found  (§17.3)
    action: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    redacted_candidate_ref: Mapped[str | None] = mapped_column(String(120), nullable=True)
    reason_codes: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    policy_evaluation_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    deletion_epoch_snapshot_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detector_versions: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


class DeletionEpochRow(Base):
    """Deletion authority generation per scope (§18.2).

    GovernanceService is the SOLE writer; Runtime / Jarvis must never increment
    it. ``epoch`` is the monotonic deletion generation, ``version`` a CAS guard so
    a stale advance never overwrites a newer one. The MVP single deletion_epoch is
    the Conversation-scope epoch; the ReleaseGate compares it before publish
    (§17.6) and the Harness fingerprint binds it (§36.2).
    """

    __tablename__ = "deletion_epochs"

    scope_type: Mapped[str] = mapped_column(String(20), primary_key=True)
    scope_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    epoch: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)


class DeletionRequestRow(Base):
    """One active-forgetting request (§18.1). GovernanceService authority.

    The epoch advance and the pending→running transition commit in the SAME short
    transaction (§22.5); each DeletionAction then commits independently and
    idempotently. ``status`` becomes ``completed`` only when every cleanup action
    AND every recovery probe passes — otherwise ``partial`` (§18.5: never present
    partial as fully deleted). ``epoch_before``/``epoch_after`` pin the generation
    bump so a concurrent release/recovery is fenced (§17.6, §13.5).
    """

    __tablename__ = "deletion_requests"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    conv_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    requested_by: Mapped[str] = mapped_column(String(64), nullable=False)
    root_resource_refs: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    subject_ids: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    scope: Mapped[str] = mapped_column(String(20), default="conversation", nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # pending | running | completed | partial | failed
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False, index=True)
    epoch_before: Mapped[str | None] = mapped_column(String(32), nullable=True)
    epoch_after: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class DeletionActionRow(Base):
    """One idempotent cleanup step of a DeletionRequest (§18.1, D7).

    Deliberately NOT RuntimeEffectRow (§14.1 / D7: 两者不得共表) — deletion cleanup
    is governance authority, not an execution side-effect. Each action commits
    independently; the (deletion_id, resource_type, resource_id, action) unique key
    plus ``attempt`` make re-execution idempotent. ``declare_unerasable`` /
    ``skipped`` carry an evidence note instead of pretending a carrier was erased
    (§18.5: Git history / audit may be logically invisible but not erasable).
    """

    __tablename__ = "deletion_actions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    deletion_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    conv_id: Mapped[str] = mapped_column(String(26), nullable=False, index=True)
    resource_type: Mapped[str] = mapped_column(String(32), nullable=False)
    resource_id: Mapped[str] = mapped_column(String(120), nullable=False)
    # revoke | erase | redact | reindex | invalidate_projection | retire_session
    # | invalidate_checkpoint | retain_tombstone | compensate_external | declare_unerasable
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    # pending | running | completed | failed | skipped
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False, index=True)
    evidence_ref: Mapped[str | None] = mapped_column(String(256), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        Index(
            "ux_deletion_actions_idempotency",
            "deletion_id",
            "resource_type",
            "resource_id",
            "action",
            unique=True,
        ),
    )


# ── Scientific-data lineage (ErgalicsStudio P0-1) ─────────────────────────────


class ScientificRunRow(Base):
    """One recorded scientific run — the experiment ledger as a queryable row.

    Everything (the file→run→file lineage DAG, repro.lock, A/B compare) derives
    from this ONE ledger, replacing the experiment-run skill's ``runs/ledger.csv``
    convention. A failed run is recorded too (``status`` + ``error``) — failures
    are part of the audit trail, never silently dropped.

    ``scope_id`` is the ledger key: the project ``workspace_id`` when the run was
    recorded inside a workspace, else the recording ``conv_id`` (a workspace-less
    solo conv is its own ledger). ``(scope_id, run_id)`` is unique so cross-session
    reentry upserts the same run. ``input_hash``/``output_hash`` are SHA-256 over
    the canonical file-ref SET (identity), NOT verified content when a ref's
    sha256 is ``"unknown"``. Lineage covers ONLY recorded runs; historical skill
    CSV ledgers are not backfilled.
    """

    __tablename__ = "scientific_runs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    scope_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    workspace_id: Mapped[str | None] = mapped_column(String(26), nullable=True, index=True)
    conv_id: Mapped[str | None] = mapped_column(String(26), nullable=True, index=True)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # experiment | analysis | figure | etl | import | manual
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    label: Mapped[str] = mapped_column(String(256), nullable=False)
    # ok | failed | killed | superseded
    status: Mapped[str] = mapped_column(String(16), default="ok", nullable=False)
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    seed: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    parent_run: Mapped[str | None] = mapped_column(String(64), nullable=True)
    code_commit: Mapped[str | None] = mapped_column(String(64), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    input_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    output_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=_utcnow, nullable=False, index=True
    )

    __table_args__ = (
        Index("ux_scientific_runs_scope_run", "scope_id", "run_id", unique=True),
    )


class RunArtifactRow(Base):
    """One input/output file ref of a scientific run (the lineage DAG's edges).

    ``role="input"`` → file→run edge; ``role="output"`` → run→file edge. ``sha256``
    is ``"unknown"`` when content was not hashed (honest — the run's set hash then
    fingerprints file identity, not verified content). Artifacts are replaced
    wholesale when a run is re-recorded. FK-off SQLite semantics mean the repo
    deletes a run's artifacts explicitly rather than relying on CASCADE.
    """

    __tablename__ = "run_artifacts"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    run_row_id: Mapped[str] = mapped_column(
        String(40),
        ForeignKey("scientific_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # input | output
    role: Mapped[str] = mapped_column(String(8), nullable=False)
    file_id: Mapped[str] = mapped_column(String(128), nullable=False)
    path: Mapped[str] = mapped_column(String(1024), nullable=False)
    sha256: Mapped[str] = mapped_column(String(80), default="unknown", nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


# ── Reproduction locks (ErgalicsStudio P0-2) ──────────────────────────────────


class ReproLockRow(Base):
    """A frozen reproduction lock for one recorded run.

    The lock = six drift anchors (data/code/params/seed/versions/dependency) + the
    metric contract, serialized as canonical JSON in ``lock_json``. ``(scope_id,
    run_id)`` is unique so re-locking a run upserts in place. ``lock_hash`` is the
    SHA-256 integrity anchor over the core lock dict (``ReproLock.lock_hash``).

    Honest: ``container_digest`` stays ``"unknown"`` (no container runtime);
    reproduction is same-input rerun + metric tolerance compare, NOT bit-replay.
    The lock never carries the raw input dataset — only file hashes / params /
    metric contract values. FK-off SQLite means the repo deletes explicitly.
    """

    __tablename__ = "repro_locks"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    scope_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    workspace_id: Mapped[str | None] = mapped_column(String(26), nullable=True, index=True)
    conv_id: Mapped[str | None] = mapped_column(String(26), nullable=True, index=True)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    label: Mapped[str] = mapped_column(String(256), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    lock_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    lock_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=_utcnow, nullable=False, index=True
    )

    __table_args__ = (
        Index("ux_repro_locks_scope_run", "scope_id", "run_id", unique=True),
    )
