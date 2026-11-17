/** Structural A/B run diff (ErgalicsStudio P1-3).
 *
 * TS port of the server's `research/sweep.py::diff_runs` (pattern borrowed from
 * ErgalicsStudio's diff.ts, MIT — rewritten, not copied). Pure + self-contained:
 * two run-like mappings in, a key-set union diff out. The view feeds it recorded
 * runs from the P0-1 ledger; no I/O here.
 *
 * Honest boundary (mirrors the server DIFF_LABEL): this is a STRUCTURAL key-set
 * comparison (same / changed / added / removed + numeric delta). It carries NO
 * statistical-significance claim — a changed number is not evidence of a real
 * effect. `a` is the reference: a key only in b is "added", only in a "removed".
 * The numeric delta is b-a only when BOTH sides are finite numbers (booleans are
 * not numbers); it is never a coerced or fabricated value.
 */

export type DiffStatus = "same" | "changed" | "added" | "removed";
export type DiffSection = "params" | "metrics";

export const DIFF_STATUSES: DiffStatus[] = [
	"same",
	"changed",
	"added",
	"removed",
];
export const DIFF_SECTIONS: DiffSection[] = ["params", "metrics"];

export interface RunDiffEntry {
	key: string;
	section: DiffSection;
	status: DiffStatus;
	a_value: unknown;
	b_value: unknown;
	/** b - a, only when both values are finite numbers; else null. */
	delta: number | null;
}

export interface RunDiff {
	entries: RunDiffEntry[];
	counts: Record<DiffStatus, number>;
}

function isNumber(v: unknown): v is number {
	return typeof v === "number" && Number.isFinite(v);
}

/** Structural equality for JSON-like values (order-independent for objects),
 *  mirroring Python `==` on dicts/lists/scalars. NaN never equals itself. */
function deepEqual(a: unknown, b: unknown): boolean {
	if (a === b) return true;
	if (a === null || b === null || typeof a !== typeof b) return false;
	if (typeof a !== "object") return false;
	if (Array.isArray(a) || Array.isArray(b)) {
		if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length)
			return false;
		return a.every((v, i) => deepEqual(v, b[i]));
	}
	const ao = a as Record<string, unknown>;
	const bo = b as Record<string, unknown>;
	const ak = Object.keys(ao);
	if (ak.length !== Object.keys(bo).length) return false;
	return ak.every((k) => Object.hasOwn(bo, k) && deepEqual(ao[k], bo[k]));
}

function sectionDict(
	run: Record<string, unknown>,
	section: DiffSection,
): Record<string, unknown> {
	const raw = run[section];
	return raw !== null && typeof raw === "object" && !Array.isArray(raw)
		? (raw as Record<string, unknown>)
		: {};
}

function diffSection(
	a: Record<string, unknown>,
	b: Record<string, unknown>,
	section: DiffSection,
): RunDiffEntry[] {
	const ad = sectionDict(a, section);
	const bd = sectionDict(b, section);
	const keys = [...new Set([...Object.keys(ad), ...Object.keys(bd)])].sort();
	const entries: RunDiffEntry[] = [];
	for (const key of keys) {
		const inA = Object.hasOwn(ad, key);
		const inB = Object.hasOwn(bd, key);
		const av = ad[key];
		const bv = bd[key];
		let status: DiffStatus;
		if (inA && inB) status = deepEqual(av, bv) ? "same" : "changed";
		else if (inB) status = "added";
		else status = "removed";
		const delta =
			(status === "same" || status === "changed") &&
			isNumber(av) &&
			isNumber(bv)
				? bv - av
				: null;
		entries.push({ key, section, status, a_value: av, b_value: bv, delta });
	}
	return entries;
}

/** Total: any two run-like mappings produce a diff (a missing/non-object section
 *  is treated as empty). Entries are params first, then metrics, each sorted by
 *  key — the same order the server emits. */
export function diffRuns(
	a: Record<string, unknown>,
	b: Record<string, unknown>,
): RunDiff {
	const entries = [
		...diffSection(a, b, "params"),
		...diffSection(a, b, "metrics"),
	];
	const counts: Record<DiffStatus, number> = {
		same: 0,
		changed: 0,
		added: 0,
		removed: 0,
	};
	for (const e of entries) counts[e.status] += 1;
	return { entries, counts };
}
