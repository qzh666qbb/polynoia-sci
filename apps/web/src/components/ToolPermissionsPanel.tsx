import {
	Check,
	ChevronDown,
	CirclePlay,
	ShieldCheck,
	TriangleAlert,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import {
	type ApprovalMode,
	type ToolApprovalDecision,
	type ToolPermissionsSnapshot,
	api,
} from "../lib/api";
import { type Lang, type TKey, t } from "../lib/i18n";
import { useStore } from "../store";

const MODES = ["manual", "auto", "full_access"] as const;
const MODE_LABELS = {
	manual: "toolPermissionsManual",
	auto: "toolPermissionsAuto",
	full_access: "toolPermissionsFullAccess",
} as const;
const MODE_HINTS = {
	manual: "toolPermissionsManualHint",
	auto: "toolPermissionsAutoHint",
	full_access: "toolPermissionsFullAccessHint",
} as const;
const MODE_ICONS = {
	manual: ShieldCheck,
	auto: CirclePlay,
	full_access: TriangleAlert,
} as const;
const REASONS: Readonly<Record<string, TKey>> = {
	read_only: "toolReasonReadOnly",
	collaboration: "toolReasonCollaboration",
	workspace_edit: "toolReasonWorkspaceEdit",
	shell_command: "toolReasonShellCommand",
	sensitive_path: "toolReasonSensitivePath",
	unknown_tool: "toolReasonUnknownTool",
	process_control: "toolReasonProcessControl",
	conflict_write: "toolReasonConflictWrite",
	unrestricted: "toolReasonUnrestricted",
};

export type ToolPermissionsState = {
	snapshot: ToolPermissionsSnapshot | null;
	loading: boolean;
	busy: boolean;
	loadError: string | null;
	actionError: string | null;
};

const INITIAL_STATE: ToolPermissionsState = {
	snapshot: null,
	loading: true,
	busy: false,
	loadError: null,
	actionError: null,
};

function errorMessage(error: unknown): string {
	return error instanceof Error ? error.message : String(error ?? "");
}

/** One mounted conversation owns one session. Exported for jsdom-free tests.
 * GETs never overlap; writes invalidate an already-running GET and pause polling.
 * Stopping also fences off every outstanding GET/PATCH/decision completion. */
export function createToolPermissionsSession(
	convId: string,
	onChange: (state: ToolPermissionsState) => void,
) {
	let state = { ...INITIAL_STATE };
	let active = true;
	let reading = false;
	let revision = 0;
	let timer: ReturnType<typeof setTimeout> | undefined;
	const publish = (patch: Partial<ToolPermissionsState>) => {
		if (!active) return;
		state = { ...state, ...patch };
		onChange(state);
	};

	async function refresh() {
		if (!active || reading || state.busy) return;
		clearTimeout(timer);
		reading = true;
		const version = revision;
		try {
			const snapshot = await api.getToolPermissions(convId);
			if (active && version === revision) {
				publish({ snapshot, loading: false, loadError: null });
			}
		} catch (error) {
			if (active && version === revision) {
				// Virtual DMs do not exist server-side until their first message.
				const missing =
					typeof error === "object" &&
					error !== null &&
					"status" in error &&
					error.status === 404;
				publish({
					loading: false,
					loadError: missing ? null : errorMessage(error),
				});
			}
		} finally {
			reading = false;
			if (active) timer = setTimeout(() => void refresh(), 2000);
		}
	}

	async function mutate(request: () => Promise<ToolPermissionsSnapshot>) {
		if (!active || state.busy) return;
		revision += 1;
		clearTimeout(timer);
		publish({ busy: true, actionError: null });
		try {
			const snapshot = await request();
			publish({ snapshot });
		} catch (error) {
			publish({ actionError: errorMessage(error) });
		} finally {
			publish({ busy: false });
			// Reconcile expiry, mode changes and decisions made by other clients.
			void refresh();
		}
	}

	void refresh();
	return {
		async changeMode(mode: ApprovalMode, lang: Lang) {
			if (
				!active ||
				state.busy ||
				!state.snapshot ||
				state.snapshot.mode === mode
			)
				return;
			if (
				mode === "full_access" &&
				!window.confirm(
					`${t("toolPermissionsConfirmFullAccess", lang)}\n\n${t("toolPermissionsWarning", lang)}`,
				)
			)
				return;
			await mutate(() =>
				api.updateToolPermissions(convId, {
					mode,
					...(mode === "full_access" ? { confirm_full_access: true } : {}),
				}),
			);
		},
		async decide(id: string, decision: ToolApprovalDecision) {
			const snapshot = state.snapshot;
			if (
				!active ||
				state.busy ||
				!snapshot ||
				!snapshot.pending.some(
					(row) =>
						row.id === id && row.conv_id === convId && row.status === "pending",
				)
			)
				return;
			await mutate(async () => {
				const result = await api.decideToolApproval(convId, id, decision);
				return {
					...snapshot,
					pending: snapshot.pending.flatMap((row) =>
						row.id !== id ? [row] : result.status === "pending" ? [result] : [],
					),
				};
			});
		},
		stop() {
			active = false;
			clearTimeout(timer);
		},
	};
}

/** Session owner for one mounted conversation. The mode menu (composer bar)
 * and the alerts surface (above the composer) share this single state. */
export function useToolPermissions(convId: string) {
	const lang = useStore((s) => s.lang);
	const [current, setCurrent] = useState({ convId, state: INITIAL_STATE });
	const session = useRef<ReturnType<
		typeof createToolPermissionsSession
	> | null>(null);

	useEffect(() => {
		setCurrent({ convId, state: INITIAL_STATE });
		const next = createToolPermissionsSession(convId, (state) =>
			setCurrent({ convId, state }),
		);
		session.current = next;
		return () => {
			next.stop();
			session.current = null;
		};
	}, [convId]);

	return {
		state: current.convId === convId ? current.state : INITIAL_STATE,
		changeMode: (mode: ApprovalMode) =>
			void session.current?.changeMode(mode, lang),
		decide: (id: string, decision: ToolApprovalDecision) =>
			void session.current?.decide(id, decision),
	};
}

/** Pure popover content: the three modes with icon + description + check,
 * scope note on top and the safety warning at the bottom. */
export function ToolPermissionsModeList({
	mode,
	lang,
	busy,
	onPick,
}: {
	mode: ApprovalMode | null;
	lang: Lang;
	busy: boolean;
	onPick: (mode: ApprovalMode) => void;
}) {
	return (
		<div role="menu" aria-label={t("toolPermissions", lang)}>
			<p className="px-2.5 pt-1 pb-1.5 text-[10px] leading-relaxed text-[var(--color-fg-3)]">
				{t("toolPermissionsScope", lang)}
			</p>
			{MODES.map((m) => {
				const Icon = MODE_ICONS[m];
				const danger = m === "full_access";
				const active = mode === m;
				return (
					<button
						key={m}
						type="button"
						role="menuitemradio"
						aria-checked={active}
						disabled={busy}
						onClick={() => onPick(m)}
						className={`flex w-full items-start gap-2.5 rounded-lg px-2.5 py-2 text-left transition-colors disabled:opacity-60 ${
							active
								? "bg-[var(--color-surface-2)]"
								: "hover:bg-[var(--color-surface-2)]/60"
						}`}
					>
						<Icon
							size={15}
							className={`mt-0.5 flex-shrink-0 ${
								danger ? "text-[var(--color-red)]" : "text-[var(--color-fg-2)]"
							}`}
						/>
						<span className="min-w-0 flex-1">
							<span
								className={`block text-[12px] font-medium ${
									danger ? "text-[var(--color-red)]" : "text-[var(--color-fg)]"
								}`}
							>
								{t(MODE_LABELS[m], lang)}
							</span>
							<span className="mt-0.5 block text-[10.5px] leading-relaxed text-[var(--color-fg-3)]">
								{t(MODE_HINTS[m], lang)}
							</span>
						</span>
						{active && (
							<Check
								size={14}
								className={`mt-0.5 flex-shrink-0 ${
									danger
										? "text-[var(--color-red)]"
										: "text-[var(--color-accent)]"
								}`}
							/>
						)}
					</button>
				);
			})}
			<p className="mt-1 border-t border-[var(--color-line)] px-2.5 pt-1.5 pb-1 text-[10px] leading-relaxed text-[var(--color-accent)]">
				{t("toolPermissionsWarning", lang)}
			</p>
		</div>
	);
}

/** Qoder-style compact dropdown docked in the composer bar next to the
 * paperclip: current mode icon + label + chevron; opens upward. */
export function ToolPermissionsMenu({
	state,
	lang,
	onModeChange,
	mobile = false,
}: {
	state: ToolPermissionsState;
	lang: Lang;
	onModeChange: (mode: ApprovalMode) => void;
	mobile?: boolean;
}) {
	const [open, setOpen] = useState(false);
	const rootRef = useRef<HTMLDivElement>(null);

	useEffect(() => {
		if (!open) return;
		const onDown = (ev: MouseEvent) => {
			if (!rootRef.current?.contains(ev.target as Node)) setOpen(false);
		};
		const onKey = (ev: KeyboardEvent) => {
			if (ev.key === "Escape") setOpen(false);
		};
		document.addEventListener("mousedown", onDown);
		document.addEventListener("keydown", onKey);
		return () => {
			document.removeEventListener("mousedown", onDown);
			document.removeEventListener("keydown", onKey);
		};
	}, [open]);

	const mode = state.snapshot?.mode ?? null;
	const disabled = !state.snapshot || state.busy;
	const danger = mode === "full_access";
	const Icon = mode ? MODE_ICONS[mode] : ShieldCheck;
	const label = mode
		? t(MODE_LABELS[mode], lang)
		: t(state.loading ? "loading" : "toolPermissionsWaiting", lang);

	return (
		<div ref={rootRef} className="relative min-w-0">
			<button
				type="button"
				disabled={disabled}
				onClick={() => setOpen((o) => !o)}
				aria-haspopup="menu"
				aria-expanded={open}
				aria-label={t("toolPermissions", lang)}
				title={t("toolPermissions", lang)}
				className={`flex min-w-0 items-center gap-1 rounded-full px-2 transition-colors disabled:opacity-60 ${
					mobile ? "h-7 text-[11px]" : "h-8 text-[11.5px]"
				} ${
					danger
						? "text-[var(--color-red)] hover:bg-[var(--color-red-soft)]"
						: "text-[var(--color-fg-3)] hover:text-[var(--color-fg)] hover:bg-[var(--color-surface-2)]"
				}`}
			>
				<Icon size={14} className="flex-shrink-0" />
				<span className="truncate">{label}</span>
				<ChevronDown size={12} className="flex-shrink-0 opacity-70" />
			</button>
			{open && (
				<div className="absolute bottom-full left-0 z-30 mb-2 w-[300px] max-w-[82vw] rounded-xl border border-[var(--color-line-strong)] bg-[var(--color-surface)] p-1.5 shadow-[var(--shadow-card)]">
					<ToolPermissionsModeList
						mode={mode}
						lang={lang}
						busy={state.busy}
						onPick={(m) => {
							setOpen(false);
							onModeChange(m);
						}}
					/>
				</div>
			)}
		</div>
	);
}

/** Above-composer surface, rendered ONLY when there is something to act on:
 * sync/write errors and pending tool-approval cards. The mode selector itself
 * lives in the composer bar (ToolPermissionsMenu). */
export function ToolPermissionsAlerts({
	convId,
	state,
	lang,
	agents,
	onDecision,
}: {
	convId: string;
	state: ToolPermissionsState;
	lang: Lang;
	agents: readonly { id: string; name: string }[];
	onDecision: (id: string, decision: ToolApprovalDecision) => void;
}) {
	const pending =
		state.snapshot?.pending.filter(
			(row) => row.conv_id === convId && row.status === "pending",
		) ?? [];
	const errors = (["loadError", "actionError"] as const).filter(
		(key) => state[key] !== null,
	);
	if (pending.length === 0 && errors.length === 0) return null;
	return (
		<section
			aria-label={t("toolPermissions", lang)}
			className="min-w-0 max-h-[40vh] overflow-y-auto overscroll-contain border-t border-[var(--color-line)] bg-[var(--color-surface)] px-3 py-2 sm:px-6 text-[11px] text-[var(--color-fg-2)]"
		>
			{errors.map((key) => (
				<p
					key={key}
					role="alert"
					className="mt-1 break-words text-red-600 dark:text-red-400"
				>
					{t(
						key === "loadError"
							? "toolPermissionsLoadError"
							: "toolPermissionsActionError",
						lang,
					).replace(
						"{error}",
						state[key] || t("toolPermissionsUnknownError", lang),
					)}
				</p>
			))}
			{pending.length > 0 && (
				<details open className="mt-2 min-w-0">
					<summary className="cursor-pointer py-1 font-medium text-[var(--color-accent)]">
						{t("toolPermissionsPending", lang).replace(
							"{count}",
							String(pending.length),
						)}
					</summary>
					<div className="mt-1 min-w-0 space-y-2">
						{pending.map((row) => (
							<article
								key={row.id}
								className="min-w-0 rounded border border-[var(--color-line)] p-2"
							>
								<div className="flex flex-wrap gap-x-3 gap-y-1 break-all">
									<strong className="font-mono text-[var(--color-fg)]">
										{row.tool_name}
									</strong>
									<span>
										{t("toolPermissionsAgent", lang)}:{" "}
										{agents.find((agent) => agent.id === row.agent_id)?.name ??
											row.agent_id}
									</span>
								</div>
								<p className="mt-1 break-words">
									{t("toolPermissionsReason", lang)}:{" "}
									{Object.hasOwn(REASONS, row.reason)
										? t(REASONS[row.reason], lang)
										: t("toolReasonOther", lang).replace(
												"{reason}",
												row.reason,
											)}
								</p>
								<details className="mt-1 min-w-0">
									<summary className="cursor-pointer py-1">
										{t("toolPermissionsArgs", lang)}
									</summary>
									<pre
										// biome-ignore lint/a11y/noNoninteractiveTabindex: Scrollable arguments must be keyboard-accessible.
										tabIndex={0}
										aria-label={t("toolPermissionsArgs", lang)}
										className="mt-1 max-h-40 max-w-full overflow-auto whitespace-pre-wrap break-all rounded bg-[var(--color-surface-2)] p-2 font-mono text-[10.5px]"
									>
										{JSON.stringify(row.args, null, 2)}
									</pre>
								</details>
								<div className="mt-2 flex flex-wrap gap-2">
									<button
										type="button"
										disabled={state.busy}
										onClick={() => onDecision(row.id, "approve")}
										className="min-h-11 sm:min-h-8 rounded bg-[var(--color-accent)] px-3 text-white disabled:opacity-50"
									>
										{t("toolPermissionsAllowOnce", lang)}
									</button>
									<button
										type="button"
										disabled={state.busy}
										onClick={() => onDecision(row.id, "reject")}
										className="min-h-11 sm:min-h-8 rounded border border-[var(--color-line)] px-3 disabled:opacity-50"
									>
										{t("toolPermissionsReject", lang)}
									</button>
								</div>
							</article>
						))}
					</div>
				</details>
			)}
		</section>
	);
}
