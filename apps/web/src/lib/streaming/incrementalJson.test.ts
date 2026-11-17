import { describe, expect, it } from "vitest";
import {
	COMPACT_THRESHOLD,
	IncrementalJsonParser,
	QHEAD_RESET,
	detectRoot,
} from "./incrementalJson";

/** Feed text in fixed-size CHAR chunks, collecting every drained element. */
function parseChunked<T = unknown>(text: string, chunkSize: number): T[] {
	const p = new IncrementalJsonParser<T>();
	const out: T[] = [];
	for (let i = 0; i < text.length; i += chunkSize) {
		p.push(text.slice(i, i + chunkSize));
		for (const v of p.drain()) out.push(v);
	}
	p.finish();
	for (const v of p.drain()) out.push(v);
	return out;
}

describe("detectRoot — route array vs object at the first significant char", () => {
	it("classifies array / object / other / unknown (leading whitespace tolerated)", () => {
		expect(detectRoot("  \n [1,2]")).toBe("array");
		expect(detectRoot("\t{\"resourceSpans\":[]}")).toBe("object");
		expect(detectRoot("  42")).toBe("other");
		expect(detectRoot("   ")).toBe("unknown");
		expect(detectRoot("")).toBe("unknown");
	});
});

describe("IncrementalJsonParser — whole vs 1-char chunk parity", () => {
	const cases: unknown[][] = [
		[1, 2, 3],
		[{ a: 1 }, { b: "x" }],
		[[1, 2], { x: [3, { y: 4 }] }],
		[123456789, "hello world", true, false, null],
		["a\"b", "c\\d", "e\nf", "\u00e9", "\u4e2d\u6587", "😀"],
		[{ nested: { deep: [1, "two", { three: 3 }] } }],
		[],
	];
	for (const [i, arr] of cases.entries()) {
		it(`case ${i}: 1-char chunks == single push`, () => {
			const text = JSON.stringify(arr);
			const whole = parseChunked(text, text.length || 1);
			const tiny = parseChunked(text, 1);
			expect(tiny).toEqual(arr);
			expect(whole).toEqual(arr);
		});
	}

	it("tolerates leading/trailing whitespace and empty array", () => {
		expect(parseChunked("  \n [ 1 , 2 ]  ", 1)).toEqual([1, 2]);
		expect(parseChunked("[]", 1)).toEqual([]);
		expect(parseChunked("[ ]", 1)).toEqual([]);
	});

	it("keeps a scalar that spans a chunk boundary intact", () => {
		const p = new IncrementalJsonParser<number>();
		p.push("[123");
		expect(p.drain()).toEqual([]); // not yet delimited
		p.push("456,78");
		expect(p.drain()).toEqual([123456]);
		p.push("9]");
		expect(p.drain()).toEqual([789]);
	});

	it("handles escaped quotes/backslashes inside strings across chunks", () => {
		const arr = ['say "hi"', "back\\slash", "tab\there", "line\nbreak"];
		expect(parseChunked(JSON.stringify(arr), 1)).toEqual(arr);
	});
});

describe("IncrementalJsonParser — qHead cursor avoids Array.shift O(n)", () => {
	it(`drains > ${QHEAD_RESET} elements in order (cursor reclaim exercised)`, () => {
		const n = QHEAD_RESET + 905; // 5001
		const arr = Array.from({ length: n }, (_, i) => i);
		const p = new IncrementalJsonParser<number>();
		p.push(JSON.stringify(arr));
		const out = p.drain();
		expect(out.length).toBe(n);
		expect(out[0]).toBe(0);
		expect(out[n - 1]).toBe(n - 1);
		// pulling one-at-a-time also works and reclaims past the reset threshold
		const p2 = new IncrementalJsonParser<number>();
		p2.push(JSON.stringify(arr));
		let count = 0;
		for (;;) {
			const v = p2.next();
			if (v === undefined) break;
			expect(v).toBe(count);
			count++;
		}
		expect(count).toBe(n);
	});
});

describe("IncrementalJsonParser — 1MB buffer compact preserves the in-progress value", () => {
	it(`compacts past ${COMPACT_THRESHOLD} chars without cutting a cross-chunk element`, () => {
		const big = "x".repeat(COMPACT_THRESHOLD + 50_000); // > 1MB, still open
		const p = new IncrementalJsonParser<unknown>();
		// chunk 1: root '[' + an UNCLOSED string longer than the compact threshold
		p.push(`["${big}`);
		expect(p.drain()).toEqual([]); // value in progress, buffer compacted, nothing lost
		// chunk 2: close the string, add a second element, close the array
		p.push('",{"op_id":"b","phase":"start","ts_ms":1}]');
		const out = p.drain();
		expect(out.length).toBe(2);
		expect(out[0]).toBe(big);
		expect(out[1]).toEqual({ op_id: "b", phase: "start", ts_ms: 1 });
	});
});