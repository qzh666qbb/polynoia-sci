/** TraceWaterfall — execution-level waterfall timeline (NodeVerdict P0-1).
 *
 * Skeleton borrowed from NodeVerdict (MIT) `features/trace-viewer/components/
 * WaterfallChart.tsx` — REWRITTEN for Polynoia, not copied. Carried over verbatim
 * in spirit: ROW_HEIGHT=30 / OVERSCAN=12 virtual scroll (O(visible) DOM), a
 * probe-MEASURED label width (never char-count estimated), the zero-width time
 * domain guard, and an honest shown/total footer so truncation is visible.
 *
 * Polynoia is stronger here: the spans come from the GOVERNED projection
 * (runtime/trace_view.py over level-narrowed TraceFrames), so this component never
 * widens projection_level. Each bar is colored by the span's persisted P0-4 band;
 * a left stub shows whether its incoming causal edge is DECLARED (solid, fact) or
 * GAP_HEALED (dashed, inferred) — a missing parent is never drawn as a solid edge.
 * An unpairable operation (duration_ms=null) renders as a point marker, not a fake
 * zero-width bar. React 18: basic hooks/refs only, no React-19-only API.
 */
import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { bandStyle } from "../../lib/confidence";
import { t } from "../../lib/i18n";
import {
	OVERSCAN,
	ROW_HEIGHT,
	clampLabelWidth,
	formatDuration,
	laneShort,
	timeToX,
	visibleRange,
} from "../../lib/traceView";
import type { TraceEdge, TraceSpan, TraceViewData } from "../../lib/types";
import { useStore } from "../../store";

const RIGHT_PAD = 16;
const BAR_H = 14;

function EdgeStub({ edge }: { edge: TraceEdge | undefined }) {
	const lang = useStore((s) => s.lang);
	if (!edge) return <span className="w-[2px] flex-shrink-0" />;
	const style = bandStyle(edge.band);
	const title =
		edge.edge_kind === "declared"
			? t("traceDeclaredEdge", lang)
			: t("traceGapHealedEdge", lang);
	return (
		<span
			title={title}
			className="w-[3px] h-[14px] flex-shrink-0 rounded-full"
			style={{ borderLeft: `3px ${style.dashed ? "dashed" : "solid"} ${style.tone}` }}
		/>
	);
}

export function TraceWaterfall({ data }: { data: TraceViewData }) {
	const lang = useStore((s) => s.lang);
	const spans = data.spans;
	const edges = data.edges;

	const scrollRef = useRef<HTMLDivElement>(null);
	const probeRef = useRef<HTMLSpanElement>(null);
	const [scrollTop, setScrollTop] = useState(0);
	const [viewportH, setViewportH] = useState(480);
	const [containerW, setContainerW] = useState(800);
	const [labelWidth, setLabelWidth] = useState(180);

	const incoming = useMemo(() => {
		const m = new Map<string, TraceEdge>();
		for (const e of edges) m.set(e.to_span_id, e);
		return m;
	}, [edges]);

	// Probe-measure the widest label with the ACTUAL rendered font (canvas glyph
	// measurement, not a character-count estimate — WaterfallChart:94-108).
	useLayoutEffect(() => {
		const el = probeRef.current;
		const font = el ? getComputedStyle(el).font : "12px sans-serif";
		const ctx = document.createElement("canvas").getContext("2d");
		if (!ctx) return;
		ctx.font = font;
		let max = 0;
		for (const s of spans) {
			max = Math.max(max, ctx.measureText(`${laneShort(s.lane)}  ${s.label || s.kind}`).width);
		}
		setLabelWidth(clampLabelWidth(max + 28));
	}, [spans]);

	useLayoutEffect(() => {
		const el = scrollRef.current;
		if (!el) return;
		const measure = () => {
			setViewportH(el.clientHeight);
			setContainerW(el.clientWidth);
		};
		measure();
		const ro = new ResizeObserver(measure);
		ro.observe(el);
		return () => ro.disconnect();
	}, []);

	const domain = data.time_domain ?? {
		start_ms: spans.length ? Math.min(...spans.map((s) => s.start_ms)) : 0,
		end_ms: spans.length ? Math.max(...spans.map((s) => s.end_ms ?? s.start_ms)) : 1,
	};
	// Zero-width guard (WaterfallChart:115-116): a visible 1ms domain, never /0.
	const domainStart = domain.start_ms;
	const domainEnd = domain.end_ms > domainStart ? domain.end_ms : domainStart + 1;
	const plotWidth = Math.max(0, containerW - labelWidth - RIGHT_PAD);
	const totalHeight = spans.length * ROW_HEIGHT;
	const { start, end } = visibleRange(scrollTop, viewportH, spans.length, ROW_HEIGHT, OVERSCAN);
	const visible = spans.slice(start, end).map((s, i) => ({ span: s, index: start + i }));

	if (spans.length === 0) {
		return (
			<div className="flex-1 grid place-items-center text-[12.5px] text-[var(--color-fg-3)]">
				{t("traceEmpty", lang)}
			</div>
		);
	}

	const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => domainStart + f * (domainEnd - domainStart));

	return (
		<div className="flex-1 flex flex-col min-h-0">
			{/* Time domain header — honest total span of the visible window. */}
			<div className="flex-shrink-0 flex items-center gap-3 px-3 py-1.5 border-b border-[var(--color-line)] text-[10.5px] text-[var(--color-fg-3)] tabular">
				<span>{formatDuration(domainEnd - domainStart)}</span>
				<span className="flex-1" />
				<span>{t("traceVirtualScroll", lang)}</span>
			</div>
			<div
				ref={scrollRef}
				onScroll={() => setScrollTop(scrollRef.current?.scrollTop ?? 0)}
				className="relative flex-1 overflow-auto min-h-0"
			>
				<span ref={probeRef} aria-hidden className="absolute invisible whitespace-nowrap text-[12px]">
					probe
				</span>
				<div style={{ height: totalHeight, position: "relative" }}>
					{/* Label column (only the visible slice). */}
					<div className="absolute left-0 top-0" style={{ width: labelWidth }}>
						{visible.map(({ span, index }) => (
							<div
								key={span.span_id}
								className="absolute flex items-center gap-1.5 px-2 border-b border-[var(--color-line)]/40"
								style={{ top: index * ROW_HEIGHT, height: ROW_HEIGHT, width: labelWidth }}
								title={`${span.label || span.kind} · ${span.kind}`}
							>
								<EdgeStub edge={incoming.get(span.span_id)} />
								<span className="truncate text-[12px] text-[var(--color-fg-2)]">
									<span className="text-[var(--color-fg-4)] font-mono text-[10px] mr-1">
										{laneShort(span.lane)}
									</span>
									{span.label || span.kind}
								</span>
							</div>
						))}
					</div>
					{/* Full-height plot SVG; only visible bars are emitted. */}
					<svg
						className="absolute top-0"
						style={{ left: labelWidth }}
						width={plotWidth}
						height={totalHeight}
						aria-hidden="true"
					>
						{ticks.map((tk) => {
							const x = timeToX(tk, domainStart, domainEnd, plotWidth);
							return (
								<line
									key={`tick-${tk}`}
									x1={x}
									y1={0}
									x2={x}
									y2={totalHeight}
									stroke="var(--color-line)"
									strokeWidth={1}
									opacity={0.35}
								/>
							);
						})}
						{visible.map(({ span, index }) => {
							const tone = bandStyle(span.band).tone;
							const x = timeToX(span.start_ms, domainStart, domainEnd, plotWidth);
							const y = index * ROW_HEIGHT + ROW_HEIGHT / 2;
							const edge = incoming.get(span.span_id);
							const tip = `${span.label || span.kind} · ${formatDuration(span.duration_ms)} · ${
								span.closed ? t("traceClosed", lang) : t("traceUnclosed", lang)
							}${edge ? ` · ${edge.edge_kind === "declared" ? t("traceDeclaredEdge", lang) : t("traceGapHealedEdge", lang)}` : ""}`;
							if (span.duration_ms === null) {
								// Point marker: an unpairable operation, NEVER a fake 0-width bar.
								return (
									<g key={span.span_id}>
										<title>{`${tip} · ${t("tracePointMarker", lang)}`}</title>
										<circle cx={x} cy={y} r={4.5} fill={tone} opacity={0.85} />
										<circle cx={x} cy={y} r={7} fill="none" stroke={tone} strokeWidth={1} opacity={0.4} />
									</g>
								);
							}
							const w = Math.max(
								2,
								timeToX(span.end_ms ?? span.start_ms, domainStart, domainEnd, plotWidth) - x,
							);
							return (
								<g key={span.span_id}>
									<title>{tip}</title>
									<rect
										x={x}
										y={y - BAR_H / 2}
										width={w}
										height={BAR_H}
										rx={3}
										fill={tone}
										opacity={span.closed ? 0.9 : 0.5}
									/>
									{span.skew_correction_ms > 0 && (
										<rect
											x={x}
											y={y - BAR_H / 2}
											width={w}
											height={BAR_H}
											rx={3}
											fill="none"
											stroke="var(--color-accent)"
											strokeWidth={1}
											strokeDasharray="2 2"
											opacity={0.7}
										/>
									)}
								</g>
							);
						})}
					</svg>
				</div>
			</div>
			{/* Honest shown/total footer (WaterfallChart:188) + degradation counts. */}
			<div className="flex-shrink-0 flex items-center gap-3 px-3 py-1.5 border-t border-[var(--color-line)] text-[10.5px] text-[var(--color-fg-3)] tabular flex-wrap">
				<span>
					{t("traceShownTotal", lang)} {visible.length} / {spans.length} {t("traceTotalSuffix", lang)}
				</span>
				<span className="text-[var(--color-fg-4)]">
					{t("traceStatsFrames", lang)} {data.stats.frame_count}
				</span>
				{data.stats.declared_count != null && (
					<span className="text-[var(--color-green)]">
						{t("traceStatsDeclared", lang)} {data.stats.declared_count}
					</span>
				)}
				{data.stats.gap_heal_count != null && (
					<span className="text-[var(--color-amber)]">
						{t("traceStatsGapHeal", lang)} {data.stats.gap_heal_count}
					</span>
				)}
				{data.stats.orphan_count ? (
					<span className="text-[var(--color-red)]">
						{t("traceStatsOrphan", lang)} {data.stats.orphan_count}
					</span>
				) : null}
				{data.stats.cyclic_count ? (
					<span className="text-[var(--color-red)]">
						{t("traceStatsCyclic", lang)} {data.stats.cyclic_count}
					</span>
				) : null}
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