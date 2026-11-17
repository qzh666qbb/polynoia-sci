/** TraceDiffPanel — 事件差分面板 (NodeVerdict P0-2).
 *
 * 复用 P0-1 瀑布的视觉语言（bandStyle / ConfidenceBadge / 语义状态色），以
 * 「基线 A | 候选 B」双栏对齐呈现 diff_traces 工具写出的 analysis/trace-diff-*.json。
 *
 * 诚实边界（与后端 research/trace_diff.py 一致，原样展示后端 label）：
 * - 产物里的 baseline_index/candidate_index 指向传入工具的事件序列，不是投影 span
 *   索引——所以这里对齐的是「分叉事件」，绝不叠加到实时瀑布上伪造对应关系。
 * - cause_class 三态（cause/effect/ambiguous）原样呈现，ambiguous 不强行归因；
 *   置信度是因果推断（上限 95%，永不为事实），用 ConfidenceBadge 呈现。
 * - severity 是推断评分非测量事实；similarity≠显著性；overflow 是命名有损降级。
 * 前端只读 + 解析，不执行差分、不改台账、不伪造数值。
 */
import {
	AlertTriangle,
	ArrowLeftRight,
	FileText,
	Info,
	Loader2,
	RefreshCw,
} from "lucide-react";
import { type ReactNode, useCallback, useEffect, useState } from "react";
import { api } from "../../lib/api";
import { type TKey, t } from "../../lib/i18n";
import {
	type CauseClass,
	type Divergence,
	type Tone,
	type TraceDiff,
	changeTypeKey,
	changeTypeTone,
	causeClassKey,
	causeClassTone,
	countByType,
	groupRegions,
	parseTraceDiff,
	traceDiffArtifactKind,
} from "../../lib/traceDiff";
import { useStore } from "../../store";
import { ConfidenceBadge } from "./ConfidenceBadge";

const TONE_CHIP: Record<Tone, string> = {
	red: "bg-[var(--color-red-soft)] text-[var(--color-red)]",
	amber: "bg-[var(--color-amber-soft)] text-[var(--color-amber)]",
	green: "bg-[var(--color-green-soft)] text-[var(--color-green)]",
	fg: "bg-[var(--color-surface-3)] text-[var(--color-fg-3)]",
};

const TONE_CELL: Record<Tone, string> = {
	red: "bg-[var(--color-red-soft)]/30",
	amber: "bg-[var(--color-amber-soft)]/30",
	green: "bg-[var(--color-green-soft)]/30",
	fg: "bg-[var(--color-surface-2)]/40",
};

const CAUSE_HINT: Record<CauseClass, TKey> = {
	cause: "traceDiffCauseHint",
	effect: "traceDiffEffectHint",
	ambiguous: "traceDiffAmbiguousHint",
};

/** Which side a structural change affects, and its tone. The absent side of an
 *  insert/missing renders as an honest "（无）", never a fabricated event. */
function cellTone(d: Divergence, side: "a" | "b"): Tone | null {
	if (side === "a" && d.baseline_index < 0) return null;
	if (side === "b" && d.candidate_index < 0) return null;
	switch (d.change_type) {
		case "event-inserted":
			return side === "b" ? "green" : null;
		case "event-missing":
			return side === "a" ? "red" : null;
		case "error-introduced":
			return side === "b" ? "red" : null;
		case "stack-change":
		case "channel-sequence":
			return "amber";
		case "value-jitter":
			return "fg";
	}
}

function Banner({
	text,
	tone = "amber",
	icon,
}: {
	text: string;
	tone?: "amber" | "fg";
	icon?: ReactNode;
}) {
	const cls =
		tone === "amber"
			? "border-[var(--color-amber)]/25 bg-[var(--color-amber-soft)]/40 text-[var(--color-amber)]"
			: "border-[var(--color-line)] bg-[var(--color-surface-2)] text-[var(--color-fg-3)]";
	return (
		<div className={`flex items-start gap-2 px-3 py-1.5 rounded-lg border text-[11.5px] ${cls}`}>
			{icon ?? <Info size={13} className="mt-0.5 flex-shrink-0" />}
			<span>{text}</span>
		</div>
	);
}

function Chip({ children, tone }: { children: ReactNode; tone?: Tone }) {
	return (
		<span
			className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10.5px] font-medium tabular border border-[var(--color-line)] ${
				tone ? TONE_CHIP[tone] : "bg-[var(--color-surface-2)] text-[var(--color-fg-2)]"
			}`}
		>
			{children}
		</span>
	);
}

function EmptyState({ icon, text }: { icon: ReactNode; text: string }) {
	return (
		<div className="grid place-items-center py-16 anim-fade-up">
			<div className="text-center max-w-[400px]">
				<div className="w-14 h-14 mx-auto mb-3 rounded-2xl bg-[var(--color-surface-2)] border border-[var(--color-line)] grid place-items-center">
					{icon}
				</div>
				<div className="text-[13px] text-[var(--color-fg-3)]">{text}</div>
			</div>
		</div>
	);
}

function Skeleton() {
	return (
		<div className="px-4 py-3 space-y-1.5">
			{[0, 1, 2, 3, 4].map((i) => (
				<div key={i} className="skeleton h-[46px] rounded-lg" />
			))}
		</div>
	);
}

function ErrBox({ text }: { text: string }) {
	return (
		<div className="mx-4 mt-3 p-3 rounded-lg border border-[var(--color-red)]/30 bg-[var(--color-red-soft)] text-[12px] text-[var(--color-red)] break-all">
			{text}
		</div>
	);
}

type Artifact =
	| { kind: "diff"; diff: TraceDiff }
	| { kind: "error"; error: string };

export function TraceDiffPanel() {
	const lang = useStore((s) => s.lang);
	const wsId = useStore((s) => s.activeWorkspaceId);
	const workspaces = useStore((s) => s.workspaces);
	const wsName = workspaces.find((w) => w.id === wsId)?.name;

	const [artifacts, setArtifacts] = useState<{ name: string; path: string }[]>([]);
	const [loading, setLoading] = useState(true);
	const [err, setErr] = useState<string | null>(null);
	const [selectedPath, setSelectedPath] = useState<string | null>(null);
	const [artifact, setArtifact] = useState<Artifact | null>(null);
	const [artifactLoading, setArtifactLoading] = useState(false);

	const reload = useCallback(async () => {
		if (!wsId) {
			setArtifacts([]);
			setLoading(false);
			return;
		}
		setLoading(true);
		setErr(null);
		try {
			const files = await api.workspaceFiles(wsId, "analysis").catch(() => null);
			const found = (files?.entries ?? [])
				.filter((e) => e.type === "file" && /^trace-diff-.*\.json$/.test(e.name))
				.map((e) => ({ name: e.name, path: `analysis/${e.name}` }))
				.sort((a, b) => a.name.localeCompare(b.name));
			setArtifacts(found);
		} catch (e) {
			setErr(String(e instanceof Error ? e.message : e));
		} finally {
			setLoading(false);
		}
	}, [wsId]);

	useEffect(() => {
		void reload();
	}, [reload]);

	useEffect(() => {
		if (artifacts.length === 0) {
			setSelectedPath(null);
			return;
		}
		setSelectedPath((prev) =>
			prev && artifacts.some((a) => a.path === prev) ? prev : artifacts[0].path,
		);
	}, [artifacts]);

	// Read + parse the selected artifact lazily (honest rejection on bad shape).
	useEffect(() => {
		if (!selectedPath || !wsId) {
			setArtifact(null);
			return;
		}
		let cancelled = false;
		setArtifactLoading(true);
		api
			.workspaceFileRead(wsId, selectedPath)
			.then(({ content }) => {
				if (cancelled) return;
				if (traceDiffArtifactKind(content) !== "diff") {
					setArtifact({ kind: "error", error: "not a trace-diff artifact" });
					return;
				}
				const res = parseTraceDiff(content);
				setArtifact(
					res.ok
						? { kind: "diff", diff: res.value }
						: { kind: "error", error: res.error },
				);
			})
			.catch((e) => {
				if (!cancelled)
					setArtifact({
						kind: "error",
						error: String(e instanceof Error ? e.message : e),
					});
			})
			.finally(() => {
				if (!cancelled) setArtifactLoading(false);
			});
		return () => {
			cancelled = true;
		};
	}, [selectedPath, wsId]);

	return (
		<div className="flex-1 flex flex-col min-h-0">
			{/* Toolbar — workspace context + artifact picker + refresh. */}
			<div className="flex-shrink-0 flex items-center gap-2 px-5 py-2 border-b border-[var(--color-line)] flex-wrap">
				<span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] text-[12px] text-[var(--color-fg-2)] max-w-[200px]">
					<span className="truncate">{wsName ?? t("lineageNoWorkspaceShort", lang)}</span>
				</span>
				<select
					value={selectedPath ?? ""}
					onChange={(e) => setSelectedPath(e.target.value)}
					disabled={artifacts.length === 0}
					className="px-2.5 py-1.5 rounded-lg border border-[var(--color-line-strong)] bg-[var(--color-bg)] text-[12px] text-[var(--color-fg)] outline-none focus:border-[var(--color-accent)] transition-colors max-w-[280px] disabled:opacity-50"
				>
					<option value="" disabled>
						{t("traceDiffSelect", lang)}
					</option>
					{artifacts.map((a) => (
						<option key={a.path} value={a.path}>
							{a.name}
						</option>
					))}
				</select>
				<span className="text-[11px] text-[var(--color-fg-3)] tabular">
					{t("traceDiffArtifacts", lang)} · {artifacts.length}
				</span>
				<div className="flex-1" />
				<button
					type="button"
					onClick={() => void reload()}
					aria-label={t("refresh", lang)}
					className="p-2 rounded-lg border border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] hover:text-[var(--color-fg)] transition-colors"
				>
					<RefreshCw size={14} />
				</button>
			</div>

			<div className="flex-1 overflow-auto min-h-0">
				{err && <ErrBox text={err} />}
				{!wsId ? (
					<EmptyState
						icon={<ArrowLeftRight size={24} className="text-[var(--color-fg-4)]" />}
						text={t("traceDiffNoWorkspace", lang)}
					/>
				) : loading ? (
					<Skeleton />
				) : artifacts.length === 0 ? (
					<EmptyState
						icon={<FileText size={24} className="text-[var(--color-fg-4)]" />}
						text={t("traceDiffEmpty", lang)}
					/>
				) : artifactLoading ? (
					<div className="grid place-items-center py-16">
						<Loader2 size={20} className="animate-spin text-[var(--color-fg-4)]" />
					</div>
				) : artifact?.kind === "error" ? (
					<ErrBox text={`${t("traceDiffInvalid", lang)}: ${artifact.error}`} />
				) : artifact?.kind === "diff" ? (
					<DiffBody diff={artifact.diff} />
				) : (
					<EmptyState
						icon={<FileText size={24} className="text-[var(--color-fg-4)]" />}
						text={t("traceDiffNoSelection", lang)}
					/>
				)}
			</div>
		</div>
	);
}

function DiffBody({ diff }: { diff: TraceDiff }) {
	const lang = useStore((s) => s.lang);
	const regions = groupRegions(diff.divergences);
	const counts = countByType(diff.divergences);
	const masked = diff.n_masked_a + diff.n_masked_b;

	return (
		<div className="px-4 py-3 space-y-3">
			<Banner text={t("traceDiffHonest", lang)} />
			{diff.overflow && (
				<Banner
					text={t("traceDiffOverflow", lang)}
					icon={<AlertTriangle size={13} className="mt-0.5 flex-shrink-0" />}
				/>
			)}

			{/* Summary — alignment cost / inference score / counts, all honest. */}
			<div className="flex items-center gap-1.5 flex-wrap">
				<Chip>
					{t("traceDiffSimilarity", lang)} {Math.round(diff.similarity * 100)}%
				</Chip>
				<Chip tone={diff.score.severity > 0 ? "amber" : "fg"}>
					{t("traceDiffSeverity", lang)} {diff.score.severity.toFixed(3)}
				</Chip>
				<Chip>
					{t("traceDiffRegions", lang)} {diff.regions}
				</Chip>
				<Chip>
					{t("traceDiffAligned", lang)} {diff.n_aligned}
				</Chip>
				<Chip>
					A {diff.n_baseline} · B {diff.n_candidate}
				</Chip>
				{masked > 0 && (
					<Chip tone="fg">
						{t("traceDiffMasked", lang)} {masked}
					</Chip>
				)}
				<Chip tone="fg">
					{t("traceDiffBand", lang)} {diff.band_used}
				</Chip>
				<Chip tone={diff.structural_only ? "fg" : "amber"}>
					{diff.structural_only
						? t("traceDiffStructuralOnly", lang)
						: t("traceDiffValueJitterShown", lang)}
				</Chip>
			</div>

			{/* Per-type counts (only non-zero), reusing the change-type tones. */}
			{diff.divergences.length > 0 && (
				<div className="flex items-center gap-1.5 flex-wrap">
					{(Object.keys(counts) as (keyof typeof counts)[])
						.filter((k) => counts[k] > 0)
						.map((k) => (
							<Chip key={k} tone={changeTypeTone(k)}>
								{counts[k]} {t(changeTypeKey(k), lang)}
							</Chip>
						))}
					<span className="text-[10.5px] text-[var(--color-fg-4)] tabular">
						{diff.divergences.length} {t("traceDiffCountSuffix", lang)}
					</span>
				</div>
			)}

			{/* Server labels verbatim — they already state the honest boundaries. */}
			{diff.labels.length > 0 && (
				<div className="space-y-0.5">
					{diff.labels.map((label) => (
						<div key={label} className="text-[10.5px] text-[var(--color-fg-4)] leading-snug">
							{label}
						</div>
					))}
				</div>
			)}

			{diff.divergences.length === 0 ? (
				<div className="text-[12.5px] text-[var(--color-fg-3)] py-8 text-center anim-fade-up">
					{t("traceDiffNoDivergences", lang)}
				</div>
			) : (
				<div className="rounded-lg border border-[var(--color-line)] overflow-hidden anim-fade-up">
					<div className="px-2.5 py-1.5 bg-[var(--color-surface-2)] border-b border-[var(--color-line)] text-[10.5px] text-[var(--color-fg-4)]">
						{t("traceDiffIndexHint", lang)}
					</div>
					<div className="overflow-auto">
						<table className="w-full text-[11.5px] border-collapse">
							<thead>
								<tr className="text-[var(--color-fg-3)] text-left">
									<th className="px-2.5 py-1.5 font-medium w-[26%]">{t("traceDiffBaseline", lang)}</th>
									<th className="px-2.5 py-1.5 font-medium w-[26%]">{t("traceDiffCandidate", lang)}</th>
									<th className="px-2.5 py-1.5 font-medium">{t("traceDiffChange", lang)}</th>
									<th className="px-2.5 py-1.5 font-medium text-right">{t("traceDiffSignificance", lang)}</th>
									<th className="px-2.5 py-1.5 font-medium">{t("traceDiffAttribution", lang)}</th>
								</tr>
							</thead>
							{regions.map((region) => (
								<tbody key={region.region_id}>
									<tr className="bg-[var(--color-surface-2)]/60">
										<td colSpan={5} className="px-2.5 py-1 text-[10.5px] font-medium text-[var(--color-fg-3)] border-t border-[var(--color-line)]">
											{t("traceDiffRegion", lang)} {region.region_id} · {region.items.length} {t("traceDiffCountSuffix", lang)}
										</td>
									</tr>
									{region.items.map((d, i) => (
										<DivergenceRow key={`${region.region_id}-${i}`} d={d} />
									))}
								</tbody>
							))}
						</table>
					</div>
				</div>
			)}
		</div>
	);
}

function EventCell({ d, side }: { d: Divergence; side: "a" | "b" }) {
	const lang = useStore((s) => s.lang);
	const index = side === "a" ? d.baseline_index : d.candidate_index;
	const kind = side === "a" ? d.kind_a : d.kind_b;
	const tone = cellTone(d, side);
	if (index < 0) {
		return (
			<td className="px-2.5 py-1.5 border-t border-[var(--color-line)] text-[var(--color-fg-4)] italic">
				{t("traceDiffNone", lang)}
			</td>
		);
	}
	return (
		<td className={`px-2.5 py-1.5 border-t border-[var(--color-line)] ${tone ? TONE_CELL[tone] : ""}`}>
			<span className="font-mono text-[var(--color-fg-2)] break-all">{kind || "—"}</span>
			<span className="ml-1.5 text-[10px] text-[var(--color-fg-4)] tabular">#{index}</span>
		</td>
	);
}

function DivergenceRow({ d }: { d: Divergence }) {
	const lang = useStore((s) => s.lang);
	const causeTone = causeClassTone(d.cause_class);
	return (
		<tr>
			<EventCell d={d} side="a" />
			<EventCell d={d} side="b" />
			<td className="px-2.5 py-1.5 border-t border-[var(--color-line)]">
				<span className={`inline-flex items-center px-2 py-0.5 rounded-full text-[10.5px] font-medium ${TONE_CHIP[changeTypeTone(d.change_type)]}`}>
					{t(changeTypeKey(d.change_type), lang)}
				</span>
				{d.detail && (
					<span className="block mt-0.5 text-[10px] text-[var(--color-fg-4)] break-all">{d.detail}</span>
				)}
			</td>
			<td className="px-2.5 py-1.5 border-t border-[var(--color-line)] tabular text-right text-[var(--color-fg-2)] whitespace-nowrap">
				{d.significance.toFixed(2)}
			</td>
			<td className="px-2.5 py-1.5 border-t border-[var(--color-line)]">
				<span className="inline-flex items-center gap-1.5 flex-wrap">
					<span
						title={t(CAUSE_HINT[d.cause_class], lang)}
						className={`inline-flex items-center px-2 py-0.5 rounded-full text-[10.5px] font-medium ${TONE_CHIP[causeTone]}`}
					>
						{t(causeClassKey(d.cause_class), lang)}
					</span>
					<ConfidenceBadge confidence={d.confidence} />
				</span>
			</td>
		</tr>
	);
}