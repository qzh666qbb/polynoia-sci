/** LiteratureHitsCard — rich rendering of a search_literature tool result.
 *
 * The MCP tool returns {kind:"literature_hits", results:[...]} as the tool-call
 * output; ToolCallPart swaps the raw JSON for this card. Each hit deep-links
 * into the literature library at the cited PDF page (store.openLiteratureAt).
 */
import { BookOpen } from "lucide-react";
import { t } from "../../lib/i18n";
import type { LiteratureSearchHit } from "../../lib/types";
import { useStore } from "../../store";

export function LiteratureHitsCard({
	hits,
	query,
}: {
	hits: LiteratureSearchHit[];
	query?: string;
}) {
	const lang = useStore((s) => s.lang);
	const openLiteratureAt = useStore((s) => s.openLiteratureAt);
	return (
		<div
			className="rounded-lg overflow-hidden bg-[var(--color-surface)] border border-[var(--color-line)] max-w-[640px] text-[12px]"
			style={{ borderLeft: "3px solid var(--color-accent)" }}
		>
			<div className="flex items-center gap-2 px-3 py-1.5 border-b border-[var(--color-line)]">
				<BookOpen size={12} className="text-[var(--color-accent)] flex-shrink-0" />
				<span className="font-semibold text-[11.5px] text-[var(--color-fg)] flex-shrink-0">
					{t("literatureHits", lang)}
				</span>
				<span className="px-1.5 py-0.5 rounded-full bg-[var(--color-accent-soft)] text-[var(--color-accent)] text-[10px] font-medium tabular flex-shrink-0">
					{hits.length}
				</span>
				{query && (
					<span className="text-[11px] text-[var(--color-fg-3)] truncate flex-1">
						{query}
					</span>
				)}
			</div>
			{hits.length === 0 ? (
				<div className="px-3 py-2.5 text-[11.5px] text-[var(--color-fg-3)]">
					{t("askLiteratureNoHits", lang)}
				</div>
			) : (
				<ul className="divide-y divide-[var(--color-line)]/60">
					{hits.map((hit) => (
						<li key={hit.chunk_id}>
							<button
								type="button"
								onClick={() =>
									openLiteratureAt(hit.literature_id, hit.page ?? undefined)
								}
								title={t("openInLibrary", lang)}
								className="w-full text-left px-3 py-2 hover:bg-[var(--color-surface-2)] transition-colors"
							>
								<div className="flex items-center gap-2 mb-0.5">
									<span className="text-[12px] font-medium text-[var(--color-fg)] truncate flex-1">
										{hit.title}
									</span>
									{hit.page != null && (
										<span className="px-1.5 py-0.5 rounded bg-[var(--color-surface-3)] text-[10px] text-[var(--color-fg-2)] flex-shrink-0">
											p.{hit.page}
										</span>
									)}
									<span
										className="px-1.5 py-0.5 rounded-full bg-[var(--color-accent-soft)] text-[var(--color-accent)] text-[10px] font-medium tabular flex-shrink-0"
										title={t("relevance", lang)}
									>
										{Math.round(hit.score * 100)}%
									</span>
								</div>
								<div className="text-[10.5px] text-[var(--color-fg-3)] mb-0.5 truncate">
									{hit.authors.join(", ") || "—"}
									{hit.year ? ` · ${hit.year}` : ""}
								</div>
								<p className="text-[11.5px] text-[var(--color-fg-2)] leading-relaxed line-clamp-2 m-0">
									{hit.content}
								</p>
							</button>
						</li>
					))}
				</ul>
			)}
		</div>
	);
}