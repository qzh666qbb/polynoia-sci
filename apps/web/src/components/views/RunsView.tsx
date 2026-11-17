/** RunsView — 扫描与对比 (ErgalicsStudio P1-3)
 *
 * 接 P0-1 实验台账的两个只读分析面：
 * - A/B 对比：选两次已记录运行,按键集并集做结构差异（params/metrics）+ 数值差。
 * - 参数扫描：读 experiment-design/run 技能写出的 analysis/sweep-*.json 产物,
 *   展示参数组合（grid/list/LHS）与响应面（1 轴均值折线 / 2 轴均值热力）。
 *
 * 诚实边界（与后端 research/sweep.py 一致,原样展示后端 label）：
 * - A/B 是键集结构差异,非统计显著性;数值差仅供参考,不暗示优劣。
 * - 扫描只生成组合不执行;LLM 逐格扫描须先过预算门禁（G6）。
 * - 响应面是已采样组合的均值聚合,非拟合曲面;未采样组合留空不插值,非数值指标跳过。
 * 前端只读 + 解析,不执行扫描、不改台账、不伪造数值。
 *
 * 视觉：沿用系统暖纸编辑风 — 主题 token、语义状态色、font-display 标题、骨架屏与微动效。
 */
import {
	AlertTriangle,
	ArrowLeftRight,
	FileText,
	FlaskConical,
	Info,
	Loader2,
	RefreshCw,
	SlidersHorizontal,
} from "lucide-react";
import {
	type ReactNode,
	useCallback,
	useEffect,
	useMemo,
	useState,
} from "react";
import { api } from "../../lib/api";
import { type TKey, t } from "../../lib/i18n";
import {
	DIFF_SECTIONS,
	type DiffStatus,
	type RunDiff,
	diffRuns,
} from "../../lib/runDiff";
import {
	type SweepAxis,
	type SweepPlan,
	type SweepSurface,
	parseSweepPlan,
	parseSweepSurface,
	sweepArtifactKind,
} from "../../lib/sweep";
import type { LineageRun } from "../../lib/types";
import { useStore } from "../../store";

const CELL_CAP = 200;
const HEAT_CAP = 50;

const inputCls =
	"px-2.5 py-1.5 rounded-lg border border-[var(--color-line-strong)] bg-[var(--color-bg)] text-[12px] text-[var(--color-fg)] outline-none focus:border-[var(--color-accent)] transition-colors";

const DIFF_STATUS_KEY: Record<DiffStatus, TKey> = {
	same: "runsDiffSame",
	changed: "runsDiffChanged",
	added: "runsDiffAdded",
	removed: "runsDiffRemoved",
};

const DIFF_STATUS_STYLE: Record<DiffStatus, string> = {
	same: "bg-[var(--color-surface-3)] text-[var(--color-fg-3)]",
	changed: "bg-[var(--color-amber-soft)] text-[var(--color-amber)]",
	added: "bg-[var(--color-green-soft)] text-[var(--color-green)]",
	removed: "bg-[var(--color-red-soft)] text-[var(--color-red)]",
};

const DIFF_ROW_TONE: Record<DiffStatus, string> = {
	same: "",
	changed: "bg-[var(--color-amber-soft)]/25",
	added: "bg-[var(--color-green-soft)]/25",
	removed: "bg-[var(--color-red-soft)]/25",
};

function num(v: unknown): v is number {
	return typeof v === "number" && Number.isFinite(v);
}

function fmtVal(v: unknown): string {
	if (v === null || v === undefined) return "—";
	if (typeof v === "object") return JSON.stringify(v);
	return String(v);
}

function fmtDelta(d: number | null): string {
	if (d === null) return "—";
	const r = Math.abs(d) >= 100 ? Math.round(d) : Number(d.toFixed(4));
	return d > 0 ? `+${r}` : `${r}`;
}

/** Order axis values like the server's _sort_key: numeric first (numerically),
 *  then everything else lexically by str. Keeps mixed/categorical axes stable. */
function axisSort(a: unknown, b: unknown): number {
	const an = num(a);
	const bn = num(b);
	if (an && bn) return a - b;
	if (an) return -1;
	if (bn) return 1;
	return String(a).localeCompare(String(b));
}

function uniqSorted(values: unknown[]): unknown[] {
	const seen = new Map<string, unknown>();
	for (const v of values) {
		const k = JSON.stringify(v);
		if (!seen.has(k)) seen.set(k, v);
	}
	return [...seen.values()].sort(axisSort);
}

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

function HonestBanner({ text }: { text: string }) {
	return (
		<div className="flex items-start gap-2 px-3 py-2 rounded-lg border border-[var(--color-amber)]/25 bg-[var(--color-amber-soft)]/40 text-[11.5px] text-[var(--color-amber)]">
			<Info size={13} className="mt-0.5 flex-shrink-0" />
			<span>{text}</span>
		</div>
	);
}

function Chip({
	children,
	tone,
}: {
	children: ReactNode;
	tone?: "amber";
}) {
	return (
		<span
			className={`px-2 py-0.5 rounded-full text-[11px] border tabular ${
				tone === "amber"
					? "bg-[var(--color-amber-soft)] text-[var(--color-amber)] border-[var(--color-amber)]/30"
					: "bg-[var(--color-surface-2)] text-[var(--color-fg-2)] border-[var(--color-line)]"
			}`}
		>
			{children}
		</span>
	);
}

function DiffStatusBadge({ status }: { status: DiffStatus }) {
	const lang = useStore((s) => s.lang);
	return (
		<span
			className={`inline-flex items-center px-2 py-0.5 rounded-full text-[10.5px] font-medium flex-shrink-0 ${DIFF_STATUS_STYLE[status]}`}
		>
			{t(DIFF_STATUS_KEY[status], lang)}
		</span>
	);
}

function EmptyState({ icon, text }: { icon: ReactNode; text: string }) {
	return (
		<div className="grid place-items-center py-16 anim-fade-up">
			<div className="text-center max-w-[380px]">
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
				<div key={i} className="skeleton h-[52px] rounded-lg" />
			))}
		</div>
	);
}

function RunPicker({
	runs,
	value,
	onChange,
	placeholder,
}: {
	runs: LineageRun[];
	value: string | null;
	onChange: (id: string) => void;
	placeholder: string;
}) {
	return (
		<select
			value={value ?? ""}
			onChange={(e) => onChange(e.target.value)}
			className={`${inputCls} max-w-[240px]`}
		>
			<option value="" disabled>
				{placeholder}
			</option>
			{runs.map((r) => (
				<option key={r.run_id} value={r.run_id}>
					{r.label} · {r.run_id.slice(0, 10)}
				</option>
			))}
		</select>
	);
}

type Artifact =
	| { kind: "plan"; plan: SweepPlan }
	| { kind: "surface"; surface: SweepSurface }
	| { kind: "error"; error: string };

export function RunsView() {
	const lang = useStore((s) => s.lang);
	const activeWorkspaceId = useStore((s) => s.activeWorkspaceId);
	const workspaces = useStore((s) => s.workspaces);

	const [runs, setRuns] = useState<LineageRun[]>([]);
	const [artifacts, setArtifacts] = useState<{ name: string; path: string }[]>(
		[],
	);
	const [loading, setLoading] = useState(true);
	const [err, setErr] = useState<string | null>(null);
	const [mode, setMode] = useState<"diff" | "sweep">("diff");
	const [aId, setAId] = useState<string | null>(null);
	const [bId, setBId] = useState<string | null>(null);
	const [selectedPath, setSelectedPath] = useState<string | null>(null);
	const [artifact, setArtifact] = useState<Artifact | null>(null);
	const [artifactLoading, setArtifactLoading] = useState(false);

	const wsId = activeWorkspaceId;
	const wsName = workspaces.find((w) => w.id === activeWorkspaceId)?.name;

	const reload = useCallback(async () => {
		setLoading(true);
		setErr(null);
		try {
			const [r, files] = await Promise.all([
				api.listLineageRuns({ workspaceId: wsId }),
				wsId
					? api.workspaceFiles(wsId, "analysis").catch(() => null)
					: Promise.resolve(null),
			]);
			setRuns(r.runs);
			const found = (files?.entries ?? [])
				.filter((e) => e.type === "file" && /^sweep-.*\.json$/.test(e.name))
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

	// Default the A/B selectors to the first two runs; keep a valid selection
	// across reloads, fall back when the chosen run is no longer in the ledger.
	useEffect(() => {
		if (runs.length === 0) {
			setAId(null);
			setBId(null);
			return;
		}
		setAId((prev) =>
			prev && runs.some((r) => r.run_id === prev) ? prev : runs[0].run_id,
		);
		setBId((prev) =>
			prev && runs.some((r) => r.run_id === prev)
				? prev
				: (runs[1]?.run_id ?? runs[0].run_id),
		);
	}, [runs]);

	useEffect(() => {
		if (artifacts.length === 0) {
			setSelectedPath(null);
			return;
		}
		setSelectedPath((prev) =>
			prev && artifacts.some((a) => a.path === prev) ? prev : artifacts[0].path,
		);
	}, [artifacts]);

	// Read + parse the selected sweep artifact lazily (honest rejection on bad shape).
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
				const kind = sweepArtifactKind(content);
				if (kind === "plan") {
					const res = parseSweepPlan(content);
					setArtifact(
						res.ok
							? { kind: "plan", plan: res.value }
							: { kind: "error", error: res.error },
					);
				} else if (kind === "surface") {
					const res = parseSweepSurface(content);
					setArtifact(
						res.ok
							? { kind: "surface", surface: res.value }
							: { kind: "error", error: res.error },
					);
				} else {
					setArtifact({ kind: "error", error: "not a sweep artifact" });
				}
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

	const aRun = runs.find((r) => r.run_id === aId) ?? null;
	const bRun = runs.find((r) => r.run_id === bId) ?? null;
	const diff = useMemo(
		() =>
			aRun && bRun
				? diffRuns(
						{ params: aRun.params, metrics: aRun.metrics },
						{ params: bRun.params, metrics: bRun.metrics },
					)
				: null,
		[aRun, bRun],
	);

	return (
		<main className="flex-1 flex flex-col min-w-0 bg-[var(--color-bg)]">
			{/* Header */}
			<div className="flex-shrink-0 border-b border-[var(--color-line)] bg-[var(--color-surface)]">
				<div className="flex items-center gap-2.5 px-5 pt-3.5 pb-2.5">
					<FlaskConical size={17} className="text-[var(--color-accent)]" />
					<h1 className="font-display text-[17px] font-medium tracking-wide text-[var(--color-fg)]">
						{t("runs", lang)}
					</h1>
					<span className="text-[11px] text-[var(--color-fg-3)] bg-[var(--color-surface-2)] rounded-full px-2 py-0.5 tabular">
						{runs.length} {t("lineageRunCountSuffix", lang)}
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
				<div className="flex items-center gap-2 px-5 pb-3 flex-wrap">
					<Segmented
						value={mode}
						onChange={(v) => setMode(v as "diff" | "sweep")}
						options={[
							{
								value: "diff",
								label: t("runsModeDiff", lang),
								icon: <ArrowLeftRight size={12} />,
							},
							{
								value: "sweep",
								label: t("runsModeSweep", lang),
								icon: <SlidersHorizontal size={12} />,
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

			{mode === "diff" && (
				<div className="flex-shrink-0 px-5 py-2 border-b border-[var(--color-line)]">
					<HonestBanner text={t("runsDiffHonest", lang)} />
				</div>
			)}

			{/* Body */}
			<div className="flex-1 flex min-h-0">
				{mode === "diff" ? (
					<div className="flex-1 overflow-auto min-w-0">
						{err && <ErrBox text={err} />}
						{loading ? (
							<Skeleton />
						) : !wsId ? (
							<EmptyState
								icon={
									<SlidersHorizontal
										size={24}
										className="text-[var(--color-fg-4)]"
									/>
								}
								text={t("runsNoWorkspace", lang)}
							/>
						) : runs.length < 2 ? (
							<EmptyState
								icon={
									<ArrowLeftRight
										size={24}
										className="text-[var(--color-fg-4)]"
									/>
								}
								text={t("runsDiffEmpty", lang)}
							/>
						) : (
							<div className="px-4 py-3 space-y-3">
								<div className="flex items-center gap-2 flex-wrap">
									<RunPicker
										runs={runs}
										value={aId}
										onChange={setAId}
										placeholder={t("runsDiffSelectA", lang)}
									/>
									<ArrowLeftRight
										size={14}
										className="text-[var(--color-fg-4)] flex-shrink-0"
									/>
									<RunPicker
										runs={runs}
										value={bId}
										onChange={setBId}
										placeholder={t("runsDiffSelectB", lang)}
									/>
									<div className="flex-1" />
									{diff && <DiffCounts diff={diff} />}
								</div>
								{diff && <DiffTable diff={diff} />}
							</div>
						)}
					</div>
				) : (
					<>
						<aside className="w-[240px] flex-shrink-0 border-r border-[var(--color-line)] overflow-y-auto bg-[var(--color-surface)]">
							<div className="px-3 py-2.5 border-b border-[var(--color-line)] text-[11px] font-medium text-[var(--color-fg-3)]">
								{t("runsSweepArtifacts", lang)} · {artifacts.length}
							</div>
							{loading ? (
								<div className="p-2 space-y-1.5">
									{[0, 1, 2].map((i) => (
										<div key={i} className="skeleton h-[34px] rounded-md" />
									))}
								</div>
							) : artifacts.length === 0 ? (
								<div className="px-3 py-4 text-[11.5px] text-[var(--color-fg-4)]">
									{wsId
										? t("runsSweepEmptyShort", lang)
										: t("runsNoWorkspace", lang)}
								</div>
							) : (
								<ul className="p-2 space-y-1">
									{artifacts.map((a, i) => (
										<li
											key={a.path}
											className="anim-stagger"
											style={{ animationDelay: `${Math.min(i, 10) * 25}ms` }}
										>
											<button
												type="button"
												onClick={() => setSelectedPath(a.path)}
												className={`w-full text-left flex items-center gap-1.5 px-2 py-1.5 rounded-md border transition-colors ${
													selectedPath === a.path
														? "border-[var(--color-accent)] bg-[var(--color-accent-soft)]/40"
														: "border-[var(--color-line)] bg-[var(--color-surface-2)] hover:border-[var(--color-line-strong)]"
												}`}
											>
												<FileText
													size={12}
													className="text-[var(--color-fg-3)] flex-shrink-0"
												/>
												<span className="text-[11px] text-[var(--color-fg-2)] truncate font-mono">
													{a.name}
												</span>
											</button>
										</li>
									))}
								</ul>
							)}
						</aside>
						<div className="flex-1 overflow-auto min-w-0">
							{err && <ErrBox text={err} />}
							{loading ? (
								<Skeleton />
							) : !wsId ? (
								<EmptyState
									icon={
										<SlidersHorizontal
											size={24}
											className="text-[var(--color-fg-4)]"
										/>
									}
									text={t("runsNoWorkspace", lang)}
								/>
							) : artifacts.length === 0 ? (
								<EmptyState
									icon={
										<FileText size={24} className="text-[var(--color-fg-4)]" />
									}
									text={t("runsSweepEmpty", lang)}
								/>
							) : artifactLoading ? (
								<div className="grid place-items-center py-16">
									<Loader2
										size={20}
										className="animate-spin text-[var(--color-fg-4)]"
									/>
								</div>
							) : artifact?.kind === "error" ? (
								<div className="px-4 py-3">
									<ErrBox
										text={`${t("runsArtifactInvalid", lang)}: ${artifact.error}`}
									/>
								</div>
							) : artifact?.kind === "plan" ? (
								<PlanView plan={artifact.plan} />
							) : artifact?.kind === "surface" ? (
								<SurfaceView surface={artifact.surface} />
							) : (
								<EmptyState
									icon={
										<FileText size={24} className="text-[var(--color-fg-4)]" />
									}
									text={t("runsSweepNoSelection", lang)}
								/>
							)}
						</div>
					</>
				)}
			</div>
		</main>
	);
}

function ErrBox({ text }: { text: string }) {
	return (
		<div className="mx-4 mt-3 p-3 rounded-lg border border-[var(--color-red)]/30 bg-[var(--color-red-soft)] text-[12px] text-[var(--color-red)] break-all">
			{text}
		</div>
	);
}

function DiffCounts({ diff }: { diff: RunDiff }) {
	const lang = useStore((s) => s.lang);
	return (
		<div className="flex items-center gap-1.5 flex-wrap">
			{(["changed", "added", "removed", "same"] as DiffStatus[]).map((s) => (
				<span
					key={s}
					className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10.5px] font-medium tabular ${DIFF_STATUS_STYLE[s]}`}
				>
					{diff.counts[s]} {t(DIFF_STATUS_KEY[s], lang)}
				</span>
			))}
		</div>
	);
}

function DiffTable({ diff }: { diff: RunDiff }) {
	const lang = useStore((s) => s.lang);
	if (diff.entries.length === 0)
		return (
			<div className="text-[12px] text-[var(--color-fg-4)] py-6 text-center">
				{t("runsDiffNoKeys", lang)}
			</div>
		);
	return (
		<div className="space-y-3">
			{DIFF_SECTIONS.map((section) => {
				const rows = diff.entries.filter((e) => e.section === section);
				if (rows.length === 0) return null;
				return (
					<div
						key={section}
						className="rounded-lg border border-[var(--color-line)] overflow-hidden anim-fade-up"
					>
						<div className="px-2.5 py-1.5 bg-[var(--color-surface-2)] border-b border-[var(--color-line)] text-[11px] font-medium text-[var(--color-fg-3)]">
							{t(
								section === "params" ? "lineageParams" : "lineageMetrics",
								lang,
							)}{" "}
							· {rows.length}
						</div>
						<div className="overflow-auto">
							<table className="w-full text-[11.5px] border-collapse">
								<thead>
									<tr className="text-[var(--color-fg-3)] text-left">
										<th className="px-2.5 py-1.5 font-medium">
											{t("runsDiffKey", lang)}
										</th>
										<th className="px-2.5 py-1.5 font-medium">
											{t("runsDiffA", lang)}
										</th>
										<th className="px-2.5 py-1.5 font-medium">
											{t("runsDiffB", lang)}
										</th>
										<th className="px-2.5 py-1.5 font-medium text-right">
											{t("runsDiffDelta", lang)}
										</th>
										<th className="px-2.5 py-1.5 font-medium">
											{t("runsDiffStatus", lang)}
										</th>
									</tr>
								</thead>
								<tbody>
									{rows.map((e) => (
										<tr
											key={e.key}
											className={`border-t border-[var(--color-line)] ${DIFF_ROW_TONE[e.status]}`}
										>
											<td className="px-2.5 py-1.5 font-mono text-[var(--color-fg-2)] break-all">
												{e.key}
											</td>
											<td className="px-2.5 py-1.5 tabular text-[var(--color-fg-3)] break-all">
												{fmtVal(e.a_value)}
											</td>
											<td className="px-2.5 py-1.5 tabular text-[var(--color-fg)] break-all">
												{fmtVal(e.b_value)}
											</td>
											<td className="px-2.5 py-1.5 tabular text-right text-[var(--color-fg-2)] whitespace-nowrap">
												{fmtDelta(e.delta)}
											</td>
											<td className="px-2.5 py-1.5">
												<DiffStatusBadge status={e.status} />
											</td>
										</tr>
									))}
								</tbody>
							</table>
						</div>
					</div>
				);
			})}
		</div>
	);
}

function AxisChip({ axis }: { axis: SweepAxis }) {
	const detail = axis.values
		? `${axis.values.length}`
		: axis.low !== undefined && axis.high !== undefined
			? `${axis.low}…${axis.high}`
			: "";
	return (
		<span className="px-2 py-0.5 rounded bg-[var(--color-surface-2)] border border-[var(--color-line)] text-[11px] text-[var(--color-fg-2)] font-mono">
			{axis.name}
			{detail && <span className="text-[var(--color-fg-4)]"> · {detail}</span>}
		</span>
	);
}

function PlanView({ plan }: { plan: SweepPlan }) {
	const lang = useStore((s) => s.lang);
	const keys = useMemo(
		() => [...new Set(plan.cells.flatMap((c) => Object.keys(c.params)))].sort(),
		[plan],
	);
	const shown = plan.cells.slice(0, CELL_CAP);
	return (
		<div className="px-4 py-3 space-y-3 anim-fade-up">
			<HonestBanner text={plan.label || t("runsSweepHonest", lang)} />
			<div className="flex items-center gap-1.5 flex-wrap">
				<Chip>
					{t("runsSweepMethod", lang)}: {plan.method}
				</Chip>
				<Chip>
					{plan.n_cells} {t("runsSweepCellsSuffix", lang)}
				</Chip>
				{plan.seed !== null && (
					<Chip>
						{t("runsSweepSeed", lang)}: {plan.seed}
					</Chip>
				)}
				{plan.resume && (
					<Chip>
						{t("runsSweepResume", lang)}: {plan.resume.n_done}{" "}
						{t("runsSweepDone", lang)} / {plan.resume.n_pending}{" "}
						{t("runsSweepPending", lang)}
					</Chip>
				)}
			</div>
			{plan.axes.length > 0 && (
				<div className="flex items-center gap-1.5 flex-wrap">
					<span className="text-[11px] text-[var(--color-fg-3)]">
						{t("runsSweepAxes", lang)}:
					</span>
					{plan.axes.map((a) => (
						<AxisChip key={a.name} axis={a} />
					))}
				</div>
			)}
			{plan.cells.length === 0 ? (
				<div className="text-[12px] text-[var(--color-fg-4)] py-6 text-center">
					{t("runsSweepNoCells", lang)}
				</div>
			) : (
				<div className="rounded-lg border border-[var(--color-line)] overflow-hidden">
					<div className="overflow-auto max-h-[440px]">
						<table className="w-full text-[11.5px] border-collapse">
							<thead className="sticky top-0 bg-[var(--color-surface-2)]">
								<tr className="text-[var(--color-fg-3)] text-left">
									<th className="px-2.5 py-1.5 font-medium text-[var(--color-fg-4)]">
										#
									</th>
									{keys.map((k) => (
										<th key={k} className="px-2.5 py-1.5 font-medium font-mono">
											{k}
										</th>
									))}
									<th className="px-2.5 py-1.5 font-medium">
										{t("runsSweepCellKey", lang)}
									</th>
								</tr>
							</thead>
							<tbody>
								{shown.map((c, i) => (
									<tr
										key={c.cell_key}
										className="border-t border-[var(--color-line)]"
									>
										<td className="px-2.5 py-1.5 tabular text-[var(--color-fg-4)]">
											{i + 1}
										</td>
										{keys.map((k) => (
											<td
												key={k}
												className="px-2.5 py-1.5 tabular text-[var(--color-fg-2)] break-all"
											>
												{fmtVal(c.params[k])}
											</td>
										))}
										<td className="px-2.5 py-1.5 font-mono text-[10px] text-[var(--color-fg-4)]">
											{c.cell_key.slice(0, 12)}
										</td>
									</tr>
								))}
							</tbody>
						</table>
					</div>
					{plan.cells.length > CELL_CAP && (
						<div className="px-2.5 py-1.5 text-[10.5px] text-[var(--color-amber)] border-t border-[var(--color-line)] flex items-center gap-1.5">
							<AlertTriangle size={11} />
							{t("runsSweepTruncated", lang)}
						</div>
					)}
				</div>
			)}
		</div>
	);
}

function SurfaceView({ surface }: { surface: SweepSurface }) {
	const lang = useStore((s) => s.lang);
	const is2d = surface.y_axis !== null;
	return (
		<div className="px-4 py-3 space-y-3 anim-fade-up">
			<HonestBanner text={surface.label || t("runsSurfaceHonest", lang)} />
			<div className="flex items-center gap-1.5 flex-wrap">
				<Chip>
					<span className="font-mono">
						{surface.x_axis}
						{is2d ? ` × ${surface.y_axis}` : ""} → {surface.metric}
					</span>
				</Chip>
				<Chip>
					{surface.n_used} {t("runsSurfaceUsed", lang)}
				</Chip>
				{surface.n_skipped > 0 && (
					<Chip tone="amber">
						{surface.n_skipped} {t("runsSurfaceSkipped", lang)}
					</Chip>
				)}
			</div>
			{surface.points.length === 0 ? (
				<div className="text-[12px] text-[var(--color-fg-4)] py-6 text-center">
					{t("runsSurfaceEmpty", lang)}
				</div>
			) : is2d ? (
				<SurfaceHeat surface={surface} />
			) : (
				<SurfaceLine surface={surface} />
			)}
		</div>
	);
}

const LINE_W = 600;
const LINE_H = 240;
const LINE_PAD = 44;

function SurfaceLine({ surface }: { surface: SweepSurface }) {
	const lang = useStore((s) => s.lang);
	const pts = surface.points;
	const numericX = pts.every((p) => num(p.x));
	const xs = pts.map((p) => (num(p.x) ? p.x : 0));
	const minX = Math.min(...xs);
	const maxX = Math.max(...xs);
	const means = pts.map((p) => p.mean);
	const minM = Math.min(...means);
	const maxM = Math.max(...means);
	const innerW = LINE_W - LINE_PAD * 2;
	const innerH = LINE_H - LINE_PAD * 2;
	const xOf = (p: (typeof pts)[number], i: number) => {
		if (numericX && maxX > minX && num(p.x))
			return LINE_PAD + ((p.x - minX) / (maxX - minX)) * innerW;
		const frac = pts.length > 1 ? i / (pts.length - 1) : 0.5;
		return LINE_PAD + frac * innerW;
	};
	const yOf = (m: number) =>
		maxM > minM
			? LINE_H - LINE_PAD - ((m - minM) / (maxM - minM)) * innerH
			: LINE_H / 2;
	const poly = pts.map((p, i) => `${xOf(p, i)},${yOf(p.mean)}`).join(" ");
	return (
		<div className="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] p-3">
			<div className="text-[11px] text-[var(--color-fg-3)] mb-1">
				{t("runsSurfaceLine", lang)}
			</div>
			<svg
				viewBox={`0 0 ${LINE_W} ${LINE_H}`}
				className="w-full max-w-[640px]"
				role="img"
				aria-label={`${surface.metric} vs ${surface.x_axis}`}
			>
				{/* frame */}
				<line
					x1={LINE_PAD}
					y1={LINE_H - LINE_PAD}
					x2={LINE_W - LINE_PAD}
					y2={LINE_H - LINE_PAD}
					stroke="var(--color-line-strong)"
					strokeWidth={1}
				/>
				<line
					x1={LINE_PAD}
					y1={LINE_PAD}
					x2={LINE_PAD}
					y2={LINE_H - LINE_PAD}
					stroke="var(--color-line-strong)"
					strokeWidth={1}
				/>
				{/* mean polyline (sampled points only — no interpolation between absent combos) */}
				{pts.length > 1 && (
					<polyline
						points={poly}
						fill="none"
						stroke="var(--color-accent)"
						strokeWidth={1.75}
						strokeLinejoin="round"
					/>
				)}
				{pts.map((p, i) => (
					<circle
						key={`${JSON.stringify(p.x)}|${JSON.stringify(p.y)}`}
						cx={xOf(p, i)}
						cy={yOf(p.mean)}
						r={3}
						fill="var(--color-accent)"
					>
						<title>{`${fmtVal(p.x)}: ${t("runsSurfaceMean", lang)} ${p.mean} (n=${p.n}, ${p.min}…${p.max})`}</title>
					</circle>
				))}
				{/* tick labels */}
				<text
					x={LINE_PAD}
					y={LINE_H - LINE_PAD + 16}
					fontSize={10}
					fill="var(--color-fg-4)"
					textAnchor="middle"
				>
					{numericX ? fmtVal(minX) : fmtVal(pts[0]?.x)}
				</text>
				<text
					x={LINE_W - LINE_PAD}
					y={LINE_H - LINE_PAD + 16}
					fontSize={10}
					fill="var(--color-fg-4)"
					textAnchor="middle"
				>
					{numericX ? fmtVal(maxX) : fmtVal(pts[pts.length - 1]?.x)}
				</text>
				<text
					x={LINE_PAD - 6}
					y={LINE_PAD + 4}
					fontSize={10}
					fill="var(--color-fg-4)"
					textAnchor="end"
				>
					{fmtVal(maxM)}
				</text>
				<text
					x={LINE_PAD - 6}
					y={LINE_H - LINE_PAD + 4}
					fontSize={10}
					fill="var(--color-fg-4)"
					textAnchor="end"
				>
					{fmtVal(minM)}
				</text>
				<text
					x={LINE_W / 2}
					y={LINE_H - 6}
					fontSize={11}
					fill="var(--color-fg-3)"
					textAnchor="middle"
				>
					{surface.x_axis}
				</text>
				<text
					x={12}
					y={LINE_H / 2}
					fontSize={11}
					fill="var(--color-fg-3)"
					textAnchor="middle"
					transform={`rotate(-90 12 ${LINE_H / 2})`}
				>
					{surface.metric}
				</text>
			</svg>
		</div>
	);
}

function heatColor(t: number): string {
	const pct = Math.round(Math.max(0, Math.min(1, t)) * 100);
	return `color-mix(in srgb, var(--color-accent) ${pct}%, var(--color-surface-2))`;
}

const HATCH =
	"repeating-linear-gradient(45deg, var(--color-surface-2), var(--color-surface-2) 4px, var(--color-surface-3) 4px, var(--color-surface-3) 8px)";

function SurfaceHeat({ surface }: { surface: SweepSurface }) {
	const lang = useStore((s) => s.lang);
	const pts = surface.points;
	const xsAll = uniqSorted(pts.map((p) => p.x));
	const ysAll = uniqSorted(pts.map((p) => p.y));
	const xs = xsAll.slice(0, HEAT_CAP);
	const ys = ysAll.slice(0, HEAT_CAP);
	const byKey = new Map(
		pts.map((p) => [`${JSON.stringify(p.x)}|${JSON.stringify(p.y)}`, p]),
	);
	const means = pts.map((p) => p.mean);
	const minM = Math.min(...means);
	const maxM = Math.max(...means);
	const cell = 32;
	const labelW = 64;
	const truncated = xsAll.length > HEAT_CAP || ysAll.length > HEAT_CAP;
	return (
		<div className="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] p-3 space-y-2">
			<div className="text-[11px] text-[var(--color-fg-3)]">
				{t("runsSurfaceHeat", lang)}
			</div>
			<div className="overflow-auto">
				<div className="inline-block">
					<div className="flex">
						<div style={{ width: labelW }} className="flex-shrink-0" />
						{xs.map((x) => (
							<div
								key={JSON.stringify(x)}
								style={{ width: cell }}
								className="text-center text-[9px] text-[var(--color-fg-4)] font-mono truncate pb-1"
							>
								{fmtVal(x)}
							</div>
						))}
					</div>
					{ys.map((y) => (
						<div key={JSON.stringify(y)} className="flex items-center">
							<div
								style={{ width: labelW }}
								className="flex-shrink-0 text-right pr-1.5 text-[9px] text-[var(--color-fg-4)] font-mono truncate"
							>
								{fmtVal(y)}
							</div>
							{xs.map((x) => {
								const p = byKey.get(
									`${JSON.stringify(x)}|${JSON.stringify(y)}`,
								);
								const intensity = p
									? maxM > minM
										? (p.mean - minM) / (maxM - minM)
										: 0.5
									: 0;
								return (
									<div
										key={JSON.stringify(x)}
										style={{
											width: cell,
											height: cell,
											background: p ? heatColor(intensity) : HATCH,
										}}
										className="border border-[var(--color-bg)] grid place-items-center"
										title={
											p
												? `${fmtVal(x)} × ${fmtVal(y)}: ${t("runsSurfaceMean", lang)} ${p.mean} (n=${p.n})`
												: `${fmtVal(x)} × ${fmtVal(y)}: ${t("runsSurfaceAbsent", lang)}`
										}
									>
										{!p && (
											<span className="text-[9px] text-[var(--color-fg-4)]">
												·
											</span>
										)}
									</div>
								);
							})}
						</div>
					))}
				</div>
			</div>
			{/* legend: mean low → high */}
			<div className="flex items-center gap-2 text-[10px] text-[var(--color-fg-4)]">
				<span className="tabular">{fmtVal(minM)}</span>
				<span
					className="h-2.5 w-[120px] rounded-full border border-[var(--color-line)]"
					style={{
						background:
							"linear-gradient(90deg, var(--color-surface-2), var(--color-accent))",
					}}
				/>
				<span className="tabular">{fmtVal(maxM)}</span>
				<span className="ml-1">{t("runsSurfaceMean", lang)}</span>
				<span className="ml-3 inline-flex items-center gap-1">
					<span
						className="w-3 h-3 rounded-sm border border-[var(--color-line)]"
						style={{ background: HATCH }}
					/>
					{t("runsSurfaceAbsent", lang)}
				</span>
			</div>
			{truncated && (
				<div className="text-[10.5px] text-[var(--color-amber)] flex items-center gap-1.5">
					<AlertTriangle size={11} />
					{t("runsSurfaceGridTruncated", lang)}
				</div>
			)}
		</div>
	);
}
