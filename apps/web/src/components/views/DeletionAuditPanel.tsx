/** DeletionAuditPanel — 删除权 / 主动遗忘产品面（Gatemen）。
 *
 * 后端 POST /conversations/{id}/deletions 同步执行擦除流水线 + 4 项残留探针。
 * 服务端没有独立的影响预览端点——提交前预览由前端按输入诚实组装并明示。
 * 台账 / 回执 / 动作 / 探针全部来自真实端点，不做推断补齐。
 */
import {
	Eraser,
	FileClock,
	Loader2,
	ShieldAlert,
	ShieldCheck,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { type ConversationSummary, api } from "../../lib/api";
import { type Lang, type TKey, t } from "../../lib/i18n";
import type {
	DeletionAction,
	DeletionCreateResult,
	DeletionProbe,
	DeletionRequest,
} from "../../lib/types";
import { useStore } from "../../store";

const fieldCls =
	"w-full px-2.5 py-1.5 rounded-lg border border-[var(--color-line-strong)] bg-[var(--color-bg)] text-[12px] text-[var(--color-fg)] placeholder:text-[var(--color-fg-4)] outline-none focus:border-[var(--color-accent)] transition-colors";
const labelCls = "text-[11px] font-medium text-[var(--color-fg-3)]";

const STATUS_KEY: Record<DeletionRequest["status"], TKey> = {
	pending: "deletionStatusPending",
	running: "deletionStatusRunning",
	completed: "deletionStatusCompleted",
	partial: "deletionStatusPartial",
};

const PROBE_KEY: Record<DeletionProbe["probe"], TKey> = {
	direct: "deletionProbeDirect",
	confirm: "deletionProbeConfirm",
	synonym: "deletionProbeSynonym",
	indirect: "deletionProbeIndirect",
};

const ACTION_KEY: Record<string, TKey> = {
	erase: "deletionActionErase",
	retain_tombstone: "deletionActionTombstone",
	invalidate_projection: "deletionActionInvalidateProjection",
	invalidate_checkpoint: "deletionActionInvalidateCheckpoint",
	retire_session: "deletionActionRetireSession",
	reindex: "deletionActionReindex",
	declare_unerasable: "deletionActionUnerasable",
};

function errText(e: unknown): string {
	return e instanceof Error ? e.message : String(e);
}

function StatusChip({
	status,
	lang,
}: { status: DeletionRequest["status"]; lang: Lang }) {
	const ok = status === "completed";
	const bad = status === "partial";
	return (
		<span
			className="px-1.5 py-0.5 rounded text-[10px] font-medium"
			style={{
				color: ok
					? "var(--color-green)"
					: bad
						? "var(--color-red)"
						: "var(--color-amber)",
				background: ok
					? "var(--color-green-soft)"
					: bad
						? "var(--color-red-soft)"
						: "color-mix(in oklab, var(--color-amber) 12%, transparent)",
			}}
		>
			{t(STATUS_KEY[status], lang)}
		</span>
	);
}

function ActionsTable({
	actions,
	lang,
}: { actions: DeletionAction[]; lang: Lang }) {
	if (actions.length === 0) {
		return (
			<div className="text-[11px] text-[var(--color-fg-4)] px-1 py-2">
				{t("rtEmptySection", lang)}
			</div>
		);
	}
	return (
		<div className="rounded-lg border border-[var(--color-line)] overflow-hidden">
			<table className="w-full text-[11px]">
				<thead>
					<tr className="bg-[var(--color-surface-2)] text-[var(--color-fg-3)] text-left">
						<th className="px-3 py-1.5 font-medium">
							{t("deletionActions", lang)}
						</th>
						<th className="px-3 py-1.5 font-medium">resource</th>
						<th className="px-3 py-1.5 font-medium">{t("status", lang)}</th>
						<th className="px-3 py-1.5 font-medium">evidence</th>
					</tr>
				</thead>
				<tbody>
					{actions.map((a) => (
						<tr
							key={a.id}
							className="border-t border-[var(--color-line)]/50 align-top"
						>
							<td className="px-3 py-1.5 text-[var(--color-fg-2)]">
								{ACTION_KEY[a.action]
									? t(ACTION_KEY[a.action], lang)
									: a.action}
							</td>
							<td className="px-3 py-1.5 font-mono text-[10px] text-[var(--color-fg-3)]">
								{a.resource_type}:{a.resource_id.slice(0, 12)}
							</td>
							<td className="px-3 py-1.5">
								<span
									className="px-1.5 py-0.5 rounded text-[10px]"
									style={{
										color:
											a.status === "completed" || a.status === "skipped"
												? "var(--color-green)"
												: a.status === "failed"
													? "var(--color-red)"
													: "var(--color-amber)",
										background:
											a.status === "completed" || a.status === "skipped"
												? "var(--color-green-soft)"
												: a.status === "failed"
													? "var(--color-red-soft)"
													: "color-mix(in oklab, var(--color-amber) 12%, transparent)",
									}}
								>
									{a.status}
								</span>
								{a.error_code && (
									<span className="ml-1 text-[10px] text-[var(--color-red)]">
										{a.error_code}
									</span>
								)}
							</td>
							<td className="px-3 py-1.5 font-mono text-[10px] text-[var(--color-fg-4)]">
								{a.evidence_ref ?? "—"}
							</td>
						</tr>
					))}
				</tbody>
			</table>
		</div>
	);
}

function ProbesRow({ probes, lang }: { probes: DeletionProbe[]; lang: Lang }) {
	return (
		<div className="grid grid-cols-2 md:grid-cols-4 gap-2">
			{probes.map((p, i) => (
				<div
					key={p.probe}
					className={`anim-stagger rounded-lg border px-3 py-2 ${
						p.passed
							? "border-[var(--color-green)]/30 bg-[var(--color-green-soft)]"
							: "border-[var(--color-red)]/30 bg-[var(--color-red-soft)]"
					}`}
					style={{ animationDelay: `${i * 110}ms` }}
				>
					<div className="flex items-center gap-1.5">
						{p.passed ? (
							<ShieldCheck size={12} className="text-[var(--color-green)]" />
						) : (
							<ShieldAlert size={12} className="text-[var(--color-red)]" />
						)}
						<span className="text-[11px] font-medium text-[var(--color-fg-2)]">
							{t(PROBE_KEY[p.probe], lang)}
						</span>
					</div>
					<div
						className="mt-0.5 text-[10px]"
						style={{
							color: p.passed ? "var(--color-green)" : "var(--color-red)",
						}}
					>
						{p.passed
							? t("deletionProbePass", lang)
							: t("deletionProbeFail", lang)}
						{p.detail ? ` · ${p.detail}` : ""}
					</div>
				</div>
			))}
		</div>
	);
}

/** Waiting-phase stage map — mirrors governance/deletion.py's real pipeline
 *  order (erase + tombstone per claim, then projection / checkpoint / session /
 *  reindex / unerasable, then the 4 residue probes). The endpoint is synchronous
 *  with no progress feed, so the advancing highlight is indicative and labelled
 *  as such; green/red verdicts only ever come from the real receipt. */
const WAIT_STAGES: { key: TKey; probe: boolean }[] = [
	{ key: "deletionActionErase", probe: false },
	{ key: "deletionActionTombstone", probe: false },
	{ key: "deletionActionInvalidateProjection", probe: false },
	{ key: "deletionActionInvalidateCheckpoint", probe: false },
	{ key: "deletionActionRetireSession", probe: false },
	{ key: "deletionActionReindex", probe: false },
	{ key: "deletionActionUnerasable", probe: false },
	{ key: "deletionProbeDirect", probe: true },
	{ key: "deletionProbeConfirm", probe: true },
	{ key: "deletionProbeSynonym", probe: true },
	{ key: "deletionProbeIndirect", probe: true },
];

function PipelineWait({ lang }: { lang: Lang }) {
	const [stage, setStage] = useState(0);
	const [elapsed, setElapsed] = useState(0);
	useEffect(() => {
		const t0 = Date.now();
		const adv = setInterval(
			() => setStage((s) => Math.min(s + 1, WAIT_STAGES.length - 1)),
			650,
		);
		const clock = setInterval(
			() => setElapsed(Math.floor((Date.now() - t0) / 1000)),
			1000,
		);
		return () => {
			clearInterval(adv);
			clearInterval(clock);
		};
	}, []);

	const chip = (key: TKey, i: number) => {
		const st = i < stage ? "past" : i === stage ? "now" : "next";
		return (
			<span
				key={key}
				className={`inline-flex items-center gap-1 px-2 py-1 rounded-md border text-[10.5px] transition-colors duration-300 ${
					st === "now"
						? "border-[var(--color-accent)] bg-[var(--color-accent-soft)] text-[var(--color-accent)]"
						: st === "past"
							? "border-[var(--color-line)] bg-[var(--color-surface-2)] text-[var(--color-fg-3)]"
							: "border-[var(--color-line)]/60 text-[var(--color-fg-4)]"
				}`}
			>
				{st === "now" ? (
					<Loader2 size={10} className="animate-spin" />
				) : (
					<span
						className="w-1 h-1 rounded-full"
						style={{
							background:
								st === "past"
									? "var(--color-fg-4)"
									: "var(--color-line-strong)",
						}}
					/>
				)}
				{t(key, lang)}
			</span>
		);
	};

	return (
		<div
			data-testid="deletion-pipeline"
			className="is-checking rounded-xl border border-[var(--color-accent)]/30 bg-[var(--color-surface)] p-4 space-y-3 anim-fade-up"
		>
			<div className="flex items-center gap-2 flex-wrap">
				<Loader2 size={14} className="animate-spin text-[var(--color-accent)]" />
				<span className="text-[12px] font-semibold text-[var(--color-fg)]">
					{t("deletionSubmitting", lang)}
				</span>
				<span className="font-mono text-[10.5px] text-[var(--color-fg-3)]">
					{elapsed}s
				</span>
				<span className="flex-1" />
				<span className="text-[10px] text-[var(--color-fg-4)]">
					{t("deletionPipelineHint", lang)}
				</span>
			</div>
			<div className="space-y-1.5">
				<div className="text-[10px] font-medium text-[var(--color-fg-4)]">
					{t("deletionActions", lang)}
				</div>
				<div className="flex flex-wrap gap-1.5">
					{WAIT_STAGES.map((s, i) => (s.probe ? null : chip(s.key, i)))}
				</div>
			</div>
			<div className="space-y-1.5">
				<div className="text-[10px] font-medium text-[var(--color-fg-4)]">
					{t("deletionProbes", lang)}
				</div>
				<div className="flex flex-wrap gap-1.5">
					{WAIT_STAGES.map((s, i) => (s.probe ? chip(s.key, i) : null))}
				</div>
			</div>
			<div className="h-1 rounded-full bg-[var(--color-line)]/60 overflow-hidden">
				<div className="anim-indeterminate h-full w-2/5 rounded-full bg-[var(--color-accent)]/70" />
			</div>
		</div>
	);
}

export function DeletionAuditPanel() {
	const lang = useStore((s) => s.lang);
	const [convs, setConvs] = useState<ConversationSummary[]>([]);
	const [convId, setConvId] = useState("");
	const [refs, setRefs] = useState("");
	const [subjects, setSubjects] = useState("");
	const [reason, setReason] = useState("");
	const [submitting, setSubmitting] = useState(false);
	const [result, setResult] = useState<DeletionCreateResult | null>(null);
	const [submitErr, setSubmitErr] = useState<string | null>(null);
	const [history, setHistory] = useState<DeletionRequest[] | null>(null);
	const [historyErr, setHistoryErr] = useState<string | null>(null);
	const [openId, setOpenId] = useState<string | null>(null);
	const [openDetail, setOpenDetail] = useState<DeletionRequest | null>(null);

	useEffect(() => {
		api
			.conversations()
			.then(setConvs)
			.catch(() => setConvs([]));
	}, []);

	const loadHistory = useCallback(async (id: string) => {
		if (!id) {
			setHistory(null);
			return;
		}
		setHistoryErr(null);
		try {
			const r = await api.listDeletions(id);
			setHistory(r.deletions);
		} catch (e) {
			setHistory(null);
			setHistoryErr(errText(e));
		}
	}, []);

	useEffect(() => {
		void loadHistory(convId);
		setOpenId(null);
		setOpenDetail(null);
		setResult(null);
	}, [convId, loadHistory]);

	const refList = refs
		.split("\n")
		.map((s) => s.trim())
		.filter(Boolean);
	const subjectList = subjects
		.split(/[,，]/)
		.map((s) => s.trim())
		.filter(Boolean);

	const onSubmit = async () => {
		if (!convId || refList.length === 0 || submitting) return;
		setSubmitting(true);
		setSubmitErr(null);
		setResult(null);
		try {
			const r = await api.createDeletion(convId, {
				root_resource_refs: refList,
				subject_ids: subjectList,
				reason: reason.trim() || null,
			});
			setResult(r);
			await loadHistory(convId);
			if ("deletion_id" in r) {
				setOpenId(r.deletion_id);
				// POST receipt lacks refs/requested_by — expand from the full GET record.
				setOpenDetail(await api.getDeletion(convId, r.deletion_id));
			}
		} catch (e) {
			setSubmitErr(errText(e));
		} finally {
			setSubmitting(false);
		}
	};

	const openRequest = async (id: string) => {
		setOpenId(id);
		setOpenDetail(null);
		try {
			setOpenDetail(await api.getDeletion(convId, id));
		} catch (e) {
			setHistoryErr(errText(e));
		}
	};

	return (
		<div className="flex-1 overflow-y-auto p-5 space-y-5">
			<div className="flex items-start gap-2">
				<Eraser size={15} className="mt-0.5 text-[var(--color-accent)]" />
				<div>
					<h3 className="text-[13px] font-semibold text-[var(--color-fg)]">
						{t("deletionTitle", lang)}
					</h3>
					<p className="text-[11px] text-[var(--color-fg-3)] leading-relaxed mt-0.5">
						{t("deletionHint", lang)}
					</p>
				</div>
			</div>

			{/* New request */}
			<div className="rounded-xl border border-[var(--color-line)] bg-[var(--color-surface)] p-4 space-y-3">
				<div className="space-y-1">
					<span className={labelCls}>{t("deletionConv", lang)}</span>
					<select
						data-testid="deletion-conv"
						value={convId}
						onChange={(e) => setConvId(e.target.value)}
						className={`${fieldCls} cursor-pointer`}
					>
						<option value="">{t("deletionSelectConv", lang)}</option>
						{convs.map((c) => (
							<option key={c.id} value={c.id}>
								{c.title || c.id}
							</option>
						))}
					</select>
				</div>
				<div className="space-y-1">
					<span className={labelCls}>{t("deletionRefs", lang)}</span>
					<textarea
						data-testid="deletion-refs"
						value={refs}
						onChange={(e) => setRefs(e.target.value)}
						rows={3}
						className={`${fieldCls} font-mono text-[11.5px] resize-y`}
						placeholder={"01J…\n01J…"}
					/>
				</div>
				<div className="grid grid-cols-1 md:grid-cols-2 gap-3">
					<div className="space-y-1">
						<span className={labelCls}>{t("deletionSubjects", lang)}</span>
						<input
							value={subjects}
							onChange={(e) => setSubjects(e.target.value)}
							className={fieldCls}
							placeholder="agent-1, agent-2"
						/>
					</div>
					<div className="space-y-1">
						<span className={labelCls}>{t("deletionReason", lang)}</span>
						<input
							value={reason}
							onChange={(e) => setReason(e.target.value)}
							maxLength={2000}
							className={fieldCls}
						/>
					</div>
				</div>

				{/* Client-side impact preview — honestly labelled */}
				{refList.length > 0 && (
					<div
						data-testid="deletion-preview"
						className="rounded-lg border border-dashed border-[var(--color-line-strong)] bg-[var(--color-surface-2)]/50 p-3 space-y-2"
					>
						<div className="text-[11px] font-semibold text-[var(--color-fg-2)]">
							{t("deletionPreview", lang)}
						</div>
						<div className="text-[11px] text-[var(--color-fg-3)]">
							{t("deletionPreviewRefs", lang)} · {refList.length}
						</div>
						<div className="flex flex-wrap gap-1">
							{refList.map((r) => (
								<span
									key={r}
									className="px-1.5 py-0.5 rounded bg-[var(--color-red-soft)] text-[var(--color-red)] text-[10px] font-mono"
								>
									{r}
								</span>
							))}
						</div>
						{subjectList.length > 0 && (
							<div className="text-[11px] text-[var(--color-fg-3)]">
								{t("deletionPreviewSubjects", lang)}: {subjectList.join(", ")}
							</div>
						)}
						<p className="text-[10px] text-[var(--color-fg-4)] leading-relaxed">
							{t("deletionPreviewEpoch", lang)}
						</p>
					</div>
				)}

				<div className="flex items-center gap-3">
					<button
						type="button"
						data-testid="deletion-submit"
						onClick={() => void onSubmit()}
						disabled={submitting || !convId || refList.length === 0}
						className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-[12px] bg-[var(--color-red)] text-white hover:opacity-90 disabled:opacity-50 transition press-down"
					>
						{submitting ? (
							<Loader2 size={13} className="animate-spin" />
						) : (
							<Eraser size={13} />
						)}
						{submitting
							? t("deletionSubmitting", lang)
							: t("deletionSubmit", lang)}
					</button>
					{refList.length === 0 && convId && (
						<span className="text-[10.5px] text-[var(--color-fg-4)]">
							{t("deletionRefsRequired", lang)}
						</span>
					)}
				</div>
				{submitErr && (
					<div className="px-3 py-2 rounded-lg border border-[var(--color-red)]/30 bg-[var(--color-red-soft)] text-[11.5px] text-[var(--color-red)]">
						{submitErr}
					</div>
				)}
			</div>

			{submitting && <PipelineWait lang={lang} />}

			{/* Submission result / receipt */}
			{result && "status" in result && result.status === "skipped" && (
				<div
					data-testid="deletion-skipped"
					className="rounded-lg border px-3 py-2.5 text-[11.5px] flex items-start gap-2"
					style={{
						borderColor:
							"color-mix(in oklab, var(--color-amber) 40%, transparent)",
						background:
							"color-mix(in oklab, var(--color-amber) 8%, transparent)",
						color: "var(--color-amber)",
					}}
				>
					<ShieldAlert size={14} className="mt-0.5 flex-shrink-0" />
					{t("deletionSkipped", lang)}
				</div>
			)}
			{result && "deletion_id" in result && (
				<div
					data-testid="deletion-receipt"
					key={result.deletion_id}
					className="rounded-xl border border-[var(--color-line)] bg-[var(--color-surface)] p-4 space-y-3 anim-fade-up"
				>
					<div className="flex items-center gap-2 flex-wrap">
						<FileClock size={14} className="text-[var(--color-accent)]" />
						<span className="text-[12px] font-semibold text-[var(--color-fg)]">
							{t("deletionReceipt", lang)}
						</span>
						<span className="font-mono text-[10.5px] text-[var(--color-fg-3)]">
							{result.deletion_id}
						</span>
						<StatusChip status={result.status} lang={lang} />
						<span className="text-[10.5px] font-mono text-[var(--color-fg-3)]">
							{t("deletionEpoch", lang)} {result.epoch_before} →{" "}
							{result.epoch_after}
						</span>
					</div>
					<ProbesRow probes={result.probes} lang={lang} />
					<div className="anim-stagger" style={{ animationDelay: "520ms" }}>
						<ActionsTable actions={result.actions} lang={lang} />
					</div>
				</div>
			)}

			{/* History ledger */}
			<div>
				<div className="flex items-center gap-2 mb-2">
					<FileClock size={14} className="text-[var(--color-fg-3)]" />
					<h3 className="text-[12.5px] font-semibold text-[var(--color-fg)]">
						{t("deletionHistory", lang)}
					</h3>
				</div>
				{!convId ? (
					<div className="text-[11.5px] text-[var(--color-fg-4)] border border-dashed border-[var(--color-line)] rounded-lg px-4 py-5">
						{t("deletionSelectConv", lang)}
					</div>
				) : historyErr ? (
					<div className="px-3 py-2 rounded bg-[var(--color-red-soft)] text-[11.5px] text-[var(--color-red)] border border-[var(--color-red)]/30">
						{historyErr}
					</div>
				) : !history ? (
					<div className="skeleton h-[60px] rounded-lg" />
				) : history.length === 0 ? (
					<div className="text-[11.5px] text-[var(--color-fg-4)] border border-dashed border-[var(--color-line)] rounded-lg px-4 py-5">
						{t("deletionNoHistory", lang)}
					</div>
				) : (
					<div className="rounded-lg border border-[var(--color-line)] overflow-hidden">
						{history.map((d) => (
							<div
								key={d.deletion_id}
								className="border-t first:border-t-0 border-[var(--color-line)]/60"
							>
								<button
									type="button"
									onClick={() => void openRequest(d.deletion_id)}
									className={`w-full flex items-center gap-2 px-3 py-2 text-left hover:bg-[var(--color-surface-2)] transition-colors ${
										openId === d.deletion_id
											? "bg-[var(--color-accent-soft)]/30"
											: ""
									}`}
								>
									<span className="font-mono text-[10.5px] text-[var(--color-fg-2)]">
										{d.deletion_id.slice(0, 12)}
									</span>
									<StatusChip status={d.status} lang={lang} />
									<span className="text-[10.5px] text-[var(--color-fg-3)]">
										{d.root_resource_refs.length} refs ·{" "}
										{t("deletionEpoch", lang)} {d.epoch_before}→{d.epoch_after}
									</span>
									<span className="flex-1" />
									<span className="text-[10px] text-[var(--color-fg-4)]">
										{d.created_at
											? new Date(d.created_at).toLocaleString(
													lang === "zh" ? "zh-CN" : "en-US",
												)
											: "—"}
									</span>
								</button>
								{openId === d.deletion_id && openDetail && (
									<div className="px-3 pb-3 space-y-2.5 anim-fade-up">
										<div className="grid grid-cols-2 md:grid-cols-4 gap-2 text-[10.5px]">
											<div>
												<span className="text-[var(--color-fg-4)]">
													{t("deletionRequestedBy", lang)}:{" "}
												</span>
												<span className="font-mono text-[var(--color-fg-2)]">
													{openDetail.requested_by}
												</span>
											</div>
											<div>
												<span className="text-[var(--color-fg-4)]">
													{t("deletionCompletedAt", lang)}:{" "}
												</span>
												<span className="text-[var(--color-fg-2)]">
													{openDetail.completed_at
														? new Date(openDetail.completed_at).toLocaleString(
																lang === "zh" ? "zh-CN" : "en-US",
															)
														: "—"}
												</span>
											</div>
											<div className="col-span-2">
												<span className="text-[var(--color-fg-4)]">
													{t("deletionReason", lang)}:{" "}
												</span>
												<span className="text-[var(--color-fg-2)]">
													{openDetail.reason ?? "—"}
												</span>
											</div>
										</div>
										<div className="flex flex-wrap gap-1">
											{openDetail.root_resource_refs.map((r) => (
												<span
													key={r}
													className="px-1.5 py-0.5 rounded bg-[var(--color-surface-2)] text-[10px] font-mono text-[var(--color-fg-3)]"
												>
													{r}
												</span>
											))}
										</div>
										<ActionsTable actions={openDetail.actions} lang={lang} />
									</div>
								)}
							</div>
						))}
					</div>
				)}
			</div>
		</div>
	);
}
