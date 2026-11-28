/** TraceView — 执行轨迹观察面 (NodeVerdict P0-1 / P0-2).
 *
 * 一次 Run 里各 Attempt/Effect 的时间分布（瀑布）与因果链（DAG）。数据全部来自
 * 后端受治理投影（runtime/trace_view.py 经 TraceProjection 治理层，不裸读台账）：
 * 前端只读 + 呈现，绝不绕过 projection_level 泄露治理明细。
 *
 * 第三模式「事件差分」(P0-2) 是按项目（workspace）读 analysis/trace-diff-*.json
 * 产物的只读面板（TraceDiffPanel），与按会话的瀑布/DAG 不同源：产物索引指向传入
 * diff_traces 的事件序列而非投影 span，故对齐分叉事件，绝不叠加到实时瀑布上。
 *
 * 诚实边界（与后端映射器一致，原样呈现）：
 * - causation 缺失的边标 low 置信度虚线（gap-healed），绝不画成实线声明父边。
 * - 投影级（status/summary/governed_detail）决定可见字段；此处只能请求更窄视图。
 * - 未闭合/无法配对的操作用点标记 + 「时长未知」，不伪造 0ms。
 * - 虚拟根只存在于因果层，绝不出现在瀑布 span 中；降级（愈合/孤儿/环）可计数。
 *
 * 视觉：沿用系统暖纸编辑风 — 主题 token、语义状态色、font-display 标题、骨架屏。
 */
import { Activity, ArrowLeftRight, FileUp, Info, Loader2, MessagesSquare, RefreshCw, Waypoints } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useState } from "react";
import { CausalDagView } from "../trace/CausalDagView";
import { TraceImportPanel } from "../trace/TraceImportPanel";
import { TraceDiffPanel } from "../trace/TraceDiffPanel";
import { TraceWaterfall } from "../trace/TraceWaterfall";
import { api } from "../../lib/api";
import { type TKey, t } from "../../lib/i18n";
import type { TraceProjectionLevel, TraceViewData } from "../../lib/types";
import { useStore } from "../../store";

const LEVEL_KEY: Record<TraceProjectionLevel, TKey> = {
	status: "traceLevelStatus",
	summary: "traceLevelSummary",
	governed_detail: "traceLevelDetail",
};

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

function Banner({ text, tone = "amber" }: { text: string; tone?: "amber" | "fg" }) {
	const cls =
		tone === "amber"
			? "border-[var(--color-amber)]/25 bg-[var(--color-amber-soft)]/40 text-[var(--color-amber)]"
			: "border-[var(--color-line)] bg-[var(--color-surface-2)] text-[var(--color-fg-3)]";
	return (
		<div className={`flex items-start gap-2 px-3 py-1.5 rounded-lg border text-[11.5px] ${cls}`}>
			<Info size={13} className="mt-0.5 flex-shrink-0" />
			<span>{text}</span>
		</div>
	);
}

export function TraceView() {
	const lang = useStore((s) => s.lang);
	const activeConvId = useStore((s) => s.activeConvId);

	const [data, setData] = useState<TraceViewData | null>(null);
	const [loading, setLoading] = useState(true);
	const [err, setErr] = useState<string | null>(null);
	const [level, setLevel] = useState<TraceProjectionLevel>("governed_detail");
	const [mode, setMode] = useState<"waterfall" | "dag" | "diff" | "import">("waterfall");

	const convId = activeConvId;
	// Waterfall/DAG are conv-scoped (governed projection); diff is project-scoped;
	// import is an external file view, independent of any conversation.
	const convScoped = mode === "waterfall" || mode === "dag";

	const [convTitle, setConvTitle] = useState<string | null>(null);
	useEffect(() => {
		if (!convId) {
			setConvTitle(null);
			return;
		}
		let cancelled = false;
		api
			.getConv(convId)
			.then((c) => {
				if (!cancelled) setConvTitle(c.title);
			})
			.catch(() => {
				if (!cancelled) setConvTitle(null);
			});
		return () => {
			cancelled = true;
		};
	}, [convId]);

	const reload = useCallback(async () => {
		if (!convId) {
			setData(null);
			setLoading(false);
			return;
		}
		setLoading(true);
		setErr(null);
		try {
			const view = await api.getConvTraceView(convId, { level });
			setData(view);
		} catch (e) {
			setErr(String(e instanceof Error ? e.message : e));
		} finally {
			setLoading(false);
		}
	}, [convId, level]);

	useEffect(() => {
		void reload();
	}, [reload]);

	const stats = data?.stats;
	const gapHeal = stats?.gap_heal_count ?? 0;
	const skew = stats?.skew_corrected_count ?? 0;
	const orphan = stats?.orphan_count ?? 0;

	return (
		<main className="flex-1 flex flex-col min-w-0 bg-[var(--color-bg)]">
			{/* Header */}
			<div className="flex-shrink-0 border-b border-[var(--color-line)] bg-[var(--color-surface)]">
				<div className="flex items-center gap-2.5 px-5 pt-3.5 pb-2.5">
					<Activity size={17} className="text-[var(--color-accent)]" />
					<h1 className="font-display text-[17px] font-medium tracking-wide text-[var(--color-fg)]">
						{t("trace", lang)}
					</h1>
					{convScoped && data?.run_id && (
						<span className="text-[11px] text-[var(--color-fg-3)] bg-[var(--color-surface-2)] rounded-full px-2 py-0.5 font-mono tabular">
							{data.run_id}
						</span>
					)}
					{convScoped && convId && (
						<span
							className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border border-[var(--color-line-strong)] bg-[var(--color-surface-2)] text-[12px] text-[var(--color-fg-2)] max-w-[260px]"
							title={t("scopeConvHint", lang)}
						>
							<MessagesSquare size={13} className="flex-shrink-0" />
							<span className="text-[10.5px] opacity-70 flex-shrink-0">
								{t("scopeConv", lang)}
							</span>
							<span className="truncate font-medium">
								{convTitle ?? convId}
							</span>
						</span>
					)}
					<div className="flex-1" />
					{convScoped && (
						<button
							type="button"
							onClick={() => void reload()}
							aria-label={t("traceRefresh", lang)}
							className="p-2 rounded-lg border border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] hover:text-[var(--color-fg)] transition-colors"
						>
							<RefreshCw size={14} />
						</button>
					)}
				</div>
				<div className="flex items-center gap-2 px-5 pb-3 flex-wrap">
					<Segmented
						value={mode}
						onChange={(v) => setMode(v as "waterfall" | "dag" | "diff" | "import")}
						options={[
							{ value: "waterfall", label: t("traceWaterfall", lang), icon: <Activity size={12} /> },
							{ value: "dag", label: t("traceDag", lang), icon: <Waypoints size={12} /> },
							{ value: "diff", label: t("traceDiffMode", lang), icon: <ArrowLeftRight size={12} /> },
							{ value: "import", label: t("traceImportMode", lang), icon: <FileUp size={12} /> },
						]}
					/>
					{convScoped && (
						<>
							<span className="text-[11px] text-[var(--color-fg-4)] ml-1">{t("traceLevel", lang)}</span>
							<Segmented
								value={level}
								onChange={(v) => setLevel(v as TraceProjectionLevel)}
								options={(["status", "summary", "governed_detail"] as TraceProjectionLevel[]).map(
									(l) => ({ value: l, label: t(LEVEL_KEY[l], lang) }),
								)}
							/>
						</>
					)}
				</div>
			</div>

			{/* Honest disclosures — always visible, server-derived (conv-scoped modes). */}
			{convScoped && data && (
				<div className="flex-shrink-0 flex flex-col gap-1.5 px-5 py-2 border-b border-[var(--color-line)]">
					{data.mediation_enabled === false ? (
						<Banner text={t("traceDisabled", lang)} />
					) : data.run_id === null ? (
						<Banner text={t("traceNoRun", lang)} tone="fg" />
					) : (
						<>
							<Banner
								tone="fg"
								text={`${t("traceLevel", lang)}: ${
									data.projection_level ? t(LEVEL_KEY[data.projection_level], lang) : "—"
								}. ${t("traceLevelHint", lang)}`}
							/>
							{gapHeal > 0 && <Banner text={`${gapHeal}${t("traceGapHealBanner", lang)}`} />}
							{orphan > 0 && <Banner text={`${orphan}${t("traceOrphanBanner", lang)}`} />}
							{skew > 0 && <Banner text={`${skew}${t("traceSkewBanner", lang)}`} tone="fg" />}
						</>
					)}
				</div>
			)}

			{/* Body */}
			{mode === "import" ? (
				<TraceImportPanel />
			) : mode === "diff" ? (
				<TraceDiffPanel />
			) : !convId ? (
				<div className="flex-1 grid place-items-center text-[12.5px] text-[var(--color-fg-3)] px-6 text-center">
					{t("traceNoConv", lang)}
				</div>
			) : loading ? (
				<div className="flex-1 grid place-items-center text-[var(--color-fg-3)]">
					<Loader2 size={20} className="animate-spin" />
				</div>
			) : err ? (
				<div className="flex-1 grid place-items-center px-6">
					<div className="text-center text-[12.5px] text-[var(--color-red)]">
						{err}
						<button
							type="button"
							onClick={() => void reload()}
							className="block mx-auto mt-3 px-3 py-1.5 rounded-lg border border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)]"
						>
							{t("traceRefresh", lang)}
						</button>
					</div>
				</div>
			) : data ? (
				mode === "waterfall" ? (
					<TraceWaterfall data={data} />
				) : (
					<CausalDagView data={data} />
				)
			) : null}
		</main>
	);
}