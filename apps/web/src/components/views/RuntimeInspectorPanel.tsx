/** RuntimeInspectorPanel — 只读运行台账（UPDATE U0–U8）。
 *
 * Run / 分支 / 尝试 / 信封 / 租约 / 恢复点 / 检查点 / 等待 / 副作用 / 事件时间线，
 * 全部来自 /api/runtime/* 只读端点；不暴露 fencing_token，不做推断补齐。
 */
import {
	Activity,
	Anchor,
	ChevronDown,
	GitBranch,
	History,
	KeyRound,
	Loader2,
	RefreshCw,
	Save,
	ShieldCheck,
	Timer,
	Zap,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { type ConversationSummary, api } from "../../lib/api";
import { type Lang, t } from "../../lib/i18n";
import type {
	RuntimeCheckpoint,
	RuntimeEffect,
	RuntimeEvent,
	RuntimeLease,
	RuntimeRunDetail,
	RuntimeRunSummary,
	RuntimeWait,
} from "../../lib/types";
import { useStore } from "../../store";

const fieldCls =
	"w-full px-2.5 py-1.5 rounded-lg border border-[var(--color-line-strong)] bg-[var(--color-bg)] text-[12px] text-[var(--color-fg)] outline-none focus:border-[var(--color-accent)] transition-colors";

function errText(e: unknown): string {
	return e instanceof Error ? e.message : String(e);
}

function fmtTime(iso: string | null | undefined, lang: Lang): string {
	if (!iso) return "—";
	const d = new Date(iso);
	if (Number.isNaN(d.getTime())) return iso;
	return d.toLocaleString(lang === "zh" ? "zh-CN" : "en-US");
}

function statusTone(status: string): { color: string; background: string } {
	if (
		status === "completed" ||
		status === "committed" ||
		status === "resolved" ||
		status === "succeeded" ||
		status === "active" ||
		status === "reconciled"
	) {
		return {
			color: "var(--color-green)",
			background: "var(--color-green-soft)",
		};
	}
	if (status === "failed" || status === "invalidated" || status === "error") {
		return { color: "var(--color-red)", background: "var(--color-red-soft)" };
	}
	return {
		color: "var(--color-amber)",
		background: "color-mix(in oklab, var(--color-amber) 12%, transparent)",
	};
}

function Chip({ label }: { label: string }) {
	return (
		<span
			className="px-1.5 py-0.5 rounded text-[10px] font-medium"
			style={statusTone(label)}
		>
			{label}
		</span>
	);
}

function Section({
	icon,
	title,
	count,
	children,
}: {
	icon: React.ReactNode;
	title: string;
	count?: number;
	children: React.ReactNode;
}) {
	return (
		<div className="rounded-xl border border-[var(--color-line)] bg-[var(--color-surface)] p-4 space-y-2.5">
			<div className="flex items-center gap-2">
				{icon}
				<h4 className="text-[12.5px] font-semibold text-[var(--color-fg)]">
					{title}
				</h4>
				{count !== undefined && (
					<span className="px-1.5 py-0.5 rounded-full bg-[var(--color-surface-2)] text-[10px] font-medium text-[var(--color-fg-3)]">
						{count}
					</span>
				)}
			</div>
			{children}
		</div>
	);
}

function Empty({ lang }: { lang: Lang }) {
	return (
		<div className="text-[11px] text-[var(--color-fg-4)] px-1 py-1.5">
			{t("rtEmptySection", lang)}
		</div>
	);
}

const thCls = "px-3 py-1.5 font-medium text-left";
const tdCls = "px-3 py-1.5";

function CheckpointRow({ c, lang }: { c: RuntimeCheckpoint; lang: Lang }) {
	return (
		<div className="border-t first:border-t-0 border-[var(--color-line)]/60 px-3 py-2 space-y-1">
			<div className="flex items-center gap-2 flex-wrap">
				<span className="font-mono text-[10.5px] text-[var(--color-fg-2)]">
					{c.id.slice(0, 14)}
				</span>
				<Chip label={c.status} />
				{c.committed_at && (
					<span className="text-[10px] text-[var(--color-fg-4)]">
						{fmtTime(c.committed_at, lang)}
					</span>
				)}
			</div>
			<div className="flex flex-wrap gap-x-4 gap-y-0.5 text-[10.5px] text-[var(--color-fg-3)]">
				{c.git_head_sha && (
					<span>
						{t("rtGitHead", lang)}:{" "}
						<span className="font-mono">{c.git_head_sha.slice(0, 10)}</span>
					</span>
				)}
				{c.deletion_epoch !== null && (
					<span>
						{t("rtDeletionEpoch", lang)}:{" "}
						<span className="font-mono">{c.deletion_epoch}</span>
					</span>
				)}
				{c.manifest_hash && (
					<span>
						manifest:{" "}
						<span className="font-mono">{c.manifest_hash.slice(0, 10)}</span>
					</span>
				)}
			</div>
			{c.invalidation_reason && (
				<div className="text-[10.5px] text-[var(--color-red)]">
					{t("rtInvalidationReason", lang)}: {c.invalidation_reason}
				</div>
			)}
		</div>
	);
}

function WaitsTable({ waits, lang }: { waits: RuntimeWait[]; lang: Lang }) {
	if (!waits.length) return <Empty lang={lang} />;
	return (
		<div className="rounded-lg border border-[var(--color-line)] overflow-x-auto">
			<table className="w-full text-[11px]">
				<thead>
					<tr className="bg-[var(--color-surface-2)] text-[var(--color-fg-3)]">
						<th className={thCls}>kind</th>
						<th className={thCls}>{t("status", lang)}</th>
						<th className={thCls}>resume</th>
						<th className={thCls}>{t("rtExpires", lang)}</th>
					</tr>
				</thead>
				<tbody>
					{waits.map((w) => (
						<tr key={w.id} className="border-t border-[var(--color-line)]/50">
							<td className={`${tdCls} text-[var(--color-fg-2)]`}>
								{w.wait_kind}
							</td>
							<td className={tdCls}>
								<Chip label={w.status} />
							</td>
							<td className={`${tdCls} text-[var(--color-fg-3)]`}>
								{w.resume_strategy ?? "—"}
							</td>
							<td className={`${tdCls} text-[10px] text-[var(--color-fg-4)]`}>
								{fmtTime(w.expires_at, lang)}
							</td>
						</tr>
					))}
				</tbody>
			</table>
		</div>
	);
}

function EffectsTable({
	effects,
	lang,
}: { effects: RuntimeEffect[]; lang: Lang }) {
	if (!effects.length) return <Empty lang={lang} />;
	return (
		<div className="rounded-lg border border-[var(--color-line)] overflow-x-auto">
			<table className="w-full text-[11px]">
				<thead>
					<tr className="bg-[var(--color-surface-2)] text-[var(--color-fg-3)]">
						<th className={thCls}>operation</th>
						<th className={thCls}>{t("status", lang)}</th>
						<th className={thCls}>{t("rtIdempotencyKey", lang)}</th>
						<th className={thCls}>{t("rtRisk", lang)}</th>
					</tr>
				</thead>
				<tbody>
					{effects.map((e) => (
						<tr
							key={e.id}
							className="border-t border-[var(--color-line)]/50 align-top"
						>
							<td className={`${tdCls} text-[var(--color-fg-2)]`}>
								{e.target_system}/{e.operation}
								<div className="text-[10px] text-[var(--color-fg-4)]">
									{e.effect_kind}
								</div>
							</td>
							<td className={tdCls}>
								<Chip label={e.status} />
								{e.error_code && (
									<div className="mt-0.5 text-[10px] text-[var(--color-red)]">
										{e.error_code}
									</div>
								)}
							</td>
							<td
								className={`${tdCls} font-mono text-[10px] text-[var(--color-fg-3)]`}
							>
								{e.idempotency_key.slice(0, 16)}
							</td>
							<td className={`${tdCls} text-[var(--color-fg-3)]`}>
								{e.risk_level ?? "—"}
							</td>
						</tr>
					))}
				</tbody>
			</table>
		</div>
	);
}

function TimelineList({ events }: { events: RuntimeEvent[] }) {
	return (
		<div className="rounded-lg border border-[var(--color-line)] divide-y divide-[var(--color-line)]/50 max-h-[320px] overflow-y-auto">
			{events.map((ev, i) => (
				<div
					key={ev.event_id}
					data-testid="rt-event"
					className="flex items-center gap-2 px-3 py-1.5"
				>
					<span className="font-mono text-[10px] text-[var(--color-fg-4)] w-[52px] flex-shrink-0">
						#{typeof ev.global_seq === "number" ? ev.global_seq : i}
					</span>
					<span className="text-[11px] text-[var(--color-fg-2)] font-medium">
						{ev.event_type}
					</span>
					<span className="text-[10px] text-[var(--color-fg-4)]">
						{ev.aggregate_type}
					</span>
				</div>
			))}
		</div>
	);
}

export function RuntimeInspectorPanel() {
	const lang = useStore((s) => s.lang);
	const [convs, setConvs] = useState<ConversationSummary[]>([]);
	const [convId, setConvId] = useState("");
	const [runs, setRuns] = useState<RuntimeRunSummary[] | null>(null);
	const [runsErr, setRunsErr] = useState<string | null>(null);
	const [runId, setRunId] = useState<string | null>(null);

	const [detail, setDetail] = useState<RuntimeRunDetail | null>(null);
	const [lease, setLease] = useState<RuntimeLease | null>(null);
	const [recovery, setRecovery] = useState<RuntimeCheckpoint | null>(null);
	const [checkpoints, setCheckpoints] = useState<RuntimeCheckpoint[]>([]);
	const [waits, setWaits] = useState<RuntimeWait[]>([]);
	const [effects, setEffects] = useState<RuntimeEffect[]>([]);
	const [events, setEvents] = useState<RuntimeEvent[]>([]);
	const [detailLoading, setDetailLoading] = useState(false);
	const [detailErr, setDetailErr] = useState<string | null>(null);
	const [moreLoading, setMoreLoading] = useState(false);
	const [hasMore, setHasMore] = useState(false);

	useEffect(() => {
		api
			.conversations()
			.then(setConvs)
			.catch(() => setConvs([]));
	}, []);

	const loadRuns = useCallback(async (id: string) => {
		if (!id) {
			setRuns(null);
			return;
		}
		setRunsErr(null);
		setRuns(null);
		try {
			const r = await api.listConversationRuns(id);
			setRuns(r.runs);
		} catch (e) {
			setRuns([]);
			setRunsErr(errText(e));
		}
	}, []);

	useEffect(() => {
		void loadRuns(convId);
		setRunId(null);
		setDetail(null);
	}, [convId, loadRuns]);

	const loadDetail = useCallback(async (id: string) => {
		setDetailLoading(true);
		setDetailErr(null);
		setDetail(null);
		setEvents([]);
		setHasMore(false);
		try {
			const [d, l, rp, cps, ws, eff, tl] = await Promise.all([
				api.getRuntimeRun(id),
				api.getRuntimeLease(id),
				api.getRuntimeRecoveryPoint(id),
				api.getRuntimeCheckpoints(id),
				api.getRuntimeWaits(id),
				api.getRuntimeEffects(id),
				api.getRuntimeTimeline(id, 0),
			]);
			setDetail(d);
			setLease(l.lease);
			setRecovery(rp.checkpoint);
			setCheckpoints(cps.checkpoints);
			setWaits(ws.waits);
			setEffects(eff.effects);
			setEvents(tl.events);
			setHasMore(tl.events.length >= 100);
		} catch (e) {
			setDetailErr(errText(e));
		} finally {
			setDetailLoading(false);
		}
	}, []);

	const selectRun = (id: string) => {
		setRunId(id);
		void loadDetail(id);
	};

	const loadMore = async () => {
		if (!runId || moreLoading) return;
		setMoreLoading(true);
		try {
			const last = events[events.length - 1];
			const after =
				typeof last?.global_seq === "number" ? last.global_seq : events.length;
			const r = await api.getRuntimeTimeline(runId, after);
			setEvents((prev) => [...prev, ...r.events]);
			setHasMore(r.events.length >= 100);
		} catch (e) {
			setDetailErr(errText(e));
		} finally {
			setMoreLoading(false);
		}
	};

	const iconCls = "text-[var(--color-accent)] flex-shrink-0";

	return (
		<div className="flex-1 overflow-y-auto p-5 space-y-5">
			<div className="flex items-start gap-2">
				<Activity size={15} className="mt-0.5 text-[var(--color-accent)]" />
				<div className="flex-1">
					<h3 className="text-[13px] font-semibold text-[var(--color-fg)]">
						{t("runtimeTab", lang)}
					</h3>
					<p className="text-[11px] text-[var(--color-fg-3)] leading-relaxed mt-0.5">
						{t("rtReadOnly", lang)}
					</p>
				</div>
				<span
					data-testid="rt-readonly-badge"
					className="inline-flex items-center gap-1 px-2 py-1 rounded-full text-[10px] font-medium bg-[var(--color-blue-soft)] text-[var(--color-blue)] flex-shrink-0"
				>
					<ShieldCheck size={11} />
					read-only
				</span>
			</div>

			{/* Conversation → runs */}
			<div className="rounded-xl border border-[var(--color-line)] bg-[var(--color-surface)] p-4 space-y-3">
				<div className="flex items-end gap-2">
					<div className="flex-1 space-y-1">
						<span className="text-[11px] font-medium text-[var(--color-fg-3)]">
							{t("rtSelectConv", lang)}
						</span>
						<select
							data-testid="rt-conv"
							value={convId}
							onChange={(e) => setConvId(e.target.value)}
							className={`${fieldCls} cursor-pointer`}
						>
							<option value="">—</option>
							{convs.map((c) => (
								<option key={c.id} value={c.id}>
									{c.title || c.id}
								</option>
							))}
						</select>
					</div>
					{convId && (
						<button
							type="button"
							onClick={() => void loadRuns(convId)}
							aria-label={t("refresh", lang)}
							className="p-2 rounded-lg border border-[var(--color-line-strong)] text-[var(--color-fg-3)] hover:text-[var(--color-fg)] hover:bg-[var(--color-surface-2)] transition press-down"
						>
							<RefreshCw size={13} />
						</button>
					)}
				</div>
				{convId && (
					<div>
						<div className="text-[11px] font-medium text-[var(--color-fg-3)] mb-1.5">
							{t("rtRuns", lang)}
						</div>
						{runsErr ? (
							<div className="px-3 py-2 rounded bg-[var(--color-red-soft)] text-[11.5px] text-[var(--color-red)] border border-[var(--color-red)]/30">
								{t("loadFailed", lang)} {runsErr}
							</div>
						) : !runs ? (
							<div className="skeleton h-[48px] rounded-lg" />
						) : runs.length === 0 ? (
							<div className="text-[11.5px] text-[var(--color-fg-4)] border border-dashed border-[var(--color-line)] rounded-lg px-4 py-4">
								{t("rtNoRuns", lang)}
							</div>
						) : (
							<div className="rounded-lg border border-[var(--color-line)] overflow-hidden max-h-[220px] overflow-y-auto">
								{runs.map((r) => (
									<button
										key={r.id}
										type="button"
										data-testid={`rt-run-${r.id}`}
										onClick={() => selectRun(r.id)}
										className={`w-full flex items-center gap-2 px-3 py-2 text-left border-t first:border-t-0 border-[var(--color-line)]/60 hover:bg-[var(--color-surface-2)] transition-colors ${
											runId === r.id ? "bg-[var(--color-accent-soft)]/40" : ""
										}`}
									>
										<span className="font-mono text-[10.5px] text-[var(--color-fg-2)]">
											{r.id.slice(0, 14)}
										</span>
										<Chip label={r.status} />
										{r.purpose && (
											<span className="text-[10.5px] text-[var(--color-fg-3)] truncate">
												{r.purpose}
											</span>
										)}
										<span className="flex-1" />
										<span className="text-[10px] font-mono text-[var(--color-fg-4)]">
											epoch {r.lease_epoch}
										</span>
										<span className="text-[10px] text-[var(--color-fg-4)] flex-shrink-0">
											{fmtTime(r.created_at, lang)}
										</span>
									</button>
								))}
							</div>
						)}
					</div>
				)}
			</div>

			{/* Run detail */}
			{runId && detailLoading && (
				<div className="flex items-center gap-2 text-[12px] text-[var(--color-fg-3)] px-1">
					<Loader2 size={14} className="animate-spin" />
					{t("rtRunDetail", lang)}…
				</div>
			)}
			{runId && detailErr && (
				<div className="px-3 py-2 rounded-lg bg-[var(--color-red-soft)] text-[11.5px] text-[var(--color-red)] border border-[var(--color-red)]/30">
					{t("loadFailed", lang)} {detailErr}
				</div>
			)}
			{detail && (
				<div data-testid="rt-detail" className="space-y-4 anim-fade-up">
					{/* Run meta */}
					<Section
						icon={<Activity size={14} className={iconCls} />}
						title={t("rtRunDetail", lang)}
					>
						<div className="grid grid-cols-2 md:grid-cols-4 gap-x-4 gap-y-1.5 text-[11px]">
							<div>
								<span className="text-[var(--color-fg-4)]">id: </span>
								<span className="font-mono text-[var(--color-fg-2)]">
									{detail.run.id.slice(0, 14)}
								</span>
							</div>
							<div className="flex items-center gap-1.5">
								<span className="text-[var(--color-fg-4)]">
									{t("status", lang)}:
								</span>
								<Chip label={detail.run.status} />
								{detail.run.outcome && <Chip label={detail.run.outcome} />}
							</div>
							<div>
								<span className="text-[var(--color-fg-4)]">epoch: </span>
								<span className="font-mono text-[var(--color-fg-2)]">
									{detail.run.lease_epoch}
								</span>
							</div>
							<div>
								<span className="text-[var(--color-fg-4)]">
									v{detail.run.version}
								</span>
							</div>
							<div>
								<span className="text-[var(--color-fg-4)]">created: </span>
								<span className="text-[var(--color-fg-2)]">
									{fmtTime(detail.run.created_at, lang)}
								</span>
							</div>
							<div>
								<span className="text-[var(--color-fg-4)]">started: </span>
								<span className="text-[var(--color-fg-2)]">
									{fmtTime(detail.run.started_at, lang)}
								</span>
							</div>
							<div>
								<span className="text-[var(--color-fg-4)]">finished: </span>
								<span className="text-[var(--color-fg-2)]">
									{fmtTime(detail.run.finished_at, lang)}
								</span>
							</div>
							{detail.run.purpose && (
								<div>
									<span className="text-[var(--color-fg-4)]">purpose: </span>
									<span className="text-[var(--color-fg-2)]">
										{detail.run.purpose}
									</span>
								</div>
							)}
						</div>
					</Section>

					{/* Lease + recovery point */}
					<div className="grid grid-cols-1 md:grid-cols-2 gap-4">
						<Section
							icon={<KeyRound size={14} className={iconCls} />}
							title={t("rtLease", lang)}
						>
							{lease ? (
								<div className="space-y-1 text-[11px]" data-testid="rt-lease">
									<div className="flex items-center gap-2">
										<span className="text-[var(--color-fg-4)]">
											{t("rtWorker", lang)}:
										</span>
										<span className="font-mono text-[var(--color-fg-2)]">
											{lease.worker_id}
										</span>
										<Chip label={lease.status} />
									</div>
									<div>
										<span className="text-[var(--color-fg-4)]">epoch: </span>
										<span className="font-mono text-[var(--color-fg-2)]">
											{lease.epoch}
										</span>
									</div>
									<div>
										<span className="text-[var(--color-fg-4)]">
											{t("rtExpires", lang)}:{" "}
										</span>
										<span className="text-[var(--color-fg-2)]">
											{fmtTime(lease.expires_at, lang)}
										</span>
									</div>
								</div>
							) : (
								<div className="text-[11px] text-[var(--color-fg-4)]">
									{t("rtNoLease", lang)}
								</div>
							)}
						</Section>
						<Section
							icon={<Anchor size={14} className={iconCls} />}
							title={t("rtRecoveryPoint", lang)}
						>
							{recovery ? (
								<div data-testid="rt-recovery">
									<CheckpointRow c={recovery} lang={lang} />
								</div>
							) : (
								<div className="text-[11px] text-[var(--color-fg-4)]">
									{t("rtNoRecoveryPoint", lang)}
								</div>
							)}
						</Section>
					</div>

					{/* Branches */}
					<Section
						icon={<GitBranch size={14} className={iconCls} />}
						title={t("rtBranches", lang)}
						count={detail.branches.length}
					>
						{detail.branches.length === 0 ? (
							<Empty lang={lang} />
						) : (
							<div className="rounded-lg border border-[var(--color-line)] overflow-hidden">
								{detail.branches.map((b) => (
									<div
										key={b.id}
										className="border-t first:border-t-0 border-[var(--color-line)]/60 px-3 py-2"
									>
										<div className="flex items-center gap-2 flex-wrap">
											<span className="font-mono text-[10.5px] text-[var(--color-fg-2)]">
												{b.id.slice(0, 14)}
											</span>
											<Chip label={b.status} />
											{b.agent_id && (
												<span className="text-[10.5px] text-[var(--color-fg-3)]">
													{b.agent_id}
												</span>
											)}
											{b.lane_key && (
												<span className="px-1.5 py-0.5 rounded bg-[var(--color-purple-soft)] text-[var(--color-purple)] text-[10px]">
													{b.lane_key}
												</span>
											)}
											<span className="flex-1" />
											<span className="text-[10px] text-[var(--color-fg-4)]">
												{b.attempts.length} {t("rtAttempts", lang)} ·{" "}
												{b.envelopes.length} {t("rtEnvelopes", lang)}
											</span>
										</div>
										{b.attempts.length > 0 && (
											<div className="mt-1 flex flex-wrap gap-1">
												{b.attempts.map((a) => (
													<span
														key={a.id}
														className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-[var(--color-surface-2)] text-[10px] text-[var(--color-fg-3)]"
														title={`${fmtTime(a.started_at, lang)} → ${fmtTime(a.ended_at, lang)}`}
													>
														#{a.attempt_no}
														<Chip label={a.status} />
														{a.end_commit_sha && (
															<span className="font-mono">
																{a.end_commit_sha.slice(0, 7)}
															</span>
														)}
													</span>
												))}
											</div>
										)}
									</div>
								))}
							</div>
						)}
					</Section>

					{/* Checkpoints */}
					<Section
						icon={<Save size={14} className={iconCls} />}
						title={t("rtCheckpoints", lang)}
						count={checkpoints.length}
					>
						{checkpoints.length === 0 ? (
							<Empty lang={lang} />
						) : (
							<div
								data-testid="rt-checkpoints"
								className="rounded-lg border border-[var(--color-line)] overflow-hidden"
							>
								{checkpoints.map((c) => (
									<CheckpointRow key={c.id} c={c} lang={lang} />
								))}
							</div>
						)}
					</Section>

					{/* Waits + effects */}
					<Section
						icon={<Timer size={14} className={iconCls} />}
						title={t("rtWaits", lang)}
						count={waits.length}
					>
						<WaitsTable waits={waits} lang={lang} />
					</Section>
					<Section
						icon={<Zap size={14} className={iconCls} />}
						title={t("rtEffects", lang)}
						count={effects.length}
					>
						<EffectsTable effects={effects} lang={lang} />
					</Section>

					{/* Timeline */}
					<Section
						icon={<History size={14} className={iconCls} />}
						title={t("rtTimeline", lang)}
						count={events.length}
					>
						{events.length === 0 ? (
							<Empty lang={lang} />
						) : (
							<>
								<TimelineList events={events} />
								{hasMore && (
									<button
										type="button"
										data-testid="rt-load-more"
										onClick={() => void loadMore()}
										disabled={moreLoading}
										className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-[var(--color-line-strong)] text-[11.5px] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] disabled:opacity-50 transition press-down"
									>
										{moreLoading ? (
											<Loader2 size={12} className="animate-spin" />
										) : (
											<ChevronDown size={12} />
										)}
										{t("rtLoadMore", lang)}
									</button>
								)}
							</>
						)}
					</Section>
				</div>
			)}
		</div>
	);
}
