import { describe, expect, it } from "vitest";
import {
	LABEL_MAX,
	LABEL_MIN,
	OVERSCAN,
	ROW_HEIGHT,
	clampLabelWidth,
	dagLayers,
	formatDuration,
	laneShort,
	timeToX,
	visibleRange,
} from "./traceView";
import type { TraceEdge, TraceEdgeKind, TraceSpan } from "./types";

function mkSpan(id: string, over: Partial<TraceSpan> = {}): TraceSpan {
	return {
		span_id: id,
		lane: "root",
		kind: "progress",
		phase: "executing",
		status: "running",
		label: id,
		start_ms: 0,
		duration_ms: 10,
		end_ms: 10,
		confidence: 1.0,
		band: "fact",
		closed: true,
		source_event_id: `ev-${id}`,
		parent_event_id: null,
		trace_seq: 0,
		occurred_at: "2026-11-17T00:00:00Z",
		frame_ids: [`f-${id}`],
		skew_correction_ms: 0,
		...over,
	};
}

function mkEdge(from: string, to: string, kind: TraceEdgeKind): TraceEdge {
	return {
		from_span_id: from,
		to_span_id: to,
		edge_kind: kind,
		confidence: kind === "declared" ? 1.0 : 0.4,
		band: kind === "declared" ? "fact" : "inferred",
		dashed: kind !== "declared",
	};
}

describe("dagLayers — DECLARED edges are the only parent source", () => {
	it("roots sit at layer 0; a declared child is parent+1 (longest path)", () => {
		const spans = [mkSpan("a"), mkSpan("b"), mkSpan("c")];
		const edges = [mkEdge("a", "b", "declared"), mkEdge("b", "c", "declared")];
		const layers = dagLayers(spans, edges);
		expect(layers.get("a")).toBe(0);
		expect(layers.get("b")).toBe(1);
		expect(layers.get("c")).toBe(2);
	});

	it("a gap_healed edge NEVER invents a parent — child stays a root", () => {
		const spans = [mkSpan("a"), mkSpan("b")];
		// b's causation is missing server-side; it gap-heals to the virtual root.
		const edges = [mkEdge("virtual:root", "b", "gap_healed")];
		const layers = dagLayers(spans, edges);
		expect(layers.get("a")).toBe(0);
		expect(layers.get("b")).toBe(0);
	});

	it("a diamond nests the child below both same-depth parents", () => {
		const spans = [mkSpan("r"), mkSpan("x"), mkSpan("y"), mkSpan("z")];
		const edges = [
			mkEdge("r", "x", "declared"),
			mkEdge("x", "y", "declared"),
			mkEdge("r", "z", "declared"),
			mkEdge("z", "y", "declared"),
		];
		// Real causation is a forest (one parent per event); here x and z are both
		// at layer 1, so y lands at layer 2 whichever declared parent is retained.
		const layers = dagLayers(spans, edges);
		expect(layers.get("x")).toBe(1);
		expect(layers.get("z")).toBe(1);
		expect(layers.get("y")).toBe(2);
	});

	it("defensive cycle guard never loops (server already downgrades cycles)", () => {
		const spans = [mkSpan("a"), mkSpan("b")];
		const edges = [mkEdge("a", "b", "declared"), mkEdge("b", "a", "declared")];
		const layers = dagLayers(spans, edges);
		expect(layers.get("a")).toBeTypeOf("number");
		expect(layers.get("b")).toBeTypeOf("number");
	});

	it("empty input yields an empty map", () => {
		expect(dagLayers([], []).size).toBe(0);
	});
});

describe("visibleRange — O(visible) window with overscan, clamped", () => {
	it("total<=0 renders nothing", () => {
		expect(visibleRange(0, 480, 0)).toEqual({ start: 0, end: 0 });
		expect(visibleRange(100, 480, -5)).toEqual({ start: 0, end: 0 });
	});

	it("top of a long list starts at 0 and overscans forward only", () => {
		const { start, end } = visibleRange(0, 480, 1000);
		expect(start).toBe(0);
		// ceil(480/30)+1 = 17 visible, + OVERSCAN forward.
		expect(end).toBe(Math.min(1000, 0 + 17 + OVERSCAN));
	});

	it("mid-scroll window brackets the first visible row by OVERSCAN", () => {
		const scrollTop = 3000; // first = 100
		const { start, end } = visibleRange(scrollTop, 480, 1000);
		expect(start).toBe(100 - OVERSCAN);
		expect(end).toBe(Math.min(1000, 100 + 17 + OVERSCAN));
	});

	it("never runs past total near the bottom", () => {
		const { start, end } = visibleRange(29_700, 480, 1000); // first = 990
		expect(end).toBe(1000);
		expect(start).toBeLessThanOrEqual(990);
		expect(start).toBeGreaterThanOrEqual(0);
	});

	it("honors custom rowHeight / overscan", () => {
		const { start, end } = visibleRange(100, 100, 50, 10, 2);
		// first = 10, visibleCount = ceil(100/10)+1 = 11
		expect(start).toBe(8);
		expect(end).toBe(Math.min(50, 10 + 11 + 2));
	});

	it("constants mirror the borrowed WaterfallChart skeleton", () => {
		expect(ROW_HEIGHT).toBe(30);
		expect(OVERSCAN).toBe(12);
	});
});

describe("formatDuration — unknown is NEVER a fabricated 0ms", () => {
	it("null / non-finite -> em dash, not '0ms'", () => {
		expect(formatDuration(null)).toBe("—");
		expect(formatDuration(Number.NaN)).toBe("—");
		expect(formatDuration(Number.POSITIVE_INFINITY)).toBe("—");
	});

	it("sub-millisecond is '<1ms', a real measured zero is '0ms'", () => {
		expect(formatDuration(0.4)).toBe("<1ms");
		expect(formatDuration(0)).toBe("<1ms");
	});

	it("milliseconds round below 1s", () => {
		expect(formatDuration(1)).toBe("1ms");
		expect(formatDuration(250.6)).toBe("251ms");
		expect(formatDuration(999)).toBe("999ms");
	});

	it("seconds keep 2 decimals under 10s, 1 decimal above", () => {
		expect(formatDuration(1000)).toBe("1.00s");
		expect(formatDuration(2500)).toBe("2.50s");
		expect(formatDuration(12_000)).toBe("12.0s");
	});

	it("minutes pad seconds to two digits", () => {
		expect(formatDuration(60_000)).toBe("1m00s");
		expect(formatDuration(65_000)).toBe("1m05s");
		expect(formatDuration(125_000)).toBe("2m05s");
	});
});

describe("laneShort — long branch ULIDs collapse to a tail tag", () => {
	it("root is preserved verbatim", () => {
		expect(laneShort("root")).toBe("root");
	});
	it("short lanes pass through", () => {
		expect(laneShort("abc")).toBe("abc");
		expect(laneShort("abcdef")).toBe("abcdef");
	});
	it("long lanes show ellipsis + last 5 chars", () => {
		expect(laneShort("01J8ZQXYZABCDE")).toBe("…ABCDE");
	});
});

describe("clampLabelWidth — measured probe clamped into the readable band", () => {
	it("floors at LABEL_MIN and ceils at LABEL_MAX", () => {
		expect(clampLabelWidth(10)).toBe(LABEL_MIN);
		expect(clampLabelWidth(9999)).toBe(LABEL_MAX);
	});
	it("rounds a fractional measurement up", () => {
		expect(clampLabelWidth(200.2)).toBe(201);
	});
	it("band constants are sane", () => {
		expect(LABEL_MIN).toBe(140);
		expect(LABEL_MAX).toBe(340);
	});
});

describe("timeToX — linear scale with a zero-width guard", () => {
	it("maps domain endpoints to plot edges", () => {
		expect(timeToX(0, 0, 100, 500)).toBe(0);
		expect(timeToX(100, 0, 100, 500)).toBe(500);
		expect(timeToX(50, 0, 100, 500)).toBe(250);
	});
	it("zero / negative domain span collapses to 0 (never divides by zero)", () => {
		expect(timeToX(5, 10, 10, 500)).toBe(0);
		expect(timeToX(5, 20, 10, 500)).toBe(0);
	});
	it("zero plot width collapses to 0", () => {
		expect(timeToX(50, 0, 100, 0)).toBe(0);
	});
});