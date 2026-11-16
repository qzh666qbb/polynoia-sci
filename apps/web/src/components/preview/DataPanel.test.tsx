import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

const state = { lang: "zh" as const };

vi.mock("../../store", () => ({
	useStore: (selector: (snapshot: typeof state) => unknown) => selector(state),
}));

import {
	ContractStatusCard,
	DataPanelEmptyState,
	UploadHealthCard,
} from "./DataPanel";
import {
	parseMetricContract,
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
