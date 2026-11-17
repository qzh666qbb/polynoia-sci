/** IncrementalJsonParser — recoverable streaming parser for a top-level JSON ARRAY.
 *
 * Skeleton borrowed from NodeVerdict (MIT) `features/trace-import/streaming-json.ts`
 * — REWRITTEN for Polynoia, not copied. Carried over in spirit: the recoverable
 * char state machine (depth / inString / escaped / valueStart), scalar values that
 * span chunk boundaries, a 1MB buffer-compact that PRESERVES the in-progress value,
 * and a qHead cursor on the event queue so pulling elements never pays Array.shift
 * O(n) (the queue is reclaimed once the cursor passes 4096).
 *
 * Scope: this parses the ELEMENTS of a root array one at a time, so a 20MB+ export
 * never hits a single blocking JSON.parse of the whole document. A non-array root
 * (OTel `{resourceSpans}` object) is detected by `detectRoot` and routed elsewhere
 * — the parser itself only ever consumes array text. Pure TS: no DOM, no React.
 */

/** Root shape, decided at the first non-whitespace character. */
export type RootKind = "unknown" | "array" | "object" | "other";

const WS = new Set([" ", "\n", "\r", "\t"]);

/** Peek the leading non-whitespace char to route array vs object imports. */
export function detectRoot(text: string): RootKind {
	for (let i = 0; i < text.length; i++) {
		const c = text[i];
		if (WS.has(c)) continue;
		if (c === "[") return "array";
		if (c === "{") return "object";
		return "other";
	}
	return "unknown";
}

/** Buffer is compacted past this many chars, dropping only the consumed prefix. */
export const COMPACT_THRESHOLD = 1 << 20; // 1MB
/** The event queue is reclaimed once the head cursor advances past this many. */
export const QHEAD_RESET = 4096;

export class IncrementalJsonParser<T = unknown> {
	private buffer = "";
	private pos = 0; // next char index to scan within buffer
	private valueStart = -1; // buffer index where the current root element begins
	private depth = 0; // 0 before root '[', 1 inside the root array, >1 nested
	private inString = false;
	private escaped = false;
	private started = false; // consumed the root '['
	private done = false; // consumed the root ']' (or hit a non-array root)
	private queue: T[] = [];
	private qHead = 0;

	/** Feed a chunk of text. Safe to call with arbitrary split points (even 1 char). */
	push(chunk: string): void {
		if (this.done || chunk.length === 0) return;
		this.buffer += chunk;
		this.scan();
		this.compact();
	}

	/** Signal EOF. Well-formed arrays already emitted on ']'; this just seals it. */
	finish(): void {
		this.done = true;
	}

	/** Pull one parsed element, or undefined when the queue is exhausted.
	 * The qHead cursor avoids Array.shift; the queue is reclaimed past QHEAD_RESET. */
	next(): T | undefined {
		if (this.qHead >= this.queue.length) return undefined;
		const value = this.queue[this.qHead];
		this.qHead++;
		if (this.qHead > QHEAD_RESET) {
			this.queue = this.queue.slice(this.qHead);
			this.qHead = 0;
		}
		return value;
	}

	/** Pull every pending element (FIFO). JSON.parse never yields undefined, so
	 * undefined is an unambiguous end-of-queue sentinel. */
	drain(): T[] {
		const out: T[] = [];
		for (;;) {
			const v = this.next();
			if (v === undefined) break;
			out.push(v);
		}
		return out;
	}

	get finished(): boolean {
		return this.done;
	}

	private scan(): void {
		const buf = this.buffer;
		let i = this.pos;
		while (i < buf.length) {
			const c = buf[i];
			if (!this.started) {
				if (WS.has(c)) {
					i++;
					continue;
				}
				if (c === "[") {
					this.started = true;
					this.depth = 1;
					i++;
					continue;
				}
				// Non-array root: detectRoot routes it; the parser stops here.
				this.done = true;
				this.pos = i;
				return;
			}
			if (this.inString) {
				if (this.escaped) this.escaped = false;
				else if (c === "\\") this.escaped = true;
				else if (c === '"') this.inString = false;
				i++;
				continue;
			}
			if (c === '"') {
				if (this.depth === 1 && this.valueStart < 0) this.valueStart = i;
				this.inString = true;
				i++;
				continue;
			}
			if (c === "{" || c === "[") {
				if (this.depth === 1 && this.valueStart < 0) this.valueStart = i;
				this.depth++;
				i++;
				continue;
			}
			if (c === "}" || c === "]") {
				if (c === "]" && this.depth === 1) {
					this.emit(i);
					this.done = true;
					this.pos = i + 1;
					return;
				}
				this.depth--;
				i++;
				continue;
			}
			if (c === "," && this.depth === 1) {
				this.emit(i);
				this.valueStart = -1;
				i++;
				continue;
			}
			if (this.depth === 1 && this.valueStart < 0 && !WS.has(c)) {
				this.valueStart = i; // a scalar element begins here
			}
			i++;
		}
		this.pos = i;
	}

	/** Slice + parse the complete element ending at endIndex (a ',' or root ']'). */
	private emit(endIndex: number): void {
		if (this.valueStart < 0) return; // empty slot / trailing comma
		const raw = this.buffer.slice(this.valueStart, endIndex).trim();
		this.valueStart = -1;
		if (raw.length === 0) return;
		this.queue.push(JSON.parse(raw) as T);
	}

	/** Drop the consumed prefix once the buffer is large, preserving the value in
	 * progress (valueStart) so a cross-chunk element is never cut in half. */
	private compact(): void {
		if (this.buffer.length <= COMPACT_THRESHOLD) return;
		const keepFrom = this.valueStart >= 0 ? this.valueStart : this.pos;
		if (keepFrom <= 0) return;
		this.buffer = this.buffer.slice(keepFrom);
		this.pos -= keepFrom;
		if (this.valueStart >= 0) this.valueStart -= keepFrom;
	}
}