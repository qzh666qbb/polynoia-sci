import { describe, expect, it } from "vitest";
import {
	FAST_PATH_THRESHOLD,
	RETAINED_SPAN_CAP,
	STREAM_RULES_VERSION,
	StreamingTraceAnalyzer,
	analyzeTraceStream,
	analyzeTraceText,
	flattenOtel,
	normalizeEvent,
	toTraceViewData,
} from "./traceAnalyzer";

function streamFromChunks(chunks: Uint8Array[]): ReadableStream<Uint8Array> {
	return new ReadableStream<Uint8Array>({
		start(c) {
			for (const ch of chunks) c.enqueue(ch);
			c.close();
		},
	});
}
/** Split the UTF-8 BYTES (not chars) so a multibyte char straddles chunk boundaries. */
function byteChunks(text: string, size = 1): Uint8Array[] {
	const bytes = new TextEncoder().encode(text);
	const out: Uint8Array[] = [];
	for (let i = 0; i < bytes.length; i += size) out.push(bytes.slice(i, i + size));
	return out;
}

describe("constants — single source, doc ↔ code", () => {
	it("FAST_PATH_THRESHOLD is pinned to 10MB (not NodeVerdict's drifted 16MB)", () => {
		expect(FAST_PATH_THRESHOLD).toBe(10 * 1024 * 1024);
	});
	it("retained cap is 250k; rules are versioned", () => {
		expect(RETAINED_SPAN_CAP).toBe(250_000);
		expect(STREAM_RULES_VERSION).toBe("streaming-trace/v1");
	});
});

describe("normalizeEvent — multi-format extraction", () => {
	it("reads an OTel flattened span as self-contained (ns -> ms)", () => {
		const ev = normalizeEvent(
			{ spanId: "s1", parentSpanId: "p", name: "GET", startTimeUnixNano: 2e9, endTimeUnixNano: 5e9, status: { code: 2 } },
			0,
		);
		expect(ev).toMatchObject({ type: "span", op_id: "s1", start_ms: 2000, end_ms: 5000, parent_id: "p", error: true, status: "error" });
	});
	it("maps Polynoia lifecycle event_type to start/end with payload id", () => {
		const start = normalizeEvent({ event_type: "runtime.attempt_started", payload: { attempt_id: "a1", branch_id: "b1" }, occurred_at: "2026-11-17T00:00:00Z" }, 1);
		const end = normalizeEvent({ event_type: "runtime.attempt_finished", payload: { attempt_id: "a1", status: "failed" }, occurred_at: "2026-11-17T00:00:01Z" }, 2);
		expect(start).toMatchObject({ type: "start", op_id: "a1", lane: "b1" });
		expect(end).toMatchObject({ type: "end", op_id: "a1", status: "failed", error: true });
	});
	it("returns null for an object with no operation id (skipped, named)", () => {
		expect(normalizeEvent({ foo: 1 }, 0)).toBeNull();
		expect(normalizeEvent(null, 0)).toBeNull();
		expect(normalizeEvent(42, 0)).toBeNull();
	});
});

describe("StreamingTraceAnalyzer — pairing + honesty", () => {
	it("pairs start/end into a closed span; duration comes from the PAIR", () => {
		const r = analyzeTraceText(JSON.stringify([
			{ op_id: "a", phase: "start", ts_ms: 100, lane: "root", label: "A" },
			{ op_id: "b", phase: "start", ts_ms: 150, lane: "w1", parent_id: "a" },
			{ op_id: "b", phase: "end", ts_ms: 250, status: "completed" },
			{ op_id: "a", phase: "end", ts_ms: 400, status: "completed" },
		]));
		expect(r.stats).toMatchObject({ event_count: 4, span_count: 2, closed_count: 2, open_count: 0, truncated: false });
		expect(r.spans.map((s) => s.span_id)).toEqual(["a", "b"]); // pre-sorted by start_ms
		expect(r.spans[0]).toMatchObject({ start_ms: 100, duration_ms: 300, end_ms: 400, closed: true, band: "fact", confidence: 1.0 });
		expect(r.spans[1]).toMatchObject({ start_ms: 150, duration_ms: 100, closed: true });
		expect(r.edges).toEqual([{ from_span_id: "a", to_span_id: "b", edge_kind: "declared", confidence: 1.0, band: "fact", dashed: false }]);
	});

	it("end-without-start and start-without-end both yield duration null, NEVER a fake 0", () => {
		const r = analyzeTraceText(JSON.stringify([
			{ op_id: "open", phase: "start", ts_ms: 10 },
			{ op_id: "orphan", phase: "end", ts_ms: 20 },
		]));
		expect(r.stats).toMatchObject({ span_count: 2, closed_count: 0, open_count: 2 });
		for (const s of r.spans) {
			expect(s.duration_ms).toBeNull();
			expect(s.end_ms).toBeNull();
			expect(s.closed).toBe(false);
			expect(s.band).toBe("inferred");
		}
		expect(r.duration_buckets.every((b) => b.count === 0)).toBe(true);
	});

	it("counts errors from a failed end event", () => {
		const r = analyzeTraceText(JSON.stringify([
			{ op_id: "x", phase: "start", ts_ms: 0 },
			{ op_id: "x", phase: "end", ts_ms: 5, status: "failed" },
		]));
		expect(r.stats.error_count).toBe(1);
		expect(r.spans[0].status).toBe("failed");
	});

	it("pre-sorts retained spans by start_ms regardless of arrival order", () => {
		const r = analyzeTraceText(JSON.stringify([
			{ op_id: "late", phase: "start", ts_ms: 500 },
			{ op_id: "early", phase: "start", ts_ms: 100 },
			{ op_id: "late", phase: "end", ts_ms: 600 },
			{ op_id: "early", phase: "end", ts_ms: 200 },
		]));
		expect(r.spans.map((s) => s.span_id)).toEqual(["early", "late"]);
	});
});

describe("StreamingTraceAnalyzer — retained cap ⊥ FULL aggregate (gap fix)", () => {
	const many: unknown[] = [];
	for (let i = 0; i < 10; i++) {
		many.push({ op_id: `s${i}`, phase: "start", ts_ms: i * 10, lane: i % 2 ? "w1" : "root" });
		many.push({ op_id: `s${i}`, phase: "end", ts_ms: i * 10 + 5 });
	}
	const r = analyzeTraceText(JSON.stringify(many), { retainedCap: 3 });

	it("truncates retained but keeps FULL counts + flag + label", () => {
		expect(r.stats.span_count).toBe(10);
		expect(r.stats.retained_count).toBe(3);
		expect(r.stats.closed_count).toBe(10);
		expect(r.stats.truncated).toBe(true);
		expect(r.spans.length).toBe(3);
		expect(r.labels).toContain("retained-capped/aggregate-full/lossy");
	});
	it("duration histogram covers ALL 10 spans (O(1) buckets, not a capped array)", () => {
		const total = r.duration_buckets.reduce((a, b) => a + b.count, 0);
		expect(total).toBe(10);
		expect(r.duration_buckets.find((b) => b.label === "1-10ms")?.count).toBe(10);
	});
	it("lane counts are FULL; indexes cover only the retained subset", () => {
		expect(r.lanes.find((l) => l.id === "root")?.span_count).toBe(5);
		expect(r.lanes.find((l) => l.id === "w1")?.span_count).toBe(5);
		expect(Object.keys(r.by_operation_id).length).toBe(3);
		expect(Object.values(r.by_lane).flat().length).toBe(3);
	});
	it("by_operation_id maps to the sorted retained index", () => {
		expect(r.by_operation_id[r.spans[0].span_id]).toBe(0);
		expect(r.by_operation_id[r.spans[2].span_id]).toBe(2);
	});
});

describe("OTel object form is SUPPORTED (NodeVerdict rejected it)", () => {
	const otel = {
		resourceSpans: [{ scopeSpans: [{ spans: [
			{ spanId: "s1", name: "GET /x", startTimeUnixNano: 1e9, endTimeUnixNano: 2e9, status: { code: 1 } },
			{ spanId: "s2", parentSpanId: "s1", name: "db", startTimeUnixNano: 1.2e9, endTimeUnixNano: 1.5e9, status: { code: 2 } },
		] }] }],
	};
	it("flattens resourceSpans.scopeSpans.spans and labels it not-streamed", () => {
		const r = analyzeTraceText(JSON.stringify(otel));
		expect(r.source).toBe("otel-object");
		expect(r.stats.span_count).toBe(2);
		expect(r.stats.error_count).toBe(1);
		expect(r.labels).toContain("otel-object-parsed-in-full/not-streamed");
		expect(r.edges[0]).toMatchObject({ from_span_id: "s1", to_span_id: "s2" });
	});
	it("flattenOtel also accepts common wrappers and rejects unknown objects honestly", () => {
		expect(flattenOtel({ events: [{ op_id: "a" }] })).toEqual([{ op_id: "a" }]);
		expect(() => flattenOtel({ foo: 1 })).toThrow(/unrecognized trace object/);
	});
});

describe("streaming ↔ full-parse PARITY (1-byte chunks, multibyte + escapes)", () => {
	const events = [
		{ op_id: "a", phase: "start", ts_ms: 100, lane: "root", label: '根 "quoted" 操作 😀' },
		{ op_id: "b", phase: "start", ts_ms: 150, lane: "w1", parent_id: "a", label: "子\\任务\n换行" },
		{ op_id: "b", phase: "end", ts_ms: 250, status: "completed" },
		{ op_id: "a", phase: "end", ts_ms: 400, status: "completed" },
		{ op_id: "open", phase: "start", ts_ms: 420, label: "未闭合 café" },
		{ spanId: "otel1", name: "GET", startTimeUnixNano: 5e9, endTimeUnixNano: 5.001e9 },
	];
	const text = JSON.stringify(events);

	it("analyzeTraceStream(1-byte chunks) == analyzeTraceText(whole)", async () => {
		const full = analyzeTraceText(text);
		const streamed = await analyzeTraceStream(streamFromChunks(byteChunks(text, 1)));
		expect(streamed.spans).toEqual(full.spans);
		expect(streamed.edges).toEqual(full.edges);
		expect(streamed.stats).toEqual(full.stats);
		expect(streamed.lanes).toEqual(full.lanes);
		expect(streamed.time_domain).toEqual(full.time_domain);
		expect(streamed.by_operation_id).toEqual(full.by_operation_id);
		expect(streamed.by_lane).toEqual(full.by_lane);
		expect(streamed.duration_buckets).toEqual(full.duration_buckets);
		expect(streamed.source).toBe("array");
		// multibyte label survived the byte-split + TextDecoder stream:true reassembly
		expect(streamed.spans.find((s) => s.span_id === "a")?.label).toBe('根 "quoted" 操作 😀');
	});

	it("OTel object form also reaches parity through the stream", async () => {
		const otel = { resourceSpans: [{ scopeSpans: [{ spans: [{ spanId: "s1", name: "操作😀", startTimeUnixNano: 1e9, endTimeUnixNano: 2e9 }] }] }] };
		const t = JSON.stringify(otel);
		const full = analyzeTraceText(t);
		const streamed = await analyzeTraceStream(streamFromChunks(byteChunks(t, 1)));
		expect(streamed.spans).toEqual(full.spans);
		expect(streamed.source).toBe("otel-object");
	});

	it("emits throttled progress ending at ratio 1 with full event count", async () => {
		const seen: number[] = [];
		const r = await analyzeTraceStream(streamFromChunks(byteChunks(text, 7)), {
			totalBytes: new TextEncoder().encode(text).byteLength,
			onProgress: (p) => seen.push(p.ratio),
		});
		expect(seen[seen.length - 1]).toBe(1);
		expect(r.stats.event_count).toBe(events.length);
	});

	it("rejects an empty / non-JSON file honestly", async () => {
		await expect(analyzeTraceStream(streamFromChunks(byteChunks("   ")))).rejects.toThrow(/empty or non-JSON/);
		expect(() => analyzeTraceText("{not json")).toThrow();
	});
});

describe("toTraceViewData — waterfall adapter, no fabricated governance counts", () => {
	it("maps spans/edges/lanes/domain and sets frame_count = full event count", () => {
		const r = analyzeTraceText(JSON.stringify([
			{ op_id: "a", phase: "start", ts_ms: 0 },
			{ op_id: "a", phase: "end", ts_ms: 10 },
		]));
		const view = toTraceViewData(r);
		expect(view.spans).toBe(r.spans);
		expect(view.stats.frame_count).toBe(r.stats.event_count);
		expect(view.stats.span_count).toBe(r.stats.span_count);
		expect(view.stats.declared_count).toBe(r.edges.length);
		expect(view.stats.gap_heal_count).toBeUndefined();
		expect(view.stats.orphan_count).toBeUndefined();
		expect(view.run_id).toBeNull();
	});
});

describe("StreamingTraceAnalyzer — direct observe API", () => {
	it("last start wins for a repeated op_id (retry of the same attempt)", () => {
		const a = new StreamingTraceAnalyzer();
		a.observe({ type: "start", op_id: "x", ts_ms: 0, lane: "root", kind: "op", label: "x", status: null, error: false, parent_id: null, seq: 0 });
		a.observe({ type: "start", op_id: "x", ts_ms: 50, lane: "root", kind: "op", label: "x", status: null, error: false, parent_id: null, seq: 1 });
		a.observe({ type: "end", op_id: "x", ts_ms: 80, status: "completed", error: false, seq: 2 });
		const r = a.finish();
		expect(r.spans[0]).toMatchObject({ start_ms: 50, duration_ms: 30 });
		expect(r.stats.span_count).toBe(1);
	});
});