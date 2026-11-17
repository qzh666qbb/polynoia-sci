/** CausalDagView — the causal DAG, the SINGLE source of truth (NodeVerdict P0-1).
 *
 * The waterfall is an ordered projection of THESE nodes; there is no second
 * "waterfall guesses its own parents" path (借鉴方案 §3.4). Layering derives from
 * DECLARED edges only (longest-path, computed in lib/traceView.dagLayers).
 *
 * Rendered with plain SVG + positioned cards, matching LineageView's convention
 * (the web app has no D3 dependency; adding one for a layered DAG is unnecessary).
 * Edge visual language reuses P0-4 bandStyle: DECLARED = solid green (fact),
 * GAP_HEALED = dashed amber (inferred). The virtual root is a causal-layer heal
 * anchor ONLY — explicitly never a waterfall span. Degradation is countable
 * (declared/gap-heal/orphan/cyclic), surfaced in the footer. React 18 safe.
 */
import { useMemo } from "react";
import { bandStyle } from "../../lib/confidence";
import { t } from "../../lib/i18n";
import { dagLayers, formatDuration } from "../../lib/traceView";
import type { TraceSpan, TraceViewData } from "../../lib/types";
import { useStore } from "../../store";
import { ConfidenceBadge } from "./ConfidenceBadge";

const COL_W = 184;
const NODE_H = 66;
const COL_GAP = 76;
const NODE_GAP = 16;
const PAD = 24;

type Placed = { span: TraceSpan; x: number; y: number };

function useLayout(data: TraceViewData) {
	return useMemo(() => {
		const { spans, edges } = data;
		const layers = dagLayers(spans, edges);
		const byLayer = new Map<number, TraceSpan[]>();
		for (const s of spans) {
			const l = layers.get(s.span_id) ?? 0;
			const bucket = byLayer.get(l);
			if (bucket) bucket.push(s);
			else byLayer.set(l, [s]);
		}
		const layerKeys = [...byLayer.keys()].sort((a, b) => a - b);
		const pos = new Map<string, { x: number; y: number }>();
		const placed: Placed[] = [];
		let maxRows = 0;
		// Column 0 is reserved for the virtual-root heal anchor; spans start at col 1.
		layerKeys.forEach((l, ci) => {
			const col = ci + 1;
			const nodes = (byLayer.get(l) ?? [])
				.slice()
				.sort((a, b) => a.start_ms - b.start_ms || a.trace_seq - b.trace_seq);
			maxRows = Math.max(maxRows, nodes.length);
			nodes.forEach((s, ri) => {
				const x = PAD + col * (COL_W + COL_GAP);
				const y = PAD + ri * (NODE_H + NODE_GAP);
				pos.set(s.span_id, { x, y });
				placed.push({ span: s, x, y });
			});
		});
		const cols = layerKeys.length + 1; // + virtual-root column
		const width = PAD * 2 + cols * COL_W + Math.max(0, cols - 1) * COL_GAP;
		const height = PAD * 2 + Math.max(1, maxRows) * NODE_H + Math.max(0, maxRows - 1) * NODE_GAP;
		// Virtual root sits in column 0, vertically centered on the first span column.
		const vrX = PAD;
		const vrY = PAD + Math.max(0, (maxRows - 1) * (NODE_H + NODE_GAP)) / 2;
		const virtualRootId = data.virtual_root_id ?? "virtual:root";
		pos.set(virtualRootId, { x: vrX, y: vrY });
		return { placed, pos, width, height, virtualRootId, vrX, vrY };
	}, [data]);
}

export function CausalDagView({ data }: { data: TraceViewData }) {
	const lang = useStore((s) => s.lang);
	const { placed, pos, width, height, virtualRootId, vrX, vrY } = useLayout(data);
	const { edges, stats } = data;

	if (data.spans.length === 0) {
		return (
			<div className="flex-1 grid place-items-center text-[12.5px] text-[var(--color-fg-3)]">
				{t("traceEmpty", lang)}
			</div>
		);
	}

	return (
		<div className="flex-1 flex flex-col min-h-0">
			<div className="flex-1 overflow-auto min-h-0 p-1">
				<div className="relative" style={{ width, height }}>
					<svg
						className="absolute inset-0 pointer-events-none"
						width={width}
						height={height}
						aria-hidden="true"
					>
						{edges.map((e, i) => {
							const s = pos.get(e.from_span_id);
							const d = pos.get(e.to_span_id);
							if (!s || !d) return null;
							const style = bandStyle(e.band);
							const x1 = s.x + COL_W;
							const y1 = s.y + NODE_H / 2;
							const x2 = d.x;
							const y2 = d.y + NODE_H / 2;
							const mx = (x1 + x2) / 2;
							return (
								<path
									key={`${e.from_span_id}->${e.to_span_id}#${i}`}
									d={`M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`}
									fill="none"
									stroke={style.tone}
									strokeWidth={e.edge_kind === "declared" ? 2 : 1.25}
									strokeDasharray={e.dashed ? "5 4" : undefined}
									opacity={e.edge_kind === "declared" ? 0.85 : 0.5}
								/>
							);
						})}
					</svg>
					{/* Virtual-root heal anchor — causal layer only, never a waterfall span. */}
					<div
						className="absolute rounded-lg border border-dashed border-[var(--color-fg-4)] bg-[var(--color-surface-2)] px-2.5 py-2 flex flex-col justify-center"
						style={{ left: vrX, top: vrY, width: COL_W, height: NODE_H }}
						title={t("traceVirtualRootHint", lang)}
					>
						<span className="text-[11px] font-medium text-[var(--color-fg-3)]">
							{t("traceVirtualRoot", lang)}
						</span>
						<span className="text-[9.5px] text-[var(--color-fg-4)] leading-tight mt-0.5">
							{t("traceVirtualRootHint", lang)}
						</span>
					</div>
					{placed.map(({ span, x, y }) => {
						const style = bandStyle(span.band);
						return (
							<div
								key={span.span_id}
								className="absolute rounded-lg border bg-[var(--color-surface)] px-2.5 py-1.5 flex flex-col gap-0.5 shadow-sm"
								style={{
									left: x,
									top: y,
									width: COL_W,
									height: NODE_H,
									borderColor: style.tone,
								}}
								title={`${span.label || span.kind} · ${span.kind} · ${formatDuration(span.duration_ms)}`}
							>
								<div className="flex items-center gap-1.5">
									<span
										className="w-1.5 h-1.5 rounded-full flex-shrink-0"
										style={{ background: style.tone }}
									/>
									<span className="text-[9.5px] uppercase tracking-wide text-[var(--color-fg-4)] truncate">
										{span.kind}
									</span>
									<span className="flex-1" />
									<ConfidenceBadge confidence={span.confidence} showPercent={false} />
								</div>
								<span className="text-[11.5px] text-[var(--color-fg)] truncate leading-tight">
									{span.label || span.kind}
								</span>
								<span className="text-[9.5px] text-[var(--color-fg-3)] tabular truncate">
									{formatDuration(span.duration_ms)} ·{" "}
									{span.closed ? t("traceClosed", lang) : t("traceUnclosed", lang)}
								</span>
							</div>
						);
					})}
				</div>
			</div>
			{/* Countable degradation + edge legend. */}
			<div className="flex-shrink-0 flex items-center gap-3 px-3 py-1.5 border-t border-[var(--color-line)] text-[10.5px] text-[var(--color-fg-3)] tabular flex-wrap">
				<span className="text-[var(--color-green)]">
					{t("traceStatsDeclared", lang)} {stats.declared_count ?? 0}
				</span>
				<span className="text-[var(--color-amber)]">
					{t("traceStatsGapHeal", lang)} {stats.gap_heal_count ?? 0}
				</span>
				<span className="text-[var(--color-red)]">
					{t("traceStatsOrphan", lang)} {stats.orphan_count ?? 0}
				</span>
				<span className="text-[var(--color-red)]">
					{t("traceStatsCyclic", lang)} {stats.cyclic_count ?? 0}
				</span>
				<span className="flex-1" />
				<span className="inline-flex items-center gap-1">
					<span className="w-[14px] h-0 border-t-2 border-[var(--color-green)]" />
					{t("traceDeclaredEdge", lang)}
				</span>
				<span className="inline-flex items-center gap-1">
					<span className="w-[14px] h-0 border-t-2 border-dashed border-[var(--color-amber)]" />
					{t("traceGapHealedEdge", lang)}
				</span>
			</div>
		</div>
	);
}