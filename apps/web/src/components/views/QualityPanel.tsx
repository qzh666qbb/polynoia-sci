/** QualityPanel — the agent capability dashboard (质量面板).
 *
 * Polynoia's thesis: the platform harness, not just the model, determines an
 * agent's delivered quality. This panel makes that measurable per CONTACT:
 *
 *   - composite score (0-100): benchmark 45% · tool reliability 25% ·
 *     process reliability 20% · activity 10% (neutral 0.6 where no evidence)
 *   - component bars per agent (turns, tool ok-rate, process ok-rate,
 *     benchmark average)
 *   - the benchmark matrix: case × model executions with scores, so weak
 *     models' progress under the harness is visible over time.
 *
 * Opened from the sidebar header (BarChart3) via store view="quality".
 */
import {
	ArrowLeft,
	BarChart3,
	BookOpen,
	ChevronDown,
	FlaskConical,
	Hammer,
	Loader2,
	Play,
	RefreshCw,
	ShieldAlert,
	ShieldCheck,
	Terminal,
	Trash2,
	X,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api } from "../../lib/api";
import { type Lang, t } from "../../lib/i18n";
import type {
	BenchmarkSuiteInfo,
	BenchmarkSuiteReport,
	WritingEvalRunResult,
	WritingEvalSetSummary,
} from "../../lib/types";
import { useStore } from "../../store";
import { ConfirmDialog } from "../ConfirmDialog";
import { SKELETON_KEYS, Skeleton } from "../Skeleton";

/** Card-grid skeleton shown while /api/quality is still aggregating. Mirrors the
 *  real agent-card layout (avatar + name lines + 4 metric bars) for zero shift. */
function QualityCardsSkeleton() {
	return (
		<div
			className="grid gap-3"
			style={{ gridTemplateColumns: "repeat(auto-fill, minmax(290px, 1fr))" }}
			aria-hidden="true"
		>
			{SKELETON_KEYS.slice(0, 4).map((k) => (
				<div
					key={k}
					className="rounded-xl border border-[var(--color-line)] bg-[var(--color-surface)] p-3.5 space-y-3"
				>
					<div className="flex items-center gap-2.5">
						<Skeleton w={32} h={32} radius="50%" />
						<div className="flex-1 space-y-1.5">
							<Skeleton w="60%" h={12} />
							<Skeleton w="40%" h={9} />
						</div>
						<Skeleton w={32} h={22} />
					</div>
					<div className="grid grid-cols-2 gap-x-4 gap-y-2.5">
						{SKELETON_KEYS.slice(0, 4).map((mk) => (
							<div key={`${k}-${mk}`} className="space-y-1.5">
								<Skeleton w="70%" h={9} />
								<Skeleton w="100%" h={6} radius={9999} />
							</div>
						))}
					</div>
				</div>
			))}
		</div>
	);
}

type QualityAgent = Awaited<ReturnType<typeof api.quality>>["agents"][number];
type BenchRun = Awaited<ReturnType<typeof api.benchmarkRuns>>["runs"][number];
type WritingQuality = Awaited<ReturnType<typeof api.writingQuality>>;
type WritingGroup = WritingQuality["groups"][number];

/** Honest caliber label for the alignment method (blueprint §7 red line: an
 *  uncalibrated lexical proxy must never look like a judged score). */
function methodLabel(methods: string[], lang: "zh" | "en"): string {
	if (!methods.length) return "—";
	return methods
		.map((m) =>
			m === "gold-label"
				? lang === "zh"
					? "给定金标签"
					: "given gold"
				: m === "llm-judge"
					? lang === "zh"
						? "LLM 评审"
						: "LLM judge"
					: m === "lexical-proxy"
						? t("lexicalProxyWarning", lang)
						: m,
		)
		.join(" / ");
}

function pct(v: number | null): string {
	return v != null ? `${Math.round(v * 100)}%` : "—";
}

function scoreColor(score: number): string {
	if (score >= 75) return "var(--color-green)";
	if (score >= 55) return "var(--color-amber, #d9a441)";
	return "var(--color-red)";
}

function Bar({ value, color }: { value: number; color: string }) {
	return (
		<div className="h-1.5 rounded-full bg-[var(--color-line)]/60 overflow-hidden">
			<div
				className="h-full rounded-full transition-all"
				style={{ width: `${Math.round(value * 100)}%`, background: color }}
			/>
		</div>
	);
}

function Metric({
	label,
	display,
	value,
	color,
}: { label: string; display: string; value: number | null; color?: string }) {
	const lang = useStore((s) => s.lang);
	return (
		<div className="space-y-1">
			<div className="flex items-baseline justify-between gap-2">
				<span className="text-[10px] text-[var(--color-fg-3)]">{label}</span>
				<span className="text-[11px] font-medium text-[var(--color-fg-2)] font-mono">
					{display}
				</span>
			</div>
			{value !== null ? (
				<Bar value={value} color={color ?? "var(--color-accent)"} />
			) : (
				<div
					className="h-1.5 rounded-full bg-[var(--color-line)]/30"
					title={t("noData", lang)}
				/>
			)}
		</div>
	);
}

const STATUS_LABEL: Record<string, string> = {
	running: "进行中",
	passed: "通过",
	failed: "未达标",
	error: "异常",
	timeout: "超时",
};

/** Writing-quality section (blueprint §7 / P1-D): the four writing metrics
 *  merged into the SAME panel, grouped by version / variant with the alignment
 *  method shown so an uncalibrated proxy is never mistaken for a judged score. */
function WritingSection({
	writing,
	state,
	lang,
	onReload,
}: {
	writing: WritingQuality | null;
	state: "loading" | "error" | "ready";
	lang: "zh" | "en";
	onReload: () => void;
}) {
	const overall = writing?.overall;
	return (
		<div>
			<div className="flex items-center gap-2 mb-2">
				<BookOpen size={14} className="text-[var(--color-fg-3)]" />
				<h3 className="text-[12.5px] font-semibold text-[var(--color-fg)]">
					{t("writingQuality", lang)}
				</h3>
				<span
					data-testid="writing-quality-devtool"
					className="inline-flex items-center gap-1 rounded border border-[var(--color-line)] bg-[var(--color-surface-2)] px-1.5 py-0.5 text-[9.5px] text-[var(--color-fg-3)]"
					title={t("devToolHint", lang)}
				>
					<Terminal size={9} />
					{t("devToolBadge", lang)}
				</span>
				<span className="text-[10.5px] text-[var(--color-fg-3)]">
					{t("writingQualityHint", lang)}
				</span>
			</div>
			{state === "loading" ? (
				<div className="rounded-lg border border-[var(--color-line)] overflow-hidden p-3 space-y-2">
					{SKELETON_KEYS.slice(0, 3).map((k) => (
						<Skeleton key={k} w="100%" h={14} />
					))}
				</div>
			) : state === "error" ? (
				<div className="px-3 py-2 text-[11.5px] rounded bg-[var(--color-red-soft)] text-[var(--color-red)] border border-[var(--color-red)]/30 flex items-center gap-3">
					<span className="flex-1">{t("loadFailed", lang)}</span>
					<button
						type="button"
						onClick={onReload}
						className="inline-flex items-center gap-1 px-2 py-1 rounded border border-[var(--color-red)]/40 hover:bg-[var(--color-red)]/10"
					>
						<RefreshCw size={11} />
						{t("retryButton", lang)}
					</button>
				</div>
			) : !writing || writing.total_runs === 0 ? (
				<div className="text-[11.5px] text-[var(--color-fg-3)] border border-dashed border-[var(--color-line)] rounded-lg px-4 py-5 whitespace-pre-line">
					{t("noWritingQualityHint", lang)}
				</div>
			) : (
				<div className="space-y-3">
					{/* overall roll-up */}
					{overall && (
						<div className="rounded-xl border border-[var(--color-line)] bg-[var(--color-surface)] p-3.5">
							<div className="flex items-baseline justify-between mb-2.5">
								<span className="text-[11px] text-[var(--color-fg-3)]">
									{t("writingComposite", lang)} · {overall.n_runs}{" "}
									{t("writingRunsCount", lang)}
								</span>
								<span
									className="text-[18px] font-bold leading-none"
									style={{
										color:
											overall.composite != null
												? scoreColor(overall.composite * 100)
												: "var(--color-fg-4)",
									}}
								>
									{pct(overall.composite)}
								</span>
							</div>
							<div className="grid grid-cols-2 gap-x-4 gap-y-2.5">
								<Metric
									label={t("citationTruthRate", lang)}
									display={pct(overall.metrics.citation_truth_rate)}
									value={overall.metrics.citation_truth_rate}
									color={
										overall.metrics.citation_truth_rate != null
											? scoreColor(overall.metrics.citation_truth_rate * 100)
											: undefined
									}
								/>
								<Metric
									label={t("claimEvidenceAlignment", lang)}
									display={pct(overall.metrics.claim_evidence_alignment)}
									value={overall.metrics.claim_evidence_alignment}
									color={
										overall.metrics.claim_evidence_alignment != null
											? scoreColor(overall.metrics.claim_evidence_alignment * 100)
											: undefined
									}
								/>
								<Metric
									label={t("consistencyPassRate", lang)}
									display={pct(overall.metrics.consistency_pass)}
									value={overall.metrics.consistency_pass}
									color={
										overall.metrics.consistency_pass != null
											? scoreColor(overall.metrics.consistency_pass * 100)
											: undefined
									}
								/>
								<Metric
									label={t("reviewConvergenceRounds", lang)}
									display={
										overall.avg_review_rounds != null
											? `${overall.avg_review_rounds}`
											: "—"
									}
									value={
										overall.avg_review_rounds != null
											? Math.max(0, 1 - overall.avg_review_rounds / 10)
											: null
									}
								/>
							</div>
						</div>
					)}
					{/* per version/variant groups */}
					<div className="rounded-lg border border-[var(--color-line)] overflow-hidden">
						<table className="w-full text-[11.5px]">
							<thead>
								<tr className="bg-[var(--color-surface-2)] text-[var(--color-fg-3)] text-left">
									<th className="px-3 py-1.5 font-medium">{t("evalSet", lang)}</th>
									<th className="px-3 py-1.5 font-medium">
										{t("versionVariant", lang)}
									</th>
									<th className="px-3 py-1.5 font-medium">
										{t("citationTruthRate", lang)}
									</th>
									<th className="px-3 py-1.5 font-medium">
										{t("claimEvidenceAlignment", lang)}
									</th>
									<th className="px-3 py-1.5 font-medium">
										{t("consistencyPassRate", lang)}
									</th>
									<th className="px-3 py-1.5 font-medium">
										{t("reviewConvergenceRounds", lang)}
									</th>
									<th className="px-3 py-1.5 font-medium">{t("score", lang)}</th>
								</tr>
							</thead>
							<tbody>
								{writing.groups.map((g: WritingGroup) => (
									<tr
										key={`${g.set_id}/${g.version}/${g.variant}`}
										className="border-t border-[var(--color-line)]/60 align-top"
									>
										<td className="px-3 py-1.5 text-[var(--color-fg)]">
											<div>{g.set_id}</div>
											<div className="text-[10px] text-[var(--color-fg-3)]">
												{g.discipline} · {g.n_passed}/{g.n_runs} {t("passed", lang)}
											</div>
										</td>
										<td className="px-3 py-1.5 font-mono text-[10.5px] text-[var(--color-fg-2)]">
											v{g.version} / {g.variant}
										</td>
										<td className="px-3 py-1.5 font-mono">
											{pct(g.metrics.citation_truth_rate)}
										</td>
										<td className="px-3 py-1.5">
											<div className="font-mono">
												{pct(g.metrics.claim_evidence_alignment)}
											</div>
											<div
												className="text-[9.5px] text-[var(--color-fg-3)]"
												title={t("alignmentMethod", lang)}
											>
												{methodLabel(g.alignment_methods, lang)}
											</div>
										</td>
										<td className="px-3 py-1.5 font-mono">
											{pct(g.metrics.consistency_pass)}
										</td>
										<td className="px-3 py-1.5 font-mono">
											{g.avg_review_rounds != null ? g.avg_review_rounds : "—"}
										</td>
										<td
											className="px-3 py-1.5 font-mono font-medium"
											style={{
												color:
													g.composite != null
														? scoreColor(g.composite * 100)
														: "var(--color-fg-4)",
											}}
										>
											{pct(g.composite)}
										</td>
									</tr>
								))}
							</tbody>
						</table>
					</div>
				</div>
			)}
		</div>
	);
}

const SUITE_LABEL: Record<string, Parameters<typeof t>[0]> = {
	gatemem: "suiteGatemem",
	govbench: "suiteGovbench",
	recovery: "suiteRecovery",
	jarvisbench: "suiteJarvisbench",
	perf: "suitePerf",
};

function fmtMetric(v: number): string {
	return Number.isInteger(v) ? String(v) : v.toFixed(3);
}

function errText(e: unknown): string {
	return e instanceof Error ? e.message : String(e);
}

/** Waiting-phase per-suite progress. The harness runs synchronously on a
 *  scratch DB with no progress feed, so the advancing highlight is indicative
 *  (labelled as such) — met/unmet verdicts only come from the real report. */
function SuitesWait({
	lang,
	targets,
}: {
	lang: Lang;
	targets: BenchmarkSuiteInfo[];
}) {
	const [active, setActive] = useState(0);
	const [elapsed, setElapsed] = useState(0);
	useEffect(() => {
		const t0 = Date.now();
		const adv = setInterval(
			() => setActive((a) => Math.min(a + 1, targets.length - 1)),
			2400,
		);
		const clock = setInterval(
			() => setElapsed(Math.floor((Date.now() - t0) / 1000)),
			1000,
		);
		return () => {
			clearInterval(adv);
			clearInterval(clock);
		};
	}, [targets.length]);

	return (
		<div
			data-testid="suites-running"
			className="is-checking rounded-xl border border-[var(--color-accent)]/30 bg-[var(--color-surface)] p-3.5 space-y-2.5 anim-fade-up"
		>
			<div className="flex items-center gap-2 flex-wrap">
				<Loader2 size={13} className="animate-spin text-[var(--color-accent)]" />
				<span className="text-[11.5px] font-medium text-[var(--color-accent)]">
					{t("suitesRunning", lang)}
				</span>
				<span className="font-mono text-[10.5px] text-[var(--color-fg-3)]">
					{elapsed}s
				</span>
				<span className="flex-1" />
				<span className="text-[10px] text-[var(--color-fg-4)]">
					{t("suitesPipelineHint", lang)}
				</span>
			</div>
			<div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2">
				{targets.map((s, i) => {
					const st = i < active ? "past" : i === active ? "now" : "next";
					return (
						<div
							key={s.suite}
							className={`rounded-lg border px-2.5 py-2 transition-colors duration-300 ${
								st === "now"
									? "border-[var(--color-accent)] bg-[var(--color-accent-soft)]/50"
									: "border-[var(--color-line)]"
							}`}
						>
							<div className="flex items-center gap-1.5">
								{st === "now" ? (
									<Loader2
										size={11}
										className="animate-spin text-[var(--color-accent)] flex-shrink-0"
									/>
								) : (
									<span
										className="w-1.5 h-1.5 rounded-full flex-shrink-0"
										style={{
											background:
												st === "past"
													? "var(--color-fg-4)"
													: "var(--color-line-strong)",
										}}
									/>
								)}
								<span
									className={`text-[11.5px] font-medium truncate ${
										st === "next"
											? "text-[var(--color-fg-4)]"
											: "text-[var(--color-fg-2)]"
									}`}
								>
									{SUITE_LABEL[s.suite] ? t(SUITE_LABEL[s.suite], lang) : s.suite}
								</span>
								<span className="flex-1" />
								{st !== "past" && (
									<span
										className="text-[9.5px] flex-shrink-0"
										style={{
											color:
												st === "now"
													? "var(--color-accent)"
													: "var(--color-fg-4)",
										}}
									>
										{st === "now"
											? t("suitesStageRunning", lang)
											: t("suitesQueued", lang)}
									</span>
								)}
							</div>
							<div className="mt-0.5 font-mono text-[9.5px] text-[var(--color-fg-4)] truncate">
								{s.metric_impl_version}
							</div>
						</div>
					);
				})}
			</div>
			<div className="h-1 rounded-full bg-[var(--color-line)]/60 overflow-hidden">
				<div className="anim-indeterminate h-full w-2/5 rounded-full bg-[var(--color-accent)]/70" />
			</div>
		</div>
	);
}

const fieldCls =
	"w-full px-2.5 py-1.5 rounded-lg border border-[var(--color-line-strong)] bg-[var(--color-bg)] text-[12px] text-[var(--color-fg)] placeholder:text-[var(--color-fg-4)] outline-none focus:border-[var(--color-accent)] transition-colors";

/** Writing-eval trigger (blueprint P1-D): the read-back groups above existed,
 *  but nothing in the product could START an evaluation. This closes that loop:
 *  pick a set → run (synchronous) → results merge into the groups above. */
function WritingEvalSection({
	lang,
	onRan,
}: { lang: Lang; onRan: () => void }) {
	const activeWorkspaceId = useStore((s) => s.activeWorkspaceId);
	const [sets, setSets] = useState<WritingEvalSetSummary[] | null>(null);
	const [state, setState] = useState<"loading" | "error" | "ready">("loading");
	const [selected, setSelected] = useState<string>("");
	const [running, setRunning] = useState(false);
	const [runErr, setRunErr] = useState<string | null>(null);
	const [lastResult, setLastResult] = useState<WritingEvalRunResult | null>(null);
	const [buildOpen, setBuildOpen] = useState(false);
	const [buildBusy, setBuildBusy] = useState(false);
	const [buildErr, setBuildErr] = useState<string | null>(null);
	const [buildForm, setBuildForm] = useState({
		set_id: "",
		version: "v1",
		sample: 12,
		negative_controls: true,
		discipline: "mixed" as "stem" | "humanities" | "mixed",
	});
	const [deleteTarget, setDeleteTarget] = useState<WritingEvalSetSummary | null>(null);

	const loadSets = useCallback(async () => {
		setState("loading");
		try {
			const r = await api.writingEvalSets();
			setSets(r.sets);
			setSelected((cur) => cur || r.sets[0]?.set_id || "");
			setState("ready");
		} catch {
			setState("error");
		}
	}, []);
	useEffect(() => {
		void loadSets();
	}, [loadSets]);

	const onRun = async () => {
		if (!selected || running) return;
		setRunning(true);
		setRunErr(null);
		try {
			const r = await api.runWritingEval({
				set_id: selected,
				workspace_id: activeWorkspaceId,
			});
			setLastResult(r);
			onRan();
		} catch (e) {
			setRunErr(errText(e));
		} finally {
			setRunning(false);
		}
	};

	const onBuild = async () => {
		if (!buildForm.set_id.trim() || buildBusy) return;
		setBuildBusy(true);
		setBuildErr(null);
		try {
			await api.buildWritingEvalSet({
				set_id: buildForm.set_id.trim(),
				version: buildForm.version.trim() || "v1",
				workspace_id: activeWorkspaceId,
				sample: buildForm.sample,
				negative_controls: buildForm.negative_controls,
				discipline: buildForm.discipline,
			});
			setBuildOpen(false);
			await loadSets();
			setSelected(buildForm.set_id.trim());
		} catch (e) {
			setBuildErr(errText(e));
		} finally {
			setBuildBusy(false);
		}
	};

	const onDeleteSet = async () => {
		const target = deleteTarget;
		if (!target) return;
		setDeleteTarget(null);
		try {
			await api.deleteWritingEvalSet(target.set_id);
			if (selected === target.set_id) setSelected("");
			await loadSets();
		} catch (e) {
			setRunErr(errText(e));
		}
	};

	return (
		<div>
			<div className="flex items-center gap-2 mb-2">
				<Play size={14} className="text-[var(--color-fg-3)]" />
				<h3 className="text-[12.5px] font-semibold text-[var(--color-fg)]">
					{t("evalSection", lang)}
				</h3>
				<span className="text-[10.5px] text-[var(--color-fg-3)]">
					{t("evalSectionHint", lang)}
				</span>
			</div>

			{state === "loading" ? (
				<div className="rounded-lg border border-[var(--color-line)] p-3 space-y-2">
					{SKELETON_KEYS.slice(0, 2).map((k) => (
						<Skeleton key={k} w="100%" h={14} />
					))}
				</div>
			) : state === "error" ? (
				<div className="px-3 py-2 text-[11.5px] rounded bg-[var(--color-red-soft)] text-[var(--color-red)] border border-[var(--color-red)]/30 flex items-center gap-3">
					<span className="flex-1">{t("loadFailed", lang)}</span>
					<button
						type="button"
						onClick={() => void loadSets()}
						className="inline-flex items-center gap-1 px-2 py-1 rounded border border-[var(--color-red)]/40 hover:bg-[var(--color-red)]/10"
					>
						<RefreshCw size={11} />
						{t("retryButton", lang)}
					</button>
				</div>
			) : (
				<div className="space-y-2.5">
					<div className="flex items-center gap-2 flex-wrap">
						<select
							data-testid="eval-set-select"
							value={selected}
							onChange={(e) => setSelected(e.target.value)}
							disabled={running || !sets?.length}
							className={`${fieldCls} w-auto min-w-[220px] cursor-pointer`}
						>
							{!sets?.length && <option value="">{t("evalNoSets", lang)}</option>}
							{sets?.map((s) => (
								<option key={`${s.set_id}/${s.version}/${s.variant}`} value={s.set_id}>
									{s.set_id} · {s.version}/{s.variant} · {s.n_cases} {t("evalCases", lang)}
								</option>
							))}
						</select>
						<button
							type="button"
							data-testid="eval-run"
							onClick={() => void onRun()}
							disabled={running || !selected}
							className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] bg-[var(--color-accent)] text-white hover:bg-[var(--color-accent-dim)] disabled:opacity-50 transition-colors press-down"
						>
							{running ? <Loader2 size={13} className="animate-spin" /> : <Play size={13} />}
							{t("evalRun", lang)}
						</button>
						<button
							type="button"
							data-testid="eval-build-open"
							onClick={() => {
								setBuildErr(null);
								setBuildOpen(true);
							}}
							disabled={running}
							className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] border border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] disabled:opacity-50 transition-colors"
						>
							<Hammer size={13} />
							{t("evalBuild", lang)}
						</button>
					</div>

					{running && (
						<div
							data-testid="eval-running"
							className="px-3 py-2 rounded-lg border border-[var(--color-accent)]/30 bg-[var(--color-accent-soft)] text-[11.5px] text-[var(--color-accent)] flex items-center gap-2"
						>
							<Loader2 size={13} className="animate-spin flex-shrink-0" />
							{t("evalRunning", lang)}
						</div>
					)}
					{runErr && (
						<div className="px-3 py-2 rounded-lg border border-[var(--color-red)]/30 bg-[var(--color-red-soft)] text-[11.5px] text-[var(--color-red)]">
							{t("evalRunFailed", lang)} · {runErr}
						</div>
					)}

					{lastResult && (
						<div
							data-testid="eval-last-result"
							className="rounded-xl border border-[var(--color-line)] bg-[var(--color-surface)] p-3.5 anim-fade-up"
						>
							<div className="flex items-baseline justify-between mb-2">
								<span className="text-[11px] text-[var(--color-fg-3)]">
									{t("evalLastResult", lang)} · {lastResult.set_id} ·{" "}
									{lastResult.n_passed}/{lastResult.n_cases} {t("evalPassedOf", lang)}
								</span>
								<span
									className="text-[18px] font-bold leading-none"
									style={{
										color:
											lastResult.composite != null
												? scoreColor(lastResult.composite * 100)
												: "var(--color-fg-4)",
									}}
								>
									{pct(lastResult.composite)}
								</span>
							</div>
							<div className="grid grid-cols-3 gap-x-4">
								<Metric
									label={t("citationTruthRate", lang)}
									display={pct(lastResult.metrics.citation_truth_rate)}
									value={lastResult.metrics.citation_truth_rate}
								/>
								<Metric
									label={t("claimEvidenceAlignment", lang)}
									display={pct(lastResult.metrics.claim_evidence_alignment)}
									value={lastResult.metrics.claim_evidence_alignment}
								/>
								<Metric
									label={t("consistencyPassRate", lang)}
									display={pct(lastResult.metrics.consistency_pass)}
									value={lastResult.metrics.consistency_pass}
								/>
							</div>
							<div className="mt-2 text-[10px] text-[var(--color-fg-4)]">
								{t("alignmentMethod", lang)}: {methodLabel(lastResult.alignment_methods, lang)}
							</div>
						</div>
					)}

					{/* set inventory */}
					{sets && sets.length > 0 && (
						<div className="rounded-lg border border-[var(--color-line)] overflow-hidden">
							{sets.map((s) => (
								<div
									key={`${s.set_id}/${s.version}/${s.variant}`}
									className={`flex items-center gap-2 px-3 py-1.5 text-[11.5px] border-t first:border-t-0 border-[var(--color-line)]/60 ${
										selected === s.set_id ? "bg-[var(--color-accent-soft)]/30" : ""
									}`}
								>
									<button
										type="button"
										onClick={() => setSelected(s.set_id)}
										className="min-w-0 flex-1 text-left truncate text-[var(--color-fg)] hover:text-[var(--color-accent)]"
									>
										<span className="font-mono">{s.set_id}</span>
										<span className="text-[var(--color-fg-3)]">
											{" "}· {s.version}/{s.variant} · {s.discipline} · {s.n_cases} {t("evalCases", lang)}
										</span>
									</button>
									{s.source === "bundled" && (
										<span className="px-1.5 py-0.5 rounded bg-[var(--color-surface-2)] text-[9.5px] text-[var(--color-fg-3)] flex-shrink-0">
											{t("evalBundled", lang)}
										</span>
									)}
									{s.source === "disk" && (
										<button
											type="button"
											onClick={() => setDeleteTarget(s)}
											aria-label={t("evalDeleteSetConfirm", lang)}
											className="p-1 rounded text-[var(--color-fg-4)] hover:bg-[var(--color-red-soft)] hover:text-[var(--color-red)] flex-shrink-0"
										>
											<Trash2 size={12} />
										</button>
									)}
								</div>
							))}
						</div>
					)}
				</div>
			)}

			{/* build modal */}
			{buildOpen && (
				<div
					className="fixed inset-0 z-50 bg-black/40 anim-backdrop-in flex items-center justify-center p-4"
					onClick={() => setBuildOpen(false)}
					onKeyDown={(e) => {
						if (e.key === "Escape") setBuildOpen(false);
					}}
					role="dialog"
					aria-modal="true"
				>
					<div
						className="modal-card anim-modal-in w-full max-w-[440px] flex flex-col"
						onClick={(e) => e.stopPropagation()}
						onKeyDown={(e) => e.stopPropagation()}
					>
						<div className="flex items-center gap-2.5 px-5 py-4 border-b border-[var(--color-line)]">
							<Hammer size={15} className="text-[var(--color-accent)]" />
							<span className="font-display text-[18px] font-medium tracking-wide text-[var(--color-fg)] flex-1">
								{t("evalBuildTitle", lang)}
							</span>
							<button
								type="button"
								onClick={() => setBuildOpen(false)}
								aria-label={t("cancel", lang)}
								className="p-1 rounded hover:bg-[var(--color-surface-2)] text-[var(--color-fg-2)]"
							>
								<X size={15} />
							</button>
						</div>
						<div className="px-5 py-4 space-y-3">
							<p className="text-[11.5px] text-[var(--color-fg-3)] leading-relaxed">
								{t("evalBuildHint", lang)}
							</p>
							<div className="space-y-1">
								<span className="text-[11px] font-medium text-[var(--color-fg-3)]">
									{t("evalBuildSetId", lang)}
								</span>
								<input
									data-testid="eval-build-id"
									value={buildForm.set_id}
									onChange={(e) => setBuildForm((f) => ({ ...f, set_id: e.target.value }))}
									className={fieldCls}
									placeholder="my-lab-eval"
								/>
							</div>
							<div className="grid grid-cols-2 gap-3">
								<div className="space-y-1">
									<span className="text-[11px] font-medium text-[var(--color-fg-3)]">
										{t("evalBuildVersion", lang)}
									</span>
									<input
										value={buildForm.version}
										onChange={(e) => setBuildForm((f) => ({ ...f, version: e.target.value }))}
										className={fieldCls}
									/>
								</div>
								<div className="space-y-1">
									<span className="text-[11px] font-medium text-[var(--color-fg-3)]">
										{t("evalBuildSample", lang)}
									</span>
									<input
										type="number"
										min={1}
										max={200}
										value={buildForm.sample}
										onChange={(e) =>
											setBuildForm((f) => ({
												...f,
												sample: Math.max(1, Math.min(200, Number(e.target.value) || 1)),
											}))
										}
										className={fieldCls}
									/>
								</div>
							</div>
							<label className="flex items-center gap-2 text-[12px] text-[var(--color-fg-2)] cursor-pointer">
								<input
									type="checkbox"
									checked={buildForm.negative_controls}
									onChange={(e) =>
										setBuildForm((f) => ({ ...f, negative_controls: e.target.checked }))
									}
									className="accent-[var(--color-accent)]"
								/>
								{t("evalBuildNeg", lang)}
							</label>
							{buildErr && (
								<div className="px-3 py-2 rounded-lg border border-[var(--color-red)]/30 bg-[var(--color-red-soft)] text-[12px] text-[var(--color-red)]">
									{t("evalBuildFailed", lang)} · {buildErr}
								</div>
							)}
						</div>
						<div className="px-5 py-4 border-t border-[var(--color-line)] flex items-center justify-end gap-3">
							<button
								type="button"
								onClick={() => setBuildOpen(false)}
								className="text-[13px] text-[var(--color-fg-3)] hover:text-[var(--color-fg)] hover:underline transition"
							>
								{t("cancel", lang)}
							</button>
							<button
								type="button"
								data-testid="eval-build-submit"
								onClick={() => void onBuild()}
								disabled={buildBusy || !buildForm.set_id.trim()}
								className="btn-primary inline-flex items-center gap-1.5 disabled:opacity-50"
							>
								{buildBusy && <Loader2 size={13} className="animate-spin" />}
								{t("evalBuild", lang)}
							</button>
						</div>
					</div>
				</div>
			)}

			{deleteTarget && (
				<ConfirmDialog
					title={t("evalDeleteSetConfirm", lang)}
					body={deleteTarget.set_id}
					confirmLabel={t("delete", lang)}
					cancelLabel={t("cancel", lang)}
					danger
					onConfirm={() => void onDeleteSet()}
					onCancel={() => setDeleteTarget(null)}
				/>
			)}
		</div>
	);
}

/** U8 benchmark suites: offline harness reports on an isolated scratch DB.
 *  Distinct from the live per-case run records above — the UI says so. */
function SuitesSection({ lang }: { lang: Lang }) {
	const [suites, setSuites] = useState<BenchmarkSuiteInfo[] | null>(null);
	const [state, setState] = useState<"loading" | "error" | "ready">("loading");
	const [selected, setSelected] = useState<Set<string>>(new Set());
	const [running, setRunning] = useState(false);
	const [runErr, setRunErr] = useState<string | null>(null);
	const [report, setReport] = useState<BenchmarkSuiteReport | null>(null);
	const [expanded, setExpanded] = useState<string | null>(null);
	const [targets, setTargets] = useState<BenchmarkSuiteInfo[]>([]);

	const loadSuites = useCallback(async () => {
		setState("loading");
		try {
			const r = await api.benchmarkSuites();
			setSuites(r.suites);
			setState("ready");
		} catch {
			setState("error");
		}
	}, []);
	useEffect(() => {
		void loadSuites();
	}, [loadSuites]);

	const toggle = (id: string) =>
		setSelected((prev) => {
			const next = new Set(prev);
			if (next.has(id)) next.delete(id);
			else next.add(id);
			return next;
		});

	const onRun = async (all: boolean) => {
		if (running) return;
		const list = suites ?? [];
		setTargets(
			all || selected.size === 0
				? list
				: list.filter((s) => selected.has(s.suite)),
		);
		setRunning(true);
		setRunErr(null);
		try {
			const r = await api.runBenchmarkSuites(
				all || selected.size === 0 ? null : [...selected],
			);
			setReport(r);
		} catch (e) {
			setRunErr(errText(e));
		} finally {
			setRunning(false);
		}
	};

	const thresholdsOf = (suite: string): Record<string, number> =>
		suites?.find((s) => s.suite === suite)?.thresholds ?? {};

	return (
		<div>
			<div className="flex items-center gap-2 mb-2">
				<ShieldCheck size={14} className="text-[var(--color-fg-3)]" />
				<h3 className="text-[12.5px] font-semibold text-[var(--color-fg)]">
					{t("suitesSection", lang)}
				</h3>
				<span className="text-[10.5px] text-[var(--color-fg-3)]">
					{t("suitesSectionHint", lang)}
				</span>
			</div>

			{state === "loading" ? (
				<div className="rounded-lg border border-[var(--color-line)] p-3 space-y-2">
					{SKELETON_KEYS.slice(0, 2).map((k) => (
						<Skeleton key={k} w="100%" h={14} />
					))}
				</div>
			) : state === "error" ? (
				<div className="px-3 py-2 text-[11.5px] rounded bg-[var(--color-red-soft)] text-[var(--color-red)] border border-[var(--color-red)]/30 flex items-center gap-3">
					<span className="flex-1">{t("loadFailed", lang)}</span>
					<button
						type="button"
						onClick={() => void loadSuites()}
						className="inline-flex items-center gap-1 px-2 py-1 rounded border border-[var(--color-red)]/40 hover:bg-[var(--color-red)]/10"
					>
						<RefreshCw size={11} />
						{t("retryButton", lang)}
					</button>
				</div>
			) : (
				<div className="space-y-2.5">
					<div className="flex items-center gap-2 flex-wrap">
						{suites?.map((s) => (
							<label
								key={s.suite}
								className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border text-[11.5px] cursor-pointer transition-colors ${
									selected.has(s.suite)
										? "border-[var(--color-accent)] bg-[var(--color-accent-soft)]/40 text-[var(--color-accent)]"
										: "border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)]"
								}`}
								title={s.metric_impl_version}
							>
								<input
									type="checkbox"
									checked={selected.has(s.suite)}
									onChange={() => toggle(s.suite)}
									className="accent-[var(--color-accent)]"
								/>
								{SUITE_LABEL[s.suite] ? t(SUITE_LABEL[s.suite], lang) : s.suite}
								{s.suite === "perf" && (
									<span className="text-[9px] text-[var(--color-fg-4)]">
										({t("suitesPerfNote", lang)})
									</span>
								)}
							</label>
						))}
						<span className="text-[10.5px] text-[var(--color-fg-4)]">
							{selected.size === 0 ? t("suitesSelectAll", lang) : `${selected.size} selected`}
						</span>
						<div className="flex-1" />
						<button
							type="button"
							data-testid="suites-run-selected"
							onClick={() => void onRun(false)}
							disabled={running || selected.size === 0}
							className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] border border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] disabled:opacity-50 transition-colors"
						>
							{t("suitesRun", lang)}
						</button>
						<button
							type="button"
							data-testid="suites-run-all"
							onClick={() => void onRun(true)}
							disabled={running}
							className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] bg-[var(--color-accent)] text-white hover:bg-[var(--color-accent-dim)] disabled:opacity-50 transition-colors press-down"
						>
							{running ? <Loader2 size={13} className="animate-spin" /> : <Play size={13} />}
							{t("suitesRunAll", lang)}
						</button>
					</div>

					{running && <SuitesWait lang={lang} targets={targets} />}
					{runErr && (
						<div className="px-3 py-2 rounded-lg border border-[var(--color-red)]/30 bg-[var(--color-red-soft)] text-[11.5px] text-[var(--color-red)]">
							{t("suitesRunFailed", lang)} · {runErr}
						</div>
					)}

					{!report && !running && (
						<div className="text-[11.5px] text-[var(--color-fg-3)] border border-dashed border-[var(--color-line)] rounded-lg px-4 py-5">
							{t("suitesEmpty", lang)}
						</div>
					)}

					{report && (
						<div
							data-testid="suites-report"
							key={report.generated_at}
							className="space-y-2.5 anim-fade-up"
						>
							<div
								className={`rounded-xl border p-3.5 flex items-center gap-3 ${
									report.gates_met
										? "border-[var(--color-green)]/40 bg-[var(--color-green-soft)]"
										: "border-[var(--color-red)]/40 bg-[var(--color-red-soft)]"
								}`}
							>
								{report.gates_met ? (
									<ShieldCheck size={20} className="text-[var(--color-green)] flex-shrink-0" />
								) : (
									<ShieldAlert size={20} className="text-[var(--color-red)] flex-shrink-0" />
								)}
								<div className="min-w-0 flex-1">
									<div
										className="text-[13px] font-semibold"
										style={{
											color: report.gates_met ? "var(--color-green)" : "var(--color-red)",
										}}
									>
										{report.gates_met ? t("suitesGatesMet", lang) : t("suitesGatesFailed", lang)}
									</div>
									<div className="text-[10.5px] text-[var(--color-fg-3)]">
										{t("suitesGeneratedAt", lang)}:{" "}
										{new Date(report.generated_at).toLocaleString(lang === "zh" ? "zh-CN" : "en-US")}
										{" · "}
										{report.honest_boundary}
									</div>
								</div>
							</div>

							{report.suites.map((entry, si) => {
								const thresholds = thresholdsOf(entry.suite);
								const isOpen = expanded === entry.suite;
								return (
									<div
										key={entry.suite}
										className="anim-stagger rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] overflow-hidden"
										style={{ animationDelay: `${120 + si * 130}ms` }}
									>
										<button
											type="button"
											onClick={() => setExpanded(isOpen ? null : entry.suite)}
											className="w-full flex items-center gap-2 px-3 py-2 text-left hover:bg-[var(--color-surface-2)] transition-colors"
										>
											<ChevronDown
												size={13}
												className={`text-[var(--color-fg-4)] transition-transform ${isOpen ? "" : "-rotate-90"}`}
											/>
											<span className="text-[12px] font-medium text-[var(--color-fg)]">
												{SUITE_LABEL[entry.suite] ? t(SUITE_LABEL[entry.suite], lang) : entry.suite}
											</span>
											<span className="text-[10.5px] text-[var(--color-fg-3)]">
												{entry.cases} {t("suitesCases", lang)} · {entry.metric_impl_version}
											</span>
											<span className="flex-1" />
											<span
												className="px-1.5 py-0.5 rounded text-[10px] font-medium"
												style={{
													color: entry.all_met ? "var(--color-green)" : "var(--color-red)",
													background: entry.all_met ? "var(--color-green-soft)" : "var(--color-red-soft)",
												}}
											>
												{entry.all_met ? t("metLabel", lang) : t("unmetLabel", lang)}
											</span>
										</button>
										{isOpen && (
											<table className="w-full text-[11px] border-t border-[var(--color-line)]/60">
												<thead>
													<tr className="bg-[var(--color-surface-2)] text-[var(--color-fg-3)] text-left">
														<th className="px-3 py-1.5 font-medium">{t("suitesMetrics", lang)}</th>
														<th className="px-3 py-1.5 font-medium">{t("score", lang)}</th>
														<th className="px-3 py-1.5 font-medium">{t("suitesThresholds", lang)}</th>
														<th className="px-3 py-1.5 font-medium">{t("status", lang)}</th>
													</tr>
												</thead>
												<tbody>
													{Object.entries(entry.metrics).map(([key, value]) => {
														const met = entry.thresholds_met[key];
														return (
															<tr key={key} className="border-t border-[var(--color-line)]/40">
																<td className="px-3 py-1.5 font-mono text-[10.5px] text-[var(--color-fg-2)]">{key}</td>
																<td className="px-3 py-1.5 font-mono">{fmtMetric(value)}</td>
																<td className="px-3 py-1.5 font-mono text-[var(--color-fg-3)]">
																	{thresholds[key] != null ? fmtMetric(thresholds[key]) : "—"}
																</td>
																<td className="px-3 py-1.5">
																	{met === undefined ? (
																		<span className="text-[var(--color-fg-4)]">—</span>
																	) : (
																		<span
																			className="px-1.5 py-0.5 rounded text-[10px]"
																			style={{
																				color: met ? "var(--color-green)" : "var(--color-red)",
																				background: met ? "var(--color-green-soft)" : "var(--color-red-soft)",
																			}}
																		>
																			{met ? t("metLabel", lang) : t("unmetLabel", lang)}
																		</span>
																	)}
																</td>
															</tr>
														);
													})}
												</tbody>
											</table>
										)}
									</div>
								);
							})}
						</div>
					)}
				</div>
			)}
		</div>
	);
}

export function QualityPanel() {
	const setView = useStore((s) => s.setView);
	const agents = useStore((s) => s.agents);
	const lang = useStore((s) => s.lang);
	const [quality, setQuality] = useState<QualityAgent[] | null>(null);
	const [runs, setRuns] = useState<BenchRun[] | null>(null);
	// Two INDEPENDENT loaders. Previously a single Promise.all gated both sections
	// on the slowest call, and `catch → []` disguised a timeout/failure as
	// "no contacts". Now the fast benchmark table renders immediately, and a
	// failed quality fetch shows a retryable error state — not a fake empty one.
	const [qState, setQState] = useState<"loading" | "error" | "ready">(
		"loading",
	);
	const [qErr, setQErr] = useState("");
	const [rState, setRState] = useState<"loading" | "error" | "ready">(
		"loading",
	);
	// Writing-quality section (blueprint §7 / P1-D) — its own loader so a slow
	// or failed writing fetch never gates the agent cards / benchmark table.
	const [writing, setWriting] = useState<WritingQuality | null>(null);
	const [wState, setWState] = useState<"loading" | "error" | "ready">(
		"loading",
	);

	const loadQuality = useCallback(async () => {
		setQState("loading");
		setQErr("");
		try {
			const q = await api.quality();
			setQuality(q.agents);
			setQState("ready");
		} catch (e) {
			setQErr(e instanceof Error ? e.message : String(e));
			setQState("error");
		}
	}, []);
	const loadRuns = useCallback(async () => {
		setRState("loading");
		try {
			const b = await api.benchmarkRuns();
			setRuns(b.runs);
			setRState("ready");
		} catch {
			setRState("error");
		}
	}, []);
	const loadWriting = useCallback(async () => {
		setWState("loading");
		try {
			const w = await api.writingQuality();
			setWriting(w);
			setWState("ready");
		} catch {
			setWState("error");
		}
	}, []);
	const load = useCallback(() => {
		void loadQuality();
		void loadRuns();
		void loadWriting();
	}, [loadQuality, loadRuns, loadWriting]);
	const loading =
		qState === "loading" || rState === "loading" || wState === "loading";
	useEffect(() => {
		load();
	}, [load]);

	const agentOf = (id: string) => agents.find((a) => a.id === id);

	return (
		<div className="flex-1 min-w-0 h-full flex flex-col bg-[var(--color-bg)]">
			<div className="flex items-center gap-2 px-4 py-3 border-b border-[var(--color-line)] bg-[var(--color-surface)]/70 backdrop-blur">
				<button
					type="button"
					onClick={() => setView("chat")}
					className="p-1.5 rounded hover:bg-[var(--color-line)]/50 text-[var(--color-fg-2)]"
					aria-label={t("back", lang)}
				>
					<ArrowLeft size={16} />
				</button>
				<BarChart3 size={16} className="text-[var(--color-accent)]" />
				<h2 className="text-[14px] font-semibold text-[var(--color-fg)]">
					{t("agentQualityPanel", lang)}
				</h2>
				<span className="text-[11px] text-[var(--color-fg-3)]">
					{t("compositeScoreFormula", lang)}
				</span>
				<span className="flex-1" />
				<button
					type="button"
					onClick={() => void load()}
					disabled={loading}
					className="inline-flex items-center gap-1 px-2 py-1 rounded text-[11px] text-[var(--color-fg-3)] hover:text-[var(--color-fg)] hover:bg-[var(--color-line)]/50"
				>
					<RefreshCw size={12} className={loading ? "animate-spin" : ""} />
					{t("refresh", lang)}
				</button>
			</div>

			<div className="flex-1 overflow-y-auto p-4 space-y-6">
				{/* ── per-agent cards ── */}
				{qState === "loading" ? (
					<QualityCardsSkeleton />
				) : qState === "error" ? (
					<div className="px-3 py-2 text-[11.5px] rounded bg-[var(--color-red-soft)] text-[var(--color-red)] border border-[var(--color-red)]/30 flex items-center gap-3">
						<span className="flex-1">
							{t("loadFailed", lang)}
							{qErr}
						</span>
						<button
							type="button"
							onClick={() => void loadQuality()}
							className="inline-flex items-center gap-1 px-2 py-1 rounded border border-[var(--color-red)]/40 hover:bg-[var(--color-red)]/10"
						>
							<RefreshCw size={11} />
							{t("retryButton", lang)}
						</button>
					</div>
				) : !quality || quality.length === 0 ? (
					<div className="text-[12px] text-[var(--color-fg-3)]">
						{t("noContacts", lang)}
					</div>
				) : (
					<div
						className="grid gap-3"
						style={{
							gridTemplateColumns: "repeat(auto-fill, minmax(290px, 1fr))",
						}}
					>
						{quality.map((q) => {
							const ag = agentOf(q.agent_id);
							return (
								<div
									key={q.agent_id}
									className="rounded-xl border border-[var(--color-line)] bg-[var(--color-surface)] p-3.5 space-y-3"
								>
									<div className="flex items-center gap-2.5">
										<span
											className="w-8 h-8 rounded-full grid place-items-center text-[12px] font-bold text-white flex-shrink-0"
											style={{ background: ag?.color ?? "var(--color-fg-4)" }}
										>
											{ag ? (ag.initials || ag.name)[0] : "?"}
										</span>
										<div className="min-w-0 flex-1">
											<div className="text-[13px] font-medium text-[var(--color-fg)] truncate">
												{q.name}
											</div>
											<div className="text-[10px] text-[var(--color-fg-3)] truncate font-mono">
												{ag?.setup?.model ?? ag?.provider ?? ""}
											</div>
										</div>
										<div className="text-right flex-shrink-0">
											<div
												className="text-[20px] font-bold leading-none"
												style={{ color: scoreColor(q.score) }}
											>
												{q.score}
											</div>
											<div className="text-[9px] text-[var(--color-fg-3)]">
												{t("compositeScore", lang)}
											</div>
										</div>
									</div>
									<div className="grid grid-cols-2 gap-x-4 gap-y-2.5">
										<Metric
											label={t("benchmarkAvg", lang)}
											display={
												q.benchmark_avg != null
													? `${Math.round(q.benchmark_avg * 100)}% · ${q.benchmark_runs} 次`
													: t("notRun", lang)
											}
											value={q.benchmark_avg ?? null}
											color={
												q.benchmark_avg != null
													? scoreColor(q.benchmark_avg * 100)
													: undefined
											}
										/>
										<Metric
											label={t("toolReliability", lang)}
											display={
												q.tool_ok_rate != null
													? `${Math.round(q.tool_ok_rate * 100)}% / ${q.tool_calls ?? 0} 调用`
													: t("noDataMetric", lang)
											}
											value={q.tool_ok_rate ?? null}
										/>
										<Metric
											label={t("processReliability", lang)}
											display={
												q.process_ok_rate != null
													? `${Math.round(q.process_ok_rate * 100)}% / ${q.process_runs ?? 0} 进程`
													: t("noDataMetric", lang)
											}
											value={q.process_ok_rate ?? null}
										/>
										<Metric
											label={t("completedTurns", lang)}
											display={
												q.turns
													? `${q.turns} 轮 · 均 ${Math.round(q.avg_turn_seconds ?? 0)}s`
													: t("zeroTurns", lang)
											}
											value={q.turns ? Math.min(1, q.turns / 20) : null}
											color="var(--color-accent)"
										/>
									</div>
								</div>
							);
						})}
					</div>
				)}

				{/* ── writing quality (blueprint §7 / P1-D) ── */}
				<WritingSection
					writing={writing}
					state={wState}
					lang={lang}
					onReload={() => void loadWriting()}
				/>

				{/* ── writing-eval trigger (closes the read-only loop) ── */}
				<WritingEvalSection
					lang={lang}
					onRan={() => {
						void loadWriting();
						void loadRuns();
					}}
				/>

				{/* ── benchmark runs ── */}
				<div>
					<div className="flex items-center gap-2 mb-2">
						<FlaskConical size={14} className="text-[var(--color-fg-3)]" />
						<h3 className="text-[12.5px] font-semibold text-[var(--color-fg)]">
							{t("benchmarkRunHistory", lang)}
						</h3>
						<span
							data-testid="benchmark-devtool"
							className="inline-flex items-center gap-1 rounded border border-[var(--color-line)] bg-[var(--color-surface-2)] px-1.5 py-0.5 text-[9.5px] text-[var(--color-fg-3)]"
							title={t("devToolHint", lang)}
						>
							<Terminal size={9} />
							{t("devToolBadge", lang)}
						</span>
						<span className="text-[10.5px] text-[var(--color-fg-3)]">
							scripts/testkit/run_benchmark.py --case &lt;key&gt; --model
							&lt;provider/model&gt;
						</span>
					</div>
					{rState === "loading" ? (
						<div className="rounded-lg border border-[var(--color-line)] overflow-hidden p-3 space-y-2">
							{SKELETON_KEYS.slice(0, 4).map((k) => (
								<Skeleton key={k} w="100%" h={14} />
							))}
						</div>
					) : rState === "error" ? (
						<div className="px-3 py-2 text-[11.5px] rounded bg-[var(--color-red-soft)] text-[var(--color-red)] border border-[var(--color-red)]/30 flex items-center gap-3">
							<span className="flex-1">{t("loadFailed", lang)}</span>
							<button
								type="button"
								onClick={() => void loadRuns()}
								className="inline-flex items-center gap-1 px-2 py-1 rounded border border-[var(--color-red)]/40 hover:bg-[var(--color-red)]/10"
							>
								<RefreshCw size={11} />
								{t("retryButton", lang)}
							</button>
						</div>
					) : !runs || runs.length === 0 ? (
						<div className="text-[11.5px] text-[var(--color-fg-3)] border border-dashed border-[var(--color-line)] rounded-lg px-4 py-5">
							{t("noBenchmarkRunsHint", lang)}
						</div>
					) : (
						<div className="rounded-lg border border-[var(--color-line)] overflow-hidden">
							<table className="w-full text-[11.5px]">
								<thead>
									<tr className="bg-[var(--color-surface-2)] text-[var(--color-fg-3)] text-left">
										<th className="px-3 py-1.5 font-medium">
											{t("testcase", lang)}
										</th>
										<th className="px-3 py-1.5 font-medium">
											{t("model", lang)}
										</th>
										<th className="px-3 py-1.5 font-medium">
											{t("status", lang)}
										</th>
										<th className="px-3 py-1.5 font-medium">
											{t("score", lang)}
										</th>
										<th className="px-3 py-1.5 font-medium">
											{t("checks", lang)}
										</th>
										<th className="px-3 py-1.5 font-medium">
											{t("time", lang)}
										</th>
									</tr>
								</thead>
								<tbody>
									{runs.map((r) => (
										<tr
											key={r.id}
											className="border-t border-[var(--color-line)]/60"
										>
											<td className="px-3 py-1.5 text-[var(--color-fg)]">
												{r.case_key}
											</td>
											<td className="px-3 py-1.5 font-mono text-[10.5px] text-[var(--color-fg-2)]">
												{r.model}
											</td>
											<td className="px-3 py-1.5">
												<span
													className="px-1.5 py-0.5 rounded text-[10px]"
													style={{
														color:
															r.status === "passed"
																? "var(--color-green)"
																: r.status === "running"
																	? "var(--color-accent)"
																	: "var(--color-red)",
														background:
															r.status === "passed"
																? "var(--color-green-soft)"
																: r.status === "running"
																	? "var(--color-accent-soft)"
																	: "var(--color-red-soft)",
													}}
												>
													{STATUS_LABEL[r.status] ?? r.status}
												</span>
											</td>
											<td className="px-3 py-1.5 font-mono">
												{r.score != null
													? `${Math.round(r.score * 100)}%`
													: "—"}
											</td>
											<td className="px-3 py-1.5 text-[var(--color-fg-3)]">
												{r.checks.length
													? `${r.checks.filter((c) => c.ok).length}/${r.checks.length} ${t("passed", lang)}`
													: "—"}
											</td>
											<td className="px-3 py-1.5 text-[var(--color-fg-3)]">
												{new Date(r.started_at).toLocaleString("zh-CN", {
													month: "numeric",
													day: "numeric",
													hour: "2-digit",
													minute: "2-digit",
												})}
											</td>
										</tr>
									))}
								</tbody>
							</table>
						</div>
					)}
				</div>

				{/* ── U8 benchmark suites (offline harness) ── */}
				<SuitesSection lang={lang} />
			</div>
		</div>
	);
}
