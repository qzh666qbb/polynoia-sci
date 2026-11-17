/** TraceImportPanel — stream an EXTERNAL trace file into the P0-1 waterfall (P1-1).
 *
 * Aggregate-first, detail-on-demand: the streaming analyzer's FULL counts, duration
 * histogram and lane counts render immediately; the (capped, pre-sorted) span detail
 * is revealed on request through the SAME TraceWaterfall used for governed runs.
 *
 * Honest boundaries surfaced verbatim:
 *  - This is an external file view, NOT a governed Polynoia projection, and it never
 *    replaces the SQLite ledger read path.
 *  - Retained-cap truncation is named while aggregates still cover the full stream.
 *  - An OTel object root is parsed in full (labeled not-streamed), never rejected.
 *  - Closed = a fact about the file; open = inferred; unknown duration is never 0.
 */
import { FileUp, Info, Loader2, TriangleAlert, X } from "lucide-react";
import { useRef, useState } from "react";
import { t } from "../../lib/i18n";
import { toTraceViewData } from "../../lib/streaming/traceAnalyzer";
import { useStreamingTraceFile } from "../../lib/streaming/useStreamingTraceFile";
import { useStore } from "../../store";
import { TraceWaterfall } from "./TraceWaterfall";

function Stat({ label, value, tone }: { label: string; value: number; tone?: string }) {
	return (
		<div className="flex flex-col gap-0.5 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-2.5 py-1.5">
			<span className="text-[10px] text-[var(--color-fg-4)]">{label}</span>
			<span className={`font-mono tabular text-[15px] ${tone ?? "text-[var(--color-fg)]"}`}>{value}</span>
		</div>
	);
}

export function TraceImportPanel() {
	const lang = useStore((s) => s.lang);
	const { state, analyze, reset } = useStreamingTraceFile();
	const [showDetail, setShowDetail] = useState(false);
	const inputRef = useRef<HTMLInputElement>(null);
	const result = state.result;

	const onFile = (f: File | undefined) => {
		if (!f) return;
		setShowDetail(false);
		analyze(f);
	};

	const maxBucket = result ? Math.max(1, ...result.duration_buckets.map((b) => b.count)) : 1;

	return (
		<div className="flex-1 flex flex-col min-h-0">
			{/* Picker + honest boundary. */}
			<div className="flex-shrink-0 flex flex-col gap-2 px-5 py-3 border-b border-[var(--color-line)]">
				<div className="flex items-center gap-2 flex-wrap">
					<input
						ref={inputRef}
						type="file"
						accept=".json,application/json"
						className="hidden"
						data-testid="trace-import-input"
						onChange={(e) => onFile(e.target.files?.[0])}
					/>
					<button
						type="button"
						onClick={() => inputRef.current?.click()}
						data-testid="trace-import-pick"
						className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] text-[12px] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] hover:text-[var(--color-fg)] transition-colors"
					>
						<FileUp size={14} />
						{t("traceImportPick", lang)}
					</button>
					{state.fileName && (
						<span className="font-mono text-[11px] text-[var(--color-fg-3)] truncate max-w-[280px]">{state.fileName}</span>
					)}
					{state.status !== "idle" && (
						<button
							type="button"
							onClick={() => {
								setShowDetail(false);
								reset();
							}}
							data-testid="trace-import-reset"
							className="inline-flex items-center gap-1 px-2 py-1 rounded-md text-[11px] text-[var(--color-fg-3)] hover:text-[var(--color-fg)]"
						>
							<X size={12} />
							{t("traceImportReset", lang)}
						</button>
					)}
				</div>
				<div className="flex items-start gap-2 px-3 py-1.5 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] text-[11px] text-[var(--color-fg-3)]">
					<Info size={13} className="mt-0.5 flex-shrink-0" />
					<span>{t("traceImportHint", lang)}</span>
				</div>
			</div>

			{/* Progress. */}
			{state.status === "loading" && (
				<div className="flex-shrink-0 flex items-center gap-3 px-5 py-2.5 border-b border-[var(--color-line)]" data-testid="trace-import-progress">
					<Loader2 size={15} className="animate-spin text-[var(--color-accent)]" />
					<span className="text-[12px] text-[var(--color-fg-2)]">
						{state.streamed ? t("traceImportStreaming", lang) : t("traceImportFastPath", lang)}
					</span>
					{state.progress && (
						<>
							<div className="flex-1 h-1.5 rounded-full bg-[var(--color-surface-2)] overflow-hidden">
								<div className="h-full bg-[var(--color-accent)]" style={{ width: `${Math.round(state.progress.ratio * 100)}%` }} />
							</div>
							<span className="font-mono tabular text-[11px] text-[var(--color-fg-3)]">
								{(state.progress.bytesRead / 1e6).toFixed(1)}MB {t("traceImportRead", lang)} · {state.progress.eventCount} {t("traceImportEvents", lang)}
							</span>
						</>
					)}
				</div>
			)}

			{/* Error. */}
			{state.status === "error" && (
				<div className="flex-shrink-0 flex items-start gap-2 px-5 py-2.5 border-b border-[var(--color-line)] text-[12px] text-[var(--color-red)]" data-testid="trace-import-error">
					<TriangleAlert size={14} className="mt-0.5 flex-shrink-0" />
					<span>
						{t("traceImportError", lang)}: {state.error}
					</span>
				</div>
			)}

			{/* Idle hint. */}
			{state.status === "idle" && (
				<div className="flex-1 grid place-items-center text-[12.5px] text-[var(--color-fg-3)] px-6 text-center">
					{t("traceImportDrop", lang)}
				</div>
			)}

			{/* Result: aggregate first, detail on demand. */}
			{result && (
				<div className="flex-1 flex flex-col min-h-0 overflow-auto">
					<div className="flex-shrink-0 flex flex-col gap-2 px-5 py-3">
						<div className="flex items-center gap-2 flex-wrap text-[11px]">
							<span className="px-2 py-0.5 rounded-full bg-[var(--color-surface-2)] border border-[var(--color-line)] text-[var(--color-fg-3)]">
								{result.source === "otel-object" ? t("traceImportSourceOtel", lang) : t("traceImportSourceArray", lang)}
							</span>
							<span className="text-[var(--color-fg-4)]">{t("traceImportAggregateFirst", lang)}</span>
						</div>
						<div className="flex items-start gap-2 px-3 py-1.5 rounded-lg border border-[var(--color-amber)]/25 bg-[var(--color-amber-soft)]/40 text-[11px] text-[var(--color-amber)]">
							<Info size={13} className="mt-0.5 flex-shrink-0" />
							<span>{t("traceImportExternalLabel", lang)}</span>
						</div>

						<div className="grid grid-cols-4 sm:grid-cols-7 gap-1.5" data-testid="trace-import-stats">
							<Stat label={t("traceImportEvents", lang)} value={result.stats.event_count} />
							<Stat label={t("traceImportSpans", lang)} value={result.stats.span_count} />
							<Stat label={t("traceImportClosed", lang)} value={result.stats.closed_count} tone="text-[var(--color-green)]" />
							<Stat label={t("traceImportOpen", lang)} value={result.stats.open_count} tone="text-[var(--color-amber)]" />
							<Stat label={t("traceImportErrors", lang)} value={result.stats.error_count} tone="text-[var(--color-red)]" />
							<Stat label={t("traceImportSkipped", lang)} value={result.stats.skipped_events} />
							<Stat label={t("traceImportRetained", lang)} value={result.stats.retained_count} />
						</div>

						{result.stats.truncated && (
							<div className="flex items-start gap-2 px-3 py-1.5 rounded-lg border border-[var(--color-amber)]/25 bg-[var(--color-amber-soft)]/40 text-[11px] text-[var(--color-amber)]" data-testid="trace-import-truncated">
								<TriangleAlert size={13} className="mt-0.5 flex-shrink-0" />
								<span>{t("traceImportTruncated", lang)}</span>
							</div>
						)}

						{/* Full duration histogram (O(1) buckets — the durations-cap fix). */}
						<div className="flex flex-col gap-1" data-testid="trace-import-durations">
							<span className="text-[10.5px] text-[var(--color-fg-4)]">{t("traceImportDurationDist", lang)}</span>
							<div className="flex items-end gap-1 h-[52px]">
								{result.duration_buckets.map((b) => (
									<div key={b.label} className="flex-1 flex flex-col items-center gap-0.5" title={`${b.label}: ${b.count}`}>
										<div
											className="w-full rounded-t bg-[var(--color-accent)]/70"
											style={{ height: `${Math.max(2, (b.count / maxBucket) * 40)}px` }}
										/>
										<span className="text-[8.5px] text-[var(--color-fg-4)] whitespace-nowrap">{b.label}</span>
									</div>
								))}
							</div>
						</div>

						{/* Full lane counts. */}
						<div className="flex flex-col gap-1" data-testid="trace-import-lanes">
							<span className="text-[10.5px] text-[var(--color-fg-4)]">{t("traceImportLanes", lang)}</span>
							<div className="flex flex-wrap gap-1">
								{result.lanes.slice(0, 24).map((l) => (
									<span key={l.id} className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md border border-[var(--color-line)] bg-[var(--color-surface-2)] text-[10.5px]">
										<span className="font-mono text-[var(--color-fg-3)] truncate max-w-[120px]">{l.id}</span>
										<span className="font-mono tabular text-[var(--color-fg-2)]">{l.span_count}</span>
									</span>
								))}
							</div>
						</div>

						<button
							type="button"
							onClick={() => setShowDetail((v) => !v)}
							data-testid="trace-import-toggle-detail"
							className="self-start px-3 py-1.5 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] text-[12px] text-[var(--color-accent)] hover:bg-[var(--color-surface-2)] transition-colors"
						>
							{showDetail ? t("traceImportHideDetail", lang) : t("traceImportShowDetail", lang)}
						</button>
					</div>

					{/* Detail on demand: the SAME governed-run waterfall, fed the adapted import. */}
					{showDetail && (
						<div className="flex-shrink-0 h-[440px] flex flex-col border-t border-[var(--color-line)]" data-testid="trace-import-detail">
							{result.spans.length > 0 ? (
								<TraceWaterfall data={toTraceViewData(result)} />
							) : (
								<div className="flex-1 grid place-items-center text-[12.5px] text-[var(--color-fg-3)]">{t("traceImportEmpty", lang)}</div>
							)}
						</div>
					)}
				</div>
			)}
		</div>
	);
}