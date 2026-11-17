/** StreamingTraceAnalyzer — pair an external trace event stream into waterfall spans.
 *
 * Skeleton borrowed from NodeVerdict (MIT) `features/trace-import/trace-analyzer.ts`
 * — REWRITTEN for Polynoia, not copied. Carried over: streaming startMap pairing,
 * a RETAINED span cap whose truncation is honest while the AGGREGATE stats still
 * cover the FULL stream, and a finish() that closes unmatched starts + sorts the
 * retained spans.
 *
 * Three NodeVerdict gaps are FIXED here (doc §3.2 诚实缺口):
 *  1. durations are NOT an unbounded array — they fold into a fixed O(1) histogram
 *     (bucketed) that still covers every closed span.
 *  2. the result carries by_operation_id / by_lane indexes AND is pre-sorted by
 *     start_ms, so it is at parity with a full-parse pipeline (no arrival-order
 *     dependency downstream).
 *  3. FAST_PATH_THRESHOLD is a single exported constant (10MB, the doc's intended
 *     value — NOT NodeVerdict's drifted 16MB), imported by the hook; no second copy.
 *
 * Honesty invariants (shared with the P0-1 waterfall mapper):
 *  - An unpairable operation has duration_ms = null -> "unknown", NEVER a fake 0ms.
 *  - This is an EXTERNAL FILE view, not a governed Polynoia projection: a closed
 *    span is a fact ABOUT THE FILE (band=fact, it has a source ref); an open span
 *    is inferred. Truncation is named (stats.truncated + a label), never silent.
 *  - Only file-DECLARED parents become edges; a missing parent is an orphan, never
 *    a fabricated/gap-healed edge.
 *
 * Boundary: this serves external file viewing ONLY. The Polynoia ledger stays in
 * SQLite paginated queries — this never replaces the台账 read path.
 */
import type { TraceBand, TraceEdge, TraceSpan, TraceViewData } from "../types";
import { IncrementalJsonParser, type RootKind, detectRoot } from "./incrementalJson";

/** Single source of truth for the stream-vs-fast-path size boundary (doc ↔ code).
 * Below this, a full parse is cheap enough to run inline; at/above, stream in a
 * Worker. 10MB is the doc's intended threshold (NodeVerdict shipped a drifted 16MB
 * default while its README claimed 10MB — we pin ONE value and use it). */
export const FAST_PATH_THRESHOLD = 10 * 1024 * 1024; // 10MB

/** Retained spans are capped; aggregate counters are NOT (doc: 保留上限 ⊥ 聚合全量). */
export const RETAINED_SPAN_CAP = 250_000;
/** Worker progress is throttled to at most one message per this many ms. */
export const PROGRESS_THROTTLE_MS = 100;
/** Bumped when the pairing/aggregation rules change (P0-4 rule-version discipline). */
export const STREAM_RULES_VERSION = "streaming-trace/v1";

/** Fixed log-scale duration buckets: O(1) memory, FULL coverage (durations cap fix). */
const DURATION_EDGES = [1, 10, 100, 1000, 10_000, 60_000];
const DURATION_LABELS = ["<1ms", "1-10ms", "10-100ms", "100ms-1s", "1-10s", "10-60s", ">60s"];

export type StreamSource = "array" | "otel-object";

export type DurationBucket = { label: string; lo: number; hi: number | null; count: number };

export type StreamProgress = {
	bytesRead: number;
	totalBytes: number;
	ratio: number;
	eventCount: number;
	spanCount: number;
};

export type StreamingTraceStats = {
	event_count: number; // FULL events consumed
	span_count: number; // FULL spans emitted (paired + unpaired)
	retained_count: number; // capped retained spans
	closed_count: number;
	open_count: number;
	error_count: number;
	skipped_events: number; // malformed objects skipped (named, never silent)
	truncated: boolean; // retained_count < span_count
};

export type StreamingTraceResult = {
	kind: "streaming-trace";
	source: StreamSource;
	spans: TraceSpan[]; // retained, capped, sorted by (start_ms, trace_seq)
	edges: TraceEdge[]; // file-declared parents among retained spans only
	lanes: { id: string; span_count: number }[]; // FULL per-lane counts
	time_domain: { start_ms: number; end_ms: number };
	stats: StreamingTraceStats;
	by_operation_id: Record<string, number>; // op_id -> retained index (index parity)
	by_lane: Record<string, number[]>; // lane -> retained indices (byChannel parity)
	duration_buckets: DurationBucket[]; // FULL histogram
	labels: string[]; // honesty labels
	rules_version: string;
};

export type AnalyzeOpts = {
	retainedCap?: number;
	totalBytes?: number;
	onProgress?: (p: StreamProgress) => void;
};

/** A normalized event: either a start/end pair member, or a self-contained span. */
type NormalizedEvent =
	| {
			type: "start";
			op_id: string;
			ts_ms: number;
			lane: string;
			kind: string;
			label: string;
			status: string | null;
			error: boolean;
			parent_id: string | null;
			seq: number;
	  }
	| { type: "end"; op_id: string; ts_ms: number; status: string | null; error: boolean; seq: number }
	| {
			type: "span";
			op_id: string;
			start_ms: number;
			end_ms: number | null;
			lane: string;
			kind: string;
			label: string;
			status: string | null;
			error: boolean;
			parent_id: string | null;
			seq: number;
	  };

type OpenOp = {
	start_ms: number;
	lane: string;
	kind: string;
	label: string;
	status: string | null;
	error: boolean;
	parent_id: string | null;
	seq: number;
};

function asRecord(v: unknown): Record<string, unknown> | null {
	return v !== null && typeof v === "object" && !Array.isArray(v)
		? (v as Record<string, unknown>)
		: null;
}
function str(v: unknown): string | null {
	return typeof v === "string" && v.length > 0 ? v : null;
}
function num(v: unknown): number | null {
	return typeof v === "number" && Number.isFinite(v) ? v : null;
}
function isoMs(v: unknown): number | null {
	const s = str(v);
	if (s === null) return null;
	const t = Date.parse(s);
	return Number.isFinite(t) ? t : null;
}
function otelStatus(v: unknown): string | null {
	const r = asRecord(v);
	if (r) {
		const code = num(r.code);
		if (code !== null) return code === 2 ? "error" : "ok";
	}
	return str(v);
}
function resolvePhase(o: Record<string, unknown>): "start" | "end" | null {
	const p = str(o.phase);
	if (p === "start" || p === "end") return p;
	const et = str(o.event_type) ?? str(o.type) ?? "";
	if (et === "start" || /(_started|_created|_begin|\.start)$/.test(et)) return "start";
	if (et === "end" || /(_finished|_resolved|_ended|_end|\.end)$/.test(et)) return "end";
	return null;
}

/** Map one raw parsed object to a normalized event, or null if it is unrecognizable.
 * Understands: OTel flattened spans (self-contained), Polynoia/generic lifecycle
 * start/end events (phase or event_type), and generic self-contained spans. */
export function normalizeEvent(obj: unknown, seq: number): NormalizedEvent | null {
	const o = asRecord(obj);
	if (!o) return null;
	const payload = asRecord(o.payload) ?? o;
	const opId =
		str(o.op_id) ??
		str(o.operationId) ??
		str(o.spanId) ??
		str(o.span_id) ??
		str(payload.attempt_id) ??
		str(payload.wait_id) ??
		str(o.id) ??
		str(payload.id);
	if (opId === null) return null;

	// OTel self-contained span (nanosecond epoch start/end in one object).
	const startNano = num(o.startTimeUnixNano) ?? num(o.start_time_unix_nano);
	if (startNano !== null) {
		const endNano = num(o.endTimeUnixNano) ?? num(o.end_time_unix_nano);
		const status = otelStatus(o.status);
		const name = str(o.name) ?? opId;
		return {
			type: "span",
			op_id: opId,
			start_ms: startNano / 1e6,
			end_ms: endNano !== null ? endNano / 1e6 : null,
			lane: name,
			kind: "otel-span",
			label: name,
			status,
			error: status === "error",
			parent_id: str(o.parentSpanId) ?? str(o.parent_span_id),
			seq,
		};
	}

	// Generic self-contained span (both start and end present).
	const sMs = num(o.start_ms) ?? num(o.start);
	const eMs = num(o.end_ms) ?? num(o.end);
	const lane = str(o.lane) ?? str(o.channel) ?? str(payload.branch_id) ?? str(o.branch_id) ?? "root";
	const status = str(o.status) ?? str(payload.status);
	const error = o.error === true || status === "failed" || status === "error";
	const parentId = str(o.parent_id) ?? str(payload.parent_branch_id) ?? str(o.parentSpanId);
	const kind = str(o.kind) ?? str(o.event_type) ?? "op";
	const label = str(o.label) ?? str(o.event_type) ?? opId;
	if (sMs !== null && eMs !== null) {
		return {
			type: "span",
			op_id: opId,
			start_ms: sMs,
			end_ms: eMs,
			lane,
			kind,
			label,
			status,
			error,
			parent_id: parentId,
			seq,
		};
	}

	// Phase-based start/end pairing (Polynoia lifecycle / generic event stream).
	const phase = resolvePhase(o);
	const ts = num(o.ts_ms) ?? num(o.timestamp) ?? isoMs(o.occurred_at) ?? isoMs(payload.occurred_at) ?? sMs ?? eMs;
	if (phase === null || ts === null) return null;
	if (phase === "start") {
		return {
			type: "start",
			op_id: opId,
			ts_ms: ts,
			lane,
			kind,
			label,
			status,
			error,
			parent_id: parentId,
			seq,
		};
	}
	return { type: "end", op_id: opId, ts_ms: ts, status, error, seq };
}

/** Flatten an OTel `{resourceSpans:[{scopeSpans:[{spans:[...]}]}]}` object, or a
 * common wrapper ({spans|events|data|trace|records:[...]}). Throws honestly otherwise. */
export function flattenOtel(root: unknown): unknown[] {
	const o = asRecord(root);
	if (!o) throw new Error("unrecognized trace object: expected an event array or OTel resourceSpans");
	if (Array.isArray(o.resourceSpans)) {
		const out: unknown[] = [];
		for (const rs of o.resourceSpans) {
			const r = asRecord(rs);
			if (!r || !Array.isArray(r.scopeSpans)) continue;
			for (const ss of r.scopeSpans) {
				const s = asRecord(ss);
				if (!s || !Array.isArray(s.spans)) continue;
				for (const sp of s.spans) out.push(sp);
			}
		}
		return out;
	}
	for (const key of ["spans", "events", "data", "trace", "records"]) {
		const arr = o[key];
		if (Array.isArray(arr)) return arr;
	}
	throw new Error("unrecognized trace object: expected an event array or OTel resourceSpans");
}

function bucketIndex(ms: number): number {
	for (let i = 0; i < DURATION_EDGES.length; i++) {
		if (ms < DURATION_EDGES[i]) return i;
	}
	return DURATION_EDGES.length;
}

export class StreamingTraceAnalyzer {
	source: StreamSource = "array";
	eventCount = 0;
	spanCount = 0;
	skipped = 0;

	private readonly cap: number;
	private readonly startMap = new Map<string, OpenOp>();
	private readonly retained: TraceSpan[] = [];
	private readonly laneCounts = new Map<string, number>();
	private readonly durationCounts: number[] = new Array(DURATION_LABELS.length).fill(0);
	private closedCount = 0;
	private openCount = 0;
	private errorCount = 0;
	private timeMin = Number.POSITIVE_INFINITY;
	private timeMax = Number.NEGATIVE_INFINITY;

	constructor(opts?: AnalyzeOpts) {
		this.cap = opts?.retainedCap ?? RETAINED_SPAN_CAP;
	}

	observe(ev: NormalizedEvent): void {
		this.eventCount++;
		if (ev.type === "start") {
			// Last start wins for a repeated op_id (e.g. a retry of the same attempt).
			this.startMap.set(ev.op_id, {
				start_ms: ev.ts_ms,
				lane: ev.lane,
				kind: ev.kind,
				label: ev.label,
				status: ev.status,
				error: ev.error,
				parent_id: ev.parent_id,
				seq: ev.seq,
			});
			return;
		}
		if (ev.type === "end") {
			const open = this.startMap.get(ev.op_id);
			if (open) {
				this.startMap.delete(ev.op_id);
				const duration = Math.max(0, ev.ts_ms - open.start_ms);
				this.emit({
					op_id: ev.op_id,
					start_ms: open.start_ms,
					end_ms: ev.ts_ms,
					duration_ms: duration,
					closed: true,
					lane: open.lane,
					kind: open.kind,
					label: open.label,
					status: ev.status ?? open.status,
					error: ev.error || open.error,
					parent_id: open.parent_id,
					seq: open.seq,
				});
			} else {
				// End without a start: unpairable -> duration null, NEVER a fake 0.
				this.emit({
					op_id: ev.op_id,
					start_ms: ev.ts_ms,
					end_ms: null,
					duration_ms: null,
					closed: false,
					lane: "root",
					kind: "op",
					label: ev.op_id,
					status: ev.status,
					error: ev.error,
					parent_id: null,
					seq: ev.seq,
				});
			}
			return;
		}
		// Self-contained span (OTel / generic).
		const closed = ev.end_ms !== null;
		this.emit({
			op_id: ev.op_id,
			start_ms: ev.start_ms,
			end_ms: ev.end_ms,
			duration_ms: closed ? Math.max(0, (ev.end_ms as number) - ev.start_ms) : null,
			closed,
			lane: ev.lane,
			kind: ev.kind,
			label: ev.label,
			status: ev.status,
			error: ev.error,
			parent_id: ev.parent_id,
			seq: ev.seq,
		});
	}

	private emit(s: {
		op_id: string;
		start_ms: number;
		end_ms: number | null;
		duration_ms: number | null;
		closed: boolean;
		lane: string;
		kind: string;
		label: string;
		status: string | null;
		error: boolean;
		parent_id: string | null;
		seq: number;
	}): void {
		this.spanCount++;
		if (s.closed) this.closedCount++;
		else this.openCount++;
		if (s.error) this.errorCount++;
		this.laneCounts.set(s.lane, (this.laneCounts.get(s.lane) ?? 0) + 1);
		this.timeMin = Math.min(this.timeMin, s.start_ms);
		this.timeMax = Math.max(this.timeMax, s.end_ms ?? s.start_ms);
		if (s.duration_ms !== null) this.durationCounts[bucketIndex(s.duration_ms)]++;

		// Aggregate covers FULL; retained is capped (truncation is named at finish).
		if (this.retained.length >= this.cap) return;
		const band: TraceBand = s.closed ? "fact" : "inferred";
		this.retained.push({
			span_id: s.op_id,
			lane: s.lane,
			kind: s.kind,
			phase: null,
			status: s.status,
			label: s.label,
			start_ms: s.start_ms,
			duration_ms: s.duration_ms,
			end_ms: s.end_ms,
			confidence: s.closed ? 1.0 : 0.5,
			band,
			closed: s.closed,
			source_event_id: `ext-${s.seq}`,
			parent_event_id: s.parent_id,
			trace_seq: s.seq,
			occurred_at: "",
			frame_ids: [],
			skew_correction_ms: 0,
		});
	}

	finish(): StreamingTraceResult {
		// Close unmatched starts as OPEN spans (duration null), still fully counted.
		for (const [opId, open] of this.startMap) {
			this.emit({
				op_id: opId,
				start_ms: open.start_ms,
				end_ms: null,
				duration_ms: null,
				closed: false,
				lane: open.lane,
				kind: open.kind,
				label: open.label,
				status: open.status,
				error: open.error,
				parent_id: open.parent_id,
				seq: open.seq,
			});
		}
		this.startMap.clear();

		// Pre-sort parity: retained spans ordered by (start_ms, trace_seq), not arrival.
		this.retained.sort((a, b) => a.start_ms - b.start_ms || a.trace_seq - b.trace_seq);

		const byOperationId: Record<string, number> = {};
		const byLane: Record<string, number[]> = {};
		const retainedIds = new Set<string>();
		this.retained.forEach((s, i) => {
			byOperationId[s.span_id] = i;
			const laneIdx = byLane[s.lane];
			if (laneIdx) laneIdx.push(i);
			else byLane[s.lane] = [i];
			retainedIds.add(s.span_id);
		});

		// Only file-DECLARED parents that resolve within retained become edges.
		const edges: TraceEdge[] = [];
		for (const s of this.retained) {
			const p = s.parent_event_id;
			if (p !== null && p !== s.span_id && retainedIds.has(p)) {
				edges.push({
					from_span_id: p,
					to_span_id: s.span_id,
					edge_kind: "declared",
					confidence: 1.0,
					band: "fact",
					dashed: false,
				});
			}
		}

		const lanes = [...this.laneCounts.entries()]
			.map(([id, span_count]) => ({ id, span_count }))
			.sort((a, b) => b.span_count - a.span_count || a.id.localeCompare(b.id));

		const truncated = this.spanCount > this.retained.length;
		const hasTime = Number.isFinite(this.timeMin) && Number.isFinite(this.timeMax);
		const time_domain = hasTime
			? { start_ms: this.timeMin, end_ms: this.timeMax > this.timeMin ? this.timeMax : this.timeMin + 1 }
			: { start_ms: 0, end_ms: 1 };

		const duration_buckets: DurationBucket[] = DURATION_LABELS.map((label, i) => ({
			label,
			lo: i === 0 ? 0 : DURATION_EDGES[i - 1],
			hi: i < DURATION_EDGES.length ? DURATION_EDGES[i] : null,
			count: this.durationCounts[i],
		}));

		const labels = [
			"external-file-view/not-a-governed-projection",
			"closed=fact-about-file/open=inferred",
			"duration-null-never-fake-zero",
		];
		if (truncated) labels.push("retained-capped/aggregate-full/lossy");
		if (this.source === "otel-object") labels.push("otel-object-parsed-in-full/not-streamed");
		if (this.skipped > 0) labels.push("malformed-events-skipped");

		return {
			kind: "streaming-trace",
			source: this.source,
			spans: this.retained,
			edges,
			lanes,
			time_domain,
			stats: {
				event_count: this.eventCount,
				span_count: this.spanCount,
				retained_count: this.retained.length,
				closed_count: this.closedCount,
				open_count: this.openCount,
				error_count: this.errorCount,
				skipped_events: this.skipped,
				truncated,
			},
			by_operation_id: byOperationId,
			by_lane: byLane,
			duration_buckets,
			labels,
			rules_version: STREAM_RULES_VERSION,
		};
	}
}

/** Full-parse reference path (fast path for small files + the parity oracle in tests). */
export function analyzeTraceText(text: string, opts?: AnalyzeOpts): StreamingTraceResult {
	const root: unknown = JSON.parse(text);
	const analyzer = new StreamingTraceAnalyzer(opts);
	let items: unknown[];
	if (Array.isArray(root)) {
		analyzer.source = "array";
		items = root;
	} else {
		analyzer.source = "otel-object";
		items = flattenOtel(root);
	}
	let seq = 0;
	for (const item of items) {
		const ev = normalizeEvent(item, seq++);
		if (ev) analyzer.observe(ev);
		else analyzer.skipped++;
	}
	return analyzer.finish();
}

/** Incremental streaming path: decode bytes (TextDecoder stream:true handles a
 * multibyte UTF-8 char split across chunks), parse array elements as they complete,
 * and fold them into the analyzer. An object root is buffered + parsed in full
 * (honestly labeled not-streamed) so OTel `{resourceSpans}` is still supported. */
export async function analyzeTraceStream(
	stream: ReadableStream<Uint8Array>,
	opts?: AnalyzeOpts,
): Promise<StreamingTraceResult> {
	const analyzer = new StreamingTraceAnalyzer(opts);
	const parser = new IncrementalJsonParser();
	const decoder = new TextDecoder("utf-8");
	const reader = stream.getReader();
	const total = opts?.totalBytes ?? 0;
	let rootKind: RootKind = "unknown";
	let head = "";
	let objectText = "";
	let seq = 0;
	let bytesRead = 0;
	let lastProgress = 0;

	const feed = (items: unknown[]): void => {
		for (const item of items) {
			const ev = normalizeEvent(item, seq++);
			if (ev) analyzer.observe(ev);
			else analyzer.skipped++;
		}
	};
	const progress = (ratio: number): void => {
		opts?.onProgress?.({
			bytesRead,
			totalBytes: total,
			ratio,
			eventCount: analyzer.eventCount,
			spanCount: analyzer.spanCount,
		});
	};

	for (;;) {
		const { done, value } = await reader.read();
		if (done) break;
		const text = decoder.decode(value, { stream: true });
		bytesRead += value.byteLength;
		if (rootKind === "unknown") {
			head += text;
			const k = detectRoot(head);
			if (k === "array") {
				rootKind = "array";
				parser.push(head);
				head = "";
				feed(parser.drain());
			} else if (k !== "unknown") {
				rootKind = k;
				objectText = head;
				head = "";
			}
		} else if (rootKind === "array") {
			parser.push(text);
			feed(parser.drain());
		} else {
			objectText += text;
		}
		const now = Date.now();
		if (now - lastProgress >= PROGRESS_THROTTLE_MS) {
			lastProgress = now;
			progress(total > 0 ? Math.min(1, bytesRead / total) : 0);
		}
	}

	const tail = decoder.decode();
	if (rootKind === "array") {
		if (tail.length > 0) parser.push(tail);
		parser.finish();
		feed(parser.drain());
		analyzer.source = "array";
	} else if (rootKind === "object" || rootKind === "other") {
		objectText += tail;
		analyzer.source = "otel-object";
		feed(flattenOtel(JSON.parse(objectText)));
	} else {
		throw new Error("empty or non-JSON file");
	}
	progress(1);
	return analyzer.finish();
}

/** Adapt a streaming result to the P0-1 waterfall's TraceViewData shape. Governance
 * counts (gap_heal/orphan/cyclic) are intentionally absent: an external import is
 * not a governed projection, so we never fabricate them. */
export function toTraceViewData(result: StreamingTraceResult): TraceViewData {
	return {
		run_id: null,
		conv_id: null,
		virtual_root_id: "ext-root",
		mediation_enabled: true,
		spans: result.spans,
		edges: result.edges,
		lanes: result.lanes,
		time_domain: result.time_domain,
		stats: {
			frame_count: result.stats.event_count,
			span_count: result.stats.span_count,
			declared_count: result.edges.length,
		},
		rules_version: result.rules_version,
	};
}