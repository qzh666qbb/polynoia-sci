/** LineageView — 科研数据血缘 (ErgalicsStudio P0-1)
 *
 * 实验台账的 file→run→file 溯源视图：分层 DAG（最长路径分层,非 Sugiyama）、
 * 运行台账列表、单节点上下游影响分析（BFS）、JSON / GraphML 导出。
 * 数据全部来自后端唯一台账（scientific_runs / run_artifacts），前端只读 + 导出。
 *
 * 诚实边界：血缘只覆盖已记录运行,未接技能的历史 CSV 不回填（后端 label 原样展示）；
 * 失败运行同样留档；未哈希文件 sha256=unknown,显示「未哈希」而非伪造内容指纹。
 *
 * 视觉：沿用系统暖纸编辑风 — 主题 token、语义状态色、卡片式节点、font-display 标题、
 * 骨架屏与 stagger/hover 微动效。
 */
import {
	AlertTriangle,
	ArrowDownRight,
	ArrowUpLeft,
	Download,
	FileText,
	FlaskConical,
	GitBranch,
	Info,
	Loader2,
	RefreshCw,
	X,
} from "lucide-react";
import { type ReactNode, useCallback, useEffect, useMemo, useState } from "react";
import { ScienceOutputStrip } from "../ScienceOutputStrip";
import { api } from "../../lib/api";
import { type Lang, type TKey, t } from "../../lib/i18n";
import type {
	LineageGraph,
	LineageImpact,
	LineageNode,
	LineageRun,
	LineageRunSource,
	LineageRunStatus,
} from "../../lib/types";
import { useStore } from "../../store";

const SOURCE_KEY: Record<LineageRunSource, TKey> = {
	experiment: "sourceExperiment",
	analysis: "sourceAnalysis",
	figure: "sourceFigure",
	etl: "sourceEtl",
	import: "sourceImport",
	manual: "sourceManual",
};

const STATUS_KEY: Record<LineageRunStatus, TKey> = {
	ok: "runStatusOk",
	failed: "runStatusFailed",
	killed: "runStatusKilled",
	superseded: "runStatusSuperseded",
};

const STATUS_STYLE: Record<LineageRunStatus, string> = {
	ok: "bg-[var(--color-green-soft)] text-[var(--color-green)]",
	failed: "bg-[var(--color-red-soft)] text-[var(--color-red)]",
	killed: "bg-[var(--color-amber-soft)] text-[var(--color-amber)]",
	superseded: "bg-[var(--color-surface-3)] text-[var(--color-fg-3)]",
};

const STATUS_DOT: Record<LineageRunStatus, string> = {
	ok: "bg-[var(--color-green)]",
	failed: "bg-[var(--color-red)]",
	killed: "bg-[var(--color-amber)]",
	superseded: "bg-[var(--color-fg-4)]",
};

// Deterministic layered layout — fixed card/column metrics so SVG edges can be
// drawn from computed coordinates without measuring the DOM.
const COL_W = 184;
const NODE_H = 58;
const COL_GAP = 72;
const NODE_GAP = 16;
const PAD = 24;

const inputCls =
	"w-full px-2.5 py-1.5 rounded-lg border border-[var(--color-line-strong)] bg-[var(--color-bg)] text-[12px] text-[var(--color-fg)] placeholder:text-[var(--color-fg-4)] outline-none focus:border-[var(--color-accent)] transition-colors";

function fmtVal(v: unknown): string {
	if (v === null || v === undefined) return "—";
	if (typeof v === "object") return JSON.stringify(v);
	return String(v);
}

function shortSha(sha: string): string {
	return sha === "unknown" ? "unknown" : sha.replace(/^sha256:/, "").slice(0, 12);
}

/** Segmented control — quiet pill group used for mode / scope / direction toggles. */
function Segmented({
	value,
	onChange,
	options,
}: {
	value: string;
	onChange: (v: string) => void;
	options: { value: string; label: string; icon?: ReactNode }[];
}) {
	return (
		<div className="inline-flex items-center gap-0.5 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] p-0.5">
			{options.map((opt) => (
				<button
					key={opt.value}
					type="button"
					onClick={() => onChange(opt.value)}
					className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[12px] transition-colors ${
						value === opt.value
							? "bg-[var(--color-surface)] text-[var(--color-accent)] shadow-sm font-medium"
							: "text-[var(--color-fg-3)] hover:text-[var(--color-fg)]"
					}`}
				>
					{opt.icon}
					<span className="max-w-[140px] truncate">{opt.label}</span>
				</button>
			))}
		</div>
	);
}

function StatusBadge({ status }: { status: LineageRunStatus }) {
	const lang = useStore((s) => s.lang);
	return (
		<span
			className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10.5px] font-medium flex-shrink-0 ${STATUS_STYLE[status]}`}
		>
			<span className={`w-1.5 h-1.5 rounded-full ${STATUS_DOT[status]}`} />
			{t(STATUS_KEY[status], lang)}
		</span>
	);
}

function SourceChip({ source }: { source: LineageRunSource }) {
	const lang = useStore((s) => s.lang);
	return (
		<span className="px-1.5 py-0.5 rounded bg-[var(--color-surface-3)] text-[10px] text-[var(--color-fg-2)] flex-shrink-0">
			{t(SOURCE_KEY[source], lang)}
		</span>
	);
}

type Placed = { node: LineageNode; x: number; y: number };

function computeLayout(graph: LineageGraph | null): {
	placed: Placed[];
	pos: Map<string, { x: number; y: number }>;
	width: number;
	height: number;
} {
	const pos = new Map<string, { x: number; y: number }>();
	if (!graph || graph.nodes.length === 0)
		return { placed: [], pos, width: 0, height: 0 };
	const byLayer = new Map<number, LineageNode[]>();
	for (const n of graph.nodes) {
		const l = graph.layers[n.id] ?? 0;
		const bucket = byLayer.get(l);
		if (bucket) bucket.push(n);
		else byLayer.set(l, [n]);
	}
	const layerKeys = [...byLayer.keys()].sort((a, b) => a - b);
	const placed: Placed[] = [];
	let maxRows = 0;
	layerKeys.forEach((l, ci) => {
		const nodes = (byLayer.get(l) ?? [])
			.slice()
			.sort((a, b) =>
				a.kind === b.kind
					? a.label.localeCompare(b.label)
					: a.kind === "run"
						? -1
						: 1,
			);
		maxRows = Math.max(maxRows, nodes.length);
		nodes.forEach((n, ri) => {
			const x = PAD + ci * (COL_W + COL_GAP);
			const y = PAD + ri * (NODE_H + NODE_GAP);
			pos.set(n.id, { x, y });
			placed.push({ node: n, x, y });
		});
	});
	const width =
		PAD * 2 + layerKeys.length * COL_W + Math.max(0, layerKeys.length - 1) * COL_GAP;
	const height =
		PAD * 2 + maxRows * NODE_H + Math.max(0, maxRows - 1) * NODE_GAP;
	return { placed, pos, width, height };
}

export function LineageView() {
	const lang = useStore((s) => s.lang);
	const activeWorkspaceId = useStore((s) => s.activeWorkspaceId);
	const workspaces = useStore((s) => s.workspaces);
	const publishScienceOutputs = useStore((s) => s.publishScienceOutputs);

	const [graph, setGraph] = useState<LineageGraph | null>(null);
	const [runs, setRuns] = useState<LineageRun[]>([]);
	const [loading, setLoading] = useState(true);
	const [err, setErr] = useState<string | null>(null);
	const [mode, setMode] = useState<"graph" | "runs">("graph");
	const [selectedId, setSelectedId] = useState<string | null>(null);
	const [direction, setDirection] = useState<"downstream" | "upstream">(
		"downstream",
	);
	const [maxDepth, setMaxDepth] = useState("");
	const [impact, setImpact] = useState<LineageImpact | null>(null);
	const [impactLoading, setImpactLoading] = useState(false);

	// Lineage is strictly per-workspace: the ledger is keyed by scope_id and run_ids
	// can collide across projects, so there is no safe global aggregate. Always scope
	// to the active workspace (a workspace-less solo conv scopes by conv_id server-side).
	const wsId = activeWorkspaceId;
	const wsName = workspaces.find((w) => w.id === activeWorkspaceId)?.name;

	const reload = useCallback(async () => {
		setLoading(true);
		setErr(null);
		try {
			const [g, r, so] = await Promise.all([
				api.getLineage({ workspaceId: wsId }),
				api.listLineageRuns({ workspaceId: wsId }),
				api.scienceOutput({ workspaceId: wsId, lang }),
			]);
			setGraph(g);
			setRuns(r.runs);
			// Feed the presentation bus (idempotent by hash): the run-detail strip
			// subscribes per source. A re-fetch / reconnect never re-animates.
			publishScienceOutputs(so.outputs);
		} catch (e) {
			setErr(String(e instanceof Error ? e.message : e));
		} finally {
			setLoading(false);
		}
	}, [wsId, lang, publishScienceOutputs]);

	useEffect(() => {
		void reload();
	}, [reload]);

	useEffect(() => {
		if (!selectedId) {
			setImpact(null);
			return;
		}
		let cancelled = false;
		setImpactLoading(true);
		const trimmed = maxDepth.trim();
		const depth =
			trimmed === "" ? undefined : Math.max(1, Number.parseInt(trimmed, 10) || 1);
		api
			.getLineageImpact(selectedId, { workspaceId: wsId, direction, maxDepth: depth })
			.then((r) => {
				if (!cancelled) setImpact(r);
			})
			.catch(() => {
				if (!cancelled) setImpact(null);
			})
			.finally(() => {
				if (!cancelled) setImpactLoading(false);
			});
		return () => {
			cancelled = true;
		};
	}, [selectedId, direction, maxDepth, wsId]);

	const layout = useMemo(() => computeLayout(graph), [graph]);
	const impactEdgeSet = useMemo(
		() => new Set((impact?.edges ?? []).map((e) => `${e.src}->${e.dst}`)),
		[impact],
	);
	const reachableSet = useMemo(
		() => new Set(impact?.reachable ?? []),
		[impact],
	);
	const selectedNode = graph?.nodes.find((n) => n.id === selectedId) ?? null;
	const selectedRun = runs.find((r) => r.run_id === selectedId) ?? null;
	const runCount = graph?.run_count ?? runs.length;

	return (
		<main className="flex-1 flex flex-col min-w-0 bg-[var(--color-bg)]">
			{/* Header */}
			<div className="flex-shrink-0 border-b border-[var(--color-line)] bg-[var(--color-surface)]">
				<div className="flex items-center gap-2.5 px-5 pt-3.5 pb-2.5">
					<GitBranch size={17} className="text-[var(--color-accent)]" />
					<h1 className="font-display text-[17px] font-medium tracking-wide text-[var(--color-fg)]">
						{t("lineage", lang)}
					</h1>
					<span className="text-[11px] text-[var(--color-fg-3)] bg-[var(--color-surface-2)] rounded-full px-2 py-0.5 tabular">
						{runCount} {t("lineageRunCountSuffix", lang)}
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
					<button
						type="button"
						onClick={() => api.exportLineage("json", { workspaceId: wsId })}
						className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] border border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] transition-colors"
					>
						<Download size={13} /> {t("lineageExportJson", lang)}
					</button>
					<button
						type="button"
						onClick={() => api.exportLineage("graphml", { workspaceId: wsId })}
						className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] border border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] transition-colors"
					>
						<Download size={13} /> {t("lineageExportGraphml", lang)}
					</button>
				</div>
				<div className="flex items-center gap-2 px-5 pb-3 flex-wrap">
					<Segmented
						value={mode}
						onChange={(v) => setMode(v as "graph" | "runs")}
						options={[
							{
								value: "graph",
								label: t("lineageGraph", lang),
								icon: <GitBranch size={12} />,
							},
							{
								value: "runs",
								label: t("lineageRuns", lang),
								icon: <FlaskConical size={12} />,
							},
						]}
					/>
					<span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] text-[12px] text-[var(--color-fg-2)] max-w-[220px]">
						<span className="truncate">
							{wsName ?? t("lineageNoWorkspaceShort", lang)}
						</span>
					</span>
				</div>
			</div>

			{/* Honest coverage banner — server label, always visible. */}
			{graph?.label && (
				<div className="flex-shrink-0 flex items-start gap-2 px-5 py-2 border-b border-[var(--color-line)] bg-[var(--color-amber-soft)]/40 text-[11.5px] text-[var(--color-amber)]">
					<Info size={13} className="mt-0.5 flex-shrink-0" />
					<span>{graph.label}</span>
				</div>
			)}

			{/* Body */}
			<div className="flex-1 flex min-h-0">
				<div className="flex-1 overflow-auto min-w-0">
					{err && (
						<div className="mx-4 mt-3 p-3 rounded-lg border border-[var(--color-red)]/30 bg-[var(--color-red-soft)] text-[12px] text-[var(--color-red)]">
							{err}
						</div>
					)}
					{loading ? (
						<div className="px-4 py-3 space-y-1.5">
							{[0, 1, 2, 3, 4].map((i) => (
								<div key={i} className="skeleton h-[68px] rounded-lg" />
							))}
						</div>
					) : runCount === 0 ? (
						<div className="grid place-items-center py-16 anim-fade-up">
							<div className="text-center max-w-[360px]">
								<div className="w-14 h-14 mx-auto mb-3 rounded-2xl bg-[var(--color-surface-2)] border border-[var(--color-line)] grid place-items-center">
									<GitBranch size={24} className="text-[var(--color-fg-4)]" />
								</div>
								<div className="text-[13px] text-[var(--color-fg-3)]">
									{wsId ? t("lineageEmpty", lang) : t("lineageNoWorkspace", lang)}
								</div>
							</div>
						</div>
					) : mode === "graph" ? (
						<div
							className="relative"
							style={{ width: layout.width, height: layout.height }}
						>
							<svg
								className="absolute inset-0 pointer-events-none"
								width={layout.width}
								height={layout.height}
								aria-hidden="true"
							>
								{graph?.edges.map((e, i) => {
									const s = layout.pos.get(e.src);
									const d = layout.pos.get(e.dst);
									if (!s || !d) return null;
									const x1 = s.x + COL_W;
									const y1 = s.y + NODE_H / 2;
									const x2 = d.x;
									const y2 = d.y + NODE_H / 2;
									const mx = (x1 + x2) / 2;
									const hot = impactEdgeSet.has(`${e.src}->${e.dst}`);
									return (
										<path
											key={`${e.src}->${e.dst}#${i}`}
											d={`M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`}
											fill="none"
											stroke={
												hot ? "var(--color-accent)" : "var(--color-line-strong)"
											}
											strokeWidth={hot ? 2 : 1.25}
											opacity={hot ? 0.9 : 0.45}
										/>
									);
								})}
							</svg>
							{layout.placed.map(({ node, x, y }, i) => {
								const isSel = node.id === selectedId;
								const inReach = reachableSet.has(node.id);
								const dim = impact?.found && !isSel && !inReach;
								const status = node.attrs.status as LineageRunStatus | undefined;
								return (
									<button
										key={node.id}
										type="button"
										onClick={() => setSelectedId(node.id)}
										style={{
											left: x,
											top: y,
											width: COL_W,
											height: NODE_H,
											animationDelay: `${Math.min(i, 12) * 25}ms`,
										}}
										className={`absolute anim-stagger text-left rounded-lg border px-2.5 py-1.5 transition-all hover-lift overflow-hidden ${
											isSel
												? "border-[var(--color-accent)] bg-[var(--color-accent-soft)]/50 shadow-sm"
												: inReach
													? "border-[var(--color-accent)]/50 bg-[var(--color-surface)]"
													: "border-[var(--color-line)] bg-[var(--color-surface)] hover:border-[var(--color-line-strong)]"
										} ${dim ? "opacity-40" : ""}`}
									>
										<div className="flex items-center gap-1.5 min-w-0">
											{node.kind === "run" ? (
												<FlaskConical
													size={13}
													className="text-[var(--color-accent)] flex-shrink-0"
												/>
											) : (
												<FileText
													size={13}
													className="text-[var(--color-fg-3)] flex-shrink-0"
												/>
											)}
											<span className="text-[12px] font-medium text-[var(--color-fg)] truncate flex-1">
												{node.label}
											</span>
											{node.kind === "run" && status && (
												<span
													className={`w-2 h-2 rounded-full flex-shrink-0 ${STATUS_DOT[status]}`}
												/>
											)}
										</div>
										<div className="flex items-center gap-1.5 mt-1 min-w-0">
											{node.kind === "run" ? (
												<>
													<span className="text-[10px] text-[var(--color-fg-4)] font-mono truncate">
														{node.id}
													</span>
													{node.attrs.source && (
														<SourceChip
															source={node.attrs.source as LineageRunSource}
														/>
													)}
												</>
											) : (
												<span
													className={`text-[10px] font-mono truncate ${
														node.attrs.sha256 === "unknown"
															? "text-[var(--color-amber)]"
															: "text-[var(--color-fg-4)]"
													}`}
													title={String(node.attrs.sha256 ?? "")}
												>
													{node.attrs.sha256 === "unknown"
														? t("lineageShaUnknown", lang)
														: shortSha(String(node.attrs.sha256 ?? ""))}
												</span>
											)}
										</div>
									</button>
								);
							})}
						</div>
					) : (
						<ul className="px-4 py-3 space-y-1.5">
							{runs.map((r, i) => (
								<li
									key={r.run_id}
									className="anim-stagger"
									style={{ animationDelay: `${Math.min(i, 10) * 30}ms` }}
								>
									<button
										type="button"
										onClick={() => setSelectedId(r.run_id)}
										className={`group w-full text-left flex items-start gap-3 px-3.5 py-3 rounded-lg border transition-all hover-lift ${
											selectedId === r.run_id
												? "border-[var(--color-accent)] bg-[var(--color-accent-soft)]/40"
												: "border-[var(--color-line)] bg-[var(--color-surface)] hover:border-[var(--color-line-strong)] hover:bg-[var(--color-surface-2)]"
										}`}
									>
										<span
											className={`w-9 h-9 rounded-md grid place-items-center flex-shrink-0 ${STATUS_STYLE[r.status]}`}
										>
											<FlaskConical size={16} />
										</span>
										<div className="flex-1 min-w-0">
											<div className="flex items-center gap-2">
												<span className="text-[13px] font-medium text-[var(--color-fg)] truncate flex-1">
													{r.label}
												</span>
												<StatusBadge status={r.status} />
											</div>
											<div className="flex items-center gap-2 mt-0.5 text-[11.5px] text-[var(--color-fg-3)]">
												<span className="font-mono truncate">{r.run_id}</span>
												<SourceChip source={r.source} />
												<span className="tabular">
													{r.inputs.length}→{r.outputs.length}
												</span>
											</div>
										</div>
									</button>
								</li>
							))}
						</ul>
					)}
				</div>

				{selectedNode && (
					<DetailPanel
						key={selectedNode.id}
						node={selectedNode}
						run={selectedRun}
						graph={graph}
						impact={impact}
						impactLoading={impactLoading}
						direction={direction}
						onDirection={setDirection}
						maxDepth={maxDepth}
						onMaxDepth={setMaxDepth}
						onSelect={setSelectedId}
						onClose={() => setSelectedId(null)}
					/>
				)}
			</div>
		</main>
	);
}

function KV({ label, children }: { label: string; children: ReactNode }) {
	return (
		<div className="flex items-start gap-2 text-[11.5px]">
			<span className="text-[var(--color-fg-3)] w-[72px] flex-shrink-0">
				{label}
			</span>
			<span className="text-[var(--color-fg-2)] min-w-0 break-all flex-1">
				{children}
			</span>
		</div>
	);
}

function FileRefList({
	refs,
	lang,
	onSelect,
}: {
	refs: { file_id: string; path: string; sha256: string }[];
	lang: Lang;
	onSelect: (id: string) => void;
}) {
	if (refs.length === 0)
		return <div className="text-[11.5px] text-[var(--color-fg-4)]">—</div>;
	return (
		<ul className="space-y-1">
			{refs.map((f) => (
				<li key={f.file_id}>
					<button
						type="button"
						onClick={() => onSelect(f.file_id)}
						className="w-full text-left flex items-center gap-1.5 px-2 py-1 rounded-md border border-[var(--color-line)] bg-[var(--color-surface-2)] hover:border-[var(--color-line-strong)] transition-colors"
					>
						<FileText size={11} className="text-[var(--color-fg-3)] flex-shrink-0" />
						<span className="text-[11px] text-[var(--color-fg-2)] truncate flex-1 font-mono">
							{f.path}
						</span>
						<span
							className={`text-[9.5px] font-mono flex-shrink-0 ${
								f.sha256 === "unknown"
									? "text-[var(--color-amber)]"
									: "text-[var(--color-fg-4)]"
							}`}
						>
							{f.sha256 === "unknown"
								? t("lineageShaUnknown", lang)
								: shortSha(f.sha256)}
						</span>
					</button>
				</li>
			))}
		</ul>
	);
}

function DetailPanel({
	node,
	run,
	graph,
	impact,
	impactLoading,
	direction,
	onDirection,
	maxDepth,
	onMaxDepth,
	onSelect,
	onClose,
}: {
	node: LineageNode;
	run: LineageRun | null;
	graph: LineageGraph | null;
	impact: LineageImpact | null;
	impactLoading: boolean;
	direction: "downstream" | "upstream";
	onDirection: (d: "downstream" | "upstream") => void;
	maxDepth: string;
	onMaxDepth: (v: string) => void;
	onSelect: (id: string) => void;
	onClose: () => void;
}) {
	const lang = useStore((s) => s.lang);
	const labelCls = "text-[11px] font-medium text-[var(--color-fg-3)] mb-1.5";

	const producedBy =
		graph?.edges
			.filter((e) => e.dst === node.id && e.kind === "output")
			.map((e) => e.src) ?? [];
	const consumedBy =
		graph?.edges
			.filter((e) => e.src === node.id && e.kind === "input")
			.map((e) => e.dst) ?? [];

	const reachableByDepth = useMemo(() => {
		if (!impact) return [] as { id: string; depth: number }[];
		return impact.reachable
			.map((id) => ({ id, depth: impact.depths[id] ?? 0 }))
			.sort((a, b) => a.depth - b.depth || a.id.localeCompare(b.id));
	}, [impact]);

	return (
		<aside className="w-[340px] flex-shrink-0 border-l border-[var(--color-line)] overflow-y-auto bg-[var(--color-surface)] anim-fade-up">
			<div className="px-4 py-3.5 border-b border-[var(--color-line)] flex items-start gap-2">
				<div className="flex-1 min-w-0">
					<div className="flex items-center gap-1.5 mb-1">
						{node.kind === "run" ? (
							<FlaskConical size={13} className="text-[var(--color-accent)]" />
						) : (
							<FileText size={13} className="text-[var(--color-fg-3)]" />
						)}
						<span className="text-[10px] uppercase tracking-wide text-[var(--color-fg-4)]">
							{node.kind === "run" ? t("lineageRun", lang) : t("lineageFile", lang)}
						</span>
					</div>
					<div className="font-display text-[14px] font-semibold text-[var(--color-fg)] leading-snug break-all">
						{node.label}
					</div>
					<div className="text-[10.5px] text-[var(--color-fg-4)] font-mono mt-0.5 break-all">
						{node.id}
					</div>
				</div>
				<button
					type="button"
					onClick={onClose}
					aria-label={t("close", lang)}
					className="p-1 rounded hover:bg-[var(--color-surface-2)] text-[var(--color-fg-3)]"
				>
					<X size={14} />
				</button>
			</div>

			<div className="px-4 py-4 space-y-5">
				{run ? (
					<>
						<div className="flex items-center gap-2 flex-wrap">
							<StatusBadge status={run.status} />
							<SourceChip source={run.source} />
						</div>
						{run.error && (
							<div className="p-2 rounded-lg border border-[var(--color-red)]/30 bg-[var(--color-red-soft)] text-[11.5px] text-[var(--color-red)] break-all">
								{run.error}
							</div>
						)}
						<div className="space-y-1.5">
							{run.created_at && (
								<KV label={t("lineageCreatedAt", lang)}>
									{new Date(run.created_at).toLocaleString()}
								</KV>
							)}
							{run.seed && <KV label={t("lineageSeed", lang)}>{run.seed}</KV>}
							{run.parent_run && (
								<KV label={t("lineageParentRun", lang)}>
									<button
										type="button"
										onClick={() => onSelect(run.parent_run as string)}
										className="font-mono text-[var(--color-accent)] hover:underline"
									>
										{run.parent_run}
									</button>
								</KV>
							)}
							{run.code_commit && (
								<KV label={t("lineageCodeCommit", lang)}>
									<span className="font-mono">{run.code_commit}</span>
								</KV>
							)}
							{run.note && <KV label={t("lineageNote", lang)}>{run.note}</KV>}
						</div>

						{Object.keys(run.metrics).length > 0 && (
							<div>
								<div className={labelCls}>{t("lineageMetrics", lang)}</div>
								<div className="space-y-1 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] p-2.5">
									{Object.entries(run.metrics).map(([k, v]) => (
										<div key={k} className="flex items-baseline gap-2 text-[11.5px]">
											<span className="text-[var(--color-fg-3)] truncate">{k}</span>
											<span className="flex-1" />
											<span className="text-[var(--color-fg)] font-medium tabular break-all">
												{fmtVal(v)}
											</span>
										</div>
									))}
								</div>
							</div>
						)}

						{/* P0-3 unified science-output strip: the normalized, provenance-
						    labelled numeric conclusions for this run (count-up + deep-link
						    handoff), fed by the presentation bus. */}
						<ScienceOutputStrip sourceKind="run" sourceId={run.run_id} />

						{Object.keys(run.params).length > 0 && (
							<div>
								<div className={labelCls}>{t("lineageParams", lang)}</div>
								<div className="space-y-1 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] p-2.5">
									{Object.entries(run.params).map(([k, v]) => (
										<div key={k} className="flex items-baseline gap-2 text-[11.5px]">
											<span className="text-[var(--color-fg-3)] truncate">{k}</span>
											<span className="flex-1" />
											<span className="text-[var(--color-fg-2)] tabular break-all">
												{fmtVal(v)}
											</span>
										</div>
									))}
								</div>
							</div>
						)}

						<div>
							<div className={labelCls}>
								{t("lineageInputs", lang)} · {run.inputs.length}
							</div>
							<FileRefList refs={run.inputs} lang={lang} onSelect={onSelect} />
						</div>
						<div>
							<div className={labelCls}>
								{t("lineageOutputs", lang)} · {run.outputs.length}
							</div>
							<FileRefList refs={run.outputs} lang={lang} onSelect={onSelect} />
						</div>
					</>
				) : (
					<>
						<div className="space-y-1.5">
							<KV label="path">
								<span className="font-mono">{String(node.attrs.path ?? node.label)}</span>
							</KV>
							<KV label="sha256">
								<span
									className={`font-mono ${
										node.attrs.sha256 === "unknown"
											? "text-[var(--color-amber)]"
											: ""
									}`}
								>
									{node.attrs.sha256 === "unknown"
										? t("lineageShaUnknown", lang)
										: String(node.attrs.sha256 ?? "unknown")}
								</span>
							</KV>
						</div>
						{producedBy.length > 0 && (
							<div>
								<div className={labelCls}>{t("lineageOutputs", lang)}</div>
								<NodeIdList ids={producedBy} onSelect={onSelect} />
							</div>
						)}
						{consumedBy.length > 0 && (
							<div>
								<div className={labelCls}>{t("lineageInputs", lang)}</div>
								<NodeIdList ids={consumedBy} onSelect={onSelect} />
							</div>
						)}
					</>
				)}

				{/* Impact analysis */}
				<div className="pt-4 border-t border-[var(--color-line)]">
					<div className="flex items-center gap-2 mb-2">
						<GitBranch size={13} className="text-[var(--color-fg-3)]" />
						<span className={`${labelCls} mb-0 flex-1`}>
							{t("lineageImpact", lang)}
						</span>
						{impactLoading && <Loader2 size={12} className="animate-spin text-[var(--color-fg-4)]" />}
					</div>
					<div className="flex items-center gap-2 mb-2">
						<Segmented
							value={direction}
							onChange={(v) => onDirection(v as "downstream" | "upstream")}
							options={[
								{
									value: "downstream",
									label: t("lineageDownstream", lang),
									icon: <ArrowDownRight size={12} />,
								},
								{
									value: "upstream",
									label: t("lineageUpstream", lang),
									icon: <ArrowUpLeft size={12} />,
								},
							]}
						/>
					</div>
					<div className="flex items-center gap-2 mb-2.5">
						<span className="text-[11px] text-[var(--color-fg-3)]">
							{t("lineageMaxDepth", lang)}
						</span>
						<input
							value={maxDepth}
							onChange={(e) => onMaxDepth(e.target.value.replace(/[^0-9]/g, ""))}
							placeholder="∞"
							inputMode="numeric"
							className={`${inputCls} w-[64px] py-1 text-center`}
						/>
					</div>

					{impact && !impact.found ? (
						<div className="text-[11.5px] text-[var(--color-fg-4)]">
							{t("lineageNotFound", lang)}
						</div>
					) : impact && impact.reachable.length === 0 ? (
						<div className="text-[11.5px] text-[var(--color-fg-4)]">
							{t("lineageNoImpact", lang)}
						</div>
					) : (
						<>
							{impact?.truncated && (
								<div className="flex items-center gap-1.5 mb-2 text-[11px] text-[var(--color-amber)]">
									<AlertTriangle size={12} />
									{t("lineageTruncated", lang)}
								</div>
							)}
							<ul className="space-y-1">
								{reachableByDepth.map(({ id, depth }) => {
									const n = graph?.nodes.find((x) => x.id === id);
									return (
										<li key={id}>
											<button
												type="button"
												onClick={() => onSelect(id)}
												className="w-full text-left flex items-center gap-1.5 px-2 py-1 rounded-md border border-[var(--color-line)] bg-[var(--color-surface-2)] hover:border-[var(--color-accent)]/50 transition-colors"
											>
												<span className="text-[9.5px] tabular text-[var(--color-fg-4)] w-4 flex-shrink-0">
													{depth}
												</span>
												{n?.kind === "run" ? (
													<FlaskConical size={11} className="text-[var(--color-accent)] flex-shrink-0" />
												) : (
													<FileText size={11} className="text-[var(--color-fg-3)] flex-shrink-0" />
												)}
												<span className="text-[11px] text-[var(--color-fg-2)] truncate flex-1">
													{n?.label ?? id}
												</span>
											</button>
										</li>
									);
								})}
							</ul>
						</>
					)}
				</div>
			</div>
		</aside>
	);
}

function NodeIdList({
	ids,
	onSelect,
}: {
	ids: string[];
	onSelect: (id: string) => void;
}) {
	return (
		<ul className="space-y-1">
			{ids.map((id) => (
				<li key={id}>
					<button
						type="button"
						onClick={() => onSelect(id)}
						className="w-full text-left px-2 py-1 rounded-md border border-[var(--color-line)] bg-[var(--color-surface-2)] hover:border-[var(--color-line-strong)] transition-colors text-[11px] text-[var(--color-accent)] font-mono truncate"
					>
						{id}
					</button>
				</li>
			))}
		</ul>
	);
}