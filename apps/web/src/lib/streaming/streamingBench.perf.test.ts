/** Streaming perf bench — ENV-GATED (BENCH_STREAM=1), OFF by default so CI never
 * pays for it. Mirrors NodeVerdict's `streaming-bench.perf.test.ts` discipline:
 * a large synthetic export (~20MB / 200k events) must stream with parity against
 * the full-parse reference. Run locally with:
 *   BENCH_STREAM=1 ./node_modules/.bin/vitest run src/lib/streaming/streamingBench.perf.test.ts
 */
import { describe, expect, it } from "vitest";
import { analyzeTraceStream, analyzeTraceText } from "./traceAnalyzer";

const RUN = process.env.BENCH_STREAM === "1";

function streamFromChunks(chunks: Uint8Array[]): ReadableStream<Uint8Array> {
	return new ReadableStream<Uint8Array>({
		start(c) {
			for (const ch of chunks) c.enqueue(ch);
			c.close();
		},
	});
}

describe.skipIf(!RUN)("streaming perf bench (BENCH_STREAM=1)", () => {
	it(
		"~20MB / 200k events streams with parity vs full parse",
		async () => {
			const pairs = 100_000;
			const events: unknown[] = [];
			for (let i = 0; i < pairs; i++) {
				events.push({ op_id: `op${i}`, phase: "start", ts_ms: i * 3, lane: `w${i % 8}`, label: `操作 ${i} 😀` });
				events.push({ op_id: `op${i}`, phase: "end", ts_ms: i * 3 + (i % 50), status: i % 100 === 0 ? "failed" : "completed" });
			}
			const text = JSON.stringify(events);
			const bytes = new TextEncoder().encode(text);
			const chunks: Uint8Array[] = [];
			for (let i = 0; i < bytes.length; i += 65_536) chunks.push(bytes.slice(i, i + 65_536));

			const t0 = performance.now();
			const streamed = await analyzeTraceStream(streamFromChunks(chunks), { totalBytes: bytes.byteLength });
			const ms = performance.now() - t0;
			const full = analyzeTraceText(text);

			expect(streamed.stats).toEqual(full.stats);
			expect(streamed.duration_buckets).toEqual(full.duration_buckets);
			expect(streamed.lanes).toEqual(full.lanes);
			expect(streamed.time_domain).toEqual(full.time_domain);
			expect(streamed.spans.length).toBe(full.spans.length);
			expect(streamed.spans[0]).toEqual(full.spans[0]);
			expect(streamed.spans[full.spans.length - 1]).toEqual(full.spans[full.spans.length - 1]);
			expect(streamed.stats.span_count).toBe(pairs);
			expect(streamed.stats.truncated).toBe(false); // 100k < 250k retained cap
			console.log(`[stream-bench] ${(bytes.byteLength / 1e6).toFixed(1)}MB / ${events.length} events in ${ms.toFixed(0)}ms; parity=true`);
		},
		120_000,
	);
});