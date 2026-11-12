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

export function ToolPermissionsPanel({ convId }: { convId: string }) {
	const lang = useStore((s) => s.lang);
	const agents = useStore((s) => s.agents);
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

	return (
		<ToolPermissionsView
			convId={convId}
			state={current.convId === convId ? current.state : INITIAL_STATE}
			lang={lang}
			agents={agents}
			onModeChange={(mode) => void session.current?.changeMode(mode, lang)}
			onDecision={(id, decision) => void session.current?.decide(id, decision)}
		/>
	);
}

/** Pure rendering surface; the session above is the only owner of server state. */
export function ToolPermissionsView({
	convId,
	state,
	lang,
	agents,
	onModeChange,
	onDecision,
}: {
	convId: string;
	state: ToolPermissionsState;
	lang: Lang;
	agents: readonly { id: string; name: string }[];
	onModeChange: (mode: ApprovalMode) => void;
	onDecision: (id: string, decision: ToolApprovalDecision) => void;
}) {
	const pending =
		state.snapshot?.pending.filter(
			(row) => row.conv_id === convId && row.status === "pending",
		) ?? [];
	return (
		<section
			aria-label={t("toolPermissions", lang)}
			className="min-w-0 max-h-[40vh] overflow-y-auto overscroll-contain border-t border-[var(--color-line)] bg-[var(--color-surface)] px-3 py-2 sm:px-6 text-[11px] text-[var(--color-fg-2)]"
		>
			<div className="flex flex-wrap items-center gap-x-3 gap-y-1">
				<label className="flex min-w-0 items-center gap-2 font-medium">
					{t("toolPermissions", lang)}
					<select
						aria-label={t("toolPermissions", lang)}
						value={state.snapshot?.mode ?? ""}
						disabled={!state.snapshot || state.busy}
						onChange={(event) =>
							onModeChange(event.target.value as ApprovalMode)
						}
						className="min-w-0 max-w-full min-h-11 sm:min-h-8 rounded border border-[var(--color-line)] bg-[var(--color-surface)] px-2 text-[var(--color-fg)] disabled:opacity-60"
					>
						{!state.snapshot && (
							<option value="">
								{t(state.loading ? "loading" : "toolPermissionsWaiting", lang)}
							</option>
						)}
						{MODES.map((mode) => (
							<option key={mode} value={mode}>
								{t(MODE_LABELS[mode], lang)}
							</option>
						))}
					</select>
				</label>
				{state.busy && <output>{t("saving", lang)}</output>}
				<details className="min-w-0 basis-full">
					<summary className="cursor-pointer py-1">
						{t("toolPermissionsDetails", lang)}
					</summary>
					<p className="mb-1">{t("toolPermissionsScope", lang)}</p>
					<ul className="space-y-1">
						{MODES.map((mode) => (
							<li key={mode}>
								<strong>{t(MODE_LABELS[mode], lang)}</strong> —{" "}
								{t(MODE_HINTS[mode], lang)}
							</li>
						))}
					</ul>
				</details>
			</div>
			<p className="mt-1 text-[var(--color-accent)]">
				{t("toolPermissionsWarning", lang)}
			</p>
			{(["loadError", "actionError"] as const).map(
				(key) =>
					state[key] !== null && (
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
					),
			)}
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
