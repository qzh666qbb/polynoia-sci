"""Polynoia server settings (env-driven)."""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="POLYNOIA_", env_file=".env", extra="ignore")

    # Server
    host: str = "0.0.0.0"
    port: int = 7780
    cors_origins: list[str] = [
        "http://localhost:7788",
        "http://127.0.0.1:7788",
        # Packaged desktop builds (Tauri 2) load from a custom-scheme origin and
        # call the server cross-origin; without these the .app/.dmg is CORS-blocked.
        "tauri://localhost",  # macOS / Linux
        "http://tauri.localhost",  # Windows
        # Mobile (Capacitor) WebView origins — the app loads from a localhost
        # scheme and calls the remote server cross-origin. The exact string
        # depends on the Capacitor scheme (https with iosScheme/androidScheme
        # "https"; capacitor:// legacy), so list all; confirm from server logs on
        # first device run. Overridable via POLYNOIA_CORS_ORIGINS.
        "https://localhost",  # Capacitor iOS/Android (scheme "https")
        "capacitor://localhost",  # Capacitor legacy/native scheme
        "http://localhost",  # defensive
        # LAN dev: an Android WebView / phone loads the Vite dev page from the
        # host's LAN IP, then calls the API cross-origin. Both the page origin
        # (:7788) and a direct-backend origin (:7780) must be allowed, else the
        # browser CORS-blocks every request and the app shows no data. Change the
        # IP to your host, or set POLYNOIA_CORS_ORIGINS to override the whole list.
        "http://10.12.48.166:7788",
        "http://10.12.48.166:7780",
    ]

    # Storage — strict platform/user data separation:
    #   • PLATFORM data (providers/adapters/agents/servers/workspace metadata/
    #     conversations/messages/pins/orchestration state) → the central SQLite
    #     DB below, one per Polynoia instance/account, under ~/.polynoia/.
    #   • USER data (agent-written code, git history, artifacts) → the filesystem
    #     git worktrees under `sandbox_root` or the user's real `Workspace.path`.
    #   • BLOBs (chat attachments) → `files_dir`; payloads store a short URL only.
    # `~/.polynoia/` keeps platform data in a stable per-user home, not buried in
    # the repo's cwd. Override any of these via POLYNOIA_DB_URL / _FILES_DIR /
    # _SANDBOX_ROOT.
    polynoia_home: Path = Path.home() / ".polynoia"
    # Installed skill packages (a folder per skill: SKILL.md + resources/scripts),
    # platform-level + reusable across contacts. Fetched from a git URL / local
    # path into here, then placed into each agent's sandbox skills dir at spawn.
    skills_dir: Path = Path.home() / ".polynoia" / "skills"
    # Proxy for `git clone` when installing a skill from a URL. None → git
    # inherits the backend process's http(s)_proxy env (how it's launched behind
    # the GFW). Set POLYNOIA_GIT_PROXY to override explicitly (e.g.
    # http://127.0.0.1:7890).
    git_proxy: str | None = None
    # Skill source-trust whitelist (CogitoAgent R5.4 借鉴). Skills cloned from a
    # git URL are UNTRUSTED by default; only sources listed here are trusted.
    # builtin/local skills are always trusted. An untrusted skill bound in a
    # session tightens that session's effective approval mode to manual (only
    # narrows, never loosens). Entries are repo/org URLs, e.g.
    # POLYNOIA_TRUSTED_SKILL_SOURCES='["https://github.com/obra/superpowers"]'.
    # Trust proves origin, not content safety.
    trusted_skill_sources: list[str] = []
    # Skill signing-key trust list (ErgalicsStudio P0-4). Ed25519 key fingerprints
    # (``ed25519:<sha256(pub)[:32]>``) whose signatures confer ORIGIN trust on a
    # skill manifest. ORTHOGONAL to trusted_skill_sources (source URL) and to the
    # approval handshake: a valid signature proves who signed these exact bytes,
    # never behavior safety, and never loosens a permission (signature ⊥ permission).
    # A public demo key is structurally barred from trust regardless of this list.
    # POLYNOIA_TRUSTED_SKILL_SIGNING_KEYS='["ed25519:…"]'.
    trusted_skill_signing_keys: list[str] = []
    db_url: str = f"sqlite+aiosqlite:///{Path.home() / '.polynoia' / 'polynoia.db'}"
    files_dir: Path = Path.home() / ".polynoia" / "files"
    sandbox_root: Path = Path.home() / "sandbox" / "polynoia"

    # U2 Runtime Ledger (系统总体设计 §11, §30 U2, §31 Feature Flags). The ledger
    # is a BYPASS observer: it records Run/Branch/Attempt/Envelope/Event facts
    # alongside the legacy polynoia_turns / conversation_events streams without
    # changing business behavior. Default ON so the lineage is captured; set
    # POLYNOIA_RUNTIME_LEDGER_ENABLED=0 as a kill switch (§31.3) — the recorder
    # then no-ops and the legacy path is untouched.
    runtime_ledger_enabled: bool = True

    # U3 durable runtime (系统总体设计 §12-14, §30 U3, §31). The transactional
    # layer — Lease/fencing, durable WaitState, two-phase Checkpoint, Effect
    # Ledger, dirty snapshot, recovery scanner. Master gate; the primitives also
    # require runtime_ledger_enabled. The two business-adjacent wirings have their
    # own kill switches (§31.3) so each can be disabled independently without
    # touching the legacy path: WaitState double-write at the ask endpoints, and
    # Effect wrapping at the tool-execution narrow waist.
    runtime_u3_enabled: bool = True
    runtime_wait_durable_enabled: bool = True
    runtime_effect_ledger_enabled: bool = True
    # Recovery scanner: detect expired-lease Runs and establish a fenced recovery
    # point (§13.4). Independent kill switch so the startup/periodic scan can be
    # disabled without touching the Lease/Wait/Effect/Checkpoint primitives.
    runtime_recovery_enabled: bool = True
    # Lease lifetime before the recovery scanner considers a Run abandoned.
    runtime_lease_ttl_seconds: int = 120
    # Resident recovery sweep cadence (§28: expired leases discovered in <=30s).
    runtime_recovery_scan_interval_seconds: int = 15
    # Real Harness resume (§13.4 integration): a recovered Run leaves a durable
    # resume intent that the conversation's next WS connection consumes by
    # re-driving the orphaned turn through the SAME retry primitive. Kill switch:
    # POLYNOIA_RUNTIME_RESUME_ENABLED=0 keeps the scanner's fenced recovery point
    # but never requests an execution re-drive.
    runtime_resume_enabled: bool = True

    # U4 Jarvis Observe Shadow (系统总体设计 §15, §30 U4, §31.1). The mediation
    # layer is a BYPASS observer: it rebuilds an authorized Trace from Runtime /
    # legacy facts and records shadow progress answers + checkpoints for offline
    # evaluation ONLY — nothing is shown to the user (user-visible observe waits
    # for the Output Gate, U5). Kill switch (§31.3): set
    # POLYNOIA_MEDIATOR_SHADOW_ENABLED=0 and the mediation layer no-ops without
    # touching the legacy execution path.
    mediator_shadow_enabled: bool = True

    # U6 Jarvis Checkpoint (系统总体设计 §15.4, §30 U6, §31.1). Gates the blocking
    # checkpoint machinery: presenting a detected checkpoint to the user, mapping a
    # RuntimeWaitState(wait_kind=mediator_checkpoint) and accepting a GuidanceResponse.
    # Detection still records in shadow when this is off; only the user-visible
    # present/block/answer path no-ops. Presentation additionally requires an assist
    # session (§15.5) and passes the Output ReleaseGate (U5). Kill switch (§31.3):
    # POLYNOIA_MEDIATOR_CHECKPOINT_ENABLED=0 disables blocking without touching the
    # shadow detector or the legacy execution path.
    mediator_checkpoint_enabled: bool = True

    # U7 Intervention & Pre-effect Gate (系统总体设计 §16, §30 U7, §31.1). Gates
    # applying accepted guidance to execution: queueing a typed Intervention in
    # the respond transaction and delivering it at the worker's next safe point.
    # Kill switch (§31.3): POLYNOIA_MEDIATOR_INTERVENTION_ENABLED=0 keeps U6
    # semantics — a response still answers/resolves the wait but nothing is
    # queued or injected (已回答 never becomes 已应用).
    mediator_intervention_enabled: bool = True
    # U7 pre-effect gate (§14.4 L3, §17.5): high-risk Effects require a committed
    # ReleaseDecision BEFORE dispatch; deny → the tool is not executed. Kill
    # switch: POLYNOIA_RUNTIME_EFFECT_GUARD_ENABLED=0 restores the U3
    # observe-only Effect bypass (records, never gates).
    runtime_effect_guard_enabled: bool = True

    # U8 Jarvis observe / live LLM / Voice (系统总体设计 §15.5, §22, §30 U8, §31.1).
    # observe is the first user-visible mediation mode: progress answers are
    # released ONLY through the Output ReleaseGate (U5) on an observe session.
    # Kill switch (§31.3): POLYNOIA_MEDIATOR_OBSERVE_ENABLED=0 keeps the mediator
    # shadow-only (answers recorded, never released) without touching assist
    # checkpoints or the legacy execution path.
    mediator_observe_enabled: bool = True
    # Live LLM answer composition is OFF by default: with no provider configured
    # the mediator composes a deterministic, evidence-bound answer (INV-16). When
    # POLYNOIA_MEDIATOR_LIVE_LLM_ENABLED=1 AND an OpenAI-compatible endpoint is
    # configured, the LLM composer rephrases the grounded claims; any failure or
    # empty result falls back to the deterministic answer (never fail-open).
    mediator_live_llm_enabled: bool = False
    mediator_llm_model: str = "gpt-4o-mini"
    # Voice is OFF by default (§22.5/§389 默认关闭语音). The pluggable ASR/VAD/TTS
    # framework falls back to text; turning it off never affects text mediation.
    # Kill switch (§31.3): POLYNOIA_MEDIATOR_VOICE_ENABLED=0 disables the speech
    # gateway entirely (text-only mediation unchanged).
    mediator_voice_enabled: bool = False

    # U5 unified Output ReleaseGate (系统总体设计 §17, §30 U5, §31.1). The FIRST
    # phase that actually gates user-visible output: every release across the nine
    # channels records a ReleaseDecision and unauthorized candidates are blocked.
    # Kill switch (§31.3): set POLYNOIA_RELEASE_GATE_ENABLED=0 and the gate falls
    # back to the previous stable rule (U1 policy.evaluate, deny-by-default) — it
    # MUST NOT fail-open. The deletion-epoch authority (§18.2) has its own switch
    # so the publish-time epoch compare (§17.6) can be disabled independently.
    release_gate_enabled: bool = True
    governance_deletion_epoch_enabled: bool = True
    # #7 detection-layer supplement to the ReleaseGate (系统总体设计 §17.4 step 4/6).
    # OFF by default so the legacy gate decision is byte-for-byte unchanged
    # (detector_versions stays "none"). When POLYNOIA_RELEASE_ENTITY_DETECTOR_ENABLED=1
    # the pure deterministic entity detector scans candidates and may add reason
    # codes / mask fields (→ redact); it only SUPPLEMENTS the U1 policy, never
    # replaces it. The LLM judge is a further opt-in supplement (default OFF): it
    # runs only when the detector layer is on AND POLYNOIA_RELEASE_LLM_JUDGE_ENABLED=1
    # AND an OpenAI-compatible endpoint is configured; any failure/empty result
    # falls back to a deterministic no-op (never fail-open, §17.4: judge is never
    # the sole defense).
    release_entity_detector_enabled: bool = False
    release_llm_judge_enabled: bool = False
    release_llm_judge_model: str = "gpt-4o-mini"
    # #7d streaming pre-first-token release gate (OpenRath §16.4). OFF by default:
    # the legacy path streams every token live and gates only the durable final
    # text (U5). When POLYNOIA_RELEASE_STREAM_GATE_ENABLED=1 an additive hook admits
    # the live stream BEFORE the first token — LIVE (low-risk), BUFFER (restricted
    # memory: scan a window then stream) or HOLD (high-sensitivity / deletion:
    # never stream prose live; the durable ReleaseGate gates the whole candidate).
    # It only NARROWS live disclosure; the durable gate stays the final authority.
    release_stream_gate_enabled: bool = False
    release_stream_buffer_window: int = 200
    # U-deletion active forgetting (系统总体设计 §18, §30). The DeletionService
    # orchestrator: create DeletionRequest → advance epoch → idempotent cleanup
    # actions → recovery probes → completed/partial. Kill switch (§31.3):
    # POLYNOIA_GOVERNANCE_DELETION_ENABLED=0 makes request_deletion a no-op skip;
    # the legacy revoke path and the epoch authority are untouched.
    governance_deletion_enabled: bool = True

    # Anthropic / OpenAI
    anthropic_api_key: str | None = None
    anthropic_api_base_url: str | None = None
    openai_api_key: str | None = None
    openai_api_base_url: str | None = None
    opencode_api_key: str | None = None
    opencode_api_base_url: str | None = None


settings = Settings()
