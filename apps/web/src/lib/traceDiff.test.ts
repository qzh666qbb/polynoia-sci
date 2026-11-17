import { describe, expect, it } from "vitest";
import {
	type Divergence,
	changeTypeKey,
	changeTypeTone,
	causeClassKey,
	causeClassTone,
	countByType,
	groupRegions,
	parseTraceDiff,
	traceDiffArtifactKind,
} from "./traceDiff";

const DIFF = {
	kind: "trace_diff",
	similarity: 0.82,
	n_baseline: 3,
	n_candidate: 4,
	n_aligned: 3,
	n_masked_a: 0,
	n_masked_b: 1,
	divergences: [
		{
			change_type: "event-inserted",
			baseline_index: -1,
			candidate_index: 1,
			kind_a: "",
			kind_b: "extra.step",
			significance: 0.7,
			region_id: 0,
			cause_class: "cause",
			confidence: 0.6,
			detail: "",
		},
		{
			change_type: "error-introduced",
			baseline_index: 2,
			candidate_index: 3,
			kind_a: "run.end",
			kind_b: "run.end",
			significance: 0.9,
			region_id: 1,
			cause_class: "effect",
			confidence: 0.8,
			detail: "status error",
		},
	],
	score: {
		severity: 0.5,
		confidence: 0.6,
		impact: 0.8,
		breadth: 0.66,
		structural_ratio: 0.5,
	},
	regions: 2,
	structural_only: true,
	band_used: 4,
	overflow: false,
	labels: ["事件差分默认只报结构变化;ambiguous 不强行归因;置信度是因果推断非事实"],
};

describe("parseTraceDiff — valid", () => {
	it("parses the kind-wrapped tool output", () => {
		const r = parseTraceDiff(JSON.stringify(DIFF));
		expect(r.ok).toBe(true);
		if (!r.ok) return;
		expect(r.value.similarity).toBe(0.82);
		expect(r.value.divergences).toHaveLength(2);
		expect(r.value.score.severity).toBe(0.5);
		expect(r.value.regions).toBe(2);
		expect(r.value.structural_only).toBe(true);
		expect(r.value.overflow).toBe(false);
		expect(r.value.labels[0]).toContain("不强行归因");
	});

	it("parses a bare diff (no kind wrapper)", () => {
		const { kind: _kind, ...bare } = DIFF;
		const r = parseTraceDiff(JSON.stringify(bare));
		expect(r.ok).toBe(true);
		if (r.ok) expect(r.value.divergences[1].kind_b).toBe("run.end");
	});

	it("keeps the absent side index negative (insert/missing are honest)", () => {
		const r = parseTraceDiff(JSON.stringify(DIFF));
		expect(r.ok).toBe(true);
		if (!r.ok) return;
		expect(r.value.divergences[0].baseline_index).toBe(-1);
		expect(r.value.divergences[0].cause_class).toBe("cause");
	});

	it("defaults optional region_id / cause_class / detail when absent", () => {
		const bare = {
			...DIFF,
			divergences: [
				{
					change_type: "stack-change",
					baseline_index: 0,
					candidate_index: 0,
					kind_a: "a",
					kind_b: "b",
					significance: 0.8,
					confidence: 0.5,
				},
			],
		};
		const r = parseTraceDiff(JSON.stringify(bare));
		expect(r.ok).toBe(true);
		if (!r.ok) return;
		const d = r.value.divergences[0];
		expect(d.region_id).toBe(0);
		expect(d.cause_class).toBe("ambiguous");
		expect(d.detail).toBe("");
	});

	it("filters non-string labels rather than coercing them", () => {
		const r = parseTraceDiff(
			JSON.stringify({ ...DIFF, labels: ["ok", 42, null, "two"] }),
		);
		expect(r.ok).toBe(true);
		if (r.ok) expect(r.value.labels).toEqual(["ok", "two"]);
	});
});

describe("parseTraceDiff — honest rejection", () => {
	it("rejects invalid JSON", () => {
		expect(parseTraceDiff("{not json").ok).toBe(false);
	});

	it("rejects a non-object artifact", () => {
		expect(parseTraceDiff("[]").ok).toBe(false);
		expect(parseTraceDiff("42").ok).toBe(false);
	});

	it("rejects a missing similarity / divergences / score", () => {
		const { similarity: _s, ...noSim } = DIFF;
		expect(parseTraceDiff(JSON.stringify(noSim)).ok).toBe(false);
		const { divergences: _d, ...noDiv } = DIFF;
		expect(parseTraceDiff(JSON.stringify(noDiv)).ok).toBe(false);
		const { score: _sc, ...noScore } = DIFF;
		expect(parseTraceDiff(JSON.stringify(noScore)).ok).toBe(false);
	});

	it("rejects a non-numeric score field", () => {
		const bad = { ...DIFF, score: { ...DIFF.score, severity: "high" } };
		expect(parseTraceDiff(JSON.stringify(bad)).ok).toBe(false);
	});

	it("rejects an unknown change_type", () => {
		const bad = {
			...DIFF,
			divergences: [{ ...DIFF.divergences[0], change_type: "teleport" }],
		};
		expect(parseTraceDiff(JSON.stringify(bad)).ok).toBe(false);
	});

	it("rejects non-numeric indices / significance / confidence", () => {
		for (const patch of [
			{ baseline_index: "1" },
			{ candidate_index: null },
			{ significance: "0.9" },
			{ confidence: undefined },
		]) {
			const bad = {
				...DIFF,
				divergences: [{ ...DIFF.divergences[0], ...patch }],
			};
			expect(parseTraceDiff(JSON.stringify(bad)).ok).toBe(false);
		}
	});

	it("rejects non-string kinds", () => {
		const bad = {
			...DIFF,
			divergences: [{ ...DIFF.divergences[0], kind_a: 5 }],
		};
		expect(parseTraceDiff(JSON.stringify(bad)).ok).toBe(false);
	});

	it("rejects non-boolean structural_only / overflow", () => {
		expect(
			parseTraceDiff(JSON.stringify({ ...DIFF, structural_only: "yes" })).ok,
		).toBe(false);
		expect(parseTraceDiff(JSON.stringify({ ...DIFF, overflow: 1 })).ok).toBe(
			false,
		);
	});

	it("rejects a missing count field", () => {
		const { n_aligned: _n, ...rest } = DIFF;
		expect(parseTraceDiff(JSON.stringify(rest)).ok).toBe(false);
	});
});

describe("traceDiffArtifactKind", () => {
	it("detects the kind wrapper", () => {
		expect(traceDiffArtifactKind(JSON.stringify(DIFF))).toBe("diff");
	});

	it("detects the core shape without a wrapper", () => {
		const { kind: _kind, ...bare } = DIFF;
		expect(traceDiffArtifactKind(JSON.stringify(bare))).toBe("diff");
	});

	it("returns null for a non-diff artifact", () => {
		expect(traceDiffArtifactKind(JSON.stringify({ kind: "sweep_plan" }))).toBeNull();
		expect(traceDiffArtifactKind("{bad")).toBeNull();
		expect(traceDiffArtifactKind("[]")).toBeNull();
	});
});

describe("groupRegions", () => {
	const d = (region: number, type: Divergence["change_type"]): Divergence => ({
		change_type: type,
		baseline_index: 0,
		candidate_index: 0,
		kind_a: "a",
		kind_b: "b",
		significance: 0.5,
		region_id: region,
		cause_class: "ambiguous",
		confidence: 0.4,
		detail: "",
	});

	it("groups by region_id ascending and preserves within-region order", () => {
		const regions = groupRegions([
			d(2, "stack-change"),
			d(0, "event-inserted"),
			d(0, "error-introduced"),
			d(1, "event-missing"),
		]);
		expect(regions.map((r) => r.region_id)).toEqual([0, 1, 2]);
		expect(regions[0].items.map((i) => i.change_type)).toEqual([
			"event-inserted",
			"error-introduced",
		]);
	});

	it("returns an empty list for no divergences", () => {
		expect(groupRegions([])).toEqual([]);
	});
});

describe("countByType", () => {
	it("zero-fills every known type and counts the present ones", () => {
		const r = parseTraceDiff(JSON.stringify(DIFF));
		expect(r.ok).toBe(true);
		if (!r.ok) return;
		const counts = countByType(r.value.divergences);
		expect(counts["event-inserted"]).toBe(1);
		expect(counts["error-introduced"]).toBe(1);
		expect(counts["stack-change"]).toBe(0);
		expect(counts["value-jitter"]).toBe(0);
	});
});

describe("presentation mappings", () => {
	it("maps change types to semantic tones (error/missing red, inserted green)", () => {
		expect(changeTypeTone("error-introduced")).toBe("red");
		expect(changeTypeTone("event-missing")).toBe("red");
		expect(changeTypeTone("event-inserted")).toBe("green");
		expect(changeTypeTone("stack-change")).toBe("amber");
		expect(changeTypeTone("value-jitter")).toBe("fg");
	});

	it("maps cause classes (cause red, effect amber, ambiguous gray — never forced)", () => {
		expect(causeClassTone("cause")).toBe("red");
		expect(causeClassTone("effect")).toBe("amber");
		expect(causeClassTone("ambiguous")).toBe("fg");
	});

	it("every change type / cause class has an i18n key", () => {
		expect(changeTypeKey("channel-sequence")).toBe("traceDiffChannelSequence");
		expect(causeClassKey("ambiguous")).toBe("traceDiffAmbiguous");
	});
});