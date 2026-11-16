/** dataPanelUtils — pure helpers for the experiment DataPanel (read-only
 * artifact inspector). No fetching, no store, no side effects: CSV/TSV stats
 * (SheetJS client-side parse, same approach as SheetPreview) and metric-contract
 * status parsing (structure per server research/metric_contract.py). Kept pure
 * so they unit-test without a DOM.
 */
import * as XLSX from "xlsx";

export type SheetCell = string | number | boolean;

/** Parse CSV/TSV text into a grid (first row = header). SheetJS auto-detects
 * the delimiter, mirroring SheetPreview.parseRows. */
export function parseSheetRows(content: string): {
	rows: SheetCell[][];
	error: string | null;
} {
	try {
		// raw:true keeps every cell as its original text — SheetJS would otherwise
		// coerce date-like strings into serial numbers before we can infer types.
		const wb = XLSX.read(content, { type: "string", raw: true });
		const ws = wb.Sheets[wb.SheetNames[0]];
		if (!ws) return { rows: [], error: null };
		const rows = XLSX.utils.sheet_to_json<SheetCell[]>(ws, {
			header: 1,
			defval: "",
		});
		return { rows, error: null };
	} catch (e) {
		return { rows: [], error: e instanceof Error ? e.message : String(e) };
	}
}

export type ColumnKind =
	| "number"
	| "boolean"
	| "date"
	| "text"
	| "empty"
	| "mixed";

export type ColumnStat = {
	name: string;
	kind: ColumnKind;
	/** Count of empty cells ("" / whitespace / null) in this column. */
	missing: number;
	/** missing / rowCount, 0 when there are no data rows. */
	missingRate: number;
	/** Distinct non-missing values. */
	unique: number;
};

export type SheetSummary = {
	rowCount: number;
	colCount: number;
	columns: ColumnStat[];
};

const NUM_RE = /^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$/;
const DATE_RE =
	/^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2})?(\.\d+)?(Z|[+-]\d{2}:?\d{2})?)?$/;

function isMissing(v: SheetCell | undefined | null): boolean {
	return (
		v === undefined || v === null || (typeof v === "string" && v.trim() === "")
	);
}

function valueKind(v: SheetCell): "number" | "boolean" | "date" | "text" {
	if (typeof v === "number") return Number.isFinite(v) ? "number" : "text";
	if (typeof v === "boolean") return "boolean";
	const s = v.trim();
	if (NUM_RE.test(s)) return "number";
	if (/^(true|false)$/i.test(s)) return "boolean";
	if (DATE_RE.test(s) && !Number.isNaN(Date.parse(s))) return "date";
	return "text";
}

/** Column-level health stats over a parsed grid. Row 0 is the header; the
 * reported rowCount excludes it. Honest counts only — nothing is imputed. */
export function summarizeSheet(rows: SheetCell[][]): SheetSummary {
	const header = rows[0] ?? [];
	const dataRows = rows.slice(1);
	const colCount = Math.max(header.length, ...dataRows.map((r) => r.length), 0);
	const rowCount = dataRows.length;
	const columns: ColumnStat[] = Array.from({ length: colCount }, (_, ci) => {
		let missing = 0;
		const seen = new Set<string>();
		let kind: ColumnKind = "empty";
		for (const row of dataRows) {
			const v = row[ci];
			if (isMissing(v)) {
				missing++;
				continue;
			}
			seen.add(String(v));
			const k = valueKind(v as SheetCell);
			if (kind === "empty") kind = k;
			else if (kind !== k) kind = "mixed";
		}
		return {
			name: String(header[ci] ?? `#${ci + 1}`),
			kind,
			missing,
			missingRate: rowCount > 0 ? missing / rowCount : 0,
			unique: seen.size,
		};
	});
	return { rowCount, colCount, columns };
}

export type ContractStatus = "confirmed" | "waived" | "other";

export type ContractMetric = { id: string; description: string | null };

export type ContractSummary = {
	/** false = unreadable/invalid JSON — the card must say so, not guess. */
	ok: boolean;
	error: string | null;
	baselineId: string;
	status: ContractStatus;
	statusRaw: string | null;
	decisionRef: string | null;
	primaryMetric: string | null;
	metrics: ContractMetric[];
};

/** Parse baselines/<id>/metric_contract.json (structure per
 * research/metric_contract.py): baseline.status must be confirmed|waived with a
 * decision_ref; metrics is an object keyed by metric id. Anything else maps to
 * "other" (grey) — never silently upgraded to confirmed. */
export function parseMetricContract(
	raw: string,
	fallbackId: string,
): ContractSummary {
	let doc: unknown;
	try {
		doc = JSON.parse(raw);
	} catch (e) {
		return {
			ok: false,
			error: e instanceof Error ? e.message : String(e),
			baselineId: fallbackId,
			status: "other",
			statusRaw: null,
			decisionRef: null,
			primaryMetric: null,
			metrics: [],
		};
	}
	if (typeof doc !== "object" || doc === null || Array.isArray(doc)) {
		return {
			ok: false,
			error: "contract must be a JSON object",
			baselineId: fallbackId,
			status: "other",
			statusRaw: null,
			decisionRef: null,
			primaryMetric: null,
			metrics: [],
		};
	}
	const c = doc as Record<string, unknown>;
	const baseline =
		typeof c.baseline === "object" && c.baseline !== null
			? (c.baseline as Record<string, unknown>)
			: {};
	const statusRaw =
		typeof baseline.status === "string" ? baseline.status : null;
	const status: ContractStatus =
		statusRaw === "confirmed" || statusRaw === "waived" ? statusRaw : "other";
	const refRaw = baseline.decision_ref;
	const decisionRef =
		typeof refRaw === "string" && refRaw.trim() ? refRaw : null;
	const metrics: ContractMetric[] = [];
	if (typeof c.metrics === "object" && c.metrics !== null) {
		for (const [id, entry] of Object.entries(
			c.metrics as Record<string, unknown>,
		)) {
			const description =
				typeof entry === "object" &&
				entry !== null &&
				typeof (entry as Record<string, unknown>).description === "string"
					? ((entry as Record<string, unknown>).description as string)
					: null;
			metrics.push({ id, description });
		}
	}
	return {
		ok: true,
		error: null,
		baselineId:
			typeof c.baseline_id === "string" && c.baseline_id.trim()
				? c.baseline_id
				: fallbackId,
		status,
		statusRaw,
		decisionRef,
		primaryMetric:
			typeof c.primary_metric === "string" ? c.primary_metric : null,
		metrics,
	};
}

/** uploads/ data files the health section parses. */
export const isSheetFile = (name: string): boolean =>
	/\.(csv|tsv)$/i.test(name);

/** analysis/figures/ gallery images. */
export const isFigureFile = (name: string): boolean =>
	/\.(png|jpe?g|svg|webp)$/i.test(name);

/** runs/R-*.md per-run reports (experiment-run SKILL). */
export const isRunReport = (name: string): boolean => /^R-.*\.md$/i.test(name);
