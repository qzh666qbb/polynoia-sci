/** Unified science-output strip (ErgalicsStudio P0-3).
 *
 * Borrowed from ErgalicsStudio's ScienceOutputStrip.tsx (MIT), rewritten for
 * Polynoia. A pure subscriber to the per-source presentation bus: it renders the
 * normalized numeric conclusions for ONE source (a lineage run, a writing-eval
 * group, an evidence search) with provenance-aligned severity, a reduced-motion
 * count-up, and a deep-link handoff into the analysis tools (repro / quality).
 *
 * Honest caliber: a lexical-proxy metric keeps its warning + "uncalibrated" tag
 * wherever it is shown — never a bare judged score. An unmeasurable value renders
 * "—", not a fabricated 0. The strip is fed by the read API (idempotent publish),
 * so an SSE reconnect / re-fetch never re-triggers the count-up.
 */
import { ArrowUpRight, FlaskConical } from "lucide-react";
import { type Lang, type TKey, t } from "../lib/i18n";
import { formatMetricValue, sourceKey, useCountUp } from "../lib/scienceOutput";
import type {
	ScienceMetric,
	ScienceOutput,
	ScienceSeverity,
} from "../lib/types";
import { useStore } from "../store";

const SEVERITY_STYLE: Record<ScienceSeverity, { color: string; key: TKey }> = {
	ok: { color: "var(--color-green)", key: "scienceSeverityOk" },
	warning: {
		color: "var(--color-amber, #d9a441)",
		key: "reproSeverityWarning",
	},
	error: { color: "var(--color-red)", key: "reproSeverityError" },
	info: { color: "var(--color-fg-4)", key: "reproSeverityInfo" },
};

function caliberTag(method: string, lang: Lang): string | null {
	if (method === "gold-label") return t("scienceCaliberGold", lang);
	if (method === "llm-judge") return t("scienceCaliberLlm", lang);
	if (method === "lexical-proxy") return t("lexicalProxyWarning", lang);
	return null;
}

/** One metric cell. Isolated so the count-up hook runs per metric (never
 *  conditionally) and a render error in one cell stays contained. */
function MetricCell({ m, lang }: { m: ScienceMetric; lang: Lang }) {
	const numeric = typeof m.value === "number" ? m.value : null;
	const animated = useCountUp(numeric);
	const display =
		typeof m.value === "string" ? m.value : formatMetricValue(animated, m.unit);
	const sev = SEVERITY_STYLE[m.severity] ?? SEVERITY_STYLE.info;
	const caliber = caliberTag(m.method, lang);
	return (
		<div className="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-2.5 py-2">
			<div className="flex items-baseline gap-2">
				<span
					className="w-1.5 h-1.5 rounded-full flex-shrink-0 translate-y-[-1px]"
					style={{ background: sev.color }}
					title={t(sev.key, lang)}
				/>
				<span className="text-[11.5px] text-[var(--color-fg-2)] truncate">
					{m.label}
				</span>
				<span className="flex-1" />
				<span
					className="text-[13px] font-semibold tabular font-display"
					style={{ color: sev.color }}
				>
					{display}
				</span>
			</div>
			{(caliber || m.hint) && (
				<div className="mt-1 flex items-start gap-1.5 pl-3.5">
					{caliber && (
						<span
							className="text-[9.5px] px-1.5 py-0.5 rounded-full border flex-shrink-0"
							style={{
								color: sev.color,
								borderColor: `color-mix(in srgb, ${sev.color} 40%, transparent)`,
								background: `color-mix(in srgb, ${sev.color} 10%, transparent)`,
							}}
						>
							{caliber}
						</span>
					)}
					{m.hint && m.hint !== caliber && (
						<span className="text-[10px] text-[var(--color-fg-4)] leading-snug break-all">
							{m.hint}
						</span>
					)}
				</div>
			)}
		</div>
	);
}

export function ScienceOutputStrip({
	sourceKind,
	sourceId,
	output,
}: {
	sourceKind: ScienceOutput["source_kind"];
	sourceId: string;
	/** Optional override (e.g. a panel that already holds the output). Defaults
	 *  to the bus entry for this source. */
	output?: ScienceOutput | null;
}) {
	const lang = useStore((s) => s.lang);
	const setView = useStore((s) => s.setView);
	const busOutput = useStore((s) =>
		s.scienceOutputs.get(sourceKey(sourceKind, sourceId)),
	);
	const data = output ?? busOutput ?? null;
	if (!data || data.metrics.length === 0) return null;

	const handoffView = sourceKind === "writing" ? "quality" : "repro";
	const handoffKey: TKey =
		sourceKind === "writing"
			? "scienceOutputHandoffQuality"
			: "scienceOutputHandoffRepro";

	return (
		<div className="rounded-xl border border-[var(--color-line)] bg-[var(--color-surface)] p-3 space-y-2 anim-fade-up">
			<div className="flex items-center gap-1.5">
				<FlaskConical size={13} className="text-[var(--color-accent)]" />
				<span className="text-[11px] font-medium text-[var(--color-fg-2)]">
					{t("scienceOutputTitle", lang)}
				</span>
				<span className="text-[10px] text-[var(--color-fg-4)] tabular">
					{data.metrics.length} {t("scienceOutputMetricsSuffix", lang)}
				</span>
				<span className="flex-1" />
				<button
					type="button"
					onClick={() => setView(handoffView)}
					className="flex items-center gap-0.5 text-[10px] text-[var(--color-accent)] hover:underline"
					title={t(handoffKey, lang)}
				>
					{t(handoffKey, lang)}
					<ArrowUpRight size={11} />
				</button>
			</div>
			<div className="grid grid-cols-1 gap-1.5">
				{data.metrics.map((m) => (
					<MetricCell key={m.key} m={m} lang={lang} />
				))}
			</div>
			<div className="text-[9.5px] text-[var(--color-fg-4)] leading-snug">
				{t("scienceOutputHonest", lang)}
			</div>
		</div>
	);
}
