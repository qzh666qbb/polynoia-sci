/** MediationPanel — one conversation's mediation picture in the right rail
 * (§20.4, §21.2/21.4/21.5). Progress Q&A, checkpoint cards and intervention
 * receipts. Polls GET /conversations/{id}/mediation, which server-side resolves
 * the latest Run and idempotently ensures an assist session.
 *
 * 已回答 ≠ 已应用: answering a checkpoint only QUEUES an Intervention; the card
 * flips to 已应用 once the worker actually receives it (injected/acknowledged).
 * The receipt chain reads queued → injected → acknowledged; queued ≠ executed.
 */
import {
	Activity,
	BellOff,
	Check,
	CircleDot,
	FlaskConical,
	Loader2,
	Pause,
	Play,
	RefreshCw,
	Send,
	ShieldAlert,
	X,
	XCircle,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api } from "../../lib/api";
import { type Lang, t } from "../../lib/i18n";
import type {
	CheckpointCard,
	CostSignal,
	InterventionSummary,
	MediationPicture,
	MediatorMode,
	MediatorUtterance,
	RunWarning,
	RunWarningsReport,
} from "../../lib/types";
import { useStore } from "../../store";
import { ConfirmDialog } from "../ConfirmDialog";
import { ConfidenceBadge } from "../trace/ConfidenceBadge";

function relTime(iso: string | null | undefined, lang: Lang) {
	if (!iso) return null;
	const ts = new Date(iso).getTime();
	if (!Number.isFinite(ts)) return null;
	const diff = (Date.now() - ts) / 1000;
	if (diff < 60) return t("justNow", lang);
	if (diff < 3600) return `${Math.floor(diff / 60)} ${t("minutesAgo", lang)}`;
	if (diff < 86400) return `${Math.floor(diff / 3600)} ${t("hoursAgo", lang)}`;
	return `${Math.floor(diff / 86400)} ${t("daysAgo", lang)}`;
}

function modeLabel(mode: MediatorMode, lang: Lang): string {
	switch (mode) {
		case "assist":
			return t("modeAssist", lang);
		case "observe":
			return t("modeObserve", lang);
		case "shadow":
			return t("modeShadow", lang);
		case "voice":
			return t("modeVoice", lang);
		default:
			return t("modeOff", lang);
	}
}

function severityLabel(severity: string, lang: Lang): string {
	switch (severity) {
		case "critical":
			return t("severityCritical", lang);
		case "high":
			return t("severityHigh", lang);
		case "medium":
			return t("severityMedium", lang);
		case "low":
			return t("severityLow", lang);
		default:
			return severity;
	}
}

/** Localized label for a non-presented checkpoint's terminal status. */
function checkpointStatusLabel(status: string, lang: Lang): string {
	switch (status) {
		case "dismissed":
			return t("checkpointDismissed", lang);
		case "expired":
			return t("checkpointExpired", lang);
		case "canceled":
			return t("checkpointCanceled", lang);
		case "suppressed":
			return t("checkpointSuppressed", lang);
		case "detected":
			return t("checkpointDetected", lang);
		default:
			return status;
	}
}

/** The intervention receipt chain label (§16.3). queued ≠ executed. */
function receiptLabel(status: InterventionSummary["status"], lang: Lang): string {
	switch (status) {
		case "injected":
			return t("receiptInjected", lang);
		case "acknowledged":
			return t("receiptAcknowledged", lang);
		case "canceled":
			return t("receiptCanceled", lang);
		case "expired":
			return t("receiptExpired", lang);
		case "failed":
			return t("receiptFailed", lang);
		default:
			return t("receiptQueued", lang);
	}
}

function receiptTone(status: InterventionSummary["status"]): string {
	switch (status) {
		case "acknowledged":
		case "injected":
			return "text-[var(--color-green)]";
		case "failed":
			return "text-[var(--color-red)]";
		case "canceled":
		case "expired":
			return "text-[var(--color-fg-4)]";
		default:
			return "text-[var(--color-amber)]";
	}
}

function SectionTitle({ children }: { children: React.ReactNode }) {
	return (
		<div className="px-2 py-1 text-[10px] font-semibold uppercase tracking-wider text-[var(--color-fg-3)]">
			{children}
		</div>
	);
}

export function UtteranceRow({ u }: { u: MediatorUtterance }) {
	const lang = useStore((s) => s.lang);
	const when = relTime(u.created_at, lang);
	return (
		<div
			data-testid="mediation-utterance"
			className="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-2.5 py-2"
		>
			<div className="whitespace-pre-wrap text-[12px] leading-relaxed text-[var(--color-fg)]">
				{u.content}
			</div>
			<div className="mt-1 flex flex-wrap items-center gap-2 text-[10px] text-[var(--color-fg-4)]">
				<span className="inline-flex items-center gap-1">
					<ShieldAlert size={10} />
					{t("fromFrozenEvidence", lang)}
				</span>
				{u.model_id === "deterministic-shadow" ? (
					<span>{t("deterministicFallback", lang)}</span>
				) : u.model_id ? (
					<span className="font-mono">{u.model_id}</span>
				) : null}
				{when && <span>{when}</span>}
			</div>
		</div>
	);
}

export function InterventionRow({
	iv,
	onCancel,
	busy,
}: {
	iv: InterventionSummary;
	onCancel: (id: string) => void;
	busy: boolean;
}) {
	const lang = useStore((s) => s.lang);
	const cancellable = iv.status === "queued";
	return (
		<div
			data-testid="mediation-intervention"
			data-iv-id={iv.id}
			data-status={iv.status}
			className="flex items-start gap-2 rounded-md border border-[var(--color-line)] bg-[var(--color-surface-2)] px-2 py-1.5"
		>
			<CircleDot size={12} className={`mt-0.5 flex-shrink-0 ${receiptTone(iv.status)}`} />
			<div className="min-w-0 flex-1">
				<div
					data-testid="iv-receipt"
					className={`text-[11px] font-medium ${receiptTone(iv.status)}`}
				>
					{receiptLabel(iv.status, lang)}
				</div>
				<div className="mt-0.5 truncate text-[10px] text-[var(--color-fg-4)]">
					{t("interventionTarget", lang)} · @{iv.agent_id}
					{iv.applied ? ` · ${t("checkpointApplied", lang)}` : ""}
				</div>
			</div>
			{cancellable && (
				<button
					type="button"
					data-testid="iv-cancel"
					onClick={() => onCancel(iv.id)}
					disabled={busy}
					className="flex-shrink-0 rounded p-1 text-[var(--color-red)] hover:bg-[color-mix(in_oklab,var(--color-red)_18%,transparent)] disabled:opacity-40"
					title={t("cancelIntervention", lang)}
					aria-label={t("cancelIntervention", lang)}
				>
					{busy ? <Loader2 size={12} className="animate-spin" /> : <X size={12} />}
				</button>
			)}
		</div>
	);
}

export function CheckpointCardView({
	card,
	onRespond,
	onDismiss,
	onSnooze,
	onCancelIntervention,
	busy,
}: {
	card: CheckpointCard;
	onRespond: (card: CheckpointCard, response: Record<string, unknown>) => void;
	onDismiss: (id: string) => void;
	onSnooze: (id: string) => void;
	onCancelIntervention: (id: string) => void;
	busy: boolean;
}) {
	const lang = useStore((s) => s.lang);
	const req = card.request;
	const cp = card.checkpoint;
	const presented = card.status === "presented";
	const [selected, setSelected] = useState<Set<string>>(new Set());
	const [text, setText] = useState("");
	const when = relTime(cp.created_at, lang);

	const toggleSelected = (id: string) =>
		setSelected((prev) => {
			const next = new Set(prev);
			if (next.has(id)) next.delete(id);
			else next.add(id);
			return next;
		});

	const critical = cp.severity === "critical" || cp.severity === "high";

	return (
		<div
			data-testid="mediation-checkpoint"
			data-cp-id={cp.id}
			data-status={card.status}
			className="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-2.5 py-2"
		>
			<div className="flex items-start gap-2">
				<div
					className={`mt-0.5 grid h-7 w-7 flex-shrink-0 place-items-center rounded-md bg-[var(--color-surface-2)] ${
						critical ? "text-[var(--color-red)]" : "text-[var(--color-accent)]"
					}`}
				>
					<ShieldAlert size={13} />
				</div>
				<div className="min-w-0 flex-1">
					<div className="flex flex-wrap items-center gap-1.5">
						<span className="truncate text-[12px] font-medium">
							{req?.title || cp.trigger_kind}
						</span>
						<span
							className={`rounded px-1.5 py-0.5 text-[9.5px] uppercase tracking-wide ${
								critical
									? "bg-[color-mix(in_oklab,var(--color-red)_18%,transparent)] text-[var(--color-red)]"
									: "bg-[var(--color-surface-2)] text-[var(--color-fg-3)]"
							}`}
						>
							{severityLabel(cp.severity, lang)}
						</span>
					</div>
					{req?.situation_summary && (
						<div className="mt-1 text-[11px] leading-relaxed text-[var(--color-fg-2)]">
							{req.situation_summary}
						</div>
					)}
					{req?.question && (
						<div className="mt-1 text-[12px] font-medium text-[var(--color-fg)]">
							{req.question}
						</div>
					)}
				</div>
			</div>

			{/* Answer controls — only while presented. */}
			{presented && req && (
				<div className="mt-2 flex flex-col gap-1.5">
					{req.response_kind === "free_text" ? (
						<>
							<textarea
								data-testid="cp-freetext"
								value={text}
								onChange={(e) => setText(e.target.value)}
								placeholder={t("freeTextPlaceholder", lang)}
								rows={2}
								className="w-full resize-none rounded-md border border-[var(--color-line)] bg-[var(--color-surface-2)] px-2 py-1.5 text-[12px] outline-none focus:border-[var(--color-accent)]"
							/>
							<button
								type="button"
								data-testid="cp-submit"
								disabled={busy || !text.trim()}
								onClick={() => onRespond(card, { free_text: text.trim() })}
								className="self-start rounded-md bg-[var(--color-accent)] px-2.5 py-1 text-[11px] font-medium text-white disabled:opacity-40"
							>
								{t("submitAnswer", lang)}
							</button>
						</>
					) : (
						<>
							{req.options.map((opt) => {
								const isRecommended = req.recommended_option === opt.id;
								const isMulti = req.response_kind === "multi";
								const active = isMulti && selected.has(opt.id);
								return (
									<button
										key={opt.id}
										type="button"
										data-testid="cp-option"
										data-option-id={opt.id}
										disabled={busy}
										onClick={() =>
											isMulti
												? toggleSelected(opt.id)
												: onRespond(card, { decision: opt.id })
										}
										className={`flex items-start gap-2 rounded-md border px-2 py-1.5 text-left transition-colors disabled:opacity-40 ${
											active
												? "border-[var(--color-accent)] bg-[color-mix(in_oklab,var(--color-accent)_12%,transparent)]"
												: "border-[var(--color-line)] bg-[var(--color-surface-2)] hover:border-[var(--color-accent)]"
										}`}
									>
										{isMulti && (
											<span
												className={`mt-0.5 grid h-3.5 w-3.5 flex-shrink-0 place-items-center rounded border ${
													active
														? "border-[var(--color-accent)] bg-[var(--color-accent)] text-white"
														: "border-[var(--color-fg-4)]"
												}`}
											>
												{active && <Check size={9} />}
											</span>
										)}
										<span className="min-w-0 flex-1">
											<span className="flex items-center gap-1.5 text-[12px] font-medium">
												{opt.label}
												{isRecommended && (
													<span className="rounded bg-[var(--color-surface)] px-1 py-0.5 text-[9px] text-[var(--color-accent)]">
														{t("recommended", lang)}
													</span>
												)}
											</span>
											{opt.description && (
												<span className="mt-0.5 block text-[10.5px] text-[var(--color-fg-4)]">
													{opt.description}
												</span>
											)}
										</span>
									</button>
								);
							})}
							{req.response_kind === "multi" && (
								<button
									type="button"
									data-testid="cp-submit"
									disabled={busy || selected.size === 0}
									onClick={() =>
										onRespond(card, { decisions: Array.from(selected) })
									}
									className="self-start rounded-md bg-[var(--color-accent)] px-2.5 py-1 text-[11px] font-medium text-white disabled:opacity-40"
								>
									{t("submitAnswer", lang)}
								</button>
							)}
						</>
					)}
					{req.consequence_summary && (
						<div className="text-[10px] leading-relaxed text-[var(--color-fg-4)]">
							{t("checkpointConsequence", lang)}: {req.consequence_summary}
						</div>
					)}
					<div className="flex items-center gap-1.5">
						<button
							type="button"
							data-testid="cp-dismiss"
							disabled={busy}
							onClick={() => onDismiss(cp.id)}
							className="rounded px-2 py-1 text-[10.5px] text-[var(--color-fg-3)] hover:bg-[var(--color-line)] disabled:opacity-40"
						>
							{t("dismiss", lang)}
						</button>
						<button
							type="button"
							data-testid="cp-snooze"
							disabled={busy}
							onClick={() => onSnooze(cp.id)}
							className="rounded px-2 py-1 text-[10.5px] text-[var(--color-fg-3)] hover:bg-[var(--color-line)] disabled:opacity-40"
						>
							{t("snooze", lang)}
						</button>
						{req.required && (
							<span className="text-[10px] text-[var(--color-amber)]">
								{t("checkpointRequired", lang)}
							</span>
						)}
					</div>
				</div>
			)}

			{/* Receipt state — 已回答 ≠ 已应用 made explicit (§16.3, §21.5). */}
			{!presented && (
				<div className="mt-2 flex flex-col gap-1.5">
					<div className="flex flex-wrap items-center gap-1.5">
						{card.applied ? (
							<span
								data-testid="cp-applied"
								className="inline-flex items-center gap-1 rounded bg-[color-mix(in_oklab,var(--color-green)_18%,transparent)] px-1.5 py-0.5 text-[10.5px] font-medium text-[var(--color-green)]"
							>
								<Check size={11} />
								{t("checkpointApplied", lang)}
							</span>
						) : card.answered ? (
							<span
								data-testid="cp-answered"
								className="inline-flex items-center gap-1 rounded bg-[color-mix(in_oklab,var(--color-amber)_18%,transparent)] px-1.5 py-0.5 text-[10.5px] font-medium text-[var(--color-amber)]"
							>
								<CircleDot size={11} />
								{t("checkpointAnswered", lang)}
							</span>
						) : (
							<span className="rounded bg-[var(--color-surface-2)] px-1.5 py-0.5 text-[10.5px] text-[var(--color-fg-3)]">
								{checkpointStatusLabel(card.status, lang)}
							</span>
						)}
						{when && <span className="text-[10px] text-[var(--color-fg-4)]">{when}</span>}
					</div>
					{card.answered && !card.applied && (
						<div
							data-testid="cp-answered-not-applied"
							className="rounded-md border border-[color-mix(in_oklab,var(--color-amber)_40%,transparent)] bg-[color-mix(in_oklab,var(--color-amber)_8%,transparent)] px-2 py-1.5"
						>
							<div className="text-[10.5px] font-medium text-[var(--color-amber)]">
								{t("answeredNotApplied", lang)}
							</div>
							<div className="mt-0.5 text-[10px] leading-relaxed text-[var(--color-fg-3)]">
								{t("answeredNotAppliedHint", lang)}
							</div>
						</div>
					)}
				</div>
			)}

			{/* Intervention receipts for this checkpoint (queued → injected → ack). */}
			{card.interventions.length > 0 && (
				<div className="mt-2 flex flex-col gap-1">
					<div className="text-[9.5px] uppercase tracking-wider text-[var(--color-fg-4)]">
						{t("interventions", lang)} · {t("queuedNotExecuted", lang)}
					</div>
					{card.interventions.map((iv) => (
						<InterventionRow
							key={iv.id}
							iv={iv}
							onCancel={onCancelIntervention}
							busy={busy}
						/>
					))}
				</div>
			)}
		</div>
	);
}

export function CostSignalChip({ signal, lang }: { signal: CostSignal; lang: Lang }) {
	return (
		<div
			data-testid="mediation-cost-signal"
			className="mx-2 my-1.5 flex items-start gap-1.5 rounded border border-[color-mix(in_oklab,var(--color-amber)_40%,transparent)] bg-[color-mix(in_oklab,var(--color-amber)_8%,transparent)] px-2 py-1.5"
			title={signal.note}
		>
			<ShieldAlert size={12} className="mt-0.5 flex-shrink-0 text-[var(--color-amber)]" />
			<div className="min-w-0">
				<div className="text-[10.5px] font-medium text-[var(--color-amber)]">
					{t("costSignalTitle", lang)} · {signal.ratio}×
				</div>
				<div className="mt-0.5 text-[10px] leading-relaxed text-[var(--color-fg-3)]">
					{t("costSignalHint", lang)} (${signal.current_cost_usd.toFixed(4)} vs{" "}
					{t("costSignalMedian", lang)} ${signal.baseline_median_usd.toFixed(4)},{" "}
					{signal.sample_size} {t("costSignalDays", lang)})
				</div>
			</div>
		</div>
	);
}

/** One long-run warning row (NodeVerdict P1-3). An INFERENCE, never a fact: the
 * ConfidenceBadge always reads inferred (amber, dashed); severity is a hint, not
 * a verdict. duration is null for an open/unknown op — never a fabricated 0ms. */
function RunWarningRow({ w, lang }: { w: RunWarning; lang: Lang }) {
	const critical = w.severity === "critical";
	return (
		<div
			data-testid="run-warning"
			data-op-id={w.op_id}
			data-severity={w.severity}
			className="flex items-start gap-2 rounded-md border border-[var(--color-line)] bg-[var(--color-surface-2)] px-2 py-1.5"
		>
			<CircleDot
				size={12}
				className={`mt-0.5 flex-shrink-0 ${
					critical ? "text-[var(--color-red)]" : "text-[var(--color-amber)]"
				}`}
			/>
			<div className="min-w-0 flex-1">
				<div className="flex flex-wrap items-center gap-1.5">
					<span
						className={`text-[11px] font-medium ${
							critical ? "text-[var(--color-red)]" : "text-[var(--color-amber)]"
						}`}
					>
						{critical ? t("severityCritical", lang) : t("runWarningSeverityWarning", lang)}
					</span>
					<span className="truncate font-mono text-[10px] text-[var(--color-fg-3)]">
						{w.op_id}
					</span>
					<ConfidenceBadge confidence={w.confidence} reasons={w.reason_codes} />
				</div>
				<div className="mt-0.5 flex flex-wrap items-center gap-2 text-[10px] text-[var(--color-fg-4)]">
					<span>
						{t("runWarningScore", lang)} {w.score.toFixed(2)}
					</span>
					{w.ratio != null && (
						<span>
							{w.ratio}× {t("runWarningBaseline", lang)}
						</span>
					)}
					{w.duration_ms != null ? (
						<span className="font-mono">{Math.round(w.duration_ms)} ms</span>
					) : (
						<span>{t("runWarningUnknownDuration", lang)}</span>
					)}
					{w.open && <span className="text-[var(--color-amber)]">{t("runWarningOpen", lang)}</span>}
					{w.error && <span className="text-[var(--color-red)]">{t("runWarningError", lang)}</span>}
					{w.blame > 0 && (
						<span>
							{t("runWarningBlame", lang)} {w.blame.toFixed(2)}
						</span>
					)}
				</div>
			</div>
		</div>
	);
}

/** Read-only long-run warnings section (NodeVerdict P1-3). Mirrors CostSignalChip's
 * best-effort amber banner; reaches the panel via the existing poll cycle (Polynoia
 * mediation is GET/polling, not SSE). Hidden when there are no warnings. */
export function RunWarningsSection({
	report,
	lang,
}: {
	report: RunWarningsReport;
	lang: Lang;
}) {
	if (report.warnings.length === 0) return null;
	return (
		<div
			data-testid="mediation-run-warnings"
			className="mx-2 my-1.5 flex flex-col gap-1.5 rounded border border-[color-mix(in_oklab,var(--color-amber)_40%,transparent)] bg-[color-mix(in_oklab,var(--color-amber)_8%,transparent)] px-2 py-1.5"
		>
			<div className="flex items-start gap-1.5">
				<Activity size={12} className="mt-0.5 flex-shrink-0 text-[var(--color-amber)]" />
				<div className="min-w-0 flex-1">
					<div className="text-[10.5px] font-medium text-[var(--color-amber)]">
						{t("runWarningsTitle", lang)} · {report.warnings.length}
					</div>
					<div className="mt-0.5 text-[10px] leading-relaxed text-[var(--color-fg-3)]">
						{t("runWarningsHint", lang)}
					</div>
				</div>
			</div>
			<div className="flex flex-wrap items-center gap-2 px-0.5 text-[9.5px] text-[var(--color-fg-4)]">
				{report.baseline_ms != null && (
					<span className="font-mono">
						{t("runWarningBaseline", lang)} P{report.percentile} {Math.round(report.baseline_ms)} ms
					</span>
				)}
				<span>
					{t("runWarningWindow", lang)} {Math.round(report.window_ms / 1000)}s
				</span>
				<span>
					{t("runWarningEvidence", lang)} {(report.evidence_confidence * 100).toFixed(0)}%
				</span>
				<span>
					{report.closed_count} {t("runWarningClosed", lang)} · {report.open_count}{" "}
					{t("runWarningOpenCount", lang)}
				</span>
			</div>
			<div className="flex flex-col gap-1">
				{report.warnings.map((w) => (
					<RunWarningRow key={w.op_id} w={w} lang={lang} />
				))}
			</div>
			{report.overflow && (
				<div data-testid="run-warnings-overflow" className="text-[9.5px] text-[var(--color-amber)]">
					{t("runWarningOverflow", lang)}
				</div>
			)}
		</div>
	);
}

export function MediationPanel({ convId }: { convId: string }) {
	const lang = useStore((s) => s.lang);
	const [picture, setPicture] = useState<MediationPicture | null>(null);
	const [costSignal, setCostSignal] = useState<CostSignal | null>(null);
	const [runWarnings, setRunWarnings] = useState<RunWarningsReport | null>(null);
	const [loading, setLoading] = useState(false);
	const [err, setErr] = useState<string | null>(null);
	const [question, setQuestion] = useState("");
	const [asking, setAsking] = useState(false);
	const [askNotice, setAskNotice] = useState<string | null>(null);
	const [busy, setBusy] = useState(false);
	const [confirmClose, setConfirmClose] = useState(false);

	const load = useCallback(async () => {
		setLoading(true);
		setErr(null);
		try {
			setPicture(await api.getMediation(convId));
		} catch (e) {
			setErr(String(e));
		} finally {
			setLoading(false);
		}
		// Best-effort read-only cost hint; a failure here must not blank the panel.
		try {
			setCostSignal((await api.getCostSignal(convId)).signal);
		} catch {
			setCostSignal(null);
		}
		// Best-effort read-only long-run warnings (NodeVerdict P1-3); same poll cycle.
		try {
			setRunWarnings((await api.getRunWarnings(convId)).report);
		} catch {
			setRunWarnings(null);
		}
	}, [convId]);

	useEffect(() => {
		load();
		const id = window.setInterval(load, 4000);
		return () => window.clearInterval(id);
	}, [load]);

	const session = picture?.session ?? null;

	const ask = async () => {
		const q = question.trim();
		if (!session || !q || asking) return;
		setAsking(true);
		setAskNotice(null);
		setErr(null);
		try {
			const ans = await api.askMediator(session.id, q, picture?.run_id);
			setQuestion("");
			if (!ans.released || ans.content === null) {
				setAskNotice(t("answerNotReleased", lang));
			}
			await load();
		} catch (e) {
			setErr(`${t("mediationActionFailed", lang)} ${String(e)}`);
		} finally {
			setAsking(false);
		}
	};

	const act = async (fn: () => Promise<unknown>) => {
		setBusy(true);
		setErr(null);
		try {
			await fn();
			await load();
		} catch (e) {
			setErr(`${t("mediationActionFailed", lang)} ${String(e)}`);
		} finally {
			setBusy(false);
		}
	};

	const respond = (card: CheckpointCard, response: Record<string, unknown>) =>
		act(() =>
			api.respondCheckpoint(
				card.checkpoint.id,
				response,
				`ui-${card.checkpoint.id}-${Date.now()}`,
			),
		);
	const dismiss = (id: string) => act(() => api.dismissCheckpoint(id));
	const snooze = (id: string) => act(() => api.snoozeCheckpoint(id));
	const cancelIntervention = (id: string) => act(() => api.cancelIntervention(id));
	const toggleMute = () => {
		if (!session) return;
		void act(() => api.setSessionMuted(session.id, !session.muted, session.version));
	};
	const pauseSession = () => {
		if (!session) return;
		void act(() => api.pauseMediatorSession(session.id));
	};
	const resumeSession = () => {
		if (!session) return;
		void act(() => api.resumeMediatorSession(session.id));
	};
	const closeSession = () => {
		if (!session) return;
		setConfirmClose(true);
	};
	const doCloseSession = () => {
		setConfirmClose(false);
		if (!session) return;
		void act(() => api.closeMediatorSession(session.id));
	};

	return (
		<div data-testid="mediation-panel" className="h-full overflow-y-auto px-1 py-2">
			<div className="flex items-center gap-1 px-2 py-1">
				<span className="min-w-0 flex-1 truncate text-[10px] font-semibold uppercase tracking-wider text-[var(--color-fg-3)]">
					{t("mediation", lang)}
				</span>
				{session && (
					<>
						<span className="rounded bg-[var(--color-surface-2)] px-1.5 py-0.5 text-[9.5px] text-[var(--color-fg-3)]">
							{modeLabel(session.mode, lang)}
							{session.muted ? ` · ${t("sessionMuted", lang)}` : ""}
						</span>
						<span
							data-testid="mediation-session-status"
							className="rounded px-1.5 py-0.5 text-[9.5px] font-medium"
							style={{
								color:
									session.status === "active"
										? "var(--color-green)"
										: session.status === "paused"
											? "var(--color-amber)"
											: "var(--color-fg-3)",
								background:
									session.status === "active"
										? "var(--color-green-soft)"
										: session.status === "paused"
											? "color-mix(in oklab, var(--color-amber) 12%, transparent)"
											: "var(--color-surface-2)",
							}}
						>
							{session.status === "active"
								? t("sessionStatusActive", lang)
								: session.status === "paused"
									? t("sessionStatusPaused", lang)
									: session.status === "closed"
										? t("sessionStatusClosed", lang)
										: t("sessionStatusDegraded", lang)}
						</span>
						<button
							type="button"
							data-testid="mediation-mute"
							onClick={toggleMute}
							disabled={busy || session.status === "closed"}
							className="rounded p-0.5 text-[var(--color-fg-3)] hover:bg-[var(--color-line)] hover:text-[var(--color-fg)] disabled:opacity-40"
							title={session.muted ? t("unmute", lang) : t("mute", lang)}
							aria-label={session.muted ? t("unmute", lang) : t("mute", lang)}
						>
							<BellOff size={11} />
						</button>
						{session.status === "active" && (
							<button
								type="button"
								data-testid="mediation-pause"
								onClick={pauseSession}
								disabled={busy}
								className="rounded p-0.5 text-[var(--color-fg-3)] hover:bg-[var(--color-line)] hover:text-[var(--color-fg)] disabled:opacity-40"
								title={t("sessionPause", lang)}
								aria-label={t("sessionPause", lang)}
							>
								<Pause size={11} />
							</button>
						)}
						{session.status === "paused" && (
							<button
								type="button"
								data-testid="mediation-resume"
								onClick={resumeSession}
								disabled={busy}
								className="rounded p-0.5 text-[var(--color-green)] hover:bg-[var(--color-line)] disabled:opacity-40"
								title={t("sessionResume", lang)}
								aria-label={t("sessionResume", lang)}
							>
								<Play size={11} />
							</button>
						)}
						{session.status !== "closed" && (
							<button
								type="button"
								data-testid="mediation-close"
								onClick={closeSession}
								disabled={busy}
								className="rounded p-0.5 text-[var(--color-fg-3)] hover:bg-[var(--color-red-soft)] hover:text-[var(--color-red)] disabled:opacity-40"
								title={t("sessionClose", lang)}
								aria-label={t("sessionClose", lang)}
							>
								<XCircle size={11} />
							</button>
						)}
					</>
				)}
				<button
					type="button"
					data-testid="mediation-refresh"
					onClick={load}
					disabled={loading}
					className="rounded p-0.5 text-[var(--color-fg-3)] hover:bg-[var(--color-line)] hover:text-[var(--color-fg)]"
					title={loading ? t("refreshing", lang) : t("refresh", lang)}
					aria-label={t("refresh", lang)}
				>
					<RefreshCw size={10} className={loading ? "animate-spin" : ""} />
				</button>
			</div>

			{/* Honest capability label: mediation/recovery are not yet wired into
			    live conversation runs (benchmark-only), so this panel may stay
			    empty. Shown in every state so an empty panel is not mistaken for a
			    working feature. */}
			<div
				data-testid="mediation-experimental"
				className="mx-2 my-1.5 flex items-start gap-1.5 rounded border border-[color-mix(in_oklab,var(--color-amber)_40%,transparent)] bg-[color-mix(in_oklab,var(--color-amber)_8%,transparent)] px-2 py-1.5"
			>
				<FlaskConical size={12} className="mt-0.5 flex-shrink-0 text-[var(--color-amber)]" />
				<div className="min-w-0">
					<div className="text-[10.5px] font-medium text-[var(--color-amber)]">
						{t("mediationExperimental", lang)}
					</div>
					<div className="mt-0.5 text-[10px] leading-relaxed text-[var(--color-fg-3)]">
						{t("mediationExperimentalHint", lang)}
					</div>
				</div>
			</div>

			{err && (
				<div className="mx-2 my-1.5 rounded border border-[var(--color-red)] px-2 py-1.5 text-[11px] text-[var(--color-red)]">
					{err}
				</div>
			)}

			{session?.status === "closed" && (
				<div
					data-testid="mediation-closed-notice"
					className="mx-2 my-1.5 rounded border border-[var(--color-line)] bg-[var(--color-surface-2)] px-2 py-1.5 text-[10.5px] text-[var(--color-fg-3)]"
				>
					{t("sessionClosedNotice", lang)}
				</div>
			)}

			{costSignal && <CostSignalChip signal={costSignal} lang={lang} />}

			{runWarnings && <RunWarningsSection report={runWarnings} lang={lang} />}

			{!picture ? (
				<div className="grid h-40 place-items-center text-[var(--color-fg-3)]">
					<Loader2 size={16} className="animate-spin" />
				</div>
			) : !picture.mediation_enabled ? (
				<div className="px-3 py-8 text-center text-[12px] text-[var(--color-fg-3)]">
					{t("mediationDisabled", lang)}
					<div className="mt-1 text-[10.5px] text-[var(--color-fg-4)]">
						{t("mediationDisabledHint", lang)}
					</div>
				</div>
			) : !picture.run_id || !session ? (
				<div className="px-3 py-8 text-center text-[12px] text-[var(--color-fg-3)]">
					{t("mediationNoRun", lang)}
					<div className="mt-1 text-[10.5px] text-[var(--color-fg-4)]">
						{t("mediationNoRunHint", lang)}
					</div>
				</div>
			) : (
				<div className="flex flex-col gap-3 px-1 pt-1">
					{/* Progress Q&A */}
					<section>
						<SectionTitle>{t("progressQA", lang)}</SectionTitle>
						<div className="flex items-center gap-1.5 px-1">
							<input
								data-testid="mediation-ask-input"
								value={question}
								onChange={(e) => setQuestion(e.target.value)}
								onKeyDown={(e) => {
									if (e.key === "Enter") void ask();
								}}
								disabled={session.status === "closed"}
								placeholder={t("askMediatorPlaceholder", lang)}
								className="min-w-0 flex-1 rounded-md border border-[var(--color-line)] bg-[var(--color-surface-2)] px-2 py-1.5 text-[12px] outline-none focus:border-[var(--color-accent)] disabled:opacity-50"
							/>
							<button
								type="button"
								data-testid="mediation-ask-submit"
								onClick={() => void ask()}
								disabled={asking || !question.trim() || session.status === "closed"}
								className="flex-shrink-0 rounded-md bg-[var(--color-accent)] p-1.5 text-white disabled:opacity-40"
								title={asking ? t("askingMediator", lang) : t("askMediator", lang)}
								aria-label={t("askMediator", lang)}
							>
								{asking ? (
									<Loader2 size={13} className="animate-spin" />
								) : (
									<Send size={13} />
								)}
							</button>
						</div>
						{askNotice && (
							<div className="mx-1 mt-1.5 rounded border border-[var(--color-amber)] px-2 py-1.5 text-[10.5px] text-[var(--color-amber)]">
								{askNotice}
							</div>
						)}
						<div className="mt-1.5 flex flex-col gap-1.5 px-1">
							{picture.utterances.length === 0 ? (
								<div className="px-1 py-2 text-[11px] text-[var(--color-fg-4)]">
									{t("noUtterances", lang)}
								</div>
							) : (
								picture.utterances.map((u) => <UtteranceRow key={u.id} u={u} />)
							)}
						</div>
					</section>

					{/* Checkpoints */}
					<section>
						<SectionTitle>
							{t("checkpoints", lang)}
							{picture.checkpoints.length > 0 ? ` · ${picture.checkpoints.length}` : ""}
						</SectionTitle>
						<div className="flex flex-col gap-1.5 px-1">
							{picture.checkpoints.length === 0 ? (
								<div className="px-1 py-2 text-[11px] text-[var(--color-fg-4)]">
									{t("noCheckpoints", lang)}
								</div>
							) : (
								picture.checkpoints.map((card) => (
									<CheckpointCardView
										key={card.checkpoint.id}
										card={card}
										onRespond={respond}
										onDismiss={dismiss}
										onSnooze={snooze}
										onCancelIntervention={cancelIntervention}
										busy={busy}
									/>
								))
							)}
						</div>
					</section>
				</div>
			)}
			{confirmClose && (
				<ConfirmDialog
					title={t("sessionClose", lang)}
					body={t("sessionCloseConfirm", lang)}
					confirmLabel={t("sessionClose", lang)}
					cancelLabel={t("cancel", lang)}
					danger
					onConfirm={doCloseSession}
					onCancel={() => setConfirmClose(false)}
				/>
			)}
		</div>
	);
}