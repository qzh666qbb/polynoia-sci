import { describe, expect, it } from "vitest";
import {
	bandStyle,
	confidenceBand,
	confidencePercent,
	INFERRED_CEILING,
	INFERRED_FLOOR,
	reasonKey,
	styleForConfidence,
} from "./confidence";

describe("confidenceBand (mirrors server runtime/confidence.py)", () => {
	it("maps fact / unknown / inferred exactly", () => {
		expect(confidenceBand(1.0)).toBe("fact");
		expect(confidenceBand(0.0)).toBe("unknown");
		expect(confidenceBand(0.95)).toBe("inferred");
		expect(confidenceBand(0.6)).toBe("inferred");
		expect(confidenceBand(0.3)).toBe("inferred");
	});
});

describe("bandStyle visual language", () => {
	it("fact is solid green, inferred/unknown are dashed", () => {
		expect(bandStyle("fact").dashed).toBe(false);
		expect(bandStyle("fact").tone).toBe("var(--color-green)");
		expect(bandStyle("inferred").dashed).toBe(true);
		expect(bandStyle("inferred").tone).toBe("var(--color-amber)");
		expect(bandStyle("unknown").dashed).toBe(true);
	});
	it("styleForConfidence routes through the band inverse", () => {
		expect(styleForConfidence(1.0).labelKey).toBe("confidenceFact");
		expect(styleForConfidence(0.6).labelKey).toBe("confidenceInferred");
		expect(styleForConfidence(0.0).labelKey).toBe("confidenceUnknown");
	});
});

describe("confidencePercent honors the inferred ceiling", () => {
	it("fact shows 100%, unknown shows 0%", () => {
		expect(confidencePercent(1.0)).toBe("100%");
		expect(confidencePercent(0.0)).toBe("0%");
	});
	it("inferred never displays as certainty", () => {
		expect(confidencePercent(0.95)).toBe("95%");
		expect(confidencePercent(0.6)).toBe("60%");
		// A stray value above the ceiling is clamped down, never shown as 100%.
		expect(confidencePercent(0.999)).toBe("95%");
		expect(confidencePercent(0.01)).toBe("30%");
	});
	it("ceiling/floor constants match the server", () => {
		expect(INFERRED_CEILING).toBe(0.95);
		expect(INFERRED_FLOOR).toBe(0.3);
	});
});

describe("reasonKey maps server reason codes", () => {
	it("maps known codes and returns null for unknown", () => {
		expect(reasonKey("unclosed_outcome")).toBe("confidenceReasonUnclosed");
		expect(reasonKey("gap_healed")).toBe("confidenceReasonGapHealed");
		expect(reasonKey("explicit_causation")).toBe("confidenceReasonExplicitCausation");
		expect(reasonKey("blame_inference")).toBe("confidenceReasonBlameInference");
		expect(reasonKey("unknown_duration")).toBe("confidenceReasonUnknownDuration");
		expect(reasonKey("not_a_code")).toBeNull();
	});
});
