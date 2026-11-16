import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

const state = { lang: "zh" as const };

vi.mock("../../store", () => ({
	useStore: (selector: (snapshot: typeof state) => unknown) => selector(state),
}));

import {
	ContractStatusCard,
	DataPanelEmptyState,
	EtlCard,
	FigureCheckCard,
	SchemaCard,
	UploadHealthCard,
} from "./DataPanel";
import {
	isEtlFile,
	isFigureCheckFile,
	isSchemaFile,
	parseEtlArtifact,
	parseFigureCheckArtifact,
	parseMetricContract,
	parseSchemaArtifact,
	parseSheetRows,
	summarizeSheet,
} from "./dataPanelUtils";

describe("dataPanelUtils · CSV/TSV health stats (pure)", () => {
	it("parses CSV and computes rows/cols/type/missing/unique honestly", () => {
		const { rows, error } = parseSheetRows(
			"score,label,flag\n1,a,true\n2,,false\n,a,true\n",
		);
		expect(error).toBeNull();
		const s = summarizeSheet(rows);
		expect(s.rowCount).toBe(3); // header excluded
		expect(s.colCount).toBe(3);
		const [score, label, flag] = s.columns;
		expect(score.name).toBe("score");
		expect(score.kind).toBe("number");
		expect(score.missing).toBe(1);
		expect(score.missingRate).toBeCloseTo(1 / 3);
		expect(score.unique).toBe(2);
		expect(label.kind).toBe("text");
		expect(label.missing).toBe(1);
		expect(flag.kind).toBe("boolean");
		expect(flag.unique).toBe(2);
	});

	it("parses TSV (tab delimiter auto-detect, same as SheetPreview)", () => {
		const { rows, error } = parseSheetRows("a\tb\n1\t2\n3\t4\n");
		expect(error).toBeNull();
		const s = summarizeSheet(rows);
		expect(s.colCount).toBe(2);
		expect(s.rowCount).toBe(2);
		expect(s.columns[0].kind).toBe("number");
	});

	it("infers date columns and flags mixed types instead of guessing", () => {
		const { rows } = parseSheetRows("day,mix\n2026-01-02,1\n2026-01-03,abc\n");
		const s = summarizeSheet(rows);
		expect(s.columns[0].kind).toBe("date");
		expect(s.columns[1].kind).toBe("mixed");
	});

	it("all-empty column reports kind=empty and 100% missing", () => {
		const { rows } = parseSheetRows("a,b\n1,\n2,\n");
		const s = summarizeSheet(rows);
		expect(s.columns[1].kind).toBe("empty");
		expect(s.columns[1].missingRate).toBe(1);
		expect(s.columns[1].unique).toBe(0);
	});

	it("header-only sheet has zero data rows and no division by zero", () => {
		const { rows } = parseSheetRows("a,b\n");
		const s = summarizeSheet(rows);
		expect(s.rowCount).toBe(0);
		expect(s.columns[0].missingRate).toBe(0);
	});
});

describe("dataPanelUtils · metric contract status parsing", () => {
	const contract = (over: Record<string, unknown> = {}) =>
		JSON.stringify({
			baseline_id: "bert-base-glue",
			baseline: { status: "confirmed", decision_ref: "G7:dec-01" },
			primary_metric: "accuracy",
			metrics: {
				accuracy: { description: "GLUE dev 准确率" },
				f1: { description: "macro F1" },
			},
			...over,
		});

	it("confirmed baseline keeps status + decision_ref + metric list", () => {
		const s = parseMetricContract(contract(), "dir-id");
		expect(s.ok).toBe(true);
		expect(s.baselineId).toBe("bert-base-glue");
		expect(s.status).toBe("confirmed");
		expect(s.decisionRef).toBe("G7:dec-01");
		expect(s.primaryMetric).toBe("accuracy");
		expect(s.metrics.map((m) => m.id)).toEqual(["accuracy", "f1"]);
		expect(s.metrics[0].description).toBe("GLUE dev 准确率");
	});

	it("waived baseline is waived, not confirmed", () => {
		const s = parseMetricContract(
			contract({ baseline: { status: "waived", decision_ref: "G7:dec-02" } }),
			"dir-id",
		);
		expect(s.status).toBe("waived");
		expect(s.decisionRef).toBe("G7:dec-02");
	});

	it("draft/unknown status maps to other — never silently confirmed", () => {
		const s = parseMetricContract(
			contract({ baseline: { status: "draft", decision_ref: "x" } }),
			"dir-id",
		);
		expect(s.status).toBe("other");
		expect(s.statusRaw).toBe("draft");
	});

	it("missing/blank decision_ref surfaces as null", () => {
		const s = parseMetricContract(
			contract({ baseline: { status: "confirmed", decision_ref: "  " } }),
			"dir-id",
		);
		expect(s.status).toBe("confirmed");
		expect(s.decisionRef).toBeNull();
	});

	it("falls back to the directory name when baseline_id is absent", () => {
		const s = parseMetricContract(
			JSON.stringify({ baseline: { status: "waived", decision_ref: "d" } }),
			"dir-id",
		);
		expect(s.baselineId).toBe("dir-id");
		expect(s.metrics).toEqual([]);
	});

	it("invalid JSON is an explicit error, not a fabricated card", () => {
		const s = parseMetricContract("{not json", "dir-id");
		expect(s.ok).toBe(false);
		expect(s.error).toBeTruthy();
		expect(s.status).toBe("other");
		expect(s.metrics).toEqual([]);
	});

	it("non-object JSON is rejected", () => {
		const s = parseMetricContract("[1,2]", "dir-id");
		expect(s.ok).toBe(false);
	});
});

describe("DataPanel · honest empty state (renderToStaticMarkup)", () => {
	it("zh empty state guides to the experiment-data skill, no fake data", () => {
		const html = renderToStaticMarkup(<DataPanelEmptyState lang="zh" />);
		expect(html).toContain("data-panel-empty");
		expect(html).toContain("暂无实验产物");
		expect(html).toContain("experiment-data");
	});

	it("en empty state is localized", () => {
		const html = renderToStaticMarkup(<DataPanelEmptyState lang="en" />);
		expect(html).toContain("No experiment artifacts yet");
		expect(html).toContain("experiment-data");
	});
});

describe("DataPanel · contract status card tones", () => {
	const summary = (status: "confirmed" | "waived" | "other") =>
		parseMetricContract(
			JSON.stringify({
				baseline_id: "b1",
				baseline: { status, decision_ref: "G7:dec-01" },
				metrics: { accuracy: { description: "acc" } },
			}),
			"b1",
		);

	it("confirmed reads green", () => {
		const html = renderToStaticMarkup(
			<ContractStatusCard summary={summary("confirmed")} lang="zh" />,
		);
		expect(html).toContain("已确认");
		expect(html).toContain("--color-green");
		expect(html).toContain("G7:dec-01");
		expect(html).toContain("accuracy");
	});

	it("waived reads amber", () => {
		const html = renderToStaticMarkup(
			<ContractStatusCard summary={summary("waived")} lang="zh" />,
		);
		expect(html).toContain("已豁免");
		expect(html).toContain("--color-amber");
		expect(html).not.toContain("--color-green");
	});

	it("unconfirmed reads grey and keeps the raw status visible", () => {
		const s = parseMetricContract(
			JSON.stringify({ baseline: { status: "draft" }, metrics: {} }),
			"b1",
		);
		const html = renderToStaticMarkup(
			<ContractStatusCard summary={s} lang="zh" />,
		);
		expect(html).toContain("未确认");
		expect(html).toContain("draft");
		expect(html).toContain("缺少 decision_ref");
		expect(html).not.toContain("--color-green");
	});

	it("invalid contract shows the parse error, never a status upgrade", () => {
		const s = parseMetricContract("oops", "b1");
		const html = renderToStaticMarkup(
			<ContractStatusCard summary={s} lang="zh" />,
		);
		expect(html).toContain("解析失败");
		expect(html).not.toContain("已确认");
	});
});

describe("DataPanel · upload health card", () => {
	it("renders real stats from parsed CSV, missing rate highlighted", () => {
		const { rows } = parseSheetRows("a,b\n1,x\n,y\n");
		const html = renderToStaticMarkup(
			<UploadHealthCard
				card={{
					path: "uploads/d.csv",
					name: "d.csv",
					summary: summarizeSheet(rows),
					error: null,
				}}
				lang="zh"
			/>,
		);
		expect(html).toContain("d.csv");
		expect(html).toContain("50.0%");
		expect(html).toContain("数值");
		expect(html).toContain("文本");
	});

	it("read/parse failure is shown honestly instead of stats", () => {
		const html = renderToStaticMarkup(
			<UploadHealthCard
				card={{
					path: "uploads/big.csv",
					name: "big.csv",
					summary: null,
					error: "413 file too large",
				}}
				lang="zh"
			/>,
		);
		expect(html).toContain("解析失败");
		expect(html).toContain("413");
	});
});

describe("dataPanelUtils · schema artifact parsing (pure)", () => {
	const report = {
		row_count: 3,
		columns: [
			{
				name: "id",
				type: "string",
				nullable: false,
				null_count: 0,
				distinct_count: 3,
				pk_candidate: true,
				fingerprint: "integer",
			},
			{
				name: "x",
				type: "number",
				nullable: true,
				null_count: 1,
				distinct_count: 2,
				pk_candidate: false,
				fingerprint: null,
			},
		],
		primary_key_candidates: ["id"],
		functional_dependencies: [{ determinant: ["id"], dependent: "x" }],
		correlations: [],
	};

	it("unwraps the infer_schema tool result and keeps candidate fields", () => {
		const s = parseSchemaArtifact(
			JSON.stringify({ kind: "schema", schema: report }),
		);
		expect(s.ok).toBe(true);
		expect(s.rowCount).toBe(3);
		expect(s.columns.map((c) => c.name)).toEqual(["id", "x"]);
		expect(s.columns[0].type).toBe("string"); // leading-zero id stays text
		expect(s.columns[0].fingerprint).toBe("integer");
		expect(s.columns[0].pkCandidate).toBe(true);
		expect(s.columns[1].nullable).toBe(true);
		expect(s.columns[1].nullCount).toBe(1);
		expect(s.primaryKeyCandidates).toEqual(["id"]);
		expect(s.fdCount).toBe(1);
		expect(s.correlationCount).toBe(0);
		expect(s.drift).toBeNull();
	});

	it("accepts a bare schema report too", () => {
		const s = parseSchemaArtifact(JSON.stringify(report));
		expect(s.ok).toBe(true);
		expect(s.columns).toHaveLength(2);
	});

	it("parses advisory drift from the wrapper with graded counts", () => {
		const s = parseSchemaArtifact(
			JSON.stringify({
				kind: "schema",
				schema: report,
				drift: {
					ok: false,
					error_count: 1,
					warning_count: 1,
					info_count: 1,
					issues: [
						{
							kind: "type_changed",
							severity: "error",
							column: "x",
							message: "integer -> number",
						},
						{
							kind: "column_added",
							severity: "info",
							column: "y",
							message: "new column",
						},
					],
				},
			}),
		);
		expect(s.drift).not.toBeNull();
		expect(s.drift?.ok).toBe(false);
		expect(s.drift?.errorCount).toBe(1);
		expect(s.drift?.warningCount).toBe(1);
		expect(s.drift?.infoCount).toBe(1);
		expect(s.drift?.issues[0].severity).toBe("error");
		expect(s.drift?.issues[0].column).toBe("x");
	});

	it("invalid JSON is an explicit error, never a fabricated schema", () => {
		const s = parseSchemaArtifact("{not json");
		expect(s.ok).toBe(false);
		expect(s.error).toBeTruthy();
		expect(s.columns).toEqual([]);
	});

	it("non-object JSON is rejected", () => {
		expect(parseSchemaArtifact("[1,2]").ok).toBe(false);
	});

	it("a JSON Schema projection (no columns list) is rejected honestly", () => {
		const s = parseSchemaArtifact(
			JSON.stringify({
				type: "object",
				properties: { x: { type: "integer" } },
			}),
		);
		expect(s.ok).toBe(false);
		expect(s.error).toContain("columns");
	});

	it("isSchemaFile matches schema reports, not other analysis JSON", () => {
		expect(isSchemaFile("schema.json")).toBe(true);
		expect(isSchemaFile("schema-v2.json")).toBe(true);
		expect(isSchemaFile("data.schema.json")).toBe(true);
		expect(isSchemaFile("results.json")).toBe(false);
		expect(isSchemaFile("metric_contract.json")).toBe(false);
		expect(isSchemaFile("schema.csv")).toBe(false);
	});
});

describe("DataPanel · schema card (renderToStaticMarkup)", () => {
	const card = (raw: string) => ({
		path: "analysis/schema.json",
		name: "schema.json",
		summary: parseSchemaArtifact(raw),
	});
	const report = JSON.stringify({
		row_count: 2,
		columns: [
			{
				name: "id",
				type: "string",
				nullable: false,
				null_count: 0,
				distinct_count: 2,
				pk_candidate: true,
				fingerprint: "integer",
			},
		],
		primary_key_candidates: ["id"],
		functional_dependencies: [],
		correlations: [],
	});

	it("renders the heuristic notice + column type + PK candidate honestly", () => {
		const html = renderToStaticMarkup(
			<SchemaCard card={card(report)} lang="zh" />,
		);
		expect(html).toContain("data-schema-card");
		expect(html).toContain("启发式候选");
		expect(html).toContain("id");
		expect(html).toContain("string");
		expect(html).toContain("主键候选");
	});

	it("drift block reads red when error-level drift exists", () => {
		const raw = JSON.stringify({
			kind: "schema",
			schema: JSON.parse(report),
			drift: {
				ok: false,
				error_count: 1,
				warning_count: 0,
				info_count: 0,
				issues: [
					{
						kind: "type_changed",
						severity: "error",
						column: "id",
						message: "string -> integer",
					},
				],
			},
		});
		const html = renderToStaticMarkup(
			<SchemaCard card={card(raw)} lang="zh" />,
		);
		expect(html).toContain("data-schema-drift");
		expect(html).toContain("存在 error 级漂移");
		expect(html).toContain("--color-red");
		expect(html).toContain("string -&gt; integer");
	});

	it("no-drift report shows no drift block", () => {
		const html = renderToStaticMarkup(
			<SchemaCard card={card(report)} lang="zh" />,
		);
		expect(html).not.toContain("data-schema-drift");
	});

	it("invalid artifact shows the parse error, never fabricated columns", () => {
		const html = renderToStaticMarkup(
			<SchemaCard card={card("oops")} lang="zh" />,
		);
		expect(html).toContain("解析失败");
		expect(html).not.toContain("启发式候选");
	});
});

describe("dataPanelUtils · ETL artifact parsing (pure)", () => {
	const artifact = {
		kind: "etl",
		steps: [
			{
				kind: "filter",
				label: "keep positives",
				params: { column: "x", op: "gt", value: 0 },
			},
			{ kind: "map", label: null, params: { column: "y", expr: "x * 2" } },
		],
		result: {
			ok: true,
			error: null,
			row_count: 2,
			rows_truncated: false,
			rows: [{ x: 1, y: 2 }],
			trace: [
				{
					index: 0,
					kind: "filter",
					label: "keep positives",
					rows_in: 3,
					rows_out: 2,
					ms: 0.12,
					ok: true,
					error: null,
				},
				{
					index: 1,
					kind: "map",
					label: null,
					rows_in: 2,
					rows_out: 2,
					ms: 0.08,
					ok: true,
					error: null,
				},
			],
		},
		code: {
			pandas: "import pandas as pd\ndf = df[df['x'] > 0]",
			r: "df <- df[df$x > 0, ]",
			sql: "WITH step_0 AS (SELECT * FROM src WHERE x > 0) SELECT * FROM step_0;",
		},
	};

	it("unwraps the run_etl artifact and keeps steps/trace/code", () => {
		const s = parseEtlArtifact(JSON.stringify(artifact));
		expect(s.ok).toBe(true);
		expect(s.pipelineOk).toBe(true);
		expect(s.pipelineError).toBeNull();
		expect(s.rowCount).toBe(2);
		expect(s.rowsTruncated).toBe(false);
		expect(s.steps.map((x) => x.kind)).toEqual(["filter", "map"]);
		expect(s.steps[0].label).toBe("keep positives");
		expect(s.steps[1].label).toBeNull();
		expect(s.steps[0].params.column).toBe("x");
		expect(s.trace).toHaveLength(2);
		expect(s.trace[0].rowsIn).toBe(3);
		expect(s.trace[0].rowsOut).toBe(2);
		expect(s.trace[0].ms).toBeCloseTo(0.12);
		expect(s.trace[0].ok).toBe(true);
		expect(s.code.map((c) => c.dialect)).toEqual(["pandas", "r", "sql"]);
		expect(s.code[2].source).toContain("WITH step_0 AS (");
	});

	it("accepts a bare {steps, result} without the kind wrapper", () => {
		const s = parseEtlArtifact(
			JSON.stringify({ steps: artifact.steps, result: artifact.result }),
		);
		expect(s.ok).toBe(true);
		expect(s.steps).toHaveLength(2);
		expect(s.code).toEqual([]);
	});

	it("a stopped pipeline surfaces ok=false + the error message honestly", () => {
		const stopped = {
			...artifact,
			result: {
				ok: false,
				error: {
					code: "EINVALID",
					message: "step 1 (map) failed: unknown column z",
				},
				row_count: 2,
				rows_truncated: false,
				trace: [
					artifact.result.trace[0],
					{
						index: 1,
						kind: "map",
						label: null,
						rows_in: 2,
						rows_out: 2,
						ms: 0.05,
						ok: false,
						error: { code: "EINVALID", message: "unknown column z" },
					},
				],
			},
		};
		const s = parseEtlArtifact(JSON.stringify(stopped));
		expect(s.ok).toBe(true); // the artifact parsed fine
		expect(s.pipelineOk).toBe(false); // but the run stopped
		expect(s.pipelineError).toContain("unknown column z");
		expect(s.trace[1].ok).toBe(false);
		expect(s.trace[1].error).toBe("unknown column z");
	});

	it("rows_truncated flag is preserved (capped preview, truthful count)", () => {
		const s = parseEtlArtifact(
			JSON.stringify({
				...artifact,
				result: { ...artifact.result, row_count: 9000, rows_truncated: true },
			}),
		);
		expect(s.rowCount).toBe(9000);
		expect(s.rowsTruncated).toBe(true);
	});

	it("invalid JSON is an explicit error, never a fabricated pipeline", () => {
		const s = parseEtlArtifact("{not json");
		expect(s.ok).toBe(false);
		expect(s.error).toBeTruthy();
		expect(s.steps).toEqual([]);
	});

	it("non-object JSON is rejected", () => {
		expect(parseEtlArtifact("[1,2]").ok).toBe(false);
	});

	it("a schema report (no steps list) is rejected honestly", () => {
		const s = parseEtlArtifact(
			JSON.stringify({ kind: "schema", schema: { columns: [] } }),
		);
		expect(s.ok).toBe(false);
		expect(s.error).toContain("steps");
	});

	it("isEtlFile matches ETL artifacts, not other analysis JSON", () => {
		expect(isEtlFile("etl.json")).toBe(true);
		expect(isEtlFile("etl-clean.json")).toBe(true);
		expect(isEtlFile("data.etl.json")).toBe(true);
		expect(isEtlFile("schema.json")).toBe(false);
		expect(isEtlFile("results.json")).toBe(false);
		expect(isEtlFile("etl.csv")).toBe(false);
	});
});

describe("DataPanel · ETL card (renderToStaticMarkup)", () => {
	const card = (raw: string) => ({
		path: "analysis/etl.json",
		name: "etl.json",
		summary: parseEtlArtifact(raw),
	});
	const clean = JSON.stringify({
		kind: "etl",
		steps: [
			{
				kind: "filter",
				label: "keep positives",
				params: { column: "x", op: "gt", value: 0 },
			},
			{ kind: "map", label: null, params: { column: "y", expr: "x * 2" } },
		],
		result: {
			ok: true,
			error: null,
			row_count: 2,
			rows_truncated: false,
			trace: [
				{
					index: 0,
					kind: "filter",
					label: "keep positives",
					rows_in: 3,
					rows_out: 2,
					ms: 0.12,
					ok: true,
					error: null,
				},
				{
					index: 1,
					kind: "map",
					label: null,
					rows_in: 2,
					rows_out: 2,
					ms: 0.08,
					ok: true,
					error: null,
				},
			],
		},
		code: {
			pandas: "import pandas as pd",
			r: "df <- df",
			sql: "WITH step_0 AS (SELECT 1)",
		},
	});

	it("renders the honest notice + step chain + ran-clean badge + code dialects", () => {
		const html = renderToStaticMarkup(<EtlCard card={card(clean)} lang="zh" />);
		expect(html).toContain("data-etl-card");
		expect(html).toContain("忠实起点");
		expect(html).toContain("受限求值器");
		expect(html).toContain("运行完成");
		expect(html).toContain("--color-green");
		expect(html).toContain("filter");
		expect(html).toContain("map");
		expect(html).toContain("keep positives");
		expect(html).toContain("data-etl-step");
		expect(html).toContain("data-etl-code");
		expect(html).toContain("pandas");
		expect(html).toContain("sql");
	});

	it("a stopped pipeline reads red and shows the failure message", () => {
		const stopped = JSON.stringify({
			kind: "etl",
			steps: [
				{ kind: "map", label: null, params: { column: "y", expr: "z * 2" } },
			],
			result: {
				ok: false,
				error: { code: "EINVALID", message: "unknown column z" },
				row_count: 0,
				rows_truncated: false,
				trace: [
					{
						index: 0,
						kind: "map",
						label: null,
						rows_in: 2,
						rows_out: 2,
						ms: 0.05,
						ok: false,
						error: { code: "EINVALID", message: "unknown column z" },
					},
				],
			},
			code: {},
		});
		const html = renderToStaticMarkup(
			<EtlCard card={card(stopped)} lang="zh" />,
		);
		expect(html).toContain("中途失败");
		expect(html).toContain("--color-red");
		expect(html).toContain("unknown column z");
		expect(html).toContain("✗");
		expect(html).not.toContain("运行完成");
	});

	it("truncated preview shows the amber cap badge but keeps the truthful count", () => {
		const truncated = JSON.stringify({
			kind: "etl",
			steps: [
				{
					kind: "filter",
					label: null,
					params: { column: "x", op: "not_null" },
				},
			],
			result: {
				ok: true,
				error: null,
				row_count: 9000,
				rows_truncated: true,
				trace: [],
			},
			code: {},
		});
		const html = renderToStaticMarkup(
			<EtlCard card={card(truncated)} lang="zh" />,
		);
		expect(html).toContain("预览已截断");
		expect(html).toContain("--color-amber");
		expect(html).toContain("9000");
	});

	it("invalid artifact shows the parse error, never the notice or a status", () => {
		const html = renderToStaticMarkup(
			<EtlCard card={card("oops")} lang="zh" />,
		);
		expect(html).toContain("解析失败");
		expect(html).not.toContain("忠实起点");
		expect(html).not.toContain("data-etl-status");
	});
});

describe("dataPanelUtils · figure-check artifact parsing (pure)", () => {
	const clean = {
		kind: "figure_check",
		meta: { format: "pdf", run_id: "R-007", color_mode: "rgb" },
		check: {
			template: "ieee",
			ok: true,
			error_count: 0,
			warning_count: 1,
			info_count: 1,
			unknown_count: 1,
			issues: [
				{
					group: "image",
					code: "width_off_column",
					severity: "warning",
					message: "width 95mm off single column 88.9mm",
					fix_key: "set_width_mm",
					locator: "figure.figsize",
				},
				{
					group: "text",
					code: "min_font_unknown",
					severity: "info",
					message: "min font not provided",
					fix_key: "provide_min_font_pt",
					locator: "meta.min_font_pt",
				},
			],
		},
		caption: "Figure 1. Mean ± SD (3 ± 0.5); n = 12.",
		template_code: "import matplotlib\nmatplotlib.use('Agg')",
	};

	it("unwraps the check_figure artifact and keeps counts/issues/caption/meta", () => {
		const s = parseFigureCheckArtifact(JSON.stringify(clean));
		expect(s.ok).toBe(true);
		expect(s.checkOk).toBe(true);
		expect(s.errorCount).toBe(0);
		expect(s.warningCount).toBe(1);
		expect(s.infoCount).toBe(1);
		expect(s.unknownCount).toBe(1);
		expect(s.template).toBe("ieee");
		expect(s.format).toBe("pdf");
		expect(s.runId).toBe("R-007");
		expect(s.caption).toContain("Mean ± SD");
		expect(s.hasTemplateCode).toBe(true);
		expect(s.issues).toHaveLength(2);
		expect(s.issues[0].fixKey).toBe("set_width_mm");
		expect(s.issues[0].locator).toBe("figure.figsize");
		expect(s.issues[1].code).toBe("min_font_unknown");
		expect(s.issues[1].severity).toBe("info");
	});

	it("accepts a bare check report without the kind wrapper", () => {
		const s = parseFigureCheckArtifact(JSON.stringify(clean.check));
		expect(s.ok).toBe(true);
		expect(s.issues).toHaveLength(2);
		expect(s.hasTemplateCode).toBe(false);
		expect(s.caption).toBeNull();
		expect(s.format).toBeNull();
	});

	it("an error-grade defect flips checkOk=false but the artifact still parses", () => {
		const defective = {
			...clean,
			check: {
				...clean.check,
				ok: false,
				error_count: 2,
				issues: [
					{
						group: "image",
						code: "dpi_below_minimum",
						severity: "error",
						message: "dpi 72 < 300",
						fix_key: "raise_dpi",
						locator: "meta.dpi",
					},
					{
						group: "text",
						code: "fonts_not_embedded",
						severity: "error",
						message: "fonts not embedded",
						fix_key: "embed_fonts",
						locator: "pdf.fonttype",
					},
				],
			},
		};
		const s = parseFigureCheckArtifact(JSON.stringify(defective));
		expect(s.ok).toBe(true);
		expect(s.checkOk).toBe(false);
		expect(s.errorCount).toBe(2);
		expect(s.issues[0].severity).toBe("error");
		expect(s.issues[1].code).toBe("fonts_not_embedded");
	});

	it("all-unknown metadata stays info-grade and ok=true — never a fabricated pass", () => {
		const unknownOnly = {
			kind: "figure_check",
			meta: {},
			check: {
				template: null,
				ok: true,
				error_count: 0,
				warning_count: 0,
				info_count: 3,
				unknown_count: 3,
				issues: [
					{
						group: "image",
						code: "format_unknown",
						severity: "info",
						message: "format not provided",
						fix_key: "provide_format",
						locator: "meta.format",
					},
					{
						group: "image",
						code: "dpi_unknown",
						severity: "info",
						message: "dpi not provided",
						fix_key: "provide_dpi",
						locator: "meta.dpi",
					},
					{
						group: "text",
						code: "min_font_unknown",
						severity: "info",
						message: "font not provided",
						fix_key: "provide_font",
						locator: "meta.min_font_pt",
					},
				],
			},
			caption: null,
		};
		const s = parseFigureCheckArtifact(JSON.stringify(unknownOnly));
		expect(s.checkOk).toBe(true);
		expect(s.unknownCount).toBe(3);
		expect(s.infoCount).toBe(3);
		expect(s.template).toBeNull();
		expect(s.issues.every((i) => i.severity === "info")).toBe(true);
	});

	it("invalid JSON is an explicit error, never a fabricated checklist", () => {
		const s = parseFigureCheckArtifact("{not json");
		expect(s.ok).toBe(false);
		expect(s.error).toBeTruthy();
		expect(s.issues).toEqual([]);
	});

	it("non-object JSON is rejected", () => {
		expect(parseFigureCheckArtifact("[1,2]").ok).toBe(false);
	});

	it("a report without an issues list is rejected honestly", () => {
		const s = parseFigureCheckArtifact(
			JSON.stringify({ kind: "figure_check", meta: { format: "png" } }),
		);
		expect(s.ok).toBe(false);
		expect(s.error).toContain("issues");
	});

	it("isFigureCheckFile matches precheck artifacts, not other analysis JSON", () => {
		expect(isFigureCheckFile("figure-check.json")).toBe(true);
		expect(isFigureCheckFile("figure-check-fig1.json")).toBe(true);
		expect(isFigureCheckFile("fig.figure-check.json")).toBe(true);
		expect(isFigureCheckFile("schema.json")).toBe(false);
		expect(isFigureCheckFile("etl.json")).toBe(false);
		expect(isFigureCheckFile("figure-check.csv")).toBe(false);
	});
});

describe("DataPanel · figure-check card (renderToStaticMarkup)", () => {
	const card = (raw: string) => ({
		path: "analysis/figure-check.json",
		name: "figure-check.json",
		summary: parseFigureCheckArtifact(raw),
	});
	const clean = JSON.stringify({
		kind: "figure_check",
		meta: { format: "pdf", run_id: "R-007" },
		check: {
			template: "ieee",
			ok: true,
			error_count: 0,
			warning_count: 1,
			info_count: 0,
			unknown_count: 0,
			issues: [
				{
					group: "image",
					code: "width_off_column",
					severity: "warning",
					message: "width 95mm off single column 88.9mm",
					fix_key: "set_width_mm",
					locator: "figure.figsize",
				},
			],
		},
		caption: "Figure 1. Mean ± SD (3 ± 0.5); n = 12.",
		template_code: "import matplotlib",
	});

	it("renders the honest notice + pass badge + four groups + caption + code chip", () => {
		const html = renderToStaticMarkup(
			<FigureCheckCard card={card(clean)} lang="zh" />,
		);
		expect(html).toContain("data-figure-check-card");
		expect(html).toContain("data-figure-check-status");
		expect(html).toContain("机器可判定");
		expect(html).toContain("绝不伪造为通过");
		expect(html).toContain("预检通过");
		expect(html).toContain("--color-green");
		expect(html).toContain("图像");
		expect(html).toContain("标注");
		expect(html).toContain("文字");
		expect(html).toContain("溯源");
		expect(html).toContain("data-figure-check-group");
		expect(html).toContain("data-figure-check-issue");
		expect(html).toContain("width_off_column");
		expect(html).toContain("修复");
		expect(html).toContain("set_width_mm");
		expect(html).toContain("图注");
		expect(html).toContain("含模板代码");
		expect(html).toContain("ieee");
		expect(html).toContain("R-007");
	});

	it("an error-grade defect reads red with the defect count, never a pass", () => {
		const defective = JSON.stringify({
			kind: "figure_check",
			meta: { format: "png" },
			check: {
				template: "generic",
				ok: false,
				error_count: 2,
				warning_count: 0,
				info_count: 0,
				unknown_count: 0,
				issues: [
					{
						group: "image",
						code: "dpi_below_minimum",
						severity: "error",
						message: "dpi 72 < 300",
						fix_key: "raise_dpi",
						locator: "meta.dpi",
					},
					{
						group: "text",
						code: "fonts_not_embedded",
						severity: "error",
						message: "fonts not embedded",
						fix_key: "embed_fonts",
						locator: "pdf.fonttype",
					},
				],
			},
			caption: null,
		});
		const html = renderToStaticMarkup(
			<FigureCheckCard card={card(defective)} lang="zh" />,
		);
		expect(html).toContain("项硬伤");
		expect(html).toContain("--color-red");
		expect(html).toContain("dpi_below_minimum");
		expect(html).toContain("fonts_not_embedded");
		expect(html).not.toContain("预检通过");
	});

	it("unknown info issues show the unknown count and clear lines for empty groups", () => {
		const unknownOnly = JSON.stringify({
			kind: "figure_check",
			meta: {},
			check: {
				template: null,
				ok: true,
				error_count: 0,
				warning_count: 0,
				info_count: 1,
				unknown_count: 1,
				issues: [
					{
						group: "image",
						code: "dpi_unknown",
						severity: "info",
						message: "dpi not provided",
						fix_key: "provide_dpi",
						locator: "meta.dpi",
					},
				],
			},
			caption: null,
		});
		const html = renderToStaticMarkup(
			<FigureCheckCard card={card(unknownOnly)} lang="zh" />,
		);
		expect(html).toContain("未知");
		expect(html).toContain("dpi_unknown");
		expect(html).toContain("无问题");
		expect(html).toContain("预检通过");
	});

	it("invalid artifact shows the parse error, never the notice or a status", () => {
		const html = renderToStaticMarkup(
			<FigureCheckCard card={card("oops")} lang="zh" />,
		);
		expect(html).toContain("解析失败");
		expect(html).not.toContain("机器可判定");
		expect(html).not.toContain("data-figure-check-status");
	});

	it("en card is localized", () => {
		const html = renderToStaticMarkup(
			<FigureCheckCard card={card(clean)} lang="en" />,
		);
		expect(html).toContain("Precheck passed");
		expect(html).toContain("Image");
		expect(html).toContain("Provenance");
		expect(html).toContain("template code included");
	});
});
