import { describe, expect, it } from "vitest";
import { formatMetricValue, sameOutput, sourceKey } from "./scienceOutput";
import type { ScienceOutput } from "./types";

function out(overrides: Partial<ScienceOutput> = {}): ScienceOutput {
	return {
		source_kind: "run",
		source_id: "R1",
		label: "fit",
		lang: "zh",
		metrics: [
			{
				key: "rmse",
				label: "RMSE",
				value: 0.5,
				unit: "",
				severity: "info",
				hint: "",
				method: "",
			},
		],
		hash: "sha256:abc",
		...overrides,
	};
}

describe("sourceKey", () => {
	it("isolates per kind + id", () => {
		expect(sourceKey("run", "R1")).toBe("run:R1");
		expect(sourceKey("writing", "set1/v1/default")).toBe(
			"writing:set1/v1/default",
		);
		expect(sourceKey("run", "R1")).not.toBe(sourceKey("writing", "R1"));
	});
});

describe("sameOutput (idempotent publish)", () => {
	it("equal by hash regardless of locale chrome", () => {
		const a = out({ label: "拟合", lang: "zh" });
		const b = out({ label: "fit", lang: "en" });
		expect(sameOutput(a, b)).toBe(true);
	});

	it("different hash is a different output", () => {
		expect(
			sameOutput(out({ hash: "sha256:abc" }), out({ hash: "sha256:def" })),
		).toBe(false);
	});

	it("null/undefined never equals", () => {
		expect(sameOutput(null, out())).toBe(false);
		expect(sameOutput(out(), undefined)).toBe(false);
		expect(sameOutput(null, null)).toBe(false);
	});

	it("falls back to semantic identity when hash absent", () => {
		const a = out({ hash: "" });
		const b = out({ hash: "" });
		expect(sameOutput(a, b)).toBe(true);
		const c = out({ hash: "", source_id: "R2" });
		expect(sameOutput(a, c)).toBe(false);
	});
});

describe("formatMetricValue", () => {
	it("renders a 0..1 rate as a percentage", () => {
		expect(formatMetricValue(0.9, "%")).toBe("90%");
		expect(formatMetricValue(0.825, "%")).toBe("83%");
		expect(formatMetricValue(1, "%")).toBe("100%");
	});

	it("appends a non-percent unit", () => {
		expect(formatMetricValue(3, "轮")).toBe("3 轮");
		expect(formatMetricValue(0.5, "")).toBe("0.5");
	});

	it("trims trailing zeros and rounds large numbers", () => {
		expect(formatMetricValue(0.5, "")).toBe("0.5");
		expect(formatMetricValue(0.123456789, "")).toBe("0.1235");
		expect(formatMetricValue(1234.5678, "")).toBe("1235");
	});

	it("null is unmeasurable, never a fabricated 0", () => {
		expect(formatMetricValue(null, "%")).toBe("—");
		expect(formatMetricValue(null, "")).toBe("—");
	});

	it("a pre-formatted string passes through verbatim", () => {
		expect(formatMetricValue("n/a", "")).toBe("n/a");
	});
});
