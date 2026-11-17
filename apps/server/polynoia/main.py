"""Polynoia FastAPI app entry."""

import contextlib
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from polynoia.api.benchmark_routes import router as benchmark_router
from polynoia.api.contacts_routes import router as contacts_router
from polynoia.api.conversations_routes import router as conversations_router
from polynoia.api.lineage_routes import router as lineage_router
from polynoia.api.literature_routes import router as literature_router
from polynoia.api.mediation_routes import router as mediation_router
from polynoia.api.onboarding import router as onboarding_router
from polynoia.api.quality_routes import router as quality_router
from polynoia.api.repro_routes import router as repro_router
from polynoia.api.research_routes import router as research_router
from polynoia.api.research_workspace import router as research_workspace_router
from polynoia.api.role_presets import router as role_presets_router
from polynoia.api.routes import router
from polynoia.api.runtime_routes import router as runtime_router
from polynoia.api.science_output_routes import router as science_output_router
from polynoia.api.templates_routes import router as templates_router
from polynoia.api.terminal import router as terminal_router
from polynoia.api.tool_permissions import router as tool_permissions_router
from polynoia.api.workspace_files import router as workspace_files_router
from polynoia.api.workspaces_routes import router as workspaces_router
from polynoia.api.writing_eval_routes import router as writing_eval_router
from polynoia.api.ws_conv import ws_router
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import SessionLocal, dispose_engine
from polynoia.storage.repo import (
    reap_orphan_burst_tasks,
    reap_orphan_terminal_cards,
    reap_orphan_tool_calls,
    reap_stale_process_runs,
)

# App-level logging. uvicorn configures only its own loggers and leaves the
# root handler-less, so our `logging.getLogger("polynoia.*")` calls would be
# swallowed. Install a root StreamHandler at INFO so app logs (orchestration
# lifecycle, etc.) actually surface in the server output.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Startup: ensure DB schema + seed-if-empty
    await bootstrap_db()
    from polynoia.storage.repo.tool_approvals import reap_tool_approvals

    # Reap any tool-call payloads left at running/pending from a previous
    # process that died mid-turn (uvicorn --reload, kill, OOM …). Without
    # this, the UI's 进行中 spinner sticks forever on those tool cards.
    # Also reap process-run rows left at starting/running by a prior instance —
    # their pids/pgids are stale, so just mark them killed (DB-only) to clear the
    # right-rail panel's phantom-running entries. (No OS kill: the pgid may have
    # been reused by an unrelated process.)
    async with SessionLocal() as _s:
        await reap_tool_approvals(_s)
        _reaped = await reap_orphan_tool_calls(_s)
        _reaped_proc = await reap_stale_process_runs(_s)
        # Close chat terminal cards stranded at 运行中 by the dead prior instance.
        # reap_stale_process_runs only clears the right-rail PANEL (and skips
        # already-killed runs); this reconciles the CHAT cards regardless of
        # whether a process_run still exists for them.
        _reaped_term = await reap_orphan_terminal_cards(_s)
        # Reconcile burst (tasks) cards: a mid-burst restart leaves worker lanes
        # stranded at state='run' with no live turn/dispatcher to settle them →
        # a zombie 运行中 BurstCard lane. No other reaper touches the tasks card.
        _reaped_burst = await reap_orphan_burst_tasks(_s)
        await _s.commit()
    if _reaped:
        logging.getLogger("polynoia.main").info(
            "reaped %d orphan tool-call(s) left at running/pending",
            _reaped,
        )
    if _reaped_proc:
        logging.getLogger("polynoia.main").info(
            "reaped %d stale process-run(s) (marked killed)",
            _reaped_proc,
        )
    if _reaped_term:
        logging.getLogger("polynoia.main").info(
            "closed %d orphan terminal card(s) left at 运行中",
            _reaped_term,
        )
    # Hydrate custom-workspace locations into the sandbox resolver so agents on
    # any conv resolve the right real dir + integration branch after a restart
    # (the sandbox layer is storage-agnostic; only routes/main touch the DB).
    import json as _json
    from pathlib import Path as _Path

    from polynoia.sandbox import register_workspace_location
    from polynoia.storage import repo as _repo

    def _resolve_branch(path: str, db_value: str | None) -> str | None:
        # Prefer the DB value; else recover from the manifest adopt/init wrote
        # (so a row with path but NULL integration_branch doesn't silently fall
        # back to "main" for a repo whose real branch is master/develop/…).
        if db_value:
            return db_value
        mani = _Path(path) / ".polynoia" / "manifest.json"
        if mani.exists():
            try:
                return _json.loads(mani.read_text()).get("integration_branch") or None
            except Exception:  # noqa: BLE001
                return None
        return None

    async with SessionLocal() as _s:
        _dirty = False
        for _w in await _repo.list_workspaces(_s):
            if not getattr(_w, "path", None):
                continue
            _branch = _resolve_branch(_w.path, _w.integration_branch)
            register_workspace_location(_w.id, path=_w.path, integration_branch=_branch)
            if _branch and _branch != _w.integration_branch:
                _w.integration_branch = _branch  # persist the recovered value
                await _repo.upsert_workspace(_s, _w)
                _dirty = True
        if _dirty:
            await _s.commit()

    # LingFrame P0-2: freeze the platform shared-contract snapshot (MCP tool input
    # schemas + message payload kinds) at startup so any runtime mutation of a
    # published shape fails closed (ensureMutable). The committed-baseline drift
    # check is ADVISORY here (the CI test is the hard gate); exception-isolated so
    # it never blocks boot, like the recovery hooks below.
    try:
        from polynoia import contracts

        _snap = contracts.freeze_contracts()
        _report = contracts.verify_against_baseline()
        if _report.ok:
            logging.getLogger("polynoia.main").info(
                "contracts frozen: %d entries (%s)", len(_snap.entries), _snap.sha256[:19]
            )
        else:
            logging.getLogger("polynoia.main").warning(
                "contract drift vs baseline: %s", "; ".join(_report.violations)
            )
    except Exception:
        logging.getLogger("polynoia.main").exception("contract freeze failed")

    # LingFrame P1-2: assert the tool-invocation interception order contract at
    # startup. Unlike the advisory drift check above, this is FAIL-FAST: a violated
    # order invariant (e.g. the L3 floor falling behind the full_access short-circuit)
    # is a programming error that must block boot, not a warning. It only declares
    # and probes order — no decision logic is changed and no call is gated here.
    from polynoia.mcp.intercept_chain import assert_intercept_contract

    assert_intercept_contract()

    # U3 recovery scanner (§13.4): a prior instance may have died mid-turn, leaving
    # Runs whose lease expired. Detect them and establish a fenced recovery point,
    # or fail closed with an explicit reason (§13.5). Flagged + exception-isolated so
    # it never blocks startup or touches the legacy execution path.
    try:
        from polynoia.runtime.recovery import RECOVERY, live_deletion_epoch
        from polynoia.runtime.resume import request_resume

        # Live integration (§13.4): the scanner's resume hook now requests a
        # real Harness re-drive (durable intent consumed on WS connect).
        RECOVERY.set_resume_hook(request_resume)
        # Active forgetting (§18.2): compare against the LIVE deletion epoch so an
        # advanced epoch fails recovery closed instead of resuming deleted context.
        RECOVERY.set_deletion_epoch_hook(live_deletion_epoch)
        _recovery_decisions = await RECOVERY.scan_once()
        if _recovery_decisions:
            logging.getLogger("polynoia.main").info(
                "recovery scan processed %d abandoned run(s)", len(_recovery_decisions)
            )
    except Exception:
        logging.getLogger("polynoia.main").exception("recovery scan failed")

    # U7 intervention recovery (§16, §23.4): queued guidance survives a restart
    # and is delivered at the next safe point; stale/terminal rows expire and an
    # injected-without-receipt row fails after the timeout — never auto-injected.
    # U6 presented checkpoints whose Run died are expired here too. Both are
    # flag-gated + exception-isolated and never block startup.
    try:
        from polynoia.mediation.intervention import INTERVENTIONS

        _iv_recovery = await INTERVENTIONS.recover()
        if _iv_recovery["expired"] or _iv_recovery["failed"]:
            logging.getLogger("polynoia.main").info(
                "intervention recovery: %d expired, %d failed",
                len(_iv_recovery["expired"]),
                len(_iv_recovery["failed"]),
            )
    except Exception:
        logging.getLogger("polynoia.main").exception("intervention recovery failed")
    try:
        from polynoia.mediation.guidance import GUIDANCE

        await GUIDANCE.recover_pending()
    except Exception:
        logging.getLogger("polynoia.main").exception("checkpoint recovery failed")

    # Authoritative background-process liveness sweeper. The MCP-side monitor
    # dies with the agent's MCP subprocess (turn end / CLI restart), stranding
    # terminal cards at 运行中 for dead processes. The backend owns the pgids —
    # probe them periodically, close dead rows, and RE-BROADCAST the corrected
    # cards so open clients converge without a refresh.
    import asyncio as _asyncio

    async def _liveness_sweeper() -> None:
        from polynoia.api.routes import _broadcast_to_conv
        from polynoia.transport.ui_message_chunk import encode_polynoia_card

        _log = logging.getLogger("polynoia.liveness")
        while True:
            await _asyncio.sleep(30)
            try:
                async with SessionLocal() as _db:
                    closed = await _repo.sweep_process_liveness(_db)
                    await _db.commit()
                for conv_id, msg_id, sender_id, payload in closed:
                    _log.info("liveness: closed dead process card %s", msg_id)
                    try:
                        frame = encode_polynoia_card(
                            "terminal", payload, msg_id,
                            sender_id=sender_id, sender_label=sender_id,
                        )
                        await _broadcast_to_conv(conv_id, frame)
                    except Exception:  # noqa: BLE001
                        pass
            except Exception:  # noqa: BLE001
                _log.exception("liveness sweep failed")

    _sweeper_task = _asyncio.create_task(_liveness_sweeper())

    # Resident recovery sweep (§28: expired leases discovered in <=30s). The
    # startup scan above only establishes recovery points at boot; this loop
    # keeps detecting abandoned Runs + upkeeping intervention receipts while
    # the process lives. Each pass is flag-gated + exception-isolated inside
    # recovery_sweep_once, so the loop never dies on a bad pass.
    async def _recovery_sweeper() -> None:
        from polynoia.runtime.recovery import recovery_sweep_once
        from polynoia.settings import settings as _settings

        while True:
            await _asyncio.sleep(
                max(1, int(_settings.runtime_recovery_scan_interval_seconds))
            )
            await recovery_sweep_once()

    _recovery_task = _asyncio.create_task(_recovery_sweeper())

    yield
    # Shutdown
    _sweeper_task.cancel()
    _recovery_task.cancel()
    with contextlib.suppress(_asyncio.CancelledError):
        await _sweeper_task
    with contextlib.suppress(_asyncio.CancelledError):
        await _recovery_task
    from polynoia.adapters.pool import get_pool

    await get_pool().suspend_all()
    await dispose_engine()


def create_app() -> FastAPI:
    app = FastAPI(
        title="Polynoia",
        description="IM-style multi-agent collaboration platform",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        # Local/mobile dev server: allow any browser/WebView origin. The app
        # does not use cookie auth, so we can keep credentials disabled and
        # return the standards-compliant wildcard header.
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(router)
    app.include_router(onboarding_router)
    app.include_router(terminal_router)
    app.include_router(workspace_files_router)
    app.include_router(workspaces_router)
    app.include_router(contacts_router)
    app.include_router(conversations_router)
    app.include_router(tool_permissions_router)
    app.include_router(quality_router)
    app.include_router(benchmark_router)
    app.include_router(role_presets_router)
    app.include_router(literature_router)
    app.include_router(lineage_router)
    app.include_router(repro_router)
    app.include_router(science_output_router)
    app.include_router(research_router)
    app.include_router(research_workspace_router)
    app.include_router(templates_router)
    app.include_router(writing_eval_router)
    app.include_router(runtime_router)
    app.include_router(mediation_router)
    app.include_router(ws_router)
    return app


app = create_app()
