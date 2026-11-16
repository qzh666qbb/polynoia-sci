/** Unified science-output presentation bus (ErgalicsStudio P0-3).
 *
 * Borrowed from ErgalicsStudio's research/scienceOutput.ts (MIT), rewritten for
 * Polynoia's zustand store. The store slice IS the per-source Map (keyed by
 * `${source_kind}:${source_id}`); these are the pure helpers + the count-up hook.
 *
 * Honest boundaries mirror the server normalizer:
 * - Idempotent publish: `sameOutput` compares the canonical hash (order/locale
 *   independent), so an SSE reconnect or language switch re-publishing the SAME
 *   result is a no-op — the store does not set state, no re-render, no duplicate
 *   count-up animation.
 * - Count-up respects prefers-reduced-motion (instant when reduced).
 * - severity/hint carry the provenance caliber; an uncalibrated proxy is never
 *   rendered as a judged score (the strip shows the warning + hint).
 */
import { useEffect, useRef, useState } from "react";
import type { ScienceOutput } from "./types";

/** Per-source isolation key (runId / writing-group / evidence-source). */
export function sourceKey(kind: string, id: string): string {
	return `${kind}:${id}`;
}

/** JSON-compare two outputs for idempotent publish. Compares the canonical hash
 *  when present (order/locale-independent), else the semantic identity. */
export function sameOutput(
	a: ScienceOutput | null | undefined,
	b: ScienceOutput | null | undefined,
): boolean {
	if (!a || !b) return false;
	if (a.hash && b.hash) return a.hash === b.hash;
	return (
		a.source_kind === b.source_kind &&
		a.source_id === b.source_id &&
		JSON.stringify(a.metrics) === JSON.stringify(b.metrics)
	);
}

/** Format a metric value for display. `unit === "%" ` signals a 0..1 rate the
 *  server kept raw; everything else appends the unit. null → "—" (unmeasurable,
 *  never a fabricated 0). A pre-formatted string passes through verbatim. */
export function formatMetricValue(
	value: number | string | null,
	unit: string,
): string {
	if (value === null || value === undefined) return "—";
	if (typeof value === "string") return value;
	if (unit === "%") return `${Math.round(value * 100)}%`;
	const rounded =
		Math.abs(value) >= 100 ? Math.round(value) : Number(value.toFixed(4));
	return unit ? `${rounded} ${unit}` : `${rounded}`;
}

/** Smooth count-up toward `target` (~650ms easeOutCubic), respecting
 *  prefers-reduced-motion (instant when reduced). Animates from the previous
 *  target so an idempotent re-publish (same value) never re-triggers it. Returns
 *  null when the target is null (the strip renders "—", no animation). */
export function useCountUp(
	target: number | null,
	durationMs = 650,
): number | null {
	const [display, setDisplay] = useState<number | null>(null);
	const prevRef = useRef<number | null>(null);
	const rafRef = useRef<number | null>(null);

	useEffect(() => {
		if (target === null) {
			prevRef.current = null;
			setDisplay(null);
			return;
		}
		const reduce =
			typeof window !== "undefined" &&
			typeof window.matchMedia === "function" &&
			window.matchMedia("(prefers-reduced-motion: reduce)").matches;
		const from = prevRef.current ?? 0;
		if (reduce || from === target) {
			prevRef.current = target;
			setDisplay(target);
			return;
		}
		const start = performance.now();
		const tick = (now: number) => {
			const t = Math.min(1, (now - start) / durationMs);
			const eased = 1 - (1 - t) ** 3;
			setDisplay(from + (target - from) * eased);
			if (t < 1) {
				rafRef.current = requestAnimationFrame(tick);
			} else {
				// Mark settled only on completion: a StrictMode double-invoke (or a
				// canceled pending animation) must still replay from `from`, while an
				// idempotent re-publish of the same target stays a no-op.
				prevRef.current = target;
			}
		};
		rafRef.current = requestAnimationFrame(tick);
		return () => {
			if (rafRef.current !== null) cancelAnimationFrame(rafRef.current);
		};
	}, [target, durationMs]);

	return display;
}
