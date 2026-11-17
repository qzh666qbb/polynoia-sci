/** Pure layout helpers for the P0-1 trace waterfall + causal DAG (NodeVerdict).
 *
 * Skeleton borrowed from NodeVerdict (MIT) `WaterfallChart.tsx` / `span-tree.ts` —
 * REWRITTEN for Polynoia, not copied. Zero DOM / React here so the layering, the
 * virtual-scroll window and the duration formatting are pytest-direct (vitest).
 *
 * Honesty invariants carried over from the server mapper:
 * - The causal DAG is the SINGLE source of truth; layers derive from DECLARED edges
 *   only. A gap_healed edge attaches to the virtual root, never inventing a parent.
 * - An unpairable operation has duration_ms = null -> "unknown", NEVER a fake "0ms".
 * - The virtual root is a causal-layer anchor only; it is never a waterfall span.
 */
import type { TraceEdge, TraceSpan } from "./types";

/** WaterfallChart.tsx:12/:14 — fixed row height + overscan rows rendered off-screen. */
export const ROW_HEIGHT = 30;
export const OVERSCAN = 12;

/** Label probe clamp (px): measured, never char-count estimated. */
export const LABEL_MIN = 140;
export const LABEL_MAX = 340;

/** Longest-path layering over DECLARED edges only (the DAG is the source).
 * Roots (no declared parent) sit at layer 0; a child is parent+1. Cycles are
 * already downgraded server-side, but guard defensively so layout never loops. */
export function dagLayers(spans: TraceSpan[], edges: TraceEdge[]): Map<string, number> {
	const parentOf = new Map<string, string>();
	for (const e of edges) {
		if (e.edge_kind === "declared") parentOf.set(e.to_span_id, e.from_span_id);
	}
	const layer = new Map<string, number>();
	const visiting = new Set<string>();
	const resolve = (id: string): number => {
		const cached = layer.get(id);
		if (cached !== undefined) return cached;
		if (visiting.has(id)) return 0; // defensive cycle guard
		visiting.add(id);
		const parent = parentOf.get(id);
		const depth = parent !== undefined && parent !== id ? resolve(parent) + 1 : 0;
		visiting.delete(id);
		layer.set(id, depth);
		return depth;
	};
	for (const s of spans) resolve(s.span_id);
	return layer;
}

/** The visible virtual-scroll window [start, end) with overscan, clamped to total.
 * WaterfallChart.tsx:65-74 — only this slice is rendered (O(visible) DOM). */
export function visibleRange(
	scrollTop: number,
	viewportH: number,
	total: number,
	rowHeight: number = ROW_HEIGHT,
	overscan: number = OVERSCAN,
): { start: number; end: number } {
	if (total <= 0 || rowHeight <= 0) return { start: 0, end: 0 };
	const first = Math.floor(Math.max(0, scrollTop) / rowHeight);
	const visibleCount = Math.ceil(Math.max(0, viewportH) / rowHeight) + 1;
	const start = Math.max(0, first - overscan);
	const end = Math.min(total, first + visibleCount + overscan);
	return { start, end: Math.max(start, end) };
}

/** Duration label. null -> "unknown" (the operation never closed / never paired),
 * NEVER "0ms" — a fabricated zero would assert a measured instantaneous span. */
export function formatDuration(ms: number | null): string {
	if (ms === null || !Number.isFinite(ms)) return "—";
	if (ms < 1) return "<1ms";
	if (ms < 1000) return `${Math.round(ms)}ms`;
	if (ms < 60_000) return `${(ms / 1000).toFixed(ms < 10_000 ? 2 : 1)}s`;
	const m = Math.floor(ms / 60_000);
	const s = Math.round((ms % 60_000) / 1000);
	return `${m}m${s.toString().padStart(2, "0")}s`;
}

/** Short lane tag for the waterfall label column (branch ULIDs are long). */
export function laneShort(lane: string): string {
	if (lane === "root") return "root";
	return lane.length > 6 ? `…${lane.slice(-5)}` : lane;
}

/** Clamp a probe-measured label width into the readable band. */
export function clampLabelWidth(measured: number): number {
	return Math.max(LABEL_MIN, Math.min(LABEL_MAX, Math.ceil(measured)));
}

/** Linear time -> x scale over the (server zero-width-guarded) domain. */
export function timeToX(
	t: number,
	domainStart: number,
	domainEnd: number,
	plotWidth: number,
): number {
	const span = domainEnd - domainStart;
	if (span <= 0 || plotWidth <= 0) return 0;
	return ((t - domainStart) / span) * plotWidth;
}