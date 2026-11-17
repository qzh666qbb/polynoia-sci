/** traceStreamWorker — module Worker that streams a File through the analyzer.
 *
 * Skeleton borrowed from NodeVerdict (MIT) `trace-stream.worker.ts` — REWRITTEN.
 * The pure streaming logic lives in traceAnalyzer.ts (vitest-testable without a
 * Worker); this file is thin glue: receive a File, hand its byte stream to
 * analyzeTraceStream (TextDecoder stream:true inside handles multibyte UTF-8 split
 * across chunks), and post throttled progress + the final result. Every message
 * echoes the caller's session id so the hook can drop stale results.
 *
 * Unlike NodeVerdict (which REJECTS a non-array OTel object), analyzeTraceStream
 * supports the OTel `{resourceSpans}` object form — honestly labeled not-streamed.
 */
import { type StreamProgress, analyzeTraceStream } from "./traceAnalyzer";

type WorkerScope = {
	onmessage: ((e: MessageEvent) => void) | null;
	postMessage: (msg: unknown) => void;
};
const scope = self as unknown as WorkerScope;

type AnalyzeMsg = { type?: string; file?: File; totalBytes?: number; session?: number };

scope.onmessage = (e: MessageEvent) => {
	const data = e.data as AnalyzeMsg;
	if (data?.type !== "analyze" || !data.file) return;
	void run(data.file, data.totalBytes ?? data.file.size, data.session ?? 0);
};

async function run(file: File, totalBytes: number, session: number): Promise<void> {
	try {
		const result = await analyzeTraceStream(file.stream(), {
			totalBytes,
			onProgress: (progress: StreamProgress) => scope.postMessage({ type: "progress", session, progress }),
		});
		scope.postMessage({ type: "result", session, result });
	} catch (err) {
		scope.postMessage({
			type: "error",
			session,
			message: err instanceof Error ? err.message : String(err),
		});
	}
}