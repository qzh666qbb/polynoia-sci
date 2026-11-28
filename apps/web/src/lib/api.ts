import { getServerHttpBase } from "./runtime-config";
/** HTTP API client — Polynoia server REST. */
import type {
	Agent,
	AskMediatorResult,
	BenchmarkSuiteInfo,
	BenchmarkSuiteReport,
	CheckpointCard,
	CitationConfigView,
	ConflictFile,
	CostSignal,
	DeletionCreateResult,
	DeletionRequest,
	EmbeddingConfigView,
	EvidenceConfigView,
	ExternalSearchConfigView,
	IndexStatus,
	InterventionSummary,
	LineageGraph,
	LineageImpact,
	LineageRun,
	Literature,
	LiteratureSearchHit,
	MediationPicture,
	MediationSession,
	OcrConfigView,
	Provider,
	ProxyKind,
	ReproDriftReport,
	ReproLockRow,
	ReproReproduceReport,
	ResolveCheckpointResult,
	RespondCheckpointResult,
	RuntimeCheckpoint,
	RuntimeEffect,
	RuntimeEvent,
	RuntimeLease,
	RuntimeRunDetail,
	RuntimeRunSummary,
	RuntimeWait,
	RunWarningsReport,
	ScienceOutput,
	Server,
	SkillPackage,
	TemplateMatch,
	TraceProjectionLevel,
	TraceViewData,
	VenueTemplate,
	VenueTemplateDetail,
	VenueTemplateType,
	VisionConfigView,
	Workspace,
	WritingEvalRunResult,
	WritingEvalSetSummary,
} from "./types";

export type AdapterProbe = {
	id: string;
	name: string;
	cli: string;
	cli_path: string | null;
	installed: boolean;
	version: string | null;
	authenticated: boolean;
	credential_source?: "cli-login" | "server-endpoint" | null;
	contact_endpoint?: boolean;
	ready?: boolean;
	auth_path: string | null;
	login_cmd: string;
	install_hint: string;
	docs: string;
	tagline: string;
	/** A bundled runtime (pure-API bridge): always installed, no host CLI path. */
	bundled?: boolean;
	/** Whether the user has explicitly clicked 启用 on this adapter card. */
	enabled: boolean;
};

/** An onboarded adapter as returned by /api/adapters/enabled. Network proxy
 * lives here (adapter-level), not on individual contacts. */
export type EnabledAdapter = {
	id: string;
	models: string[];
	default_model: string | null;
	model_hint: string | null;
	proxy: string | null;
	proxy_kind: ProxyKind;
	credential_ready: boolean;
	credential_source: "cli-login" | "server-endpoint" | null;
	supports_contact_endpoint: boolean;
	requires_contact_endpoint: boolean;
	allows_unverified_host_login: boolean;
	/** A bundled runtime (the pure-API bridge) ships with Polynoia — no host CLI
	 * to install. Drives the "no local CLI needed" credential messaging. */
	bundled: boolean;
};

function apiUrl(path: string): string {
	return getServerHttpBase() + path;
}

/** Pending edit row, returned by manual-mode endpoints. */
export type PendingEdit = {
	id: string;
	conv_id: string;
	agent_id: string;
	kind: "edit" | "write" | "apply_patch";
	file_path: string;
	args: Record<string, unknown>;
	status: "pending" | "accepted" | "rejected" | "timeout" | "abandoned";
	created_at: string | null;
	decided_at: string | null;
};

/** ADR-020: an agent in a private DM requesting approval to access a PROJECT.
 * Server pushes via `data-pending-access`; UI renders an approval card with a
 * project picker. On accept the chosen workspace_id is recorded + granted. */
export type PendingAccess = {
	id: string;
	conv_id: string;
	agent_id: string;
	reason: string;
	workspace_id: string | null;
	status: "pending" | "accepted" | "rejected" | "timeout";
	created_at: string | null;
	decided_at: string | null;
};

/** Conversation-wide tool approvals, independent of merge/pending-edit gates. */
export type ApprovalMode = "manual" | "auto" | "full_access";

export type ToolApproval = {
	id: string;
	conv_id: string;
	agent_id: string;
	tool_name: string;
	args: Record<string, unknown>;
	mode: ApprovalMode;
	reason: string;
	status: "pending" | "approved" | "rejected" | "expired" | "cancelled" | "consumed";
	created_at: string;
	expires_at: string;
};

export type ToolPermissionsSnapshot = {
	mode: ApprovalMode;
	sandbox: "workspace-only";
	pending: ToolApproval[];
};

export type ToolPermissionsUpdate = {
	mode: ApprovalMode;
	confirm_full_access?: boolean;
};

export type ToolApprovalDecision = "approve" | "reject";

export type HarnessPermission = {
	id: string;
	conv_id: string;
	agent_id: string;
	provider: string;
	tool_name: string;
	tool_input: Record<string, unknown>;
	title: string;
	description: string;
	options: Array<{
		optionId: string;
		name: string;
		kind: "allow_once" | "allow_always" | "reject_once" | "reject_always";
	}>;
	status: "pending" | "resolved";
};

export type EndpointProbeResult = {
	ok: boolean;
	model_found: boolean;
	models: string[];
	message: string;
};

export type Conflict = {
	id: string;
	conv_id: string;
	workspace_id?: string;
	branch: string;
	agent_id: string;
	base_agents?: string[];
	into?: string;
	status: "open" | "resolving" | "resolved" | "abandoned";
	files: ConflictFile[];
	resolved_by?: string | null;
	resolved_sha?: string | null;
	card_msg_id?: string | null;
	created_at?: string | null;
	decided_at?: string | null;
};

/** One row in the commit-history browser. */
export type CommitMeta = {
	sha: string;
	short: string;
	author: string;
	email: string;
	date: string;
	subject: string;
	files: number;
	additions: number;
	deletions: number;
	/** True for git merge commits (clean merge / resolve+merge). */
	is_merge?: boolean;
	/** Where the commit was made: an agent's worktree branch vs the shared main. */
	lane?: "branch" | "main";
	/** Parent commit SHAs (full) — only populated in graph mode; drives the tree. */
	parents?: string[];
};
/** One changed file inside a commit / working-tree diff. */
export type CommitFileDiff = {
	path: string;
	status: "added" | "deleted" | "modified" | "binary";
	additions: number;
	deletions: number;
	binary: boolean;
	too_large: boolean;
	old_text: string;
	new_text: string;
};
export type CommitDiff = {
	/** Commit sha, or "__working__" for the uncommitted working-tree diff. */
	sha: string;
	parent: string | null;
	files: CommitFileDiff[];
	truncated: boolean;
};

export type ProcessRunItem = {
	id: string;
	conv_id: string;
	message_id: string;
	agent_id: string;
	command: string;
	cwd?: string | null;
	label?: string | null;
	mode: "blocking" | "background";
	status: "starting" | "running" | "exited" | "failed" | "killed" | "lost";
	pid?: number | null;
	pgid?: number | null;
	exit_code?: number | null;
	output_tail?: string | null;
	log_path?: string | null;
	started_at?: string | null;
	ended_at?: string | null;
	last_heartbeat_at?: string | null;
};

export type MemoryKind = "contract" | "decision" | "artifact" | "finding" | "episode";
export type MemoryStatus = "active" | "superseded" | "revoked";

export type MemoryEvidence = {
	confidence?: "low" | "medium" | "high" | null;
	evidence_paths?: string[];
	boundaries?: string | null;
	retrieval_hints?: string[];
};

export type MemoryEntry = {
	id: string;
	/** The server keeps legacy/future kinds inspectable; narrow with a runtime guard. */
	kind: string;
	content: string;
	author_agent_id: string;
	status: MemoryStatus;
	/** Unknown future origins must remain visible instead of being mislabeled. */
	origin: string;
	source_ref: string | null;
	supersedes_id: string | null;
	evidence?: MemoryEvidence | null;
	created_at: string | null;
	status_changed_at: string | null;
};

export type MemoryPage = {
	conv_id: string;
	entries: MemoryEntry[];
	count: number;
	total: number;
	has_more: boolean;
	next_cursor: {
		before_created_at: string;
		before_id: string;
	} | null;
};

/** Back-compat alias for older imports; semantically this is now ProcessRun. */
export type ServiceItem = ProcessRunItem;

async function responseError(res: Response): Promise<Error> {
	const text = await res.text().catch(() => "");
	let detail = text;
	try {
		const payload = JSON.parse(text) as { detail?: unknown; error?: unknown };
		detail = String(payload.detail ?? payload.error ?? text);
	} catch {
		// Plain-text errors are already actionable.
	}
	return Object.assign(new Error(detail || `${res.status} ${res.statusText}`), {
		status: res.status,
	});
}

async function getJSON<T>(path: string, timeoutMs = 12000): Promise<T> {
	// Abortable timeout: without it a stalled backend (e.g. a read stuck behind a
	// write-lock under burst load) leaves the caller spinning forever. With it the
	// fetch rejects, which callers surface as a retryable error state.
	const ctrl = new AbortController();
	const timer = setTimeout(() => ctrl.abort(), timeoutMs);
	try {
		const res = await fetch(apiUrl(path), { signal: ctrl.signal });
		if (!res.ok) throw await responseError(res);
		return (await res.json()) as T;
	} catch (e) {
		if (e instanceof DOMException && e.name === "AbortError") {
			throw new Error(`timeout after ${Math.round(timeoutMs / 1000)}s`);
		}
		throw e;
	} finally {
		clearTimeout(timer);
	}
}

async function mutationJSON<T>(
	method: "POST" | "PUT" | "PATCH" | "DELETE",
	path: string,
	body?: unknown,
	timeoutMs?: number,
): Promise<T> {
	const ctrl = timeoutMs ? new AbortController() : null;
	const timer = timeoutMs ? setTimeout(() => ctrl?.abort(), timeoutMs) : null;
	try {
		const res = await fetch(apiUrl(path), {
			method,
			headers:
				body !== undefined ? { "content-type": "application/json" } : undefined,
			body: body !== undefined ? JSON.stringify(body) : undefined,
			signal: ctrl?.signal,
		});
		if (!res.ok) throw await responseError(res);
		return (await res.json()) as T;
	} catch (e) {
		if (timeoutMs && e instanceof DOMException && e.name === "AbortError") {
			throw new Error(`timeout after ${Math.round(timeoutMs / 1000)}s`);
		}
		throw e;
	} finally {
		if (timer) clearTimeout(timer);
	}
}

async function postJSON<T>(
	path: string,
	body?: unknown,
	timeoutMs?: number,
): Promise<T> {
	return mutationJSON("POST", path, body, timeoutMs);
}

async function patchJSON<T>(path: string, body?: unknown): Promise<T> {
	return mutationJSON("PATCH", path, body);
}

async function putJSON<T>(path: string, body?: unknown): Promise<T> {
	return mutationJSON("PUT", path, body);
}

async function deleteJSON<T>(path: string, timeoutMs?: number): Promise<T> {
	return mutationJSON("DELETE", path, undefined, timeoutMs);
}

/** Same-origin GET-download via a transient <a download>. The server sets
 * Content-Disposition so the browser saves instead of navigating. */
function triggerDownload(url: string): void {
	const a = document.createElement("a");
	a.href = apiUrl(url);
	// Empty filename = let the server's Content-Disposition decide.
	a.setAttribute("download", "");
	document.body.appendChild(a);
	a.click();
	a.remove();
}

/** Pull a filename out of a Content-Disposition header. Prefers RFC 5987
 * filename* (UTF-8 percent-encoded) over the ASCII fallback. */
function parseDispositionFilename(disposition: string): string | null {
	const star = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
	if (star) {
		try {
			return decodeURIComponent(star[1]);
		} catch {
			/* fall through */
		}
	}
	const plain = /filename="([^"]+)"/i.exec(disposition);
	return plain ? plain[1] : null;
}

/**
 * Conversation list item — server returns Pydantic `Conversation.model_dump()`.
 * Times are ISO 8601 strings here, not Date objects, to keep the wire shape
 * stable across HTTP/WS/IPC.
 */
export type ConversationSummary = {
	id: string;
	workspace_id: string | null;
	title: string;
	members: string[];
	direct: boolean;
	group: boolean;
	orchestrator_profile: "default" | "backend" | "product" | "you" | null;
	pinned: boolean;
	archived: boolean;
	unread: number;
	draft_text: string;
	draft_attachments: DraftAttachment[];
	last_message_at: string | null;
	created_at: string;
	updated_at: string;
	/** Per-conversation merge gate. Manual is retained only for legacy rows;
	 * the active product flow always uses auto. */
	merge_mode: "auto" | "manual";
	/** Per-member role assignment (agent_id → free-text role).
	 * Empty/missing keys = no role assigned for that member. */
	member_roles: Record<string, string>;
	/** Designated orchestrator member (null = flat group). */
	orchestrator_member_id: string | null;
	/** Live, non-persisted backend execution state for list badges. */
	running_agents?: Array<{
		agent_id: string;
		status: "starting" | "streaming" | "idle" | "aborted" | "error";
		phase?: "thinking" | "generating" | "executing" | "replying";
		tool?: string;
		message?: string;
	}>;
	/** Newest message preview for the sidebar subtitle (微信/Slack-style).
	 * Derived server-side, route-injected like running_agents. `text` is the
	 * flattened body for text/reasoning messages and "" for the other card
	 * kinds — for those the client localizes a label from `last_message_kind`.
	 * sender_id is "you" or an agent id; kind is the payload discriminator.
	 * All absent/null when the conversation has no messages yet. */
	last_message_text?: string;
	last_message_sender_id?: string | null;
	last_message_kind?: string | null;
};

export type DraftAttachment = {
	id?: string;
	kind: "image" | "file";
	src: string;
	name: string;
	media_type?: string | null;
	size_bytes?: number | null;
};

export const api = {
	// Seed-style read endpoints (now SQL-backed)
	providers: () => getJSON<Provider[]>("/api/providers"),
	agents: () => getJSON<Agent[]>("/api/agents"),
	servers: () => getJSON<Server[]>("/api/servers"),
	workspaces: () => getJSON<Workspace[]>("/api/workspaces"),

	// Tool approval policy is shared by every member of this conversation.
	getToolPermissions: (convId: string) =>
		getJSON<ToolPermissionsSnapshot>(
			`/api/conversations/${encodeURIComponent(convId)}/tool-permissions`,
		),
	updateToolPermissions: (convId: string, body: ToolPermissionsUpdate) =>
		mutationJSON<ToolPermissionsSnapshot>(
			"PATCH",
			`/api/conversations/${encodeURIComponent(convId)}/tool-permissions`,
			body,
			12000,
		),
	decideToolApproval: (convId: string, id: string, decision: ToolApprovalDecision) =>
		postJSON<ToolApproval>(
			`/api/conversations/${encodeURIComponent(convId)}/tool-approvals/${encodeURIComponent(id)}/decide`,
			{ decision },
			12000,
		),

	// Conversations
	conversations: (filters?: {
		archived?: boolean;
		workspaceId?: string;
		pinned?: boolean;
		unreadOnly?: boolean;
		/** Substring search across title + message body text. */
		q?: string;
	}) => {
		const qs = new URLSearchParams();
		if (filters?.archived !== undefined)
			qs.set("archived", String(filters.archived));
		if (filters?.workspaceId) qs.set("workspace_id", filters.workspaceId);
		if (filters?.pinned !== undefined) qs.set("pinned", String(filters.pinned));
		if (filters?.unreadOnly) qs.set("unread_only", "true");
		if (filters?.q && filters.q.trim()) qs.set("q", filters.q.trim());
		const query = qs.toString();
		return getJSON<ConversationSummary[]>(
			`/api/conversations${query ? "?" + query : ""}`,
		);
	},
	createWorkspace: (body: {
		name: string;
		desc?: string;
		members: string[];
		color?: string;
		server_id?: string;
		/** Optional: bind to an EXISTING absolute directory on disk (the user's own
		 * project path) instead of an auto-managed sandbox. */
		path?: string;
	}) =>
		postJSON<{ workspace: Workspace; main_conv_id: string | null }>(
			"/api/workspaces",
			body,
		),
	/** One-click research workspace: project + 5-role team (presets + skills)
	 * + a seeded group brief conversation. adapter_id + model apply to all roles. */
	createResearchWorkspace: (body: {
		name?: string;
		adapter_id: string;
		model: string;
		api_key?: string;
		api_base_url?: string;
		use_host_credentials_unverified?: boolean;
	}) =>
		postJSON<{ workspace: Workspace; contacts: Agent[]; conv_id: string }>(
			"/api/research/workspace",
			body,
		),
	/** Installed skill packages (folder per skill). Each carries a `governance`
	 * block (SDK v1 four-level badge + Ed25519 signature status); unrated when a
	 * skill has no manifest. `lang` localizes the badge. */
	listSkills: (lang?: "zh" | "en") =>
		getJSON<SkillPackage[]>(`/api/skills${lang ? `?lang=${lang}` : ""}`),
	/** Install skill(s) from a git URL, local path, or local .zip. A source can be
	 * a single skill OR a collection (e.g. a plugin's skills/), so it returns a
	 * LIST. A .zip is prescanned (traversal/symlink/zip-bomb/size) before extract. */
	installSkill: (source: string, name?: string) =>
		postJSON<{ name: string; description: string; path: string }[]>(
			"/api/skills",
			{
				source,
				name,
			},
		),
	/** Uninstall an installed skill package by name (removes its folder). */
	deleteSkill: (name: string) =>
		deleteJSON<{ ok: boolean }>(`/api/skills/${encodeURIComponent(name)}`),
	/** Edit a project's persona-level fields (name / desc / color). Sidebar ⋮
	 * 「编辑项目」. Mirrors updateContact. */
	updateWorkspace: (
		id: string,
		body: Partial<{
			name: string;
			desc: string | null;
			color: string;
			members: string[];
		}>,
	) =>
		fetch(apiUrl(`/api/workspaces/${id}`), {
			method: "PATCH",
			headers: { "content-type": "application/json" },
			body: JSON.stringify(body),
		}).then((r) => {
			if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
			return r.json() as Promise<{ workspace: Workspace }>;
		}),
	/** Delete a project + its conversations. Sidebar ⋮「删除项目」. */
	deleteWorkspace: (id: string) =>
		deleteJSON<{ ok: boolean; error?: string }>(`/api/workspaces/${id}`),
	createConversation: (body: {
		workspace_id?: string | null;
		title: string;
		members: string[];
		direct?: boolean;
		group?: boolean;
		id?: string;
		/** Per-member free-text role description, scoped to this conversation. */
		member_roles?: Record<string, string>;
		/** Which member acts as orchestrator (null = no orchestrator). */
		orchestrator_member_id?: string | null;
		/** Initial input-box draft for this conversation. */
		draft_text?: string;
		draft_attachments?: DraftAttachment[];
	}) => postJSON<ConversationSummary>("/api/conversations", body),
	deleteConv: (convId: string) =>
		deleteJSON<{ ok: boolean }>(`/api/conversations/${convId}`),
	/** Rename a conversation. Returns the updated conv summary. */
	renameConv: (convId: string, title: string) =>
		patchJSON<ConversationSummary>(`/api/conversations/${convId}/title`, {
			title,
		}),
	interruptStuckWrite: (convId: string, msgId: string) =>
		patchJSON<{ ok: boolean; updated: boolean }>(
			`/api/conversations/${convId}/messages/${msgId}/interrupt-stuck-write`,
		),
	/** Single-conv summary fetch. Returns the same shape as the list endpoint. */
	/** Upload an attachment (raw bytes) → returns a server URL to reference in
	 * the message payload (instead of inlining base64). */
	upload: (file: File, name: string, convId?: string) =>
		fetch(
			apiUrl(
				`/api/upload?name=${encodeURIComponent(name)}${convId ? `&conv_id=${encodeURIComponent(convId)}` : ""}`,
			),
			{
				method: "POST",
				headers: { "content-type": file.type || "application/octet-stream" },
				body: file,
			},
		).then(async (r) => {
			if (!r.ok)
				throw new Error(
					(await r.text().catch(() => "")) || `${r.status} ${r.statusText}`,
				);
			return r.json() as Promise<{
				id?: string;
				url: string;
				name: string;
				/** Agent-relative sandbox path for per-conv uploads, e.g. uploads/foo.png */
				path?: string;
				media_type: string;
				size_bytes: number;
			}>;
		}),
	getConv: (convId: string) => {
		// Synthetic DM conv (`dm-<agentId>`) has no DB row until the first user
		// message — the server is designed to 404 these. Short-circuit before
		// fetching so the inevitable 404 doesn't spam the devtools Console.
		// Callers (`ChatPane` / `MembersListView` / `AgentDetailView`) already
		// `.catch(() => {})` this, so reject keeps the existing fallback path.
		if (convId.startsWith("dm-")) {
			return Promise.reject(new Error("synthetic dm conv"));
		}
		return getJSON<ConversationSummary>(`/api/conversations/${convId}`);
	},
	/** Still-open ask-forms (agent questions awaiting an answer) — used to
	 * re-hydrate the floating panel after a refresh. */
	openAskForms: (convId: string) =>
		getJSON<{
			ask_forms: Array<{
				id: string;
				agent_id: string;
				kind: "ask-form";
				title: string;
				blocking: boolean;
				questions: unknown[];
				blocking_tool?: boolean;
			}>;
		}>(`/api/conversations/${convId}/ask-forms`),
	/** Resolve a blocking `ask_user` tool call (⑥) — the suspended agent turn
	 * continues with this answer. Only used for blocking_tool ask-forms. */
	answerAsk: (convId: string, askId: string, answer: string) =>
		postJSON<{ ok: boolean; orphaned?: boolean }>(
			`/api/conversations/${convId}/ask/${askId}/answer`,
			{ answer },
		),
	/** Paginated message fetch. `before` is an ISO timestamp cursor —
	 * `null` for the latest page, then pass back the oldest message's
	 * `created_at` to walk further into the past. */
	convMessages: (
		convId: string,
		opts: {
			limit?: number;
			before?: string | null;
			beforeId?: string | null;
		} = {},
	) => {
		const qs = new URLSearchParams();
		if (opts.limit) qs.set("limit", String(opts.limit));
		if (opts.before) qs.set("before", opts.before);
		// Composite cursor: pair the timestamp with the oldest row's id so we can
		// page past a millisecond shared by more rows than fit one page (else the
		// conversation start is unreachable on scroll-up).
		if (opts.beforeId) qs.set("before_id", opts.beforeId);
		const q = qs.toString();
		return getJSON<{
			messages: Array<{
				id: string;
				conv_id: string;
				sender_id: string;
				payload: Record<string, unknown>;
				created_at: string;
			}>;
			has_more: boolean;
		}>(`/api/conversations/${convId}/messages${q ? "?" + q : ""}`);
	},
	archiveConv: (convId: string) =>
		postJSON<{ ok: boolean }>(`/api/conversations/${convId}/archive`),
	unarchiveConv: (convId: string) =>
		postJSON<{ ok: boolean }>(`/api/conversations/${convId}/unarchive`),
	pinConv: (convId: string) =>
		postJSON<{ ok: boolean }>(`/api/conversations/${convId}/pin`),
	unpinConv: (convId: string) =>
		postJSON<{ ok: boolean }>(`/api/conversations/${convId}/unpin`),
	markConvRead: (convId: string) =>
		postJSON<{ ok: boolean }>(`/api/conversations/${convId}/read`),
	convMemory: (
		convId: string,
		opts: {
			view?: "context" | "active" | "history";
			limit?: number;
			beforeCreatedAt?: string | null;
			beforeId?: string | null;
		} = {},
	) => {
		const qs = new URLSearchParams();
		qs.set("view", opts.view ?? "context");
		qs.set("limit", String(opts.limit ?? 100));
		if (opts.beforeCreatedAt) qs.set("before_created_at", opts.beforeCreatedAt);
		if (opts.beforeId) qs.set("before_id", opts.beforeId);
		return getJSON<MemoryPage>(
			`/api/conversations/${convId}/memory?${qs.toString()}`,
		);
	},
	supersedeMemory: (
		convId: string,
		memoryId: string,
		body: { content: string; kind?: MemoryKind },
	) =>
		postJSON<{ kind: "superseded"; entry: MemoryEntry }>(
			`/api/conversations/${convId}/memory/${memoryId}/supersede`,
			body,
			12_000,
		),
	revokeMemory: (convId: string, memoryId: string) =>
		deleteJSON<{ ok: boolean; id: string; status: "revoked" }>(
			`/api/conversations/${convId}/memory/${memoryId}`,
			12_000,
		),
	setConvDraft: (convId: string, draftText: string) =>
		patchJSON<{ ok: boolean }>(`/api/conversations/${convId}/draft`, {
			draft_text: draftText,
		}),
	setConvDraftAttachments: (convId: string, attachments: DraftAttachment[]) =>
		patchJSON<{ ok: boolean }>(
			`/api/conversations/${convId}/draft_attachments`,
			{ draft_attachments: attachments },
		),
	/** Replace per-member role assignments for a group conv. Server appends
	 * a system-event message describing the diff, which agents pick up via
	 * L4 history on the next turn. Returns the updated conv summary. */
	setMemberRoles: (convId: string, roles: Record<string, string>) =>
		patchJSON<ConversationSummary>(
			`/api/conversations/${convId}/member_roles`,
			{ roles },
		),
	/** Replace a group conv's FULL member list (add/remove). The designated
	 * orchestrator must stay in the list. Returns the updated conv summary. */
	setConvMembers: (convId: string, members: string[]) =>
		patchJSON<ConversationSummary>(`/api/conversations/${convId}/members`, {
			members,
		}),
	/** Flip a conv's merge gate. Returns the updated conv summary. */
	setMergeMode: (convId: string, mode: "auto" | "manual") =>
		patchJSON<ConversationSummary>(`/api/conversations/${convId}/merge_mode`, {
			mode,
		}),
	/** IA: attach a project (workspace) to a conversation, or detach it
	 * (`workspaceId: null`). Workspaces are an OPTIONAL, lazily-attached
	 * capability — a thread starts plain and gains a sandbox only when needed.
	 * Server appends a system event; returns the updated conv summary. */
	setConvWorkspace: (convId: string, workspaceId: string | null) =>
		patchJSON<ConversationSummary>(`/api/conversations/${convId}/workspace`, {
			workspace_id: workspaceId,
		}),
	/** IA: promote a DM/group into a project — mint a fresh sandbox-backed
	 * workspace seeded from the conv's members and attach it. 409s if the
	 * conv already has a workspace. */
	promoteConvToProject: (
		convId: string,
		body?: { name?: string; color?: string },
	) =>
		postJSON<{ workspace: Workspace; conversation: ConversationSummary }>(
			`/api/conversations/${convId}/promote`,
			body ?? {},
		),
	/** IA: every conversation (DM + group, across all projects or none) that
	 * this agent is a member of — the unified "我和 X 的所有对话" view. */
	agentConversations: (agentId: string, opts?: { archived?: boolean }) =>
		getJSON<ConversationSummary[]>(
			`/api/agents/${agentId}/conversations${opts?.archived ? "?archived=true" : ""}`,
		),

	// Onboarding — adapter layer
	probeAdapters: () => getJSON<AdapterProbe[]>("/api/onboarding/adapters"),
	// Re-read host CLI logins into all sandboxes + evict cached sessions, so a
	// switched account (claude/codex re-login) takes effect on the next turn.
	refreshAdapterCredentials: () =>
		postJSON<{
			ok: boolean;
			sandboxes_refreshed: number;
			sessions_evicted: number;
		}>("/api/adapters/refresh-credentials"),
	enableAgent: (id: string) =>
		postJSON<{ agent: Agent }>(`/api/agents/${id}/enable`),
	disableAgent: (id: string) =>
		postJSON<{ ok: boolean }>(`/api/agents/${id}/disable`),

	// Contacts — user-created agents using an enabled adapter
	listEnabledAdapters: () => getJSON<EnabledAdapter[]>("/api/adapters/enabled"),
	// Network egress for an adapter (shared by all its contacts). proxy is only
	// honored when proxy_kind === "custom".
	setAdapterProxy: (
		id: string,
		body: { proxy_kind: ProxyKind; proxy: string | null },
	) =>
		fetch(apiUrl(`/api/adapters/${id}/proxy`), {
			method: "PUT",
			headers: { "content-type": "application/json" },
			body: JSON.stringify(body),
		}).then((r) => {
			if (!r.ok) throw new Error(`setAdapterProxy ${id}: ${r.status}`);
			return r.json() as Promise<{
				adapter_id: string;
				proxy: string | null;
				proxy_kind: ProxyKind;
			}>;
		}),
	createContact: (body: {
		adapter_id: string;
		name: string;
		model: string;
		cheap_model?: string;
		system_prompt?: string;
		color?: string;
		initials?: string;
		tagline?: string;
		tool_role?: string;
		tools_whitelist?: string[];
		api_key?: string;
		api_base_url?: string | null;
		use_host_credentials_unverified?: boolean;
		skills?: { name: string; instructions: string; description?: string }[];
	}) => postJSON<{ contact: Agent }>("/api/contacts", body),
	/** Preview a rewind anchored to one persisted user message. */
	rewindPreview: (convId: string, fromMsgId: string) =>
		getJSON<{
			ok: boolean;
			code_restore: boolean;
			commits: number;
			files: string[];
			authors: string[];
			head: string;
			blocked: boolean;
			error?: string;
		}>(
			`/api/conversations/${convId}/rewind-preview?from_msg_id=${encodeURIComponent(fromMsgId)}`,
		),
	/**「从此处重来」: delete `fromMsgId` + every later msg in this conv, AND (if
	 * the conv has a workspace) restore main to that msg's code_sha. Returns
	 * `deleted` count and the restored commit when code changed. */
	rewindConv: (convId: string, fromMsgId: string) =>
		postJSON<{
			ok: boolean;
			rewind_id: string;
			deleted: number;
			restored: string | null;
		}>(`/api/conversations/${convId}/rewind`, {
			from_msg_id: fromMsgId,
		}),
	/** 对话式创建: infer a contact config from a free-text description (prefills
	 * the create form; user reviews + edits). Deterministic heuristics server-side. */
	suggestContact: (description: string) =>
		postJSON<{
			adapter_id: string;
			name: string;
			tool_role: string;
			tools_whitelist: string[];
			system_prompt: string;
			tagline: string;
			caps: string[];
			color: string;
		}>("/api/contacts/suggest", { description }),
	updateContact: (
		id: string,
		body: Partial<{
			name: string;
			model: string;
			cheap_model: string | null;
			system_prompt: string;
			color: string;
			initials: string;
			tagline: string;
			tool_role: string;
			tools_whitelist: string[];
			api_key: string | null;
			api_base_url: string | null;
			skills: { name: string; instructions: string; description?: string }[];
		}>,
	) =>
		fetch(apiUrl(`/api/contacts/${id}`), {
			method: "PATCH",
			headers: { "content-type": "application/json" },
			body: JSON.stringify(body),
		}).then((r) => {
			if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
			return r.json() as Promise<{ contact: Agent }>;
		}),
	deleteContact: (id: string) =>
		deleteJSON<{
			ok: boolean;
			error?: string;
			kind?: string;
			workspaces?: string[];
		}>(`/api/contacts/${id}`),

	health: () =>
		getJSON<{ status: string; version: string; time: string }>("/api/health"),

	/** List managed bash process runs owned by this conv. */
	listServices: (convId: string) =>
		getJSON<{ processes: ProcessRunItem[] }>(
			`/api/conversations/${convId}/process-runs`,
		),

	/** Stop a managed process run. */
	stopService: (processId: string) =>
		deleteJSON<{ ok: boolean; killed: boolean }>(
			`/api/process-runs/${processId}`,
		),

	/** Apply a Diff card to the conv's sandbox. Server reconstructs unified
	 * diff from hunks + git apply + commit. Returns new short sha on success.
	 */
	applyDiff: (body: {
		conv_id: string;
		file: string;
		hunks: Array<{ header: string; lines: Array<[string, number, string]> }>;
		message_id?: string;
	}) =>
		postJSON<{ ok: boolean; sha?: string; error?: string; note?: string }>(
			"/api/diff/apply",
			body,
		),

	// ── Workspace files (Phase B + C) ──────────────────────────────
	/** List one level of workspace files. Pass empty path for root. */
	workspaceFiles: (wsId: string, path = "") =>
		getJSON<{
			path: string;
			entries: Array<{
				name: string;
				type: "file" | "dir";
				size: number | null;
				modified: number;
			}>;
		}>(
			`/api/workspaces/${wsId}/files${path ? "?path=" + encodeURIComponent(path) : ""}`,
		),
	/** Read a workspace file as UTF-8 text. */
	workspaceFileRead: async (wsId: string, path: string) => {
		const r = await fetch(
			apiUrl(
				`/api/workspaces/${wsId}/files/raw?path=${encodeURIComponent(path)}`,
			),
		);
		if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
		return {
			content: await r.text(),
			modified: Number(r.headers.get("X-Modified") || "0"),
		};
	},
	/** Write a workspace file + auto-commit on main. */
	workspaceFileWrite: async (wsId: string, path: string, content: string) => {
		const r = await fetch(
			apiUrl(
				`/api/workspaces/${wsId}/files/raw?path=${encodeURIComponent(path)}`,
			),
			{
				method: "PUT",
				headers: { "content-type": "text/plain; charset=utf-8" },
				body: content,
			},
		);
		if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
		return r.json() as Promise<{
			ok: boolean;
			sha: string | null;
			modified: number;
		}>;
	},
	/** Read a workspace file as raw bytes. Used for binary previews such as .xlsx,
	 * and (mobile) for ALL previews via /files/blob.
	 *
	 * Uses XMLHttpRequest, not fetch(): some Android WebViews throw
	 * "TypeError: Failed to fetch" on fetch() of a binary octet-stream response
	 * (even same-origin) while XHR with responseType=arraybuffer succeeds. Same
	 * behavior in real browsers — this is purely a WebView compatibility choice. */
	workspaceFileBytesRead: (wsId: string, path: string) => {
		const url = apiUrl(
			`/api/workspaces/${wsId}/files/blob?path=${encodeURIComponent(path)}`,
		);
		const attempt = () =>
			new Promise<{ data: ArrayBuffer; modified: number }>(
				(resolve, reject) => {
					const xhr = new XMLHttpRequest();
					xhr.open("GET", url, true);
					xhr.responseType = "arraybuffer";
					xhr.timeout = 30000;
					xhr.onload = () => {
						if (xhr.status >= 200 && xhr.status < 300) {
							resolve({
								data: xhr.response as ArrayBuffer,
								modified: Number(xhr.getResponseHeader("X-Modified") || "0"),
							});
						} else {
							reject(
								new Error(
									`${xhr.status} ${xhr.statusText || "request failed"}`,
								),
							);
						}
					};
					xhr.onerror = () => reject(new Error("network error (xhr)"));
					xhr.ontimeout = () => reject(new Error("request timed out"));
					xhr.send();
				},
			);
		// Retry transient WebView network errors (the dev server juggles HMR +
		// many module requests; the WebView occasionally drops an in-flight XHR).
		// Retry only on network/timeout, not on HTTP status errors (4xx/5xx).
		const sleep = (ms: number) =>
			new Promise<void>((r) => window.setTimeout(r, ms));
		return (async () => {
			let lastErr: unknown;
			for (let i = 0; i < 4; i++) {
				try {
					return await attempt();
				} catch (e) {
					lastErr = e;
					const msg = String((e as Error)?.message ?? e);
					if (/^\d{3}\b/.test(msg)) throw e; // real HTTP error → don't retry
					await sleep(300 * (i + 1));
				}
			}
			throw lastErr;
		})();
	},
	/** Write raw bytes + auto-commit on main. */
	workspaceFileBytesWrite: async (
		wsId: string,
		path: string,
		body: Blob | ArrayBuffer,
	) => {
		const r = await fetch(
			apiUrl(
				`/api/workspaces/${wsId}/files/blob?path=${encodeURIComponent(path)}`,
			),
			{
				method: "PUT",
				headers: { "content-type": "application/octet-stream" },
				body,
			},
		);
		if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
		return r.json() as Promise<{
			ok: boolean;
			sha: string | null;
			modified: number;
		}>;
	},
	/** URL for embedding a workspace HTML file in an iframe. */
	workspacePreviewUrl: (wsId: string, file: string) =>
		apiUrl(`/api/workspaces/${wsId}/preview?file=${encodeURIComponent(file)}`),

	/** Read a workspace file as raw bytes (for binary doc preview: docx/xlsx/pptx).
	 * Reuses the byte-faithful /files/download endpoint — its Content-Disposition:
	 * attachment is irrelevant to fetch().arrayBuffer() (no browser navigation). The
	 * text /files/raw endpoint can't serve these (it rejects non-UTF-8 + caps at 1MB). */
	workspaceFileBytes: async (wsId: string, path: string) => {
		const r = await fetch(
			apiUrl(
				`/api/workspaces/${wsId}/files/download?path=${encodeURIComponent(path)}`,
			),
		);
		if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
		return r.arrayBuffer();
	},
	/** Commit history of a workspace branch (newest first). ``graph`` returns the
	 * full set (merge nodes + parents) for the tree view. */
	workspaceCommits: (
		wsId: string,
		ref = "main",
		limit = 80,
		skip = 0,
		graph = false,
	) =>
		getJSON<{ commits: CommitMeta[] }>(
			`/api/workspaces/${wsId}/commits?ref=${encodeURIComponent(ref)}&limit=${limit}&skip=${skip}${graph ? "&graph=true" : ""}`,
		),
	/** Structured per-file diff of a commit vs its parent. */
	workspaceCommitDiff: (wsId: string, sha: string, path?: string) =>
		getJSON<CommitDiff>(
			`/api/workspaces/${wsId}/commits/${sha}/diff${path ? `?path=${encodeURIComponent(path)}` : ""}`,
		),
	/** Uncommitted working-tree changes vs HEAD on the workspace root. */
	workspaceWorkingDiff: (wsId: string) =>
		getJSON<CommitDiff>(`/api/workspaces/${wsId}/working-diff`),
	/** 丢弃工作区根目录的未提交改动(tracked 还原 + untracked 删除;ignored 与
	 * worktree 不动)。合并进行中返回 409。 */
	/** 角色预设库(agency-agents 目录)。 */
	rolePresets: (params?: { division?: string; q?: string }) => {
		const u = new URLSearchParams();
		if (params?.division) u.set("division", params.division);
		if (params?.q) u.set("q", params.q);
		const qs = u.toString();
		return getJSON<{
			synced: boolean;
			total: number;
			divisions: Array<{ key: string; label: string; count: number }>;
			presets: Array<{
				id: string;
				name: string;
				division: string;
				division_label: string;
				description: string;
				color: string;
			}>;
		}>(`/api/role-presets${qs ? `?${qs}` : ""}`);
	},
	rolePreset: (id: string) =>
		getJSON<{
			id: string;
			name: string;
			division_label: string;
			description: string;
			color: string;
			body: string;
		}>(`/api/role-presets/${encodeURIComponent(id)}`),
	rolePresetsSync: () =>
		postJSON<{ ok: boolean; count: number }>("/api/role-presets/sync"),
	rolePresetHire: (
		id: string,
		body: {
			adapter_id: string;
			model: string;
			name?: string;
			tool_role?: string;
		},
	) =>
		postJSON<{ contact: Agent }>(
			`/api/role-presets/${encodeURIComponent(id)}/hire`,
			body,
		),
	/** Per-agent quality profile (composite score + component metrics). */
	quality: () =>
		getJSON<{
			agents: Array<{
				agent_id: string;
				name: string;
				score: number;
				turns?: number;
				avg_turn_seconds?: number;
				tool_calls?: number;
				tool_errors?: number;
				tool_ok_rate?: number | null;
				process_runs?: number;
				process_failed?: number;
				process_killed?: number;
				process_ok_rate?: number | null;
				benchmark_runs?: number;
				benchmark_avg?: number | null;
			}>;
		}>("/api/quality"),
	/** Benchmark executions (case × agent × model), newest first. */
	benchmarkRuns: (params?: { case_key?: string; model?: string }) => {
		const q = new URLSearchParams();
		if (params?.case_key) q.set("case_key", params.case_key);
		if (params?.model) q.set("model", params.model);
		const qs = q.toString();
		return getJSON<{
			runs: Array<{
				id: string;
				case_key: string;
				agent_id: string;
				adapter_id: string;
				model: string;
				conv_id: string | null;
				workspace_id: string | null;
				status: string;
				score: number | null;
				checks: Array<{ name: string; ok: boolean; detail?: string }>;
				notes: string;
				started_at: string;
				ended_at: string | null;
			}>;
		}>(`/api/benchmark/runs${qs ? `?${qs}` : ""}`);
	},
	/** Writing-quality metrics (blueprint §7 / P1-D), aggregated from recorded
	 *  writing/ benchmark runs and grouped by version / variant. The caliber
	 *  (version, variant, alignment method) travels with every group. */
	writingQuality: () =>
		getJSON<{
			groups: Array<{
				set_id: string;
				version: string;
				variant: string;
				discipline: string;
				schema_version: string;
				n_runs: number;
				n_passed: number;
				metrics: {
					citation_truth_rate: number | null;
					claim_evidence_alignment: number | null;
					consistency_pass: number | null;
				};
				avg_review_rounds: number | null;
				composite: number | null;
				alignment_methods: string[];
				latest_ran_at: string | null;
			}>;
			overall: {
				n_runs: number;
				metrics: {
					citation_truth_rate: number | null;
					claim_evidence_alignment: number | null;
					consistency_pass: number | null;
				};
				avg_review_rounds: number | null;
				composite: number | null;
			};
			total_runs: number;
		}>("/api/quality/writing"),
	/** Trigger a browser download of a single workspace file (any type/size). */
	downloadWorkspaceFile: (wsId: string, path: string) => {
		const url = `/api/workspaces/${wsId}/files/download?path=${encodeURIComponent(path)}`;
		triggerDownload(url);
	},
	/** Trigger a browser download of the full workspace as a zip. */
	downloadWorkspaceArchive: (wsId: string) => {
		triggerDownload(`/api/workspaces/${wsId}/archive`);
	},
	/** Zip + download selected paths (files and/or dirs). Uses fetch POST then
	 * blob-URL because <a download> can't carry a JSON body. */
	downloadWorkspaceSelection: async (wsId: string, paths: string[]) => {
		const r = await fetch(apiUrl(`/api/workspaces/${wsId}/archive`), {
			method: "POST",
			headers: { "content-type": "application/json" },
			body: JSON.stringify({ paths }),
		});
		if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
		const blob = await r.blob();
		const disp = r.headers.get("content-disposition") || "";
		const filename =
			parseDispositionFilename(disp) || "workspace-selection.zip";
		const url = URL.createObjectURL(blob);
		const a = document.createElement("a");
		a.href = url;
		a.download = filename;
		document.body.appendChild(a);
		a.click();
		a.remove();
		setTimeout(() => URL.revokeObjectURL(url), 1000);
	},

	/** Approve a manual-mode pending edit (user clicked ✓). Server flips
	 * status=accepted, MCP tool unblocks + applies the edit. */
	approvePendingEdit: (id: string) =>
		postJSON<PendingEdit>(`/api/pending-edits/${id}/decide`, {
			decision: "accept",
		}),
	/** Reject a pending edit (user clicked ✗). MCP tool returns
	 * `{"error": "rejected by user"}` to the LLM. */
	rejectPendingEdit: (id: string) =>
		postJSON<PendingEdit>(`/api/pending-edits/${id}/decide`, {
			decision: "reject",
		}),
	decideHarnessPermission: (
		permission: HarnessPermission,
		decision: "allow" | "deny",
		optionId?: string,
	) =>
		postJSON<{ ok: boolean; permission_id: string; decision: string }>(
			`/api/conversations/${permission.conv_id}/agents/${permission.agent_id}/permissions/${permission.id}`,
			{ decision, option_id: optionId },
		),
	probeContactEndpoint: (
		adapterId: string,
		input: { api_key: string; api_base_url: string; model: string },
	) =>
		postJSON<EndpointProbeResult>(
			`/api/adapters/${encodeURIComponent(adapterId)}/probe-endpoint`,
			input,
		),
	/** Hydrate pending edits for a conv on page load (active conv). */
	listPendingEdits: (convId: string, status?: string) => {
		const qs = status ? `?status=${encodeURIComponent(status)}` : "";
		return getJSON<PendingEdit[]>(
			`/api/conversations/${convId}/pending-edits${qs}`,
		);
	},

	/** ADR-020: list project-access requests for a conv (hydrate on load). */
	listPendingAccess: (convId: string, status?: string) => {
		const qs = status ? `?status=${encodeURIComponent(status)}` : "";
		return getJSON<PendingAccess[]>(
			`/api/conversations/${convId}/pending-access${qs}`,
		);
	},
	/** Approve (with the chosen project) or reject a project-access request. */
	decidePendingAccess: (
		id: string,
		decision: "accept" | "reject",
		workspaceId?: string,
	) =>
		postJSON<PendingAccess>(`/api/pending-access/${id}/decide`, {
			decision,
			...(workspaceId ? { workspace_id: workspaceId } : {}),
		}),

	// ── Merge conflicts (closed-loop) ──
	/** Resolve a merge conflict + re-merge for real. */
	resolveConflict: (
		id: string,
		body: {
			resolutions?: Record<string, string>;
			sides?: Record<string, "ours" | "theirs">;
			deletions?: string[];
			resolved_by?: string;
		},
	) =>
		postJSON<{ ok?: boolean; sha?: string; error?: string } & Conflict>(
			`/api/conflicts/${id}/resolve`,
			body,
		),
	/** Abandon a conflict — the branch stays un-merged, but explicitly. */
	abandonConflict: (id: string) =>
		postJSON<Conflict>(`/api/conflicts/${id}/abandon`, {}),
	/** Full conflict row incl. file blobs (for the resolve pane). */
	getConflict: (id: string) => getJSON<Conflict>(`/api/conflicts/${id}`),
	/** Hydrate conflicts for a conv on conv switch / page refresh. */
	listConflicts: (convId: string, status?: string) => {
		const qs = status ? `?status=${encodeURIComponent(status)}` : "";
		return getJSON<Conflict[]>(`/api/conversations/${convId}/conflicts${qs}`);
	},

	/** Persist a user-side message with arbitrary payload (image / file /
	 * future structured types). Returns the message ID — either the supplied
	 * `msg_id` (so client + DB share the id, required for rewind/pin/reply) or
	 * a server-allocated ULID when `msg_id` is omitted. */
	createMessage: (body: {
		conv_id: string;
		payload: Record<string, unknown>;
		sender_id?: string;
		in_reply_to?: string;
		msg_id?: string;
	}) => postJSON<{ ok: boolean; id: string }>("/api/messages", body),

	/** Pin / unpin a single message ("important Q/A" — separate from
	 * workspace-level PinRow which tracks docs/colors/refs). */
	pinMessage: (msgId: string) =>
		postJSON<{ ok: boolean; pinned: boolean }>(`/api/messages/${msgId}/pin`),
	unpinMessage: (msgId: string) =>
		deleteJSON<{ ok: boolean; pinned: boolean }>(`/api/messages/${msgId}/pin`),

	/** Hard-reset the backend DB — drop + recreate tables + reseed defaults.
	 * Use this instead of `rm polynoia.db` while uvicorn is running, otherwise
	 * stale connection-pool handles 500 every DB-touching endpoint. */
	systemReset: () =>
		postJSON<{ ok: boolean; message: string }>("/api/system/reset"),

	// ── Literature library (科研文献库) ──
	listLiterature: (params?: {
		workspaceId?: string | null;
		status?: string;
		tag?: string;
		q?: string;
	}) => {
		const qs = new URLSearchParams();
		if (params?.workspaceId) qs.set("workspace_id", params.workspaceId);
		if (params?.status) qs.set("status", params.status);
		if (params?.tag) qs.set("tag", params.tag);
		if (params?.q) qs.set("q", params.q);
		const suffix = qs.toString() ? `?${qs.toString()}` : "";
		return getJSON<Literature[]>(`/api/literature${suffix}`);
	},
	createLiterature: (body: {
		workspace_id?: string | null;
		title: string;
		authors?: string[];
		year?: number | null;
		venue?: string | null;
		doi?: string | null;
		url?: string | null;
		abstract?: string | null;
		tags?: string[];
		notes?: string;
		status?: string;
	}) => postJSON<Literature>("/api/literature", body),
	uploadLiterature: (file: File, workspaceId?: string | null) => {
		const qs = new URLSearchParams({ name: file.name });
		if (workspaceId) qs.set("workspace_id", workspaceId);
		return fetch(apiUrl(`/api/literature/upload?${qs.toString()}`), {
			method: "POST",
			headers: { "content-type": "application/pdf" },
			body: file,
		}).then(async (r) => {
			if (!r.ok) throw await responseError(r);
			return (await r.json()) as Literature;
		});
	},
	updateLiterature: (id: string, fields: Record<string, unknown>) =>
		patchJSON<Literature>(`/api/literature/${id}`, fields),
	getLiterature: (id: string) => getJSON<Literature>(`/api/literature/${id}`),
	deleteLiterature: (id: string) =>
		deleteJSON<{ ok: boolean }>(`/api/literature/${id}`),
	literaturePdfUrl: (id: string) => apiUrl(`/api/literature/${id}/pdf`),
	literatureTextUrl: (id: string) => apiUrl(`/api/literature/${id}/text`),
	/** Extracted figure/table asset (spec 09 §9.5). `name` is the basename, e.g. fig-1.png. */
	literatureAssetUrl: (id: string, name: string) =>
		apiUrl(`/api/literature/${id}/assets/${encodeURIComponent(name)}`),
	reparseLiterature: (id: string) =>
		postJSON<{ ok: boolean; job: string }>(`/api/literature/${id}/reparse`, {}),
	exportBibtex: (workspaceId?: string | null) => {
		const qs = workspaceId
			? `?workspace_id=${encodeURIComponent(workspaceId)}`
			: "";
		triggerDownload(`/api/literature/export/bibtex${qs}`);
	},

	// ── Research RAG (双模式嵌入 + 向量索引) ──
	getEmbeddingConfig: () =>
		getJSON<EmbeddingConfigView>("/api/research/embedding-config"),
	updateEmbeddingConfig: (body: {
		mode: "local" | "api";
		local_model?: string;
		api_base_url?: string;
		api_model?: string;
		api_key?: string;
	}) => putJSON<EmbeddingConfigView>("/api/research/embedding-config", body),
	testEmbeddingConfig: (body?: {
		mode?: "local" | "api";
		local_model?: string;
		api_base_url?: string;
		api_model?: string;
		api_key?: string;
	}) =>
		postJSON<{ ok: boolean; dim: number; mode: string; model_id: string }>(
			"/api/research/embedding-config/test",
			body ?? {},
			180000,
		),
	getIndexStatus: () => getJSON<IndexStatus>("/api/research/index/status"),
	rebuildIndex: () =>
		postJSON<{ ok: boolean; job: IndexStatus["job"] }>(
			"/api/research/index/rebuild",
			{},
		),
	searchLiterature: (query: string, workspaceId?: string | null, topK = 5) =>
		postJSON<{ results: LiteratureSearchHit[] }>("/api/research/search", {
			query,
			workspace_id: workspaceId ?? null,
			top_k: topK,
		}),

	// ── Multimodal parse: scan OCR + figure vision (spec 09 §9.5) ──
	getOcrConfig: () => getJSON<OcrConfigView>("/api/research/ocr-config"),
	updateOcrConfig: (body: { mode: "off" | "local" | "vision" }) =>
		putJSON<OcrConfigView>("/api/research/ocr-config", body),
	testOcrConfig: () =>
		postJSON<{ ok: boolean; sample?: string; mode?: string }>(
			"/api/research/ocr-config/test",
			{},
			180000,
		),
	getVisionConfig: () =>
		getJSON<VisionConfigView>("/api/research/vision-config"),
	updateVisionConfig: (body: {
		api_base_url?: string;
		api_model?: string;
		api_key?: string;
	}) => putJSON<VisionConfigView>("/api/research/vision-config", body),
	testVisionConfig: (body?: {
		api_base_url?: string;
		api_model?: string;
		api_key?: string;
	}) =>
		postJSON<{ ok: boolean; model: string }>(
			"/api/research/vision-config/test",
			body ?? {},
			180000,
		),

	// ── Scientific-data lineage (ErgalicsStudio P0-1) ──
	// Read-only ledger surface. Workspace-scoped like literature; a workspace-less
	// solo conv scopes by convId. Recording happens server-side via the record_run
	// MCP tool, so the web client only reads + exports.
	listLineageRuns: (params?: {
		workspaceId?: string | null;
		convId?: string | null;
	}) => {
		const qs = new URLSearchParams();
		if (params?.workspaceId) qs.set("workspace_id", params.workspaceId);
		if (params?.convId) qs.set("conv_id", params.convId);
		const suffix = qs.toString() ? `?${qs.toString()}` : "";
		return getJSON<{ runs: LineageRun[]; label: string }>(
			`/api/lineage/runs${suffix}`,
		);
	},
	getLineage: (params?: {
		workspaceId?: string | null;
		convId?: string | null;
	}) => {
		const qs = new URLSearchParams();
		if (params?.workspaceId) qs.set("workspace_id", params.workspaceId);
		if (params?.convId) qs.set("conv_id", params.convId);
		const suffix = qs.toString() ? `?${qs.toString()}` : "";
		return getJSON<LineageGraph>(`/api/lineage${suffix}`);
	},
	getLineageImpact: (
		node: string,
		params?: {
			workspaceId?: string | null;
			convId?: string | null;
			direction?: "downstream" | "upstream";
			maxDepth?: number;
		},
	) => {
		const qs = new URLSearchParams({ node });
		if (params?.workspaceId) qs.set("workspace_id", params.workspaceId);
		if (params?.convId) qs.set("conv_id", params.convId);
		if (params?.direction) qs.set("direction", params.direction);
		if (params?.maxDepth != null) qs.set("max_depth", String(params.maxDepth));
		return getJSON<LineageImpact>(`/api/lineage/impact?${qs.toString()}`);
	},
	exportLineage: (
		format: "json" | "graphml",
		params?: { workspaceId?: string | null; convId?: string | null },
	) => {
		const qs = new URLSearchParams({ format });
		if (params?.workspaceId) qs.set("workspace_id", params.workspaceId);
		if (params?.convId) qs.set("conv_id", params.convId);
		triggerDownload(`/api/lineage/export?${qs.toString()}`);
	},

	// ── Reproduction locks (ErgalicsStudio P0-2) ──
	// Freeze a recorded run's inputs + contract; verify six-category drift;
	// reproduce = tolerance-compare an already-recorded rerun (never re-executes).
	// Workspace-scoped like lineage. The HTML export embeds a page validator.
	listReproLocks: (params?: {
		workspaceId?: string | null;
		convId?: string | null;
	}) => {
		const qs = new URLSearchParams();
		if (params?.workspaceId) qs.set("workspace_id", params.workspaceId);
		if (params?.convId) qs.set("conv_id", params.convId);
		const suffix = qs.toString() ? `?${qs.toString()}` : "";
		return getJSON<{ locks: ReproLockRow[]; label: string }>(
			`/api/repro/locks${suffix}`,
		);
	},
	createReproLock: (body: {
		run_id: string;
		workspace_id?: string | null;
		conv_id?: string | null;
		llm_metrics?: string[];
		tolerance_mode?: "cpu" | "gpu";
		prompt_hash?: string;
		model_version?: string;
	}) =>
		postJSON<{
			kind: string;
			lock_hash: string;
			lock: ReproLockRow["lock"];
			label: string;
		}>("/api/repro/lock", body),
	deleteReproLock: (
		runId: string,
		params?: { workspaceId?: string | null; convId?: string | null },
	) => {
		const qs = new URLSearchParams({ run_id: runId });
		if (params?.workspaceId) qs.set("workspace_id", params.workspaceId);
		if (params?.convId) qs.set("conv_id", params.convId);
		return deleteJSON<{ kind: string; deleted: boolean }>(
			`/api/repro/lock?${qs.toString()}`,
		);
	},
	exportReproLock: (
		runId: string,
		format: "json" | "html",
		params?: { workspaceId?: string | null; convId?: string | null },
	) => {
		const qs = new URLSearchParams({ run_id: runId, format });
		if (params?.workspaceId) qs.set("workspace_id", params.workspaceId);
		if (params?.convId) qs.set("conv_id", params.convId);
		triggerDownload(`/api/repro/export?${qs.toString()}`);
	},
	importReproLock: (
		lock: unknown,
		params?: { workspaceId?: string | null; convId?: string | null },
	) =>
		postJSON<{
			kind: string;
			lock_hash: string;
			lock: ReproLockRow["lock"];
			label: string;
		}>("/api/repro/import", {
			lock,
			workspace_id: params?.workspaceId ?? null,
			conv_id: params?.convId ?? null,
		}),
	verifyReproLock: (body: {
		run_id?: string;
		lock?: unknown;
		workspace_id?: string | null;
		conv_id?: string | null;
		current_run_id?: string;
		model_version?: string;
	}) => postJSON<ReproDriftReport>("/api/repro/verify", body),
	reproduceReproLock: (body: {
		run_id?: string;
		lock?: unknown;
		workspace_id?: string | null;
		conv_id?: string | null;
		fresh_run_id: string;
	}) => postJSON<ReproReproduceReport>("/api/repro/reproduce", body),

	// ── Unified science-output bus (ErgalicsStudio P0-3) ──
	// Per-source numeric-conclusion strips aggregated from recorded runs +
	// writing-eval groups. Read-primary + refresh-safe; the store publishes
	// idempotently (by hash) so a re-fetch never re-triggers the count-up.
	scienceOutput: (params?: {
		workspaceId?: string | null;
		convId?: string | null;
		runId?: string | null;
		lang?: "zh" | "en";
	}) => {
		const qs = new URLSearchParams();
		if (params?.workspaceId) qs.set("workspace_id", params.workspaceId);
		if (params?.convId) qs.set("conv_id", params.convId);
		if (params?.runId) qs.set("run_id", params.runId);
		if (params?.lang) qs.set("lang", params.lang);
		const suffix = qs.toString() ? `?${qs.toString()}` : "";
		return getJSON<{ outputs: ScienceOutput[]; label: string }>(
			`/api/science-output${suffix}`,
		);
	},

	// ── U8 mediation panel (§20.4, §21.2/21.4/21.5) ──────────────────
	/** One conv's mediation picture: server resolves the latest Run, ensures an
	 * assist session, and aggregates checkpoints/interventions/released answers. */
	getMediation: (convId: string) =>
		getJSON<MediationPicture>(`/api/conversations/${convId}/mediation`),

	// ── Execution-level trace waterfall + causal DAG (NodeVerdict P0-1) ──
	/** The conv's latest Run waterfall: server resolves the Run + idempotently
	 * ensures an authorized projection. `level` only requests a NARROWER view;
	 * policy decides the ceiling. Empty view when no Run / mediation disabled. */
	getConvTraceView: (
		convId: string,
		params?: { level?: TraceProjectionLevel; branchId?: string | null },
	) => {
		const qs = new URLSearchParams();
		if (params?.level) qs.set("level", params.level);
		if (params?.branchId) qs.set("branch_id", params.branchId);
		const suffix = qs.toString() ? `?${qs.toString()}` : "";
		return getJSON<TraceViewData>(
			`/api/conversations/${encodeURIComponent(convId)}/trace-view${suffix}`,
		);
	},
	/** One Run's waterfall + causal DAG over the governed projection (read-or-create). */
	getRunWaterfall: (
		runId: string,
		params?: {
			level?: TraceProjectionLevel;
			branchId?: string | null;
			throughSeq?: number | null;
		},
	) => {
		const qs = new URLSearchParams();
		if (params?.level) qs.set("level", params.level);
		if (params?.branchId) qs.set("branch_id", params.branchId);
		if (params?.throughSeq != null) qs.set("through_seq", String(params.throughSeq));
		const suffix = qs.toString() ? `?${qs.toString()}` : "";
		return getJSON<TraceViewData>(
			`/api/mediation/runs/${encodeURIComponent(runId)}/waterfall${suffix}`,
		);
	},

	/** Read-only cost-deviation hint (CogitoAgent P0-3). signal is null when there
	 * is no deviation or insufficient history. A hint, never a gate. */
	getCostSignal: (convId: string) =>
		getJSON<{ signal: CostSignal | null }>(`/api/conversations/${convId}/cost-signal`),

	/** Read-only long-run warnings (NodeVerdict P1-3). report is null when shadow is
	 * off / no Run / insufficient evidence. Warnings are inferences, never a gate. */
	getRunWarnings: (convId: string) =>
		getJSON<{ report: RunWarningsReport | null }>(
			`/api/conversations/${convId}/run-warnings`,
		),

	/** Ask the mediator a progress question. Released only via the Output
	 * ReleaseGate; content is null for shadow/denied. Idempotent by evidence+hash. */
	askMediator: (sessionId: string, question: string, runId?: string | null) =>
		postJSON<AskMediatorResult>(
			`/api/mediator-sessions/${sessionId}/utterances`,
			{ question, kind: "progress_query", run_id: runId ?? null },
			60000,
		),

	/** The full checkpoint card (answered ≠ applied made explicit). */
	getCheckpointCard: (checkpointId: string) =>
		getJSON<CheckpointCard>(`/api/interaction-checkpoints/${checkpointId}`),

	/** Answer a presented checkpoint. Queues an Intervention; never marks applied.
	 * `response` is e.g. {option:"approve"} for confirm/single kinds (§23.6). */
	respondCheckpoint: (
		checkpointId: string,
		response: Record<string, unknown>,
		clientRequestId?: string,
	) =>
		postJSON<RespondCheckpointResult>(
			`/api/interaction-checkpoints/${checkpointId}/responses`,
			{ response, client_request_id: clientRequestId ?? null },
			12000,
		),

	/** Close the card without answering (presented → dismissed). */
	dismissCheckpoint: (checkpointId: string) =>
		postJSON<ResolveCheckpointResult>(
			`/api/interaction-checkpoints/${checkpointId}/dismiss`,
			{},
		),

	/** “本次任务不再提醒类似问题” — dismiss + same-signature cooldown. */
	snoozeCheckpoint: (checkpointId: string) =>
		postJSON<ResolveCheckpointResult>(
			`/api/interaction-checkpoints/${checkpointId}/snooze`,
			{},
		),

	/** Withdraw a still-queued Intervention before it is injected (§16). */
	cancelIntervention: (interventionId: string) =>
		postJSON<InterventionSummary>(
			`/api/interventions/${interventionId}/cancel`,
			{},
		),

	/** Explicitly target a branch for an accepted response when auto-queue was
	 * ambiguous (the answer stands; this re-queues against a chosen branch). */
	targetIntervention: (responseId: string, targetBranchId: string) =>
		postJSON<InterventionSummary>(
			`/api/guidance-responses/${responseId}/interventions`,
			{ target_branch_id: targetBranchId },
		),

	/** Mute/unmute a mediator session (PATCH accepts ONLY muted +
	 * expected_version; lifecycle transitions are the separate POSTs below). */
	setSessionMuted: (sessionId: string, muted: boolean, expectedVersion?: number) =>
		patchJSON<MediationSession>(`/api/mediator-sessions/${sessionId}`, {
			muted,
			...(expectedVersion !== undefined
				? { expected_version: expectedVersion }
				: {}),
		}),
	pauseMediatorSession: (sessionId: string) =>
		postJSON<MediationSession>(
			`/api/mediator-sessions/${encodeURIComponent(sessionId)}/pause`,
		),
	resumeMediatorSession: (sessionId: string) =>
		postJSON<MediationSession>(
			`/api/mediator-sessions/${encodeURIComponent(sessionId)}/resume`,
		),
	closeMediatorSession: (sessionId: string) =>
		postJSON<MediationSession>(
			`/api/mediator-sessions/${encodeURIComponent(sessionId)}/close`,
		),

	// ── Venue template library (科研工作流 08 §8.2–8.9) ──────────────
	listTemplates: (params?: {
		workspace_id?: string | null;
		status?: string;
		q?: string;
	}) => {
		const qs = new URLSearchParams();
		if (params?.workspace_id) qs.set("workspace_id", params.workspace_id);
		if (params?.status) qs.set("status", params.status);
		if (params?.q) qs.set("q", params.q);
		const suffix = qs.toString() ? `?${qs.toString()}` : "";
		return getJSON<VenueTemplate[]>(`/api/templates${suffix}`);
	},
	searchTemplates: (params: {
		q?: string;
		issn?: string;
		workspace_id?: string | null;
		year_edition?: string;
		top_k?: number;
	}) => {
		const qs = new URLSearchParams();
		if (params.q) qs.set("q", params.q);
		if (params.issn) qs.set("issn", params.issn);
		if (params.workspace_id) qs.set("workspace_id", params.workspace_id);
		if (params.year_edition) qs.set("year_edition", params.year_edition);
		if (params.top_k) qs.set("top_k", String(params.top_k));
		return getJSON<{ count: number; results: TemplateMatch[] }>(
			`/api/templates/search?${qs.toString()}`,
		);
	},
	getTemplate: (id: string) =>
		getJSON<VenueTemplateDetail>(
			`/api/templates/${encodeURIComponent(id)}`,
		),
	createTemplate: (body: {
		workspace_id?: string | null;
		venue_name: string;
		aliases?: string[];
		publisher?: string | null;
		issn?: string | null;
		template_type?: VenueTemplateType;
		year_edition?: string | null;
		profile_json?: Record<string, unknown>;
		profile_md?: string | null;
	}) => postJSON<VenueTemplate>("/api/templates", body),
	updateTemplate: (id: string, fields: Record<string, unknown>) =>
		patchJSON<VenueTemplate>(
			`/api/templates/${encodeURIComponent(id)}`,
			fields,
		),
	confirmTemplate: (id: string, note?: string) =>
		postJSON<VenueTemplate & { decision_note?: string }>(
			`/api/templates/${encodeURIComponent(id)}/confirm`,
			note ? { note } : {},
		),
	archiveTemplate: (id: string) =>
		postJSON<VenueTemplate>(
			`/api/templates/${encodeURIComponent(id)}/archive`,
			{},
		),
	deleteTemplate: (id: string) =>
		deleteJSON<{ ok: boolean }>(`/api/templates/${encodeURIComponent(id)}`),
	/** RAW-body upload (not multipart); zip bundles are safe-extracted server-side. */
	uploadTemplate: (
		file: File,
		meta: {
			workspace_id?: string | null;
			venue_name?: string;
			year_edition?: string;
			template_type?: VenueTemplateType;
			issn?: string;
		},
	) => {
		const qs = new URLSearchParams({ name: file.name });
		if (meta.workspace_id) qs.set("workspace_id", meta.workspace_id);
		if (meta.venue_name) qs.set("venue_name", meta.venue_name);
		if (meta.year_edition) qs.set("year_edition", meta.year_edition);
		if (meta.template_type) qs.set("template_type", meta.template_type);
		if (meta.issn) qs.set("issn", meta.issn);
		return fetch(apiUrl(`/api/templates/upload?${qs.toString()}`), {
			method: "POST",
			headers: { "content-type": "application/octet-stream" },
			body: file,
		}).then(async (r) => {
			if (!r.ok) throw await responseError(r);
			return (await r.json()) as VenueTemplate;
		});
	},
	templateFileUrl: (id: string, path: string) =>
		apiUrl(
			`/api/templates/${encodeURIComponent(id)}/file?path=${encodeURIComponent(path)}`,
		),
	rebuildTemplates: () =>
		postJSON<{ ok: boolean; restored: number }>("/api/templates/rebuild", {}),
	reindexTemplates: () =>
		postJSON<{ ok: boolean; done: number; total: number }>(
			"/api/templates/reindex",
			{},
			180000,
		),

	// ── Writing evaluation (blueprint §7 / P1-D) ─────────────────────
	writingEvalSets: () =>
		getJSON<{ sets: WritingEvalSetSummary[] }>("/api/writing-eval/sets"),
	createWritingEvalSet: (body: Record<string, unknown>) =>
		postJSON<WritingEvalSetSummary>("/api/writing-eval/sets", body),
	deleteWritingEvalSet: (setId: string) =>
		deleteJSON<{ ok: boolean }>(
			`/api/writing-eval/sets/${encodeURIComponent(setId)}`,
		),
	buildWritingEvalSet: (body: {
		set_id: string;
		version: string;
		workspace_id?: string | null;
		variant?: string;
		discipline?: "stem" | "humanities" | "mixed";
		sample?: number;
		negative_controls?: boolean;
		save?: boolean;
	}) =>
		postJSON<{ set_id: string; n_cases?: number; cases: unknown[] }>(
			"/api/writing-eval/build",
			body,
			180000,
		),
	/** Synchronous: resolves when every case has run (can take minutes). */
	runWritingEval: (body: {
		set_id: string;
		agent_id?: string;
		adapter_id?: string;
		model?: string;
		workspace_id?: string | null;
	}) =>
		postJSON<WritingEvalRunResult>("/api/writing-eval/run", body, 600000),

	// ── U8 benchmark suites (offline harness, scratch DB) ────────────
	benchmarkSuites: () =>
		getJSON<{ suites: BenchmarkSuiteInfo[] }>("/api/benchmark/suites"),
	/** Synchronous: shells the harness on an isolated scratch DB (tens of seconds). */
	runBenchmarkSuites: (suites?: string[] | null) =>
		postJSON<BenchmarkSuiteReport>(
			"/api/benchmark/suites/run",
			{ suites: suites ?? null },
			600000,
		),

	// ── Deletion / active forgetting (Gatemen) ───────────────────────
	/** Synchronous: the whole erase pipeline + 4 probes run before responding.
	 *  Kill-switch off → {status:"skipped"} with NO deletion_id. */
	createDeletion: (
		convId: string,
		body: {
			root_resource_refs: string[];
			subject_ids?: string[];
			reason?: string | null;
		},
	) =>
		postJSON<DeletionCreateResult>(
			`/api/conversations/${encodeURIComponent(convId)}/deletions`,
			body,
			300000,
		),
	listDeletions: (convId: string, limit = 50) =>
		getJSON<{ deletions: DeletionRequest[] }>(
			`/api/conversations/${encodeURIComponent(convId)}/deletions?limit=${limit}`,
		),
	getDeletion: (convId: string, deletionId: string) =>
		getJSON<DeletionRequest>(
			`/api/conversations/${encodeURIComponent(convId)}/deletions/${encodeURIComponent(deletionId)}`,
		),

	// ── Research deep configs ────────────────────────────────────────
	getEvidenceConfig: () =>
		getJSON<EvidenceConfigView>("/api/research/evidence-config"),
	updateEvidenceConfig: (body: {
		api_base_url?: string;
		api_model?: string;
		api_key?: string;
		max_chunks?: number;
	}) => putJSON<EvidenceConfigView>("/api/research/evidence-config", body),
	testEvidenceConfig: (body?: {
		api_base_url?: string;
		api_model?: string;
		api_key?: string;
		max_chunks?: number;
	}) =>
		postJSON<{ ok: boolean; model: string }>(
			"/api/research/evidence-config/test",
			body ?? {},
			180000,
		),
	getCitationConfig: () =>
		getJSON<CitationConfigView>("/api/research/citation-config"),
	updateCitationConfig: (body: {
		s2_api_key?: string;
		crossref_mailto?: string;
	}) => putJSON<CitationConfigView>("/api/research/citation-config", body),
	getExternalSearchConfig: () =>
		getJSON<ExternalSearchConfigView>("/api/research/external-search-config"),
	updateExternalSearchConfig: (body: {
		servers: Record<
			string,
			{ enabled?: boolean; env?: Record<string, string> }
		>;
	}) =>
		putJSON<ExternalSearchConfigView>(
			"/api/research/external-search-config",
			body,
		),

	// ── Runtime ledger (read-only; UPDATE U0–U8) ─────────────────────
	listConversationRuns: (convId: string) =>
		getJSON<{ runs: RuntimeRunSummary[] }>(
			`/api/conversations/${encodeURIComponent(convId)}/runs`,
		),
	getRuntimeRun: (runId: string) =>
		getJSON<RuntimeRunDetail>(
			`/api/runtime/runs/${encodeURIComponent(runId)}`,
		),
	getRuntimeTimeline: (runId: string, after = 0) =>
		getJSON<{ events: RuntimeEvent[] }>(
			`/api/runtime/runs/${encodeURIComponent(runId)}/timeline?after=${after}`,
		),
	getRuntimeWaits: (runId: string, status?: string) =>
		getJSON<{ waits: RuntimeWait[] }>(
			`/api/runtime/runs/${encodeURIComponent(runId)}/waits${status ? `?status=${status}` : ""}`,
		),
	getRuntimeCheckpoints: (runId: string, status?: string) =>
		getJSON<{ checkpoints: RuntimeCheckpoint[] }>(
			`/api/runtime/runs/${encodeURIComponent(runId)}/checkpoints${status ? `?status=${status}` : ""}`,
		),
	getRuntimeRecoveryPoint: (runId: string) =>
		getJSON<{ checkpoint: RuntimeCheckpoint | null }>(
			`/api/runtime/runs/${encodeURIComponent(runId)}/recovery-point`,
		),
	getRuntimeEffects: (runId: string, status?: string) =>
		getJSON<{ effects: RuntimeEffect[] }>(
			`/api/runtime/runs/${encodeURIComponent(runId)}/effects${status ? `?status=${status}` : ""}`,
		),
	getRuntimeLease: (runId: string) =>
		getJSON<{ lease: RuntimeLease | null }>(
			`/api/runtime/runs/${encodeURIComponent(runId)}/lease`,
		),
};
