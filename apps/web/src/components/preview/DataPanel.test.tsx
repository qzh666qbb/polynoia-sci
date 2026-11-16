import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

const state = { lang: "zh" as const };

vi.mock("../../store", () => ({
	useStore: (selector: (snapshot: typeof state) => unknown) => selector(state),
}));

import {
	ContractStatusCard,
	DataPanelEmptyState,
	SchemaCard,
	UploadHealthCard,
} from "./DataPanel";
import {
	isSchemaFile,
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
