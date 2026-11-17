/** useStreamingTraceFile — React hook driving the streaming trace import.
 *
 * Skeleton borrowed from NodeVerdict (MIT) `useStreamingTraceFile.ts` — REWRITTEN.
 * Carried over: a session id that drops stale results, a lazily-created module
 * Worker terminated on unmount, and the fast-path size threshold. The threshold is
 * the SINGLE exported FAST_PATH_THRESHOLD (10MB) from traceAnalyzer — no second
 * copy here, so the doc ↔ code drift NodeVerdict shipped (16MB vs 10MB) cannot recur.
 *
 * Two paths, ONE analyzer (so results are at parity):
 *  - file.size <  FAST_PATH_THRESHOLD: inline full parse (cheap, no Worker spin-up).
 *  - file.size >= FAST_PATH_THRESHOLD: stream in the Worker (never blocks the UI).
 * React 18: basic hooks/refs only.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import {
	FAST_PATH_THRESHOLD,
	type StreamProgress,
	type StreamingTraceResult,
	analyzeTraceText,
} from "./traceAnalyzer";

export type StreamingStatus = "idle" | "loading" | "done" | "error";

export type StreamingState = {
	status: StreamingStatus;
	progress: StreamProgress | null;
	result: StreamingTraceResult | null;
	error: string | null;
	fileName: string | null;
	streamed: boolean; // true = Worker stream path; false = inline fast path
};

const IDLE: StreamingState = {
	status: "idle",
	progress: null,
	result: null,
	error: null,
	fileName: null,
	streamed: false,
};

function errText(err: unknown): string {
	return err instanceof Error ? err.message : String(err);
}

type WorkerMsg = {
	type: "progress" | "result" | "error";
	session: number;
	progress?: StreamProgress;
	result?: StreamingTraceResult;
	message?: string;
};

export function useStreamingTraceFile() {
	const [state, setState] = useState<StreamingState>(IDLE);
	const workerRef = useRef<Worker | null>(null);
	const sessionRef = useRef(0);

	const ensureWorker = useCallback((): Worker => {
		if (!workerRef.current) {
			workerRef.current = new Worker(new URL("./traceStreamWorker.ts", import.meta.url), {
				type: "module",
			});
		}
		return workerRef.current;
	}, []);

	const analyze = useCallback(
		(file: File) => {
			const session = ++sessionRef.current; // any prior in-flight result is now stale
			const stale = () => session !== sessionRef.current;
			const streamed = file.size >= FAST_PATH_THRESHOLD;
			setState({
				status: "loading",
				progress: null,
				result: null,
				error: null,
				fileName: file.name,
				streamed,
			});

			if (!streamed) {
				void file
					.text()
					.then((text) => {
						if (stale()) return;
						const result = analyzeTraceText(text);
						setState({ status: "done", progress: null, result, error: null, fileName: file.name, streamed: false });
					})
					.catch((err) => {
						if (stale()) return;
						setState({ status: "error", progress: null, result: null, error: errText(err), fileName: file.name, streamed: false });
					});
				return;
			}

			const worker = ensureWorker();
			worker.onmessage = (e: MessageEvent) => {
				const data = e.data as WorkerMsg;
				if (data.session !== sessionRef.current) return; // echoed-session staleness guard
				if (data.type === "progress" && data.progress) {
					const progress = data.progress;
					setState((s) => ({ ...s, progress }));
				} else if (data.type === "result" && data.result) {
					setState({ status: "done", progress: null, result: data.result, error: null, fileName: file.name, streamed: true });
				} else if (data.type === "error") {
					setState({ status: "error", progress: null, result: null, error: data.message ?? "import failed", fileName: file.name, streamed: true });
				}
			};
			worker.onerror = (e) => {
				if (stale()) return;
				setState({ status: "error", progress: null, result: null, error: e.message || "worker error", fileName: file.name, streamed: true });
			};
			worker.postMessage({ type: "analyze", file, totalBytes: file.size, session });
		},
		[ensureWorker],
	);

	const reset = useCallback(() => {
		sessionRef.current++; // invalidate any in-flight result
		setState(IDLE);
	}, []);

	// Lazy Worker is terminated on unmount so no background stream outlives the view.
	useEffect(
		() => () => {
			workerRef.current?.terminate();
			workerRef.current = null;
		},
		[],
	);

	return { state, analyze, reset };
}