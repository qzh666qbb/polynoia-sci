/**
 * TypeScript types mirroring backend Pydantic schemas.
 *
 * P0:hand-maintained. P1+:`make types` 经 datamodel-code-generator
 * 从 apps/server/polynoia/domain/messages.py 自动生成到 packages/shared/.
 */

export type ULID = string;

// ── Inline content ────────────────────────────────────────────
export type InlineSegment =
	| { type: "text"; text: string }
	| { type: "mention"; m: string };
export type TextBlock = { t: "p"; c: string | InlineSegment[] };

// ── Status item ──────────────────────────────────────────────
export type StatusItem = {
	state: "pending" | "run" | "done" | "failed";
	text: string;
};

// ── 12 payload types ─────────────────────────────────────────
export type TextPayload = { kind: "text"; body: TextBlock[] };
/** Model's thinking — streamed live, then folded away (shown on click, de-emphasized). */
export type ReasoningPayload = {
	kind: "reasoning";
	body: TextBlock[];
	seconds?: number | null;
};

export type TaskItem = {
	id: ULID;
	state: "pending" | "run" | "done" | "failed";
	agent: ULID;
	label: string;
	note?: string | null;
	context_refs?: ULID[];
	retry_count?: number;
	/** Tiered model routing: present when the dispatch requested the cheap tier. */
	model_tier?: "strong" | "cheap";
	/** True when cheap was requested but the worker has no cheap_model configured. */
	tier_fallback?: boolean;
};
export type TasksPayload = {
	kind: "tasks";
	title: string;
	tasks: TaskItem[];
	/** Shared handoff contract all sub-tasks must honor (ADR-014). Optional. */
	contract?: string;
};

export type DiscussionStatus =
	| "preparing"
	| "running"
	| "synthesizing"
	| "done"
	| "failed";

export type DiscussionPayload = {
	kind: "discussion";
	discussion_id: ULID;
	topic: string;
	participants: ULID[];
	status: DiscussionStatus;
	trigger?: "discuss";
	created_by?: ULID | null;
	started_at?: string | null;
	ended_at?: string | null;
	conclusion_message_id?: ULID | null;
	round?: number | null;
	max_rounds?: number | null;
};

export type HunkLine = ["add" | "del" | "ctx", number, string];
export type Hunk = { header: string; lines: HunkLine[] };
export type DiffPayload = {
	kind: "diff";
	file: string;
	additions: number;
	deletions: number;
	reviewers?: ULID[];
	hunks: Hunk[];
	applied?: boolean;
	applied_at?: string | null;
	/** Set when this card is an edit an agent ALREADY made + committed
	 * (proactive card) rather than a not-yet-applied proposal. */
	commit_sha?: string | null;
};

export type WebPayload = {
	kind: "web";
	title: string;
	url: string;
	preview_kind?: "url" | "static" | "bundle" | "fullstack";
	deployed?: boolean;
	/** Workspace-relative path of the HTML file to preview by default. */
	file_path?: string | null;
};

export type Swatch = { hex: string; name: string };
export type SwatchesPayload = { kind: "swatches"; swatches: Swatch[] };

export type CopyPayload = {
	kind: "copy";
	hero: string[];
	cta: { primary: string; secondary: string };
};

export type Stat = {
	label: string;
	value: string;
	trend: "up" | "down" | "flat";
	color?: string | null;
};
export type MetricsPayload = {
	kind: "metrics";
	service: string;
	stats: Stat[];
	sparkline: number[];
};

export type SqlPayload = {
	kind: "sql";
	title: string;
	query: string;
	stats: { rows: string; calls: string; avg_ms: number; p99_ms: number };
	explain: {
		node: string;
		cost: string;
		rows: number;
		hot?: boolean;
		why?: string | null;
	}[];
	diagnosis: string;
};

export type SchemaPayload = {
	kind: "schema";
	table: string;
	fields: { name: string; type: string; null: boolean; key?: string | null }[];
	indexes: {
		name: string;
		cols: string;
		kind: "btree" | "hash" | "gin" | "gist";
		existing: boolean;
		recommend: boolean;
		note?: string | null;
	}[];
};

export type LogsPayload = {
	kind: "logs";
	service: string;
	lines: {
		tm: string;
		level: "INFO" | "WARN" | "ERROR" | "DEBUG";
		text: string;
	}[];
};

export type TerminalPayload = {
	kind: "terminal";
	command: string;
	output: string;
	running: boolean;
	mode?: "blocking" | "background";
	label?: string | null;
	process_id?: string | null;
	pid?: number | null;
	pgid?: number | null;
	exit_code?: number | null;
	truncated?: boolean;
	output_bytes?: number;
	spill_files?: string[];
};

export type ApiPayload = {
	kind: "api";
	method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
	path: string;
	desc: string;
	params: {
		name: string;
		in: string;
		type: string;
		required: boolean;
		eg?: string | null;
	}[];
	perf?: { before: string; after: string } | null;
};

export type TypingPayload = { kind: "typing"; note?: string | null };

export type ToolCallPayload = {
	kind: "tool-call";
	tool_call_id: string;
	name: string;
	input: Record<string, unknown>;
	state: "pending" | "running" | "completed" | "error";
	output?: unknown;
	output_text?: string | null;
	is_error?: boolean;
	duration_ms?: number | null;
	summary?: string | null;
	input_preview?: string | null;
	execution_surface?: "polynoia-mcp" | "harness-native" | null;
};

export type AskQuestion = {
	id: string;
	kind: "single" | "multi" | "fill";
	label: string;
	sub?: string;
	optional?: boolean;
	options?: { value: string; label: string; desc?: string; tag?: string }[];
	default_value?: unknown;
	placeholder?: string;
};
export type AskFormPayload = {
	kind: "ask-form";
	title: string;
	blocking: boolean;
	questions: AskQuestion[];
};

export type ImagePayload = {
	kind: "image";
	/** data: URL (P0) or absolute http(s) URL (P1+) */
	src: string;
	name?: string | null;
	media_type?: string | null;
	width?: number | null;
	height?: number | null;
	caption?: string | null;
};

export type FilePayload = {
	kind: "file";
	/** data: URL (P0 inline) or absolute http(s) URL (P1+) */
	src: string;
	name: string;
	media_type?: string | null;
	size_bytes?: number | null;
	caption?: string | null;
};

export type FilesPanelItem = {
	src: string;
	name: string;
	media_type?: string | null;
	size_bytes?: number | null;
};

/** External link inside a deliverable panel — a deployed/exposed URL or a
 * download URL. `web` opens in a new tab; `download` triggers a download with
 * `label` as the suggested filename. */
export type LinkItem = {
	url: string;
	label?: string | null;
	kind?: "web" | "download";
	bytes?: number | null;
	note?: string | null;
};

/** The human-approval gate reference recorded on an AI disclosure. The product
 * records/renders it; `unspecified` means no approval was recorded at delivery. */
export type HumanReviewStamp = {
	status?: "approved" | "pending" | "rejected" | "unspecified";
	ref?: string | null;
	note?: string | null;
};

/** AI-generation disclosure attached to a deliverable panel (blueprint §9).
 * Default-on for manuscript documents; persisted in the message → auditable. */
export type AIDisclosure = {
	schema_version?: string;
	scope?: string;
	generated_by?: string;
	generated_at?: string;
	data_local?: boolean;
	human_review?: HumanReviewStamp | null;
	note?: string | null;
	opt_out?: boolean;
};

/** A panel bundling deliverables an agent presented in ONE `present` call —
 * sandbox files and/or external links. One-line `message` + entry list. */
export type FilesPayload = {
	kind: "files";
	message?: string | null;
	files: FilesPanelItem[];
	links?: LinkItem[] | null;
	ai_disclosure?: AIDisclosure | null;
};

/** A turn/conversation-level failure, persisted so it 回显 survives a refresh.
 * Distinct from a tool-call's own state:"error" — this is the WHOLE turn failing
 * (upstream 401/429/500, idle-timeout, adapter crash, abort, no-route). */
export type ErrorPayload = {
	kind: "error";
	message: string;
	agent_id?: ULID | null;
	reason?:
		| "turn_failed"
		| "exception"
		| "timeout"
		| "aborted"
		| "unavailable"
		| "depth_limit"
		| "queued";
	retryable?: boolean;
};

export type ConflictType =
	| "content"
	| "add_add"
	| "modify_delete"
	| "rename"
	| "binary";
export type ConflictFile = {
	path: string;
	ctype: ConflictType;
	markers?: string | null;
	ours?: string | null;
	theirs?: string | null;
	base?: string | null;
	is_binary?: boolean;
	resolution?: string | null;
	side?: "ours" | "theirs" | "delete" | null;
	state?: "conflict" | "resolved";
};
export type ConflictPayload = {
	kind: "conflict";
	conflict_id: ULID;
	conv_id: ULID;
	branch: string;
	agent_id: string;
	/** agent(s) already merged into main on the conflicting side (the "main"
	 * side of the conflict). Lets the UI name it instead of abstract "main". */
	base_agents?: string[];
	into: string;
	status: "open" | "resolving" | "resolved" | "abandoned";
	files: ConflictFile[];
	resolved_by?: string | null;
	resolved_sha?: string | null;
	created_at?: string;
	decided_at?: string | null;
};

export type MessagePayload =
	| TextPayload
	| ReasoningPayload
	| TasksPayload
	| DiscussionPayload
	| DiffPayload
	| WebPayload
	| SwatchesPayload
	| CopyPayload
	| MetricsPayload
	| SqlPayload
	| SchemaPayload
	| LogsPayload
	| TerminalPayload
	| ApiPayload
	| TypingPayload
	| ToolCallPayload
	| AskFormPayload
	| ImagePayload
	| FilePayload
	| FilesPayload
	| ErrorPayload
	| ConflictPayload;

export type Message = {
	id: ULID;
	conv_id: ULID;
	sender_id: ULID;
	payload: MessagePayload;
	statuses?: StatusItem[] | null;
	in_reply_to?: ULID | null;
	/** User can pin individual messages (separate from workspace-level Pin). */
	pinned?: boolean;
	/** Per-turn grouping id (one per run_adapter_turn). Lets the renderer keep a
	 * turn's parts contiguous even when concurrent agents' parts interleave by
	 * arrival — see ADR-024. Null for pre-turn_id rows. */
	turn_id?: string | null;
	created_at: string;
	edited_at?: string | null;
};

// ── Entities ───────────────────────────────────────────────
export type Provider = {
	id: string;
	name: string;
	vendor: string;
	version: string;
	online: boolean;
	color: string;
	bg: string;
};

export type AgentSetup = {
	cli_command?: string | null;
	detected?: boolean;
	detected_version?: string | null;
	is_custom?: boolean;
	auth_kinds?: string[];
	base_model?: string | null;
	docs?: string | null;
	/** Which harness adapter backs this contact. */
	adapter_id?: string | null;
	/** Backend model id, e.g. "claude-sonnet-4-6" or "anthropic/claude-opus-4-7". */
	model?: string | null;
	/** Optional cheap-tier model (same adapter/endpoint) for dispatch model_tier="cheap". */
	cheap_model?: string | null;
	/** Optional per-contact HTTP endpoint. The API key is write-only and is never returned. */
	api_base_url?: string | null;
	has_api_key?: boolean;
	use_host_credentials_unverified?: boolean;
};

export type Agent = {
	id: ULID;
	name: string;
	role?: string | null;
	provider: string;
	handle: string;
	initials: string;
	color: string;
	bg: string;
	tagline?: string | null;
	caps?: string[];
	online?: boolean;
	enabled?: boolean;
	custom?: boolean;
	human?: boolean;
	system_prompt?: string | null;
	tools_whitelist?: string[];
	/** Contact-level skills (capability/prompt presets) injected into this
	 * agent's system prompt at turn time. */
	skills?: {
		name: string;
		instructions: string;
		description?: string | null;
	}[];
	// NOTE: no proxy here — network egress is adapter-level (set in 适配器管理),
	// shared by all contacts of an adapter. See api.setAdapterProxy.
	foreign_from?: string | null;
	setup?: AgentSetup | null;
};

/** Network egress kind for an adapter's spawned CLI subprocesses. */
export type ProxyKind = "system" | "direct" | "custom";

export type Server = {
	id: ULID;
	name: string;
	endpoint: string;
	kind: "embedded" | "remote" | "tunnel";
	online: boolean;
};

export type Workspace = {
	id: ULID;
	server_id: ULID;
	name: string;
	desc?: string | null;
	repo?: string | null;
	color: string;
	role: "Owner" | "Maintainer" | "Contributor";
	members?: ULID[];
};

/** One paper in the literature library — mirrors backend `Literature`. */
export type LiteratureStatus =
	| "unread"
	| "reading"
	| "read"
	| "included"
	| "excluded";

export type Literature = {
	id: ULID;
	workspace_id: ULID | null;
	title: string;
	authors: string[];
	year: number | null;
	venue: string | null;
	doi: string | null;
	url: string | null;
	abstract: string | null;
	tags: string[];
	notes: string;
	status: LiteratureStatus;
	pdf_path: string | null;
	text_path: string | null;
	/** Multimodal parse tally (spec 09 §9.5); null until the background parse finishes. */
	parse_stats?: { ocr_pages: number; figures: number; tables: number } | null;
	created_at: string;
	updated_at: string;
};

/** RAG embedding config view — mirrors backend `_config_view` (key is write-only). */
export type EmbeddingConfigView = {
	mode: "local" | "api";
	local_model: string;
	api_base_url: string;
	api_model: string;
	has_api_key: boolean;
	local_available: boolean;
	models: { id: string; label: string; dim: number }[];
};

/** Scan-page OCR config (spec 09 §9.5). `local` needs the rapidocr extra. */
export type OcrConfigView = {
	mode: "off" | "local" | "vision";
	local_available: boolean;
};

/** Vision-model config for figure captions (spec 09 §9.5; key is write-only). */
export type VisionConfigView = {
	api_base_url: string;
	api_model: string;
	has_api_key: boolean;
	enabled: boolean;
};

export type IndexJobState = "idle" | "running" | "done" | "error";

export type IndexStatus = {
	total_chunks: number;
	embedded_chunks: number;
	meta: {
		model_id: string;
		mode: string;
		dim: number;
		built_at: string;
	} | null;
	stale: boolean;
	job: {
		state: IndexJobState;
		done: number;
		total: number;
		error: string | null;
	};
	local_available: boolean;
	config_model_id: string;
};

/** Provenance of an indexed chunk (spec 09 §9.4). Defaults to "text" for legacy rows. */
export type LiteratureChunkKind = "text" | "ocr" | "figure" | "table";

/** One cosine hit from /api/research/search, joined with paper metadata. */
export type LiteratureSearchHit = {
	score: number;
	chunk_id: string;
	literature_id: string;
	title: string;
	authors: string[];
	year: number | null;
	page: number | null;
	chunk_index: number;
	content: string;
	kind?: LiteratureChunkKind;
	/** "{lit_id}/fig-N.png" or "{lit_id}/tbl-N.md" for figure/table chunks; else null. */
	asset_path?: string | null;
};

// ── Scientific-data lineage (ErgalicsStudio P0-1) ───────────────────
// Mirrors polynoia/research/lineage.py + storage/repo/lineage.py. The ledger is a
// file→run→file DAG: a run consumes input files and produces output files, so
// "which experiment, on which data version, produced this figure" is a traversal.
// Honest coverage: lineage covers ONLY recorded runs (the `label`); historical
// skill CSV ledgers are not backfilled. sha256="unknown" when content wasn't hashed.

export type LineageRunSource =
	| "experiment"
	| "analysis"
	| "figure"
	| "etl"
	| "import"
	| "manual";

export type LineageRunStatus = "ok" | "failed" | "killed" | "superseded";

export type LineageFileRef = {
	file_id: string;
	path: string;
	sha256: string;
};

/** One recorded run — mirrors repo `_run_dict` (RunRecord fields + scope keys). */
export type LineageRun = {
	run_id: string;
	scope_id: string;
	workspace_id: string | null;
	conv_id: string | null;
	source: LineageRunSource;
	label: string;
	status: LineageRunStatus;
	params: Record<string, unknown>;
	metrics: Record<string, unknown>;
	seed: string | null;
	error: string | null;
	parent_run: string | null;
	code_commit: string | null;
	note: string | null;
	inputs: LineageFileRef[];
	outputs: LineageFileRef[];
	input_hash: string;
	output_hash: string;
	created_at: string;
};

export type LineageNode = {
	id: string;
	kind: "file" | "run";
	label: string;
	attrs: Record<string, unknown>;
};

export type LineageEdge = {
	src: string;
	dst: string;
	kind: "input" | "output";
};

/** GET /api/lineage — graph + longest-path layers + run count + honest label. */
export type LineageGraph = {
	nodes: LineageNode[];
	edges: LineageEdge[];
	layers: Record<string, number>;
	run_count: number;
	label: string;
};

/** GET /api/lineage/impact — BFS reachability from one node. */
export type LineageImpact = {
	root: string;
	direction: "downstream" | "upstream";
	found: boolean;
	reachable: string[];
	edges: LineageEdge[];
	depths: Record<string, number>;
	truncated: boolean;
	label: string;
};

// ── Reproduction locks (ErgalicsStudio P0-2) ─────────────────────────
// Mirrors polynoia/research/repro_lock.py. A lock freezes a recorded run's inputs
// + contract; verify reports six-category four-state drift (version skew warn-only);
// reproduce is an honest tolerance-compare of an already-recorded rerun, NOT
// bit-replay. container_digest stays "unknown"; LLM metrics never gate the verdict.

export type ReproDriftCategory =
	| "data"
	| "code"
	| "params"
	| "seed"
	| "versions"
	| "dependency";
export type ReproDriftState = "changed" | "missing" | "added" | "incompatible";
export type ReproSeverity = "error" | "warning" | "info";
export type ReproToleranceMode = "cpu" | "gpu";

/** The core lock dict — the integrity anchor (lock_hash) hashes exactly this. */
export type ReproLockCore = {
	lock_version: number;
	run_id: string;
	scope_id: string;
	label: string;
	source: string;
	data: Record<string, string>;
	code: Record<string, string>;
	params: Record<string, unknown>;
	seed: string | null;
	versions: Record<string, string>;
	dependency: Record<string, string>;
	metrics: Record<string, unknown>;
	metric_flags: Record<string, boolean>;
	tolerance_mode: ReproToleranceMode;
	container_digest: string;
	created_at: string;
};

/** A persisted lock row (GET /api/repro/locks). */
export type ReproLockRow = {
	run_id: string;
	scope_id: string;
	workspace_id: string | null;
	conv_id: string | null;
	label: string;
	source: string;
	lock_hash: string;
	lock: ReproLockCore;
	created_at: string;
};

export type ReproDriftFinding = {
	category: ReproDriftCategory;
	state: ReproDriftState;
	key: string;
	locked: unknown;
	current: unknown;
	severity: ReproSeverity;
};

/** POST /api/repro/verify — six-category drift verdict. */
export type ReproDriftReport = {
	run_id: string;
	findings: ReproDriftFinding[];
	by_category: Record<string, string[]>;
	error_count: number;
	warning_count: number;
	info_count: number;
	clean: boolean;
	label: string;
};

export type ReproMetricComparison = {
	key: string;
	locked: unknown;
	fresh: unknown;
	rel_error?: number | null;
	tolerance?: number | null;
	within?: boolean | null;
	status: "match" | "drift" | "missing" | "added" | "non_deterministic";
	non_deterministic: boolean;
};

export type ReproMetricReport = {
	comparisons: ReproMetricComparison[];
	tolerance: number;
	tolerance_mode: ReproToleranceMode;
	deterministic_total: number;
	deterministic_matched: number;
	llm_count: number;
	all_deterministic_match: boolean;
	label: string;
};

/** POST /api/repro/reproduce — drift + metric tolerance, honest verdict. */
export type ReproReproduceReport = {
	run_id: string;
	fresh_run_id: string | null;
	reproduced: boolean;
	fresh_status: string;
	drift: ReproDriftReport;
	metrics: ReproMetricReport;
	label: string;
};

// ── Unified science-output presentation bus (ErgalicsStudio P0-3) ──────────
// Mirrors polynoia/research/science_output.py. A per-source strip of normalized
// numeric conclusions that REUSES existing metric ids (never a new contract).
// severity/hint carry the provenance caliber: a lexical-proxy is "warning", an
// unmeasurable value is "info" (absence of evidence ≠ failure). The hash is the
// canonical-JSON idempotency key — order/locale-independent, so an SSE reconnect
// or language switch never re-triggers the count-up animation.
export type ScienceSeverity = "ok" | "warning" | "error" | "info";
export type ScienceSourceKind = "run" | "writing" | "evidence";

export type ScienceMetric = {
	key: string;
	label: string;
	value: number | string | null;
	unit: string;
	severity: ScienceSeverity;
	hint: string;
	method: string;
};

export type ScienceOutput = {
	source_kind: ScienceSourceKind;
	source_id: string;
	label: string;
	lang: string;
	metrics: ScienceMetric[];
	hash: string;
};

// ── Skill SDK v1 governance (ErgalicsStudio P0-4) ──────────────────────
// Mirrors governance/skill_manifest.py + skill_signature.py. The badge grades
// DECLARED structure, not verified science; a signature's `trusted` is a provenance
// display signal, never a permission grant (signature ⊥ permission). An unrated
// skill (no manifest) has badge/signature null.
export type SkillTier =
	| "research"
	| "quasi-research"
	| "demonstration"
	| "educational"
	| "unrated";

export type SkillBadge = {
	tier: SkillTier;
	label: string;
	color: string;
	severity_key: string;
	hint: string;
	downgraded: boolean;
};

export type SkillSignatureStatus =
	| "trusted"
	| "unknown_key"
	| "demo_key"
	| "unsigned"
	| "invalid";

export type SkillSignature = {
	status: SkillSignatureStatus;
	valid: boolean;
	trusted: boolean;
	needs_trust_confirmation: boolean;
	fingerprint: string;
	reason: string;
};

export type SkillGovernance = {
	version: string | null;
	tier: SkillTier;
	badge: SkillBadge | null;
	signature: SkillSignature | null;
	permissions?: string[];
};

export type SkillPackage = {
	name: string;
	description: string;
	path: string;
	builtin?: boolean;
	origin?: string;
	source?: string | null;
	trusted?: boolean;
	governance?: SkillGovernance;
};

// ── U8 mediation panel (§20.4, §21.2/21.4/21.5) ──────────────────────
// Mirrors the server projections in polynoia/mediation/{inspector,guidance,
// intervention,checkpoint}.py. 已回答 (answered) ≠ 已应用 (applied): answering a
// checkpoint only QUEUES an Intervention; applied flips once the worker receives
// it (injected/acknowledged). The receipt chain is queued → injected → acknowledged.

export type MediatorMode = "off" | "shadow" | "observe" | "assist" | "voice";
export type MediatorSessionStatus = "active" | "paused" | "degraded" | "closed";

export type MediationSession = {
	id: string;
	conv_id: string;
	root_run_lineage_id: string;
	active_run_id: string | null;
	principal_id: string;
	mode: MediatorMode;
	status: MediatorSessionStatus;
	muted: boolean;
	trace_cursor: number;
	dialogue_cursor: number;
	policy_evaluation_id: string | null;
	deletion_epoch_snapshot_id: string | null;
	version: number;
	started_at: string;
	paused_at: string | null;
	closed_at: string | null;
};

export type CheckpointStatus =
	| "detected"
	| "presented"
	| "answered"
	| "dismissed"
	| "expired"
	| "canceled"
	| "suppressed";

export type CheckpointDetail = {
	id: string;
	session_id: string;
	run_id: string;
	branch_id: string | null;
	target_turn_id: string | null;
	evidence_bundle_id: string | null;
	trigger_kind: string;
	trigger_signature: string;
	severity: string;
	score: number;
	rationale_codes: string[];
	status: CheckpointStatus;
	suppression_reason: string | null;
	created_at: string;
};

/** One mutually-exclusive choice in a GuidanceRequest (server `_opt`). */
export type GuidanceOption = {
	id: string;
	label: string;
	description: string;
};

export type GuidanceRequest = {
	id: string;
	title: string;
	situation_summary: string;
	question: string;
	response_kind: "single" | "multi" | "free_text" | "confirm";
	options: GuidanceOption[];
	recommended_option: string | null;
	consequence_summary: string;
	required: boolean;
	expires_at: string | null;
};

export type CheckpointWait = {
	id: string;
	status: string;
	wait_kind: string;
};

export type InterventionStatus =
	| "proposed"
	| "authorized"
	| "queued"
	| "injected"
	| "acknowledged"
	| "expired"
	| "canceled"
	| "failed";

export type InterventionSummary = {
	id: string;
	response_id: string;
	checkpoint_id: string;
	conv_id: string;
	run_id: string;
	branch_id: string;
	agent_id: string;
	turn_id: string | null;
	injection_mode: string;
	status: InterventionStatus;
	/** True only for injected/acknowledged — the worker actually received it. */
	applied: boolean;
	failure_reason: string | null;
	guidance_hash: string;
	expected_runtime_version: number;
	expected_lease_epoch: number | null;
	queued_at: string;
	injected_at: string | null;
	acknowledged_at: string | null;
	expires_at: string | null;
};

export type CheckpointCard = {
	checkpoint: CheckpointDetail;
	request: GuidanceRequest | null;
	wait: CheckpointWait | null;
	status: CheckpointStatus;
	answered: boolean;
	applied: boolean;
	/** "applied" | "answered" | the checkpoint status — the receipt label. */
	receipt: string;
	interventions: InterventionSummary[];
};

export type MediatorUtterance = {
	id: string;
	session_id: string;
	principal_id: string;
	kind: string;
	user_utterance_id: string | null;
	evidence_bundle_id: string | null;
	content: string;
	release_action: string;
	confidence: number;
	model_id: string | null;
	prompt_hash: string | null;
	latency_ms: number | null;
	created_at: string;
};

/** GET /api/conversations/{conv}/mediation — one conv's whole mediation picture.
 * The server resolves the latest Run and ensures an assist session; an empty
 * picture (run_id/session null) means no Run yet or mediation disabled. */
export type MediationPicture = {
	conv_id: string;
	run_id: string | null;
	session: MediationSession | null;
	mediation_enabled: boolean;
	observe_enabled: boolean;
	checkpoints: CheckpointCard[];
	interventions: InterventionSummary[];
	utterances: MediatorUtterance[];
};

/** GET /api/conversations/{id}/cost-signal — read-only cost-deviation hint
 * (CogitoAgent P0-3). A hint, not a verdict: it never blocks execution. */
export type CostSignal = {
	conv_id: string;
	day: string;
	kind: string;
	severity: string;
	current_cost_usd: number;
	baseline_median_usd: number;
	ratio: number;
	threshold: number;
	sample_size: number;
	note: string;
};

/** One long-run warning (NodeVerdict P1-3). An INFERENCE (blame/severity), never
 * a fact: band is always "inferred", confidence capped at 0.95 and sample-discounted.
 * duration_ms is null for an open/unknown op (never a fabricated 0). */
export type RunWarning = {
	op_id: string;
	parent_id: string | null;
	score: number;
	seed: number;
	blame: number;
	severity: string;
	ratio: number | null;
	duration_ms: number | null;
	open: boolean;
	error: boolean;
	status: string | null;
	confidence: number;
	band: string;
	reason_codes: string[];
};

/** GET /api/conversations/{id}/run-warnings — read-only long-run observation
 * (NodeVerdict P1-3). Replayed from the ledger; never gates. report is null when
 * shadow is off, there is no Run, or evidence is insufficient. */
export type RunWarningsReport = {
	kind: string;
	conv_id: string;
	run_id: string;
	baseline_ms: number | null;
	window_ms: number;
	percentile: number;
	closed_count: number;
	open_count: number;
	evidence_confidence: number;
	warnings: RunWarning[];
	skipped_events: number;
	overflow: boolean;
	rules_version: string;
	labels: string[];
};

/** POST /api/interaction-checkpoints/{id}/responses. applied is always false
 * here — responding queues an Intervention, it never applies guidance (§16.3). */
export type RespondCheckpointResult = {
	checkpoint_id: string;
	request_id: string;
	response_id: string;
	status: string;
	response: Record<string, unknown>;
	wait_id: string | null;
	answered: boolean;
	applied: boolean;
	already_responded: boolean;
	receipt: string;
	intervention_id: string | null;
	injection_mode: string | null;
};

/** POST /api/interaction-checkpoints/{id}/dismiss|snooze. */
export type ResolveCheckpointResult = {
	checkpoint_id: string;
	status: string;
	wait_id: string | null;
	already_resolved: boolean;
	applied: boolean;
};

/** POST /api/mediator-sessions/{id}/utterances — one progress Q&A turn. content
 * is null when the session is shadow or the ReleaseGate denied the answer. */
export type AskMediatorResult = {
	accepted: boolean;
	utterance_id: string;
	session_id: string;
	run_id: string;
	evidence_bundle_id: string | null;
	trace_cursor: number;
	status: string;
	release_action: string;
	released: boolean;
	content: string | null;
	confidence: number;
	coverage: number;
	unsupported: number;
	model_id: string | null;
	live_llm: boolean;
	fallback_reason: string | null;
	already_answered: boolean;
};

// ── Execution-level trace waterfall + causal DAG (NodeVerdict P0-1) ──
// Mirrors polynoia/runtime/trace_view.py build_trace_view over GOVERNED frames.
// The causal DAG is the single source of truth; the waterfall spans are its nodes.
// duration_ms is null for an unpairable operation (point marker, never a fake 0).
// A declared edge is a solid fact; a gap_healed edge is dashed/inferred (the recorded
// parent is missing -> healed to virtual_root_id, which is NEVER a waterfall span).
export type TraceBand = "fact" | "inferred" | "unknown";
export type TraceEdgeKind = "declared" | "gap_healed";
export type TraceProjectionLevel = "status" | "summary" | "governed_detail";

export type TraceSpan = {
	span_id: string;
	lane: string;
	kind: string;
	phase: string | null;
	status: string | null;
	label: string;
	start_ms: number;
	duration_ms: number | null;
	end_ms: number | null;
	confidence: number;
	band: TraceBand;
	closed: boolean;
	source_event_id: string | null;
	parent_event_id: string | null;
	trace_seq: number;
	occurred_at: string;
	frame_ids: string[];
	skew_correction_ms: number;
};

export type TraceEdge = {
	from_span_id: string;
	to_span_id: string;
	edge_kind: TraceEdgeKind;
	confidence: number;
	band: TraceBand;
	dashed: boolean;
};

export type TraceLane = { id: string; span_count: number };

export type TraceViewStats = {
	frame_count: number;
	span_count: number;
	declared_count?: number;
	gap_heal_count?: number;
	orphan_count?: number;
	cyclic_count?: number;
	skew_corrected_count?: number;
	confidence_counts?: { fact: number; inferred: number; unknown: number };
};

/** GET /api/conversations/{conv}/trace-view | /api/mediation/runs/{run}/waterfall.
 * Governance fields are absent on the empty (disabled / no-run) view. */
export type TraceViewData = {
	run_id: string | null;
	conv_id: string | null;
	projection_level?: TraceProjectionLevel;
	decision?: string | null;
	reason_code?: string | null;
	virtual_root_id?: string;
	mediation_enabled?: boolean;
	spans: TraceSpan[];
	edges: TraceEdge[];
	lanes: TraceLane[];
	time_domain?: { start_ms: number; end_ms: number };
	stats: TraceViewStats;
	rules_version?: string;
};

// ── Venue template library (科研工作流 08 §8.2–8.9) ──────────────────
export type VenueTemplateType =
	| "latex"
	| "docx"
	| "pdf-guideline"
	| "sample-paper"
	| "csl";
export type VenueTemplateStatus = "draft" | "confirmed" | "archived";

export type VenueTemplate = {
	id: string;
	workspace_id: string | null;
	venue_name: string;
	aliases: string[];
	publisher: string | null;
	issn: string | null;
	template_type: VenueTemplateType;
	year_edition: string | null;
	profile_json: Record<string, unknown>;
	profile_path: string | null;
	source_files: string[];
	version: number;
	status: VenueTemplateStatus;
	created_at: string;
	updated_at: string;
};

export type VenueTemplateDetail = VenueTemplate & {
	dir: string;
	versions: number[];
};

/** GET /api/templates/search — only CONFIRMED templates match; an empty
 *  result list is an honest miss, never a fabricated near-match. */
export type TemplateMatch = {
	template_id: string;
	venue_name: string;
	aliases: string[];
	publisher: string | null;
	issn: string | null;
	template_type: VenueTemplateType;
	year_edition: string | null;
	version: number;
	status: VenueTemplateStatus;
	score: number;
	match_type: "issn" | "name" | "alias" | "semantic";
	warning: string | null;
};

// ── Writing evaluation (blueprint §7 / P1-D) ─────────────────────────
export type WritingEvalSetSummary = {
	set_id: string;
	version: string;
	variant: string;
	discipline: "stem" | "humanities" | "mixed";
	description: string;
	schema_version: string;
	created_at: string | null;
	n_cases: number;
	source: "bundled" | "disk";
};

/** POST /api/writing-eval/run is SYNCHRONOUS: the aggregate arrives when all
 *  cases finish. Per-case rows persist as BenchmarkRunRow (writing/ prefix). */
export type WritingEvalRunResult = {
	set_id: string;
	version: string;
	variant: string;
	discipline: string;
	schema_version: string;
	ran_at: string;
	n_cases: number;
	n_passed: number;
	metrics: {
		citation_truth_rate: number | null;
		claim_evidence_alignment: number | null;
		consistency_pass: number | null;
	};
	avg_review_rounds: number | null;
	composite: number | null;
	alignment_methods: string[];
	runs: {
		id: string;
		case_key: string;
		status: string;
		score: number | null;
	}[];
};

// ── U8 benchmark suites (offline harness reports on a scratch DB) ────
export type BenchmarkSuiteInfo = {
	suite: string;
	metric_impl_version: string;
	thresholds: Record<string, number>;
};

export type SuiteReportEntry = {
	suite: string;
	cases: number;
	all_met: boolean;
	metrics: Record<string, number>;
	thresholds_met: Record<string, boolean>;
	metric_impl_version: string;
	artifact_dir: string;
	manifest_sha256: string;
};

export type BenchmarkSuiteReport = {
	benchmark: string;
	generated_at: string;
	suites: SuiteReportEntry[];
	gates_met: boolean;
	perf_all_met: boolean;
	honest_boundary: string;
	dimensions?: Record<
		string,
		{
			gates_met?: boolean;
			budgets_met?: boolean;
			environment_dependent?: boolean;
			metrics: Record<string, number>;
		}
	>;
};

// ── Deletion / active forgetting (Gatemen; governance/deletion.py) ───
export type DeletionActionStatus = "running" | "completed" | "skipped" | "failed";
export type DeletionAction = {
	id: string;
	resource_type: string;
	resource_id: string;
	action: string;
	status: DeletionActionStatus;
	evidence_ref: string | null;
	error_code: string | null;
	attempt: number;
};

export type DeletionProbe = {
	probe: "direct" | "confirm" | "synonym" | "indirect";
	passed: boolean;
	detail: string;
};

export type DeletionRequest = {
	deletion_id: string;
	conv_id: string;
	requested_by: string;
	root_resource_refs: string[];
	subject_ids: string[];
	scope: string;
	reason: string | null;
	status: "pending" | "running" | "completed" | "partial";
	epoch_before: string;
	epoch_after: string;
	created_at: string | null;
	completed_at: string | null;
	actions: DeletionAction[];
};

/** POST response when the kill-switch is off — no deletion_id is issued. */
export type DeletionSkipped = {
	status: "skipped";
	reason: string;
	conv_id: string;
};

/** POST success receipt — leaner than the GET record (no refs/requested_by);
 *  probes are only present here, never on GET. */
export type DeletionReceipt = {
	deletion_id: string;
	conv_id: string;
	status: DeletionRequest["status"];
	epoch_before: string;
	epoch_after: string;
	actions: DeletionAction[];
	probes: DeletionProbe[];
};

export type DeletionCreateResult = DeletionReceipt | DeletionSkipped;

// ── Research deep configs (api/research_routes.py) ───────────────────
export type EvidenceConfigView = {
	api_base_url: string;
	api_model: string;
	has_api_key: boolean;
	max_chunks: number;
	enabled: boolean;
};

export type CitationConfigView = {
	has_s2_api_key: boolean;
	crossref_mailto: string;
};

export type ExternalSearchServer = {
	id: string;
	label: string;
	package: string;
	license: string;
	homepage: string;
	note: string;
	enabled: boolean;
	env_keys: string[];
	has_env: Record<string, boolean>;
	missing_env: string[];
};

export type ExternalSearchConfigView = { servers: ExternalSearchServer[] };

// ── Runtime ledger (read-only inspector; UPDATE U0–U8) ───────────────
export type RuntimeRunSummary = {
	id: string;
	conv_id: string;
	root_turn_id: string | null;
	trigger_message_id: string | null;
	root_run_id: string | null;
	parent_run_id: string | null;
	status: string;
	outcome: string | null;
	active_branch_id: string | null;
	head_envelope_id: string | null;
	lease_epoch: number;
	purpose: string | null;
	policy_subject_id: string | null;
	version: number;
	created_at: string;
	started_at: string | null;
	finished_at: string | null;
};

export type RuntimeBranchSummary = {
	id: string;
	run_id: string;
	agent_id: string | null;
	task_id: string | null;
	lane_key: string | null;
	parent_branch_id: string | null;
	status: string;
	head_envelope_id: string | null;
	version: number;
	created_at: string;
	finished_at: string | null;
};

export type RuntimeAttemptSummary = {
	id: string;
	run_id: string;
	branch_id: string;
	turn_id: string | null;
	agent_id: string | null;
	attempt_no: number;
	retry_of_turn_id: string | null;
	status: string;
	start_commit_sha: string | null;
	end_commit_sha: string | null;
	started_at: string | null;
	ended_at: string | null;
};

export type RuntimeEnvelopeSummary = {
	id: string;
	run_id: string;
	branch_id: string;
	attempt_id: string | null;
	turn_id: string | null;
	seq: number;
	parent_envelope_id: string | null;
	envelope_hash: string;
	schema_version: number;
	body: Record<string, unknown>;
	created_at: string;
};

export type RuntimeRunDetail = {
	run: RuntimeRunSummary;
	branches: (RuntimeBranchSummary & {
		attempts: RuntimeAttemptSummary[];
		envelopes: RuntimeEnvelopeSummary[];
	})[];
};

export type RuntimeWait = {
	id: string;
	run_id: string;
	branch_id: string | null;
	conv_id: string;
	wait_kind: string;
	source_object_type: string | null;
	source_object_id: string | null;
	status: string;
	resume_strategy: string | null;
	expected_run_version: number | null;
	expected_lease_epoch: number | null;
	payload: Record<string, unknown>;
	response: Record<string, unknown> | null;
	version: number;
	created_at: string;
	expires_at: string | null;
	resolved_at: string | null;
};

export type RuntimeCheckpoint = {
	id: string;
	run_id: string;
	branch_id: string | null;
	conv_id: string;
	parent_checkpoint_id: string | null;
	status: "preparing" | "committed" | "invalidated";
	envelope_id: string | null;
	message_head_id: string | null;
	memory_projection_id: string | null;
	workspace_snapshot_id: string | null;
	git_base_sha: string | null;
	git_head_sha: string | null;
	effect_cursor: number | null;
	event_cursor: number | null;
	policy_version: number | null;
	deletion_epoch: number | null;
	manifest_hash: string | null;
	invalidation_reason: string | null;
	prepared_at: string | null;
	committed_at: string | null;
	invalidated_at: string | null;
};

export type RuntimeEffect = {
	id: string;
	run_id: string;
	branch_id: string | null;
	conv_id: string;
	effect_kind: string;
	target_system: string;
	operation: string;
	idempotency_key: string;
	status: string;
	attempt: number;
	provider_operation_id: string | null;
	request_hash: string | null;
	response_hash: string | null;
	result_summary: string | null;
	retry_policy: string | null;
	risk_level: string | null;
	error_code: string | null;
	prepared_at: string | null;
	dispatched_at: string | null;
	completed_at: string | null;
	reconciled_at: string | null;
};

export type RuntimeLease = {
	id: string;
	run_id: string;
	conv_id: string;
	worker_id: string;
	epoch: number;
	status: string;
	acquired_at: string;
	expires_at: string;
	renewed_at: string | null;
	released_at: string | null;
};

export type RuntimeEvent = {
	event_id: string;
	event_type: string;
	schema_version: number;
	aggregate_type: string;
	[key: string]: unknown;
};
