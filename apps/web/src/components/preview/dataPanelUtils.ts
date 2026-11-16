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

export type EtlStep = {
	kind: string;
	label: string | null;
	params: Record<string, unknown>;
};

export type EtlTrace = {
	index: number;
	kind: string;
	label: string | null;
	rowsIn: number;
	rowsOut: number;
	ms: number;
	ok: boolean;
	error: string | null;
};

export type EtlCode = { dialect: string; source: string };

export type EtlSummary = {
	/** false = unreadable/invalid/not-an-etl-artifact — say so, never guess. */
	ok: boolean;
	error: string | null;
	/** result.ok — did the pipeline run clean (vs. stop at a failing step)? */
	pipelineOk: boolean;
	pipelineError: string | null;
	rowCount: number;
	rowsTruncated: boolean;
	steps: EtlStep[];
	trace: EtlTrace[];
	code: EtlCode[];
};

/** Parse a run_etl artifact (structure per server research/etl.py
 * pipeline_artifact): {kind:"etl", steps:[...], result:{ok,row_count,rows,
 * rows_truncated,trace,error}, code:{pandas,r,sql}}. Also accepts a bare
 * {steps, result} without the kind wrapper. Anything without a steps list is
 * rejected honestly — never fabricated into a pipeline. The trace is advisory
 * evidence (rows/ms per step); exported code is a faithful starting point, not a
 * bit-level reproduction. */
export function parseEtlArtifact(raw: string): EtlSummary {
	const fail = (error: string): EtlSummary => ({
		ok: false,
		error,
		pipelineOk: false,
		pipelineError: null,
		rowCount: 0,
		rowsTruncated: false,
		steps: [],
		trace: [],
		code: [],
	});
	let doc: unknown;
	try {
		doc = JSON.parse(raw);
	} catch (e) {
		return fail(e instanceof Error ? e.message : String(e));
	}
	if (typeof doc !== "object" || doc === null || Array.isArray(doc))
		return fail("ETL artifact must be a JSON object");
	const top = doc as Record<string, unknown>;
	if (!Array.isArray(top.steps))
		return fail("not an ETL artifact (missing steps list)");

	const steps: EtlStep[] = [];
	for (const s of top.steps as unknown[]) {
		if (typeof s !== "object" || s === null) continue;
		const o = s as Record<string, unknown>;
		if (typeof o.kind !== "string") continue;
		steps.push({
			kind: o.kind,
			label: typeof o.label === "string" ? o.label : null,
			params:
				typeof o.params === "object" && o.params !== null
					? (o.params as Record<string, unknown>)
					: {},
		});
	}

	const result =
		typeof top.result === "object" && top.result !== null
			? (top.result as Record<string, unknown>)
			: {};
	const errRaw = result.error;
	const pipelineError =
		typeof errRaw === "object" &&
		errRaw !== null &&
		typeof (errRaw as Record<string, unknown>).message === "string"
			? ((errRaw as Record<string, unknown>).message as string)
			: null;
	const trace: EtlTrace[] = [];
	if (Array.isArray(result.trace)) {
		for (const t of result.trace as unknown[]) {
			if (typeof t !== "object" || t === null) continue;
			const o = t as Record<string, unknown>;
			const te = o.error;
			trace.push({
				index: typeof o.index === "number" ? o.index : 0,
				kind: typeof o.kind === "string" ? o.kind : "",
				label: typeof o.label === "string" ? o.label : null,
				rowsIn: typeof o.rows_in === "number" ? o.rows_in : 0,
				rowsOut: typeof o.rows_out === "number" ? o.rows_out : 0,
				ms: typeof o.ms === "number" ? o.ms : 0,
				ok: o.ok === true,
				error:
					typeof te === "object" &&
					te !== null &&
					typeof (te as Record<string, unknown>).message === "string"
						? ((te as Record<string, unknown>).message as string)
						: null,
			});
		}
	}
	const code: EtlCode[] = [];
	if (typeof top.code === "object" && top.code !== null) {
		for (const [dialect, source] of Object.entries(
			top.code as Record<string, unknown>,
		)) {
			if (typeof source === "string") code.push({ dialect, source });
		}
	}
	return {
		ok: true,
		error: null,
		pipelineOk: result.ok === true,
		pipelineError,
		rowCount: typeof result.row_count === "number" ? result.row_count : 0,
		rowsTruncated: result.rows_truncated === true,
		steps,
		trace,
		code,
	};
}

export type FigureCheckIssue = {
	/** Rule group: image / annotation / text / metadata. */
	group: string;
	code: string;
	/** error / warning / info — info-grade *_unknown means "not machine-decidable
	 * from the given metadata", NEVER a fabricated pass. */
	severity: string;
	message: string;
	/** Machine-actionable fix identifier + the metadata field / control id to jump to. */
	fixKey: string;
	locator: string;
};

export type FigureCheckSummary = {
	/** false = unreadable/invalid/not-a-figure-check-report — say so, never guess. */
	ok: boolean;
	error: string | null;
	template: string | null;
	/** check.ok — no ERROR-grade defect (warnings/info advise, never gate delivery). */
	checkOk: boolean;
	errorCount: number;
	warningCount: number;
	infoCount: number;
	unknownCount: number;
	issues: FigureCheckIssue[];
	caption: string | null;
	format: string | null;
	runId: string | null;
	hasTemplateCode: boolean;
};

/** Parse a check_figure artifact (structure per server research/figure_check.py
 * figure_artifact): {kind:"figure_check", meta:{...}, check:{template, ok,
 * error_count, warning_count, info_count, unknown_count, issues:[{group, code,
 * severity, message, fix_key, locator}]}, caption, template_code?}. Also accepts a
 * bare check report {issues:[...], ok, ...}. Anything without an issues list is
 * rejected honestly. The precheck is machine-decidable ONLY over the given
 * metadata: an absent field is *_unknown (info), never a fabricated pass; ok means
 * no ERROR-grade defect — warnings/info advise and never gate delivery. */
export function parseFigureCheckArtifact(raw: string): FigureCheckSummary {
	const fail = (error: string): FigureCheckSummary => ({
		ok: false,
		error,
		template: null,
		checkOk: false,
		errorCount: 0,
		warningCount: 0,
		infoCount: 0,
		unknownCount: 0,
		issues: [],
		caption: null,
		format: null,
		runId: null,
		hasTemplateCode: false,
	});
	let doc: unknown;
	try {
		doc = JSON.parse(raw);
	} catch (e) {
		return fail(e instanceof Error ? e.message : String(e));
	}
	if (typeof doc !== "object" || doc === null || Array.isArray(doc))
		return fail("figure-check artifact must be a JSON object");
	const top = doc as Record<string, unknown>;
	const wrapped =
		typeof top.check === "object" &&
		top.check !== null &&
		!Array.isArray(top.check);
	const check = wrapped ? (top.check as Record<string, unknown>) : top;
	if (!Array.isArray(check.issues))
		return fail("not a figure-check report (missing issues list)");

	const issues: FigureCheckIssue[] = [];
	for (const it of check.issues as unknown[]) {
		if (typeof it !== "object" || it === null) continue;
		const o = it as Record<string, unknown>;
		issues.push({
			group: typeof o.group === "string" ? o.group : "",
			code: typeof o.code === "string" ? o.code : "",
			severity: typeof o.severity === "string" ? o.severity : "info",
			message: typeof o.message === "string" ? o.message : "",
			fixKey: typeof o.fix_key === "string" ? o.fix_key : "",
			locator: typeof o.locator === "string" ? o.locator : "",
		});
	}
	const meta =
		typeof top.meta === "object" && top.meta !== null
			? (top.meta as Record<string, unknown>)
			: {};
	return {
		ok: true,
		error: null,
		template: typeof check.template === "string" ? check.template : null,
		checkOk: check.ok === true,
		errorCount: typeof check.error_count === "number" ? check.error_count : 0,
		warningCount:
			typeof check.warning_count === "number" ? check.warning_count : 0,
		infoCount: typeof check.info_count === "number" ? check.info_count : 0,
		unknownCount:
			typeof check.unknown_count === "number" ? check.unknown_count : 0,
		issues,
		caption: typeof top.caption === "string" ? top.caption : null,
		format: typeof meta.format === "string" ? meta.format : null,
		runId: typeof meta.run_id === "string" ? meta.run_id : null,
		hasTemplateCode: typeof top.template_code === "string",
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

/** analysis/ ETL artifacts the agent saved from run_etl (etl.json,
 * etl-clean.json, …). The parser still rejects non-ETL JSON honestly. */
export const isEtlFile = (name: string): boolean => /etl.*\.json$/i.test(name);

/** analysis/ figure precheck artifacts the agent saved from check_figure
 * (figure-check.json, figure-check-fig1.json, …). The parser still rejects
 * non-figure-check JSON honestly. */
export const isFigureCheckFile = (name: string): boolean =>
	/figure-check.*\.json$/i.test(name);
