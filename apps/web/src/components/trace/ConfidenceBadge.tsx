/** Confidence badge (NodeVerdict P0-4) — the shared visual language P0-1's
 * waterfall bars / causal-DAG edges reuse. fact = solid green, inferred = dashed
 * amber (never certain), unknown = gray. Shows the band label + percent and a
 * tooltip carrying the auditable reason codes. Presentation only: it never
 * re-derives evidence, it renders the confidence the server already computed.
 */
import { bandStyle, confidenceBand, confidencePercent, reasonKey } from "../../lib/confidence";
import { t } from "../../lib/i18n";
import { useStore } from "../../store";

export function ConfidenceBadge({
	confidence,
	reasons = [],
	showPercent = true,
}: {
	confidence: number;
	reasons?: string[];
	showPercent?: boolean;
}) {
	const lang = useStore((s) => s.lang);
	const band = confidenceBand(confidence);
	const style = bandStyle(band);
	const reasonLabels = reasons.map((r) => {
		const key = reasonKey(r);
		return key ? t(key, lang) : r;
	});
	const hint = reasonLabels.length
		? `${t(style.hintKey, lang)} · ${reasonLabels.join(" / ")}`
		: t(style.hintKey, lang);
	return (
		<span
			data-testid="confidence-badge"
			data-band={band}
			title={hint}
			className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[9.5px] uppercase tracking-wide ${style.badgeClass}`}
		>
			{t(style.labelKey, lang)}
			{showPercent && (
				<span className="font-mono normal-case">{confidencePercent(confidence)}</span>
			)}
		</span>
	);
}
