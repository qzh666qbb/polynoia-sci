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

export type SchemaColumn = {
	name: string;
	/** Inferred type token (integer/number/boolean/date/datetime/categorical/
	 * string/unknown) — shown raw, it is a heuristic CANDIDATE not ground truth. */
	type: string;
	nullable: boolean;
	nullCount: number;
	distinctCount: number;
	pkCandidate: boolean;
	fingerprint: string | null;
};

export type SchemaDriftIssue = {
	kind: string;
	severity: string;
	column: string;
	message: string;
};

export type SchemaDrift = {
	ok: boolean;
	errorCount: number;
	warningCount: number;
	infoCount: number;
	issues: SchemaDriftIssue[];
};

export type SchemaSummary = {
	/** false = unreadable/invalid/not-a-schema-report — say so, never guess. */
	ok: boolean;
	error: string | null;
	rowCount: number;
	columns: SchemaColumn[];
	primaryKeyCandidates: string[];
	fdCount: number;
	correlationCount: number;
	drift: SchemaDrift | null;
};

/** Parse an infer_schema artifact (structure per server research/schema.py).
 * Accepts BOTH the wrapped tool result {kind:"schema", schema:{...}, drift?} and
 * a bare schema report {columns:[...], row_count, ...}. Types/keys/dependencies/
 * correlations are heuristic candidates; drift is advisory. Anything without a
 * columns list is rejected honestly — never fabricated into a schema. */
export function parseSchemaArtifact(raw: string): SchemaSummary {
	const fail = (error: string): SchemaSummary => ({
		ok: false,
		error,
		rowCount: 0,
		columns: [],
		primaryKeyCandidates: [],
		fdCount: 0,
		correlationCount: 0,
		drift: null,
	});
	let doc: unknown;
	try {
		doc = JSON.parse(raw);
	} catch (e) {
		return fail(e instanceof Error ? e.message : String(e));
	}
	if (typeof doc !== "object" || doc === null || Array.isArray(doc))
		return fail("schema artifact must be a JSON object");
	const top = doc as Record<string, unknown>;
	const wrapped =
		typeof top.schema === "object" &&
		top.schema !== null &&
		!Array.isArray(top.schema);
	const report = wrapped ? (top.schema as Record<string, unknown>) : top;
	if (!Array.isArray(report.columns))
		return fail("not a schema report (missing columns list)");

	const columns: SchemaColumn[] = [];
	for (const c of report.columns as unknown[]) {
		if (typeof c !== "object" || c === null) continue;
		const o = c as Record<string, unknown>;
		if (typeof o.name !== "string") continue;
		columns.push({
			name: o.name,
			type: typeof o.type === "string" ? o.type : "unknown",
			nullable: o.nullable === true,
			nullCount: typeof o.null_count === "number" ? o.null_count : 0,
			distinctCount:
				typeof o.distinct_count === "number" ? o.distinct_count : 0,
			pkCandidate: o.pk_candidate === true,
			fingerprint: typeof o.fingerprint === "string" ? o.fingerprint : null,
		});
	}
	const primaryKeyCandidates = Array.isArray(report.primary_key_candidates)
		? (report.primary_key_candidates as unknown[]).filter(
				(x): x is string => typeof x === "string",
			)
		: [];
	const fdCount = Array.isArray(report.functional_dependencies)
		? report.functional_dependencies.length
		: 0;
	const correlationCount = Array.isArray(report.correlations)
		? report.correlations.length
		: 0;
	const rowCount = typeof report.row_count === "number" ? report.row_count : 0;

	// drift rides the wrapper (infer_schema result), not the bare report.
	const driftRaw = top.drift;
	let drift: SchemaDrift | null = null;
	if (
		typeof driftRaw === "object" &&
		driftRaw !== null &&
		!Array.isArray(driftRaw)
	) {
		const d = driftRaw as Record<string, unknown>;
		const issues: SchemaDriftIssue[] = [];
		if (Array.isArray(d.issues)) {
			for (const it of d.issues as unknown[]) {
				if (typeof it !== "object" || it === null) continue;
				const o = it as Record<string, unknown>;
				issues.push({
					kind: typeof o.kind === "string" ? o.kind : "",
					severity: typeof o.severity === "string" ? o.severity : "info",
					column: typeof o.column === "string" ? o.column : "",
					message: typeof o.message === "string" ? o.message : "",
				});
			}
		}
		drift = {
			ok: d.ok === true,
			errorCount: typeof d.error_count === "number" ? d.error_count : 0,
			warningCount: typeof d.warning_count === "number" ? d.warning_count : 0,
			infoCount: typeof d.info_count === "number" ? d.info_count : 0,
			issues,
		};
	}
	return {
		ok: true,
		error: null,
		rowCount,
		columns,
		primaryKeyCandidates,
		fdCount,
		correlationCount,
		drift,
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

/** analysis/ schema reports the agent saved from infer_schema (schema.json,
 * schema-v2.json, …). The parser still rejects non-schema JSON honestly. */
export const isSchemaFile = (name: string): boolean =>
	/schema.*\.json$/i.test(name);
