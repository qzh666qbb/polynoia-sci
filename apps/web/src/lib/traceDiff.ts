/** Trace-diff artifact parsing + presentation helpers (NodeVerdict P0-2).
 *
 * Reads the JSON the `diff_traces` tool writes (`analysis/trace-diff-*.json`) —
 * the `research/trace_diff.py::TraceDiff.to_dict()` shape, with or without the
 * `kind` wrapper. Pure: text in, a validated diff or an honest error out. No I/O,
 * no coercion, no silent dropping of malformed divergences.
 *
 * Honest boundaries carried through from the server module:
 * - `baseline_index` / `candidate_index` point into the EVENT SEQUENCES passed to
 *   the tool, NOT projected waterfall spans — so the panel aligns divergent
 *   events, it never overlays them on a live waterfall.
 * - `cause_class` is a three-state inference (cause / effect / ambiguous);
 *   ambiguous is never forced into a cause. `confidence` is causal-blame
 *   inference capped at 0.95 (P0-4) — never a fact.
 * - `severity` is confidence x impact (an inference score), NOT a measured fact;
 *   `similarity` is alignment cost, NOT statistical significance.
 * - `overflow` is a named lossy degradation (band budget tail -> gaps), never a
 *   silent pass. `structural_only` records whether value jitter was filtered.
 * The server's `labels` are rendered verbatim — they already state these limits.
 */
import type { TKey } from "./i18n";

export type ChangeType =
	| "error-introduced"
	| "stack-change"
	| "event-inserted"
	| "event-missing"
	| "channel-sequence"
	| "value-jitter";

export type CauseClass = "cause" | "effect" | "ambiguous";

/** Semantic tone — the component maps it to the shared color tokens. */
export type Tone = "red" | "amber" | "green" | "fg";

export interface Divergence {
	change_type: ChangeType;
	baseline_index: number;
	candidate_index: number;
	kind_a: string;
	kind_b: string;
	significance: number;
	region_id: number;
	cause_class: CauseClass;
	confidence: number;
	detail: string;
}

export interface DiffScore {
	severity: number;
	confidence: number;
	impact: number;
	breadth: number;
	structural_ratio: number;
}

export interface TraceDiff {
	similarity: number;
	n_baseline: number;
	n_candidate: number;
	n_aligned: number;
	n_masked_a: number;
	n_masked_b: number;
	divergences: Divergence[];
	score: DiffScore;
	regions: number;
	structural_only: boolean;
	band_used: number;
	overflow: boolean;
	labels: string[];
}

export interface DiffRegion {
	region_id: number;
	items: Divergence[];
}

export type ParseResult<T> =
	| { ok: true; value: T }
	| { ok: false; error: string };

export const CHANGE_TYPES: ChangeType[] = [
	"error-introduced",
	"stack-change",
	"event-inserted",
	"event-missing",
	"channel-sequence",
	"value-jitter",
];

const CAUSE_CLASSES: CauseClass[] = ["cause", "effect", "ambiguous"];

function isObj(v: unknown): v is Record<string, unknown> {
	return v !== null && typeof v === "object" && !Array.isArray(v);
}

function isNum(v: unknown): v is number {
	return typeof v === "number" && Number.isFinite(v);
}

function isStr(v: unknown): v is string {
	return typeof v === "string";
}

function readObject(text: string): ParseResult<Record<string, unknown>> {
	let raw: unknown;
	try {
		raw = JSON.parse(text);
	} catch {
		return { ok: false, error: "invalid JSON" };
	}
	if (!isObj(raw))
		return { ok: false, error: "artifact must be a JSON object" };
	return { ok: true, value: raw };
}

function parseDivergence(raw: unknown, i: number): ParseResult<Divergence> {
	if (!isObj(raw))
		return { ok: false, error: `divergences[${i}] must be an object` };
	if (!isStr(raw.change_type) || !CHANGE_TYPES.includes(raw.change_type as ChangeType))
		return {
			ok: false,
			error: `divergences[${i}].change_type must be a known structural type`,
		};
	if (!isNum(raw.baseline_index) || !isNum(raw.candidate_index))
		return {
			ok: false,
			error: `divergences[${i}] needs numeric baseline_index / candidate_index`,
		};
	if (!isStr(raw.kind_a) || !isStr(raw.kind_b))
		return {
			ok: false,
			error: `divergences[${i}] needs string kind_a / kind_b`,
		};
	if (!isNum(raw.significance) || !isNum(raw.confidence))
		return {
			ok: false,
			error: `divergences[${i}] needs numeric significance / confidence`,
		};
	return {
		ok: true,
		value: {
			change_type: raw.change_type as ChangeType,
			baseline_index: raw.baseline_index,
			candidate_index: raw.candidate_index,
			kind_a: raw.kind_a,
			kind_b: raw.kind_b,
			significance: raw.significance,
			region_id: isNum(raw.region_id) ? raw.region_id : 0,
			cause_class: CAUSE_CLASSES.includes(raw.cause_class as CauseClass)
				? (raw.cause_class as CauseClass)
				: "ambiguous",
			confidence: raw.confidence,
			detail: isStr(raw.detail) ? raw.detail : "",
		},
	};
}

function parseScore(raw: unknown): ParseResult<DiffScore> {
	if (!isObj(raw)) return { ok: false, error: "score must be an object" };
	const keys = [
		"severity",
		"confidence",
		"impact",
		"breadth",
		"structural_ratio",
	] as const;
	for (const k of keys) {
		if (!isNum(raw[k]))
			return { ok: false, error: `score.${k} must be a number` };
	}
	return {
		ok: true,
		value: {
			severity: raw.severity as number,
			confidence: raw.confidence as number,
			impact: raw.impact as number,
			breadth: raw.breadth as number,
			structural_ratio: raw.structural_ratio as number,
		},
	};
}

/** Validate a trace-diff artifact (tool output or bare diff). */
export function parseTraceDiff(text: string): ParseResult<TraceDiff> {
	const obj = readObject(text);
	if (!obj.ok) return obj;
	const raw = obj.value;
	if (!isNum(raw.similarity))
		return { ok: false, error: "trace_diff needs a numeric similarity" };
	if (!Array.isArray(raw.divergences))
		return { ok: false, error: "trace_diff needs a divergences array" };
	const score = parseScore(raw.score);
	if (!score.ok) return score;
	for (const k of [
		"n_baseline",
		"n_candidate",
		"n_aligned",
		"n_masked_a",
		"n_masked_b",
		"regions",
		"band_used",
	] as const) {
		if (!isNum(raw[k]))
			return { ok: false, error: `trace_diff needs numeric ${k}` };
	}
	if (typeof raw.structural_only !== "boolean")
		return { ok: false, error: "trace_diff.structural_only must be a boolean" };
	if (typeof raw.overflow !== "boolean")
		return { ok: false, error: "trace_diff.overflow must be a boolean" };

	const divergences: Divergence[] = [];
	for (let i = 0; i < raw.divergences.length; i++) {
		const d = parseDivergence(raw.divergences[i], i);
		if (!d.ok) return d;
		divergences.push(d.value);
	}

	return {
		ok: true,
		value: {
			similarity: raw.similarity,
			n_baseline: raw.n_baseline as number,
			n_candidate: raw.n_candidate as number,
			n_aligned: raw.n_aligned as number,
			n_masked_a: raw.n_masked_a as number,
			n_masked_b: raw.n_masked_b as number,
			divergences,
			score: score.value,
			regions: raw.regions as number,
			structural_only: raw.structural_only,
			band_used: raw.band_used as number,
			overflow: raw.overflow,
			labels: Array.isArray(raw.labels) ? raw.labels.filter(isStr) : [],
		},
	};
}

/** Detect a trace-diff artifact by its `kind` wrapper or core shape.
 *  Returns null when it is not one (the picker skips it honestly). */
export function traceDiffArtifactKind(text: string): "diff" | null {
	let raw: unknown;
	try {
		raw = JSON.parse(text);
	} catch {
		return null;
	}
	if (!isObj(raw)) return null;
	if (raw.kind === "trace_diff") return "diff";
	if (
		Array.isArray(raw.divergences) &&
		isNum(raw.similarity) &&
		isObj(raw.score)
	)
		return "diff";
	return null;
}

const CHANGE_TYPE_KEY: Record<ChangeType, TKey> = {
	"error-introduced": "traceDiffErrorIntroduced",
	"stack-change": "traceDiffStackChange",
	"event-inserted": "traceDiffEventInserted",
	"event-missing": "traceDiffEventMissing",
	"channel-sequence": "traceDiffChannelSequence",
	"value-jitter": "traceDiffValueJitter",
};

const CHANGE_TYPE_TONE: Record<ChangeType, Tone> = {
	"error-introduced": "red",
	"event-missing": "red",
	"stack-change": "amber",
	"channel-sequence": "amber",
	"event-inserted": "green",
	"value-jitter": "fg",
};

const CAUSE_CLASS_KEY: Record<CauseClass, TKey> = {
	cause: "traceDiffCause",
	effect: "traceDiffEffect",
	ambiguous: "traceDiffAmbiguous",
};

const CAUSE_CLASS_TONE: Record<CauseClass, Tone> = {
	cause: "red",
	effect: "amber",
	ambiguous: "fg",
};

export function changeTypeKey(type: ChangeType): TKey {
	return CHANGE_TYPE_KEY[type];
}

export function changeTypeTone(type: ChangeType): Tone {
	return CHANGE_TYPE_TONE[type];
}

export function causeClassKey(c: CauseClass): TKey {
	return CAUSE_CLASS_KEY[c];
}

export function causeClassTone(c: CauseClass): Tone {
	return CAUSE_CLASS_TONE[c];
}

/** Group divergences by region_id, ascending — the server's causal regions.
 *  Order within a region is preserved (the alignment order). */
export function groupRegions(divergences: Divergence[]): DiffRegion[] {
	const map = new Map<number, Divergence[]>();
	for (const d of divergences) {
		const bucket = map.get(d.region_id);
		if (bucket) bucket.push(d);
		else map.set(d.region_id, [d]);
	}
	return [...map.entries()]
		.sort((a, b) => a[0] - b[0])
		.map(([region_id, items]) => ({ region_id, items }));
}

/** Per-type counts over the divergences (zero-filled for every known type). */
export function countByType(
	divergences: Divergence[],
): Record<ChangeType, number> {
	const counts = {
		"error-introduced": 0,
		"stack-change": 0,
		"event-inserted": 0,
		"event-missing": 0,
		"channel-sequence": 0,
		"value-jitter": 0,
	} as Record<ChangeType, number>;
	for (const d of divergences) counts[d.change_type] += 1;
	return counts;
}