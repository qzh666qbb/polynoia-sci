/** Confidence band visual language (NodeVerdict P0-4).
 *
 * Mirrors the server's `runtime/confidence.py` rules so a persisted frame's
 * confidence and its presented band share one 口径: fact = solid green,
 * inferred = dashed amber (NEVER certain, capped at 95%), unknown = gray.
 * P0-1's waterfall bars, causal-DAG edges and TraceFrame badges all reuse this
 * single mapping — `tone` drives SVG stroke/fill, `badgeClass` drives the chip.
 */
import type { TKey } from "./i18n";

export type ConfidenceBand = "fact" | "inferred" | "unknown";

export const FACT_CONFIDENCE = 1.0;
export const INFERRED_CEILING = 0.95;
export const INFERRED_FLOOR = 0.3;

/** Presentation inverse of the server derivation (fact=1, unknown=0, else inferred). */
export function confidenceBand(value: number): ConfidenceBand {
	if (value >= FACT_CONFIDENCE) return "fact";
	if (value <= 0) return "unknown";
	return "inferred";
}

export interface BandStyle {
	/** CSS color var — for SVG edge stroke / bar fill. */
	tone: string;
	/** Tailwind chip classes — same color-mix pattern as the mediation badges. */
	badgeClass: string;
	labelKey: TKey;
	hintKey: TKey;
	/** Declared edges are solid; inferred / unknown edges are dashed. */
	dashed: boolean;
}

const BAND_STYLE: Record<ConfidenceBand, BandStyle> = {
	fact: {
		tone: "var(--color-green)",
		badgeClass:
			"text-[var(--color-green)] bg-[color-mix(in_oklab,var(--color-green)_18%,transparent)]",
		labelKey: "confidenceFact",
		hintKey: "confidenceFactHint",
		dashed: false,
	},
	inferred: {
		tone: "var(--color-amber)",
		badgeClass:
			"text-[var(--color-amber)] bg-[color-mix(in_oklab,var(--color-amber)_18%,transparent)]",
		labelKey: "confidenceInferred",
		hintKey: "confidenceInferredHint",
		dashed: true,
	},
	unknown: {
		tone: "var(--color-fg-4)",
		badgeClass: "text-[var(--color-fg-4)] bg-[var(--color-surface-2)]",
		labelKey: "confidenceUnknown",
		hintKey: "confidenceUnknownHint",
		dashed: true,
	},
};

export function bandStyle(band: ConfidenceBand): BandStyle {
	return BAND_STYLE[band];
}

export function styleForConfidence(value: number): BandStyle {
	return BAND_STYLE[confidenceBand(value)];
}

const REASON_KEY: Record<string, TKey> = {
	unclosed_outcome: "confidenceReasonUnclosed",
	gap_healed: "confidenceReasonGapHealed",
	no_source_ref: "confidenceReasonNoSourceRef",
	insufficient_samples: "confidenceReasonInsufficientSamples",
	explicit_causation: "confidenceReasonExplicitCausation",
	blame_inference: "confidenceReasonBlameInference",
	unknown_duration: "confidenceReasonUnknownDuration",
};

/** Localized label key for a server reason code, or null if unmapped. */
export function reasonKey(code: string): TKey | null {
	return REASON_KEY[code] ?? null;
}

/** Percent label. An inferred value is clamped to [30%, 95%] so it can never
 * display as 100% (certainty) — the presentation honors the server's ceiling. */
export function confidencePercent(value: number): string {
	const band = confidenceBand(value);
	const clamped =
		band === "inferred"
			? Math.max(INFERRED_FLOOR, Math.min(INFERRED_CEILING, value))
			: Math.max(0, Math.min(1, value));
	return `${Math.round(clamped * 100)}%`;
}
