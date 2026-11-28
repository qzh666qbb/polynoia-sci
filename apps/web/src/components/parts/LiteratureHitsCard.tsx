/** LiteratureHitsCard — rich rendering of a search_literature tool result.
 *
 * The MCP tool returns {kind:"literature_hits", results:[...]} as the tool-call
 * output; ToolCallPart swaps the raw JSON for this card. Each hit deep-links
 * into the literature library at the cited PDF page (store.openLiteratureAt).
 * Multimodal hits (spec 09 §9.4) carry a provenance badge and, for figures, an
 * inline thumbnail of the extracted image; captions are model-generated.
 */
import { BookOpen } from "lucide-react";
import { api } from "../../lib/api";
import { type TKey, t } from "../../lib/i18n";
import type { LiteratureChunkKind, LiteratureSearchHit } from "../../lib/types";
import { useStore } from "../../store";

const KIND_META: Record<LiteratureChunkKind, { key: TKey; cls: string }> = {
	text: { key: "kindText", cls: "bg-[var(--color-surface-3)] text-[var(--color-fg-3)]" },
	ocr: { key: "kindOcr", cls: "bg-[var(--color-blue-soft)] text-[var(--color-blue)]" },
	figure: {
		key: "kindFigure",
		cls: "bg-[var(--color-purple-soft)] text-[var(--color-purple)]",
	},
	table: {
		key: "kindTable",
		cls: "bg-[var(--color-green-soft)] text-[var(--color-green)]",
	},
};

/** Provenance pill; renders nothing for plain text so default hits stay clean. */
export function KindBadge({ kind }: { kind?: LiteratureChunkKind }) {
	const lang = useStore((s) => s.lang);
	if (!kind || kind === "text") return null;
	const meta = KIND_META[kind];
	return (
		<span
			className={`px-1.5 py-0.5 rounded text-[10px] font-medium flex-shrink-0 ${meta.cls}`}
		>
			{t(meta.key, lang)}
		</span>
	);
}

/** Inline preview of an extracted figure asset. Hides itself if the asset 404s
 * (e.g. a reparse is still pending), so a stale hit never shows a broken image. */
export function FigureThumb({
	literatureId,
	assetPath,
	className,
}: {
	literatureId: string;
	assetPath: string;
	className?: string;
}) {
	const lang = useStore((s) => s.lang);
	const name = assetPath.split("/").pop() ?? "";
	if (!name) return null;
	return (
		<img
			src={api.literatureAssetUrl(literatureId, name)}
			alt={t("figurePreview", lang)}
			loading="lazy"
			onError={(e) => {
				e.currentTarget.style.display = "none";
			}}
			className={
				className ??
				"max-h-[140px] w-auto rounded-md border border-[var(--color-line)] bg-[var(--color-bg)] object-contain"
			}
		/>
	);
}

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
									<KindBadge kind={hit.kind} />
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
								{hit.kind === "figure" && hit.asset_path && (
									<div className="mb-1">
										<FigureThumb
											literatureId={hit.literature_id}
											assetPath={hit.asset_path}
											className="max-h-[120px] w-auto rounded-md border border-[var(--color-line)] bg-[var(--color-bg)] object-contain"
										/>
									</div>
								)}
								<p className="text-[11.5px] text-[var(--color-fg-2)] leading-relaxed line-clamp-2 m-0">
									{hit.content}
								</p>
								{(hit.kind === "figure" || hit.kind === "table") && (
									<div className="text-[10px] text-[var(--color-fg-4)] mt-0.5 italic">
										{t("figureCaptionNote", lang)}
									</div>
								)}
							</button>
						</li>
					))}
				</ul>
			)}
		</div>
	);
}
