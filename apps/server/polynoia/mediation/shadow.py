"""U4 shadow mediation orchestrator (§15.5, §30 U4). Shadow-only entry point.

Composes the U4 pieces over one Run: open a shadow MediatorSession, project an
authorized Trace, record a deterministic shadow progress answer, and detect
InteractionCheckpoints. Everything is recorded for offline evaluation; NOTHING is
shown to the user and NOTHING blocks the Run (observe/assist need U5/U6). This is
the entry point the groundedness eval (U4-c) drives over a corpus of Runs.
"""

from __future__ import annotations

from dataclasses import dataclass

from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.governance.types import Role, ScopeType
from polynoia.mediation.answer import ANSWER, ShadowAnswer
from polynoia.mediation.checkpoint import DETECTOR, DetectionReport
from polynoia.mediation.projector import LEVEL_GOVERNED_DETAIL, PROJECTOR, ProjectionResult
from polynoia.mediation.session import SESSIONS
from polynoia.runtime.coordinator import COORDINATOR
from polynoia.settings import settings


@dataclass(frozen=True)
class ShadowObservation:
    """One fully-recorded shadow observation of a Run (never user-visible)."""

    session_id: str
    run_id: str
    conv_id: str
    projection: ProjectionResult | None
    answer: ShadowAnswer | None
    detection: DetectionReport | None


async def observe_run(
    conv_id: str,
    run_id: str,
    *,
    principal_id: str = DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
    roles: list[Role] | None = None,
    branch_id: str | None = None,
    requested_level: str | None = None,
    trace_cursor: int | None = None,
) -> ShadowObservation | None:
    """Run the shadow pipeline over one Run. Returns None when shadow is off.

    ``roles`` authorizes the projection; when omitted, the local single-user
    default (§17.3) grants the principal conversation ownership. The lineage is
    resolved from the Run so child runs share their root's MediatorSession.
    """
    if not settings.mediator_shadow_enabled:
        return None
    if roles is None:
        roles = [
            Role(
                principal_id=principal_id,
                scope_type=ScopeType.CONVERSATION,
                scope_id=conv_id,
                role="owner",
            )
        ]
    run = await COORDINATOR.get_run(run_id)
    lineage = run.root_run_id if run is not None else run_id
    sess = await SESSIONS.open(
        conv_id=conv_id,
        root_run_lineage_id=lineage,
        principal_id=principal_id,
        active_run_id=run_id,
    )
    if sess is None:
        return None
    projection = await PROJECTOR.project_run(
        sess.id,
        run_id,
        branch_id=branch_id,
        roles=roles,
        requested_level=requested_level or LEVEL_GOVERNED_DETAIL,
    )
    answer = await ANSWER.answer(sess.id, run_id, branch_id=branch_id, trace_cursor=trace_cursor)
    detection = await DETECTOR.detect(
        sess.id, run_id, branch_id=branch_id, trace_cursor=trace_cursor
    )
    return ShadowObservation(
        session_id=sess.id,
        run_id=run_id,
        conv_id=conv_id,
        projection=projection,
        answer=answer,
        detection=detection,
    )
