/** LiteratureView — 科研文献库
 *
 * 项目级文献管理：PDF 上传入库（后端自动解析题录）、搜索/标签/状态筛选、
 * 笔记与筛选状态维护、应用内 PDF 预览、BibTeX 导出。
 * RAG 设置：本地/API 双模式嵌入切换、向量索引构建与状态。
 *
 * 视觉：沿用系统暖纸编辑风 — 主题 token、语义状态色、卡片式列表、
 * modal-card 弹层、font-display 标题、骨架屏与 stagger/hover 微动效。
 */
import {
	BookOpen,
	Database,
	Download,
	Eye,
	FileText,
	Image as ImageIcon,
	LayoutTemplate,
	Loader2,
	RefreshCw,
	ScanText,
	Search,
	Settings2,
	Sparkles,
	Table,
	Trash2,
	Upload,
	X,
} from "lucide-react";
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../lib/api";
import { type Lang, type TKey, t } from "../../lib/i18n";
import type {
	EmbeddingConfigView,
	IndexStatus,
	Literature,
	LiteratureChunkKind,
	LiteratureSearchHit,
	LiteratureStatus,
	OcrConfigView,
	VisionConfigView,
} from "../../lib/types";
import { useStore } from "../../store";
import { Select } from "../Select";
import { FigureThumb, KindBadge } from "../parts/LiteratureHitsCard";
import { PdfViewer } from "../preview/PdfViewer";
import { VenueTemplatesPanel } from "./VenueTemplatesPanel";

const STATUSES: LiteratureStatus[] = [
	"unread",
	"reading",
	"read",
	"included",
	"excluded",
];

const STATUS_KEY: Record<LiteratureStatus, TKey> = {
	unread: "statusUnread",
	reading: "statusReading",
	read: "statusRead",
	included: "statusIncluded",
	excluded: "statusExcluded",
};

const STATUS_STYLE: Record<LiteratureStatus, string> = {
	unread: "bg-[var(--color-surface-3)] text-[var(--color-fg-3)]",
	reading: "bg-[var(--color-blue-soft)] text-[var(--color-blue)]",
	read: "bg-[var(--color-green-soft)] text-[var(--color-green)]",
	included: "bg-[var(--color-purple-soft)] text-[var(--color-purple)]",
	excluded: "bg-[var(--color-red-soft)] text-[var(--color-red)]",
};

const inputCls =
	"w-full px-2.5 py-1.5 rounded-lg border border-[var(--color-line-strong)] bg-[var(--color-bg)] text-[12px] text-[var(--color-fg)] placeholder:text-[var(--color-fg-4)] outline-none focus:border-[var(--color-accent)] transition-colors";

function StatusBadge({ status }: { status: LiteratureStatus }) {
	const lang = useStore((s) => s.lang);
	return (
		<span
			className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10.5px] font-medium flex-shrink-0 ${STATUS_STYLE[status]}`}
		>
			<span className="w-1.5 h-1.5 rounded-full bg-current opacity-60" />
			{t(STATUS_KEY[status], lang)}
		</span>
	);
}

/** Segmented control — quiet pill group used for mode / scope toggles. */
function Segmented({
	value,
	onChange,
	options,
}: {
	value: string;
	onChange: (v: string) => void;
	options: { value: string; label: string; icon?: ReactNode }[];
}) {
	return (
		<div className="inline-flex items-center gap-0.5 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] p-0.5">
			{options.map((opt) => (
				<button
					key={opt.value}
					type="button"
					onClick={() => onChange(opt.value)}
					className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[12px] transition-colors ${
						value === opt.value
							? "bg-[var(--color-surface)] text-[var(--color-accent)] shadow-sm font-medium"
							: "text-[var(--color-fg-3)] hover:text-[var(--color-fg)]"
					}`}
				>
					{opt.icon}
					<span className="max-w-[140px] truncate">{opt.label}</span>
				</button>
			))}
		</div>
	);
}

/** Esc-to-close for overlay dialogs. */
function useEscClose(onClose: () => void) {
	useEffect(() => {
		const h = (e: KeyboardEvent) => {
			if (e.key === "Escape") onClose();
		};
		window.addEventListener("keydown", h);
		return () => window.removeEventListener("keydown", h);
	}, [onClose]);
}

export function LiteratureView() {
	const lang = useStore((s) => s.lang);
	const activeWorkspaceId = useStore((s) => s.activeWorkspaceId);
	const workspaces = useStore((s) => s.workspaces);

	const [items, setItems] = useState<Literature[]>([]);
	const [loading, setLoading] = useState(true);
	const [err, setErr] = useState<string | null>(null);
	const [section, setSection] = useState<"library" | "templates">("library");
	const [scope, setScope] = useState<"project" | "all">("project");
	const [q, setQ] = useState("");
	const [debouncedQ, setDebouncedQ] = useState("");
	const [statusFilter, setStatusFilter] = useState("");
	const [tagFilter, setTagFilter] = useState("");
	const [selectedId, setSelectedId] = useState<string | null>(null);
	const [uploading, setUploading] = useState(false);
	const [pdfOpen, setPdfOpen] = useState(false);
	const [pdfPage, setPdfPage] = useState<number | undefined>(undefined);
	const [settingsOpen, setSettingsOpen] = useState(false);
	const [indexStatus, setIndexStatus] = useState<IndexStatus | null>(null);
	const [askMode, setAskMode] = useState(false);
	const [askQuery, setAskQuery] = useState("");
	const [askResults, setAskResults] = useState<LiteratureSearchHit[] | null>(
		null,
	);
	const [asking, setAsking] = useState(false);
	const [askErr, setAskErr] = useState<string | null>(null);
	const fileRef = useRef<HTMLInputElement | null>(null);

	const wsId = scope === "project" ? activeWorkspaceId : null;
	const wsName = workspaces.find((w) => w.id === activeWorkspaceId)?.name;

	useEffect(() => {
		const timer = window.setTimeout(() => setDebouncedQ(q), 300);
		return () => window.clearTimeout(timer);
	}, [q]);

	const reloadSeq = useRef(0);
	const reload = useCallback(async () => {
		const seq = ++reloadSeq.current;
		setLoading(true);
		setErr(null);
		try {
			const list = await api.listLiterature({
				workspaceId: wsId,
				status: statusFilter || undefined,
				tag: tagFilter || undefined,
				q: debouncedQ || undefined,
			});
			if (seq !== reloadSeq.current) return;
			setItems(list);
		} catch (e) {
			if (seq !== reloadSeq.current) return;
			setErr(String(e instanceof Error ? e.message : e));
		} finally {
			if (seq === reloadSeq.current) setLoading(false);
		}
	}, [wsId, statusFilter, tagFilter, debouncedQ]);

	useEffect(() => {
		void reload();
	}, [reload]);

	const refreshIndex = useCallback(async () => {
		try {
			setIndexStatus(await api.getIndexStatus());
		} catch {
			// Index status is advisory; the library works without it.
		}
	}, []);

	useEffect(() => {
		void refreshIndex();
	}, [refreshIndex]);

	const jobRunning = indexStatus?.job.state === "running";
	useEffect(() => {
		if (!jobRunning) return;
		const timer = window.setInterval(() => void refreshIndex(), 1500);
		return () => window.clearInterval(timer);
	}, [jobRunning, refreshIndex]);

	const selected = items.find((it) => it.id === selectedId) ?? null;
	const allTags = [...new Set(items.flatMap((it) => it.tags))].sort();

	const onUpload = async (files: FileList | null) => {
		if (!files?.length) return;
		setUploading(true);
		setErr(null);
		try {
			for (const file of Array.from(files)) {
				await api.uploadLiterature(file, wsId);
			}
			await reload();
			void refreshIndex();
		} catch (e) {
			setErr(String(e instanceof Error ? e.message : e));
		} finally {
			setUploading(false);
			if (fileRef.current) fileRef.current.value = "";
		}
	};

	const onDelete = async (it: Literature) => {
		if (!window.confirm(t("literatureDeleteConfirm", lang))) return;
		await api.deleteLiterature(it.id);
		if (selectedId === it.id) setSelectedId(null);
		await reload();
	};

	const onAsk = async () => {
		const query = askQuery.trim();
		if (!query || asking) return;
		setAsking(true);
		setAskErr(null);
		try {
			const { results } = await api.searchLiterature(query, wsId, 8);
			setAskResults(results);
		} catch (e) {
			setAskResults(null);
			setAskErr(String(e instanceof Error ? e.message : e));
		} finally {
			setAsking(false);
		}
	};

	const openHit = async (hit: LiteratureSearchHit) => {
		setAskMode(false);
		setSelectedId(hit.literature_id);
		setPdfPage(hit.page ?? undefined);
		setPdfOpen(true);
		if (!items.some((it) => it.id === hit.literature_id)) {
			try {
				const paper = await api.getLiterature(hit.literature_id);
				setItems((prev) => [paper, ...prev]);
			} catch {
				// Paper may have been deleted since the index was built.
			}
		}
	};

	// Deep link from chat literature-hits cards: focus the paper + PDF page.
	const literatureFocus = useStore((s) => s.literatureFocus);
	const clearLiteratureFocus = useStore((s) => s.clearLiteratureFocus);
	useEffect(() => {
		if (!literatureFocus) return;
		const { id, page } = literatureFocus;
		setSection("library");
		setAskMode(false);
		setScope("all");
		setSelectedId(id);
		setPdfPage(page ?? undefined);
		setPdfOpen(true);
		void api
			.getLiterature(id)
			.then((paper) => {
				setItems((prev) =>
					prev.some((p) => p.id === paper.id) ? prev : [paper, ...prev],
				);
			})
			.catch(() => {
				// Paper may have been deleted since the index was built.
			});
		clearLiteratureFocus();
	}, [literatureFocus, clearLiteratureFocus]);

	return (
		<main className="flex-1 flex flex-col min-w-0 bg-[var(--color-bg)]">
			{/* Header */}
			<div className="flex-shrink-0 border-b border-[var(--color-line)] bg-[var(--color-surface)]">
				<div className="flex items-center gap-2.5 px-5 pt-3.5 pb-2.5">
					<BookOpen size={17} className="text-[var(--color-accent)]" />
					<h1 className="font-display text-[17px] font-medium tracking-wide text-[var(--color-fg)]">
						{t("literature", lang)}
					</h1>
					<span className="text-[11px] text-[var(--color-fg-3)] bg-[var(--color-surface-2)] rounded-full px-2 py-0.5 tabular">
						{items.length}
					</span>
					<div className="flex-1" />
					<button
						type="button"
						onClick={() => setSettingsOpen(true)}
						title={t("ragSettings", lang)}
						className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-[11.5px] border transition-colors ${indexChipTone(indexStatus)}`}
					>
						{jobRunning ? (
							<Loader2 size={13} className="animate-spin" />
						) : (
							<Database size={13} />
						)}
						{indexChipText(indexStatus, lang)}
					</button>
					<button
						type="button"
						onClick={() => setSettingsOpen(true)}
						aria-label={t("ragSettings", lang)}
						className="p-2 rounded-lg border border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] hover:text-[var(--color-fg)] transition-colors"
					>
						<Settings2 size={14} />
					</button>
					<button
						type="button"
						onClick={() => api.exportBibtex(wsId)}
						className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] border border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] transition-colors"
					>
						<Download size={13} /> {t("exportBibtex", lang)}
					</button>
					<button
						type="button"
						disabled={uploading}
						onClick={() => fileRef.current?.click()}
						className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] bg-[var(--color-accent)] text-white hover:bg-[var(--color-accent-dim)] disabled:opacity-50 transition-colors press-down"
					>
						{uploading ? (
							<Loader2 size={13} className="animate-spin" />
						) : (
							<Upload size={13} />
						)}
						{uploading ? t("uploading", lang) : t("uploadPdf", lang)}
					</button>
					<input
						ref={fileRef}
						type="file"
						accept="application/pdf,.pdf"
						multiple
						className="hidden"
						onChange={(e) => void onUpload(e.target.files)}
					/>
				</div>
				<div className="flex items-center gap-2 px-5 pb-3 flex-wrap">
					<Segmented
						value={section}
						onChange={(v) => setSection(v as "library" | "templates")}
						options={[
							{
								value: "library",
								label: t("libraryTab", lang),
								icon: <BookOpen size={12} />,
							},
							{
								value: "templates",
								label: t("templatesTab", lang),
								icon: <LayoutTemplate size={12} />,
							},
						]}
					/>
					{section === "library" && (
					<>
					<Segmented
						value={askMode ? "ask" : "list"}
						onChange={(v) => setAskMode(v === "ask")}
						options={[
							{
								value: "list",
								label: t("listMode", lang),
								icon: <BookOpen size={12} />,
							},
							{
								value: "ask",
								label: t("askLiterature", lang),
								icon: <Sparkles size={12} />,
							},
						]}
					/>
					<Segmented
						value={scope}
						onChange={(v) => setScope(v as "project" | "all")}
						options={[
							{
								value: "project",
								label: wsName ?? t("currentProject", lang),
							},
							{ value: "all", label: t("allProjects", lang) },
						]}
					/>
					<div className="relative flex-1 min-w-[200px] max-w-[340px]">
						<Search
							size={13}
							className="absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--color-fg-4)]"
						/>
						<input
							value={q}
							onChange={(e) => setQ(e.target.value)}
							placeholder={t("literatureSearch", lang)}
							className="w-full pl-8 pr-3 py-1.5 rounded-lg border border-[var(--color-line-strong)] bg-[var(--color-bg)] text-[12px] text-[var(--color-fg)] placeholder:text-[var(--color-fg-4)] outline-none focus:border-[var(--color-accent)] transition-colors"
						/>
					</div>
					<Select
						value={statusFilter}
						onChange={(e) => setStatusFilter(e.target.value)}
					>
						<option value="">{t("allStatuses", lang)}</option>
						{STATUSES.map((s) => (
							<option key={s} value={s}>
								{t(STATUS_KEY[s], lang)}
							</option>
						))}
					</Select>
					{allTags.length > 0 && (
						<Select
							value={tagFilter}
							onChange={(e) => setTagFilter(e.target.value)}
							className="max-w-[200px]"
						>
							<option value="">
								{t("literatureTags", lang)}: {t("all", lang)}
							</option>
							{allTags.map((tag) => (
								<option key={tag} value={tag}>
									{tag}
								</option>
							))}
						</Select>
					)}
					</>
					)}
				</div>
			</div>

			{/* Body */}
			<div className="flex-1 flex min-h-0">
				{section === "templates" ? (
					<VenueTemplatesPanel />
				) : askMode ? (
					<AskPanel
						query={askQuery}
						onQueryChange={setAskQuery}
						onAsk={() => void onAsk()}
						asking={asking}
						results={askResults}
						err={askErr}
						onOpenHit={(hit) => void openHit(hit)}
						onOpenSettings={() => setSettingsOpen(true)}
					/>
				) : (
					<div className="flex-1 overflow-y-auto min-w-0">
						{err && (
							<div className="mx-4 mt-3 p-3 rounded-lg border border-[var(--color-red)]/30 bg-[var(--color-red-soft)] text-[12px] text-[var(--color-red)]">
								{err}
							</div>
						)}
						{loading ? (
							<div className="px-4 py-3 space-y-1.5">
								{[0, 1, 2, 3, 4].map((i) => (
									<div key={i} className="skeleton h-[68px] rounded-lg" />
								))}
							</div>
						) : items.length === 0 ? (
							<div className="grid place-items-center py-16 anim-fade-up">
								<div className="text-center">
									<div className="w-14 h-14 mx-auto mb-3 rounded-2xl bg-[var(--color-surface-2)] border border-[var(--color-line)] grid place-items-center">
										<FileText
											size={24}
											className="text-[var(--color-fg-4)]"
										/>
									</div>
									<div className="text-[13px] text-[var(--color-fg-3)] mb-3">
										{t("literatureEmpty", lang)}
									</div>
									<button
										type="button"
										onClick={() => fileRef.current?.click()}
										className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] bg-[var(--color-accent)] text-white hover:bg-[var(--color-accent-dim)] transition-colors press-down"
									>
										<Upload size={13} /> {t("uploadPdf", lang)}
									</button>
								</div>
							</div>
						) : (
							<ul className="px-4 py-3 space-y-1.5">
								{items.map((it, i) => (
									<li
										key={it.id}
										className="anim-stagger"
										style={{ animationDelay: `${Math.min(i, 10) * 30}ms` }}
									>
										<button
											type="button"
											onClick={() => setSelectedId(it.id)}
											className={`group w-full text-left flex items-start gap-3 px-3.5 py-3 rounded-lg border transition-all hover-lift ${
												selectedId === it.id
													? "border-[var(--color-accent)] bg-[var(--color-accent-soft)]/40"
													: "border-[var(--color-line)] bg-[var(--color-surface)] hover:border-[var(--color-line-strong)] hover:bg-[var(--color-surface-2)]"
											}`}
										>
											<span
												className={`w-9 h-9 rounded-md grid place-items-center flex-shrink-0 ${STATUS_STYLE[it.status]}`}
											>
												<FileText size={16} />
											</span>
											<div className="flex-1 min-w-0">
												<div className="flex items-center gap-2">
													<span className="text-[13px] font-medium text-[var(--color-fg)] truncate flex-1">
														{it.title}
													</span>
													<StatusBadge status={it.status} />
												</div>
												<div className="block text-[11.5px] text-[var(--color-fg-3)] truncate mt-0.5">
													{it.authors.join(", ") || "—"}
													{it.year ? ` · ${it.year}` : ""}
													{it.venue ? ` · ${it.venue}` : ""}
												</div>
												{it.tags.length > 0 && (
													<div className="flex gap-1 mt-1.5 flex-wrap">
														{it.tags.map((tag) => (
															<span
																key={tag}
																className="px-1.5 py-0.5 rounded bg-[var(--color-surface-3)] text-[10px] text-[var(--color-fg-2)]"
															>
																{tag}
															</span>
														))}
													</div>
												)}
											</div>
										</button>
									</li>
								))}
							</ul>
						)}
					</div>
				)}

				{selected && (
					<DetailPanel
						key={selected.id}
						item={selected}
						onClose={() => setSelectedId(null)}
						onChanged={reload}
						onPreviewPdf={() => {
							setPdfPage(undefined);
							setPdfOpen(true);
						}}
						onDelete={() => void onDelete(selected)}
					/>
				)}
			</div>

			{/* In-app PDF preview */}
			{pdfOpen && selected?.pdf_path && (
				<PdfPreviewModal
					title={selected.title}
					src={api.literaturePdfUrl(selected.id)}
					initialPage={pdfPage}
					onClose={() => setPdfOpen(false)}
				/>
			)}
			{/* RAG settings: embedding mode + vector index */}
			{settingsOpen && (
				<EmbeddingSettingsModal
					indexStatus={indexStatus}
					onClose={() => setSettingsOpen(false)}
					onIndexChanged={() => void refreshIndex()}
				/>
			)}
		</main>
	);
}

function indexChipText(status: IndexStatus | null, lang: Lang): string {
	if (!status) return t("vectorIndex", lang);
	if (status.job.state === "running")
		return `${t("indexBuilding", lang)} ${status.job.done}/${status.job.total}`;
	if (status.job.state === "error") return t("indexFailed", lang);
	if (status.stale) return t("indexStale", lang);
	if (status.total_chunks === 0) return t("indexNotBuilt", lang);
	return `${t("vectorIndex", lang)} ${status.embedded_chunks}/${status.total_chunks}`;
}

function indexChipTone(status: IndexStatus | null): string {
	if (!status)
		return "border-[var(--color-line)] text-[var(--color-fg-3)] hover:bg-[var(--color-surface-2)]";
	if (status.job.state === "running" || status.stale)
		return "border-[var(--color-amber)]/30 bg-[var(--color-amber-soft)] text-[var(--color-amber)]";
	if (status.job.state === "error")
		return "border-[var(--color-red)]/30 bg-[var(--color-red-soft)] text-[var(--color-red)]";
	if (status.total_chunks === 0)
		return "border-[var(--color-line)] text-[var(--color-fg-3)] hover:bg-[var(--color-surface-2)]";
	return "border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)]";
}

/** 问文献 — semantic RAG search over the indexed library, with page citations. */
function AskPanel({
	query,
	onQueryChange,
	onAsk,
	asking,
	results,
	err,
	onOpenHit,
	onOpenSettings,
}: {
	query: string;
	onQueryChange: (v: string) => void;
	onAsk: () => void;
	asking: boolean;
	results: LiteratureSearchHit[] | null;
	err: string | null;
	onOpenHit: (hit: LiteratureSearchHit) => void;
	onOpenSettings: () => void;
}) {
	const lang = useStore((s) => s.lang);
	return (
		<div className="flex-1 overflow-y-auto min-w-0">
			<div className="px-4 py-4 border-b border-[var(--color-line)]">
				<form
					className="flex gap-2 max-w-[720px]"
					onSubmit={(e) => {
						e.preventDefault();
						onAsk();
					}}
				>
					<div className="relative flex-1">
						<Sparkles
							size={14}
							className="absolute left-3 top-1/2 -translate-y-1/2 text-[var(--color-accent)]"
						/>
						<input
							value={query}
							onChange={(e) => onQueryChange(e.target.value)}
							placeholder={t("askLiteraturePlaceholder", lang)}
							className="w-full pl-9 pr-3 py-2.5 rounded-lg border border-[var(--color-line-strong)] bg-[var(--color-bg)] text-[13px] text-[var(--color-fg)] placeholder:text-[var(--color-fg-4)] outline-none focus:border-[var(--color-accent)] transition-colors"
						/>
					</div>
					<button
						type="submit"
						disabled={asking || !query.trim()}
						className="inline-flex items-center gap-1.5 px-4 py-2.5 rounded-lg text-[12.5px] bg-[var(--color-accent)] text-white hover:bg-[var(--color-accent-dim)] disabled:opacity-50 transition-colors press-down"
					>
						{asking && <Loader2 size={13} className="animate-spin" />}
						{t("askLiteratureAction", lang)}
					</button>
				</form>
			</div>

			{err && (
				<div className="mx-4 mt-3 p-3 rounded-lg border border-[var(--color-red)]/30 bg-[var(--color-red-soft)] text-[12px] text-[var(--color-red)]">
					<div className="mb-1.5">{err}</div>
					<button
						type="button"
						onClick={onOpenSettings}
						className="px-2 py-1 rounded border border-[var(--color-red)]/40 text-[11.5px] hover:bg-[var(--color-red)]/10 transition-colors"
					>
						{t("openRagSettings", lang)}
					</button>
				</div>
			)}

			{asking ? (
				<div className="px-4 py-3 space-y-1.5">
					{[0, 1, 2].map((i) => (
						<div key={i} className="skeleton h-[92px] rounded-lg" />
					))}
				</div>
			) : results === null ? (
				!err && (
					<div className="grid place-items-center py-16 anim-fade-up">
						<div className="text-center max-w-[360px]">
							<div className="w-14 h-14 mx-auto mb-3 rounded-2xl bg-[var(--color-accent-soft)] grid place-items-center">
								<Sparkles size={24} className="text-[var(--color-accent)]" />
							</div>
							<div className="text-[13px] text-[var(--color-fg-3)]">
								{t("askLiteratureHint", lang)}
							</div>
						</div>
					</div>
				)
			) : results.length === 0 ? (
				<div className="grid place-items-center py-16 text-[13px] text-[var(--color-fg-3)]">
					{t("askLiteratureNoHits", lang)}
				</div>
			) : (
				<ul className="px-4 py-3 space-y-1.5">
					{results.map((hit, i) => (
						<li
							key={hit.chunk_id}
							className="anim-stagger"
							style={{ animationDelay: `${Math.min(i, 10) * 30}ms` }}
						>
							<button
								type="button"
								onClick={() => onOpenHit(hit)}
								className="group w-full text-left px-3.5 py-3 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] hover:border-[var(--color-line-strong)] hover:bg-[var(--color-surface-2)] transition-all hover-lift"
							>
								<div className="flex items-center gap-2 mb-1">
									<span className="text-[13px] font-medium text-[var(--color-fg)] truncate flex-1">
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
								<div className="text-[11.5px] text-[var(--color-fg-3)] mb-1 truncate">
									{hit.authors.join(", ") || "—"}
									{hit.year ? ` · ${hit.year}` : ""}
								</div>
								{hit.kind === "figure" && hit.asset_path && (
									<div className="mb-1.5">
										<FigureThumb
											literatureId={hit.literature_id}
											assetPath={hit.asset_path}
										/>
									</div>
								)}
								<p className="text-[12px] text-[var(--color-fg-2)] leading-relaxed line-clamp-3">
									{hit.content}
								</p>
								{(hit.kind === "figure" || hit.kind === "table") && (
									<div className="text-[10.5px] text-[var(--color-fg-4)] mt-1 italic">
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

function DetailPanel({
	item,
	onClose,
	onChanged,
	onPreviewPdf,
	onDelete,
}: {
	item: Literature;
	onClose: () => void;
	onChanged: () => Promise<void>;
	onPreviewPdf: () => void;
	onDelete: () => void;
}) {
	const lang = useStore((s) => s.lang);
	const [notes, setNotes] = useState(item.notes);
	const [tagInput, setTagInput] = useState("");
	const [saving, setSaving] = useState(false);
	const [reparsing, setReparsing] = useState(false);
	const [reparseMsg, setReparseMsg] = useState<string | null>(null);

	const patch = async (fields: Record<string, unknown>) => {
		await api.updateLiterature(item.id, fields);
		await onChanged();
	};

	const onReparse = async () => {
		setReparsing(true);
		setReparseMsg(null);
		try {
			await api.reparseLiterature(item.id);
			setReparseMsg(t("reparseStarted", lang));
			await onChanged();
		} catch (e) {
			setReparseMsg(String(e instanceof Error ? e.message : e));
		} finally {
			setReparsing(false);
		}
	};

	const addTag = async () => {
		const tag = tagInput.trim();
		if (!tag || item.tags.includes(tag)) {
			setTagInput("");
			return;
		}
		setTagInput("");
		await patch({ tags: [...item.tags, tag] });
	};

	const saveNotes = async () => {
		setSaving(true);
		try {
			await patch({ notes });
		} finally {
			setSaving(false);
		}
	};

	const labelCls = "text-[11px] font-medium text-[var(--color-fg-3)] mb-1.5";

	return (
		<aside className="w-[360px] flex-shrink-0 border-l border-[var(--color-line)] overflow-y-auto bg-[var(--color-surface)] anim-fade-up">
			<div className="px-4 py-3.5 border-b border-[var(--color-line)] flex items-start gap-2">
				<div className="flex-1 min-w-0">
					<div className="font-display text-[15px] font-semibold text-[var(--color-fg)] leading-snug">
						{item.title}
					</div>
					<div className="text-[11.5px] text-[var(--color-fg-3)] mt-1">
						{item.authors.join(", ") || "—"}
						{item.year ? ` · ${item.year}` : ""}
					</div>
					{item.venue && (
						<div className="text-[11.5px] text-[var(--color-fg-3)]">
							{item.venue}
						</div>
					)}
					{item.doi && (
						<div className="text-[11px] text-[var(--color-fg-4)] mt-0.5 break-all font-mono">
							{item.doi}
						</div>
					)}
				</div>
				<button
					type="button"
					onClick={onClose}
					aria-label={t("cancel", lang)}
					className="p-1 rounded hover:bg-[var(--color-surface-2)] text-[var(--color-fg-3)]"
				>
					<X size={14} />
				</button>
			</div>

			<div className="px-4 py-4 space-y-5">
				{/* Status */}
				<div className="flex gap-1 flex-wrap">
					{STATUSES.map((s) => (
						<button
							key={s}
							type="button"
							onClick={() => void patch({ status: s })}
							className={`px-2 py-1 rounded-md text-[11px] border transition-colors ${item.status === s ? `${STATUS_STYLE[s]} border-transparent font-medium` : "border-[var(--color-line)] text-[var(--color-fg-3)] hover:bg-[var(--color-surface-2)] hover:text-[var(--color-fg)]"}`}
						>
							{t(STATUS_KEY[s], lang)}
						</button>
					))}
				</div>

				{/* Tags */}
				<div>
					<div className={labelCls}>{t("literatureTags", lang)}</div>
					<div className="flex gap-1 flex-wrap items-center">
						{item.tags.map((tag) => (
							<span
								key={tag}
								className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md bg-[var(--color-surface-3)] text-[11px] text-[var(--color-fg-2)]"
							>
								{tag}
								<button
									type="button"
									aria-label={`${t("delete", lang)} ${tag}`}
									onClick={() =>
										void patch({ tags: item.tags.filter((x) => x !== tag) })
									}
									className="text-[var(--color-fg-4)] hover:text-[var(--color-red)]"
								>
									<X size={10} />
								</button>
							</span>
						))}
						<input
							value={tagInput}
							onChange={(e) => setTagInput(e.target.value)}
							onKeyDown={(e) => {
								if (e.key === "Enter") void addTag();
							}}
							placeholder={t("addTag", lang)}
							className="px-1.5 py-0.5 w-[90px] rounded-md border border-[var(--color-line-strong)] bg-[var(--color-bg)] text-[11px] text-[var(--color-fg)] placeholder:text-[var(--color-fg-4)] outline-none focus:border-[var(--color-accent)] transition-colors"
						/>
					</div>
				</div>

				{/* Abstract */}
				{item.abstract && (
					<div>
						<div className={labelCls}>{t("literatureAbstract", lang)}</div>
						<p className="text-[12px] text-[var(--color-fg-2)] leading-relaxed max-h-[160px] overflow-y-auto rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] p-2.5">
							{item.abstract}
						</p>
					</div>
				)}

				{/* Notes */}
				<div>
					<div className={labelCls}>{t("literatureNotes", lang)}</div>
					<textarea
						value={notes}
						onChange={(e) => setNotes(e.target.value)}
						rows={5}
						className="w-full px-2.5 py-2 rounded-lg border border-[var(--color-line-strong)] bg-[var(--color-bg)] text-[12px] text-[var(--color-fg)] leading-relaxed outline-none focus:border-[var(--color-accent)] resize-y transition-colors"
					/>
					<button
						type="button"
						disabled={saving || notes === item.notes}
						onClick={() => void saveNotes()}
						className="mt-1.5 inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[11.5px] bg-[var(--color-accent)] text-white hover:bg-[var(--color-accent-dim)] disabled:opacity-40 transition-colors"
					>
						{saving && <Loader2 size={11} className="animate-spin" />}
						{t("save", lang)}
					</button>
				</div>

				{/* Multimodal parse stats + reparse (spec 09 §9.5) */}
				{item.pdf_path && (
					<div>
						<div className={labelCls}>{t("parseStats", lang)}</div>
						{item.parse_stats && (
							<div className="flex gap-1.5 flex-wrap mb-1.5">
								{(
									[
										[<ScanText size={11} key="o" />, t("parseOcrPages", lang), item.parse_stats.ocr_pages],
										[<ImageIcon size={11} key="f" />, t("parseFigures", lang), item.parse_stats.figures],
										[<Table size={11} key="t" />, t("parseTables", lang), item.parse_stats.tables],
									] as [ReactNode, string, number][]
								).map(([icon, label, value]) => (
									<span
										key={label}
										className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md bg-[var(--color-surface-2)] text-[11px] text-[var(--color-fg-2)]"
									>
										{icon}
										<span className="text-[var(--color-fg-3)]">{label}</span>
										<span className="tabular font-medium text-[var(--color-fg)]">
											{value}
										</span>
									</span>
								))}
							</div>
						)}
						<div className="text-[10.5px] text-[var(--color-fg-4)] mb-1.5">
							{t("reparseHint", lang)}
						</div>
						<div className="flex items-center gap-2">
							<button
								type="button"
								disabled={reparsing}
								onClick={() => void onReparse()}
								className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[11.5px] border border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] disabled:opacity-50 transition-colors"
							>
								{reparsing ? (
									<Loader2 size={11} className="animate-spin" />
								) : (
									<RefreshCw size={11} />
								)}
								{reparsing ? t("reparsing", lang) : t("reparse", lang)}
							</button>
							{reparseMsg && (
								<span className="text-[11px] text-[var(--color-fg-3)] truncate">
									{reparseMsg}
								</span>
							)}
						</div>
					</div>
				)}

				{/* Actions */}
				<div className="flex gap-2 pt-1">
					{item.pdf_path && (
						<button
							type="button"
							onClick={onPreviewPdf}
							className="flex-1 flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] border border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] hover:text-[var(--color-fg)] transition-colors"
						>
							<FileText size={13} /> {t("previewPdf", lang)}
						</button>
					)}
					<button
						type="button"
						onClick={onDelete}
						className="flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] border border-[var(--color-red)]/30 text-[var(--color-red)] hover:bg-[var(--color-red-soft)] transition-colors"
					>
						<Trash2 size={13} /> {t("delete", lang)}
					</button>
				</div>
			</div>
		</aside>
	);
}

/** In-app PDF preview — modal-card dialog with Esc / backdrop close. */
function PdfPreviewModal({
	title,
	src,
	initialPage,
	onClose,
}: {
	title: string;
	src: string;
	initialPage?: number;
	onClose: () => void;
}) {
	const lang = useStore((s) => s.lang);
	useEscClose(onClose);
	return (
		<div
			className="fixed inset-0 z-50 bg-black/50 anim-backdrop-in grid place-items-center p-6"
			onClick={onClose}
			role="dialog"
			aria-modal="true"
		>
			<div
				className="modal-card anim-modal-in w-full max-w-[880px] h-full max-h-[90vh] flex flex-col"
				onClick={(e) => e.stopPropagation()}
			>
				<div className="flex items-center gap-2 px-4 py-2.5 border-b border-[var(--color-line)] flex-shrink-0">
					<FileText size={14} className="text-[var(--color-accent)]" />
					<span className="text-[13px] font-medium text-[var(--color-fg)] truncate flex-1">
						{title}
					</span>
					<button
						type="button"
						onClick={onClose}
						aria-label={t("cancel", lang)}
						className="p-1.5 rounded hover:bg-[var(--color-surface-2)] text-[var(--color-fg-2)]"
					>
						<X size={15} />
					</button>
				</div>
				<div className="flex-1 min-h-0">
					<PdfViewer src={src} fileName={title} initialPage={initialPage} />
				</div>
			</div>
		</div>
	);
}

/** RAG settings — pick local vs API embeddings, test, save, rebuild index. */
function EmbeddingSettingsModal({
	indexStatus,
	onClose,
	onIndexChanged,
}: {
	indexStatus: IndexStatus | null;
	onClose: () => void;
	onIndexChanged: () => void;
}) {
	const lang = useStore((s) => s.lang);
	useEscClose(onClose);
	const [cfg, setCfg] = useState<EmbeddingConfigView | null>(null);
	const [mode, setMode] = useState<"local" | "api">("local");
	const [localModel, setLocalModel] = useState("");
	const [baseUrl, setBaseUrl] = useState("");
	const [apiModel, setApiModel] = useState("");
	const [apiKey, setApiKey] = useState("");
	const [busy, setBusy] = useState<"test" | "save" | null>(null);
	const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

	useEffect(() => {
		api
			.getEmbeddingConfig()
			.then((c) => {
				setCfg(c);
				setMode(c.mode);
				setLocalModel(c.local_model);
				setBaseUrl(c.api_base_url);
				setApiModel(c.api_model);
			})
			.catch((e) => setMsg({ ok: false, text: String(e) }));
	}, []);

	const formBody = () => ({
		mode,
		local_model: localModel,
		api_base_url: baseUrl,
		api_model: apiModel,
		...(apiKey ? { api_key: apiKey } : {}),
	});

	const errText = (e: unknown) => String(e instanceof Error ? e.message : e);

	const onTest = async () => {
		setBusy("test");
		setMsg(null);
		try {
			const r = await api.testEmbeddingConfig(formBody());
			setMsg({
				ok: true,
				text: `${t("testConnectionOk", lang)} · ${t("embedDim", lang)} ${r.dim}`,
			});
		} catch (e) {
			setMsg({ ok: false, text: errText(e) });
		} finally {
			setBusy(null);
		}
	};

	const onSave = async () => {
		setBusy("save");
		setMsg(null);
		try {
			const c = await api.updateEmbeddingConfig(formBody());
			setCfg(c);
			setApiKey("");
			setMsg({ ok: true, text: t("save", lang) });
			onIndexChanged();
		} catch (e) {
			setMsg({ ok: false, text: errText(e) });
		} finally {
			setBusy(null);
		}
	};

	const onRebuild = async () => {
		setMsg(null);
		try {
			await api.rebuildIndex();
			onIndexChanged();
		} catch (e) {
			setMsg({ ok: false, text: errText(e) });
		}
	};

	const [tab, setTab] = useState<"embed" | "multimodal">("embed");
	const running = indexStatus?.job.state === "running";
	const labelCls = "text-[11px] font-medium text-[var(--color-fg-3)]";

	return (
		<div
			className="fixed inset-0 z-50 bg-black/40 anim-backdrop-in flex items-center justify-center p-4"
			onClick={onClose}
			role="dialog"
			aria-modal="true"
		>
			<div
				className="modal-card anim-modal-in w-full max-w-[520px] max-h-[88vh] flex flex-col"
				onClick={(e) => e.stopPropagation()}
			>
				<div className="flex items-center gap-2.5 px-5 py-4 border-b border-[var(--color-line)] flex-shrink-0">
					<Settings2 size={15} className="text-[var(--color-accent)]" />
					<span className="font-display text-[18px] font-medium tracking-wide text-[var(--color-fg)] flex-1">
						{t("ragSettings", lang)}
					</span>
					<button
						type="button"
						onClick={onClose}
						aria-label={t("cancel", lang)}
						className="p-1 rounded hover:bg-[var(--color-surface-2)] text-[var(--color-fg-2)]"
					>
						<X size={15} />
					</button>
				</div>

				{/* Settings tabs: embedding/index vs multimodal parse (spec 09 §9.5) */}
				<div className="flex gap-1 px-5 pt-3 flex-shrink-0">
					{(
						[
							["embed", "embedTab"],
							["multimodal", "multimodalTab"],
						] as const
					).map(([key, labelKey]) => (
						<button
							key={key}
							type="button"
							onClick={() => setTab(key)}
							className={`px-3 py-1.5 rounded-lg text-[12px] font-medium transition-colors ${tab === key ? "bg-[var(--color-accent-soft)] text-[var(--color-accent)]" : "text-[var(--color-fg-3)] hover:bg-[var(--color-surface-2)]"}`}
						>
							{t(labelKey, lang)}
						</button>
					))}
				</div>

				{tab === "embed" ? (
				<div className="flex-1 overflow-y-auto px-5 py-4 space-y-4">
					{/* Mode picker */}
					<div>
						<div className={`${labelCls} mb-1.5`}>
							{t("embeddingMode", lang)}
						</div>
						<div className="space-y-1.5">
							{(
								[
									["local", "embedLocal", "embedLocalDesc"],
									["api", "embedApi", "embedApiDesc"],
								] as const
							).map(([m, titleKey, descKey]) => (
								<button
									key={m}
									type="button"
									onClick={() => setMode(m)}
									className={`w-full text-left flex items-start gap-2.5 px-3 py-2.5 rounded-lg border transition-colors ${mode === m ? "border-[var(--color-accent)] bg-[var(--color-accent-soft)]/40" : "border-[var(--color-line)] hover:bg-[var(--color-surface-2)]"}`}
								>
									<span
										className={`mt-0.5 w-4 h-4 rounded-full border-2 grid place-items-center flex-shrink-0 ${mode === m ? "border-[var(--color-accent)]" : "border-[var(--color-line-strong)]"}`}
									>
										{mode === m && (
											<span className="w-2 h-2 rounded-full bg-[var(--color-accent)]" />
										)}
									</span>
									<span className="flex-1 min-w-0">
										<span className="block text-[12.5px] font-medium text-[var(--color-fg)]">
											{t(titleKey, lang)}
										</span>
										<span className="block text-[11px] text-[var(--color-fg-3)] mt-0.5">
											{t(descKey, lang)}
										</span>
									</span>
								</button>
							))}
						</div>
					</div>

					{mode === "local" ? (
						<div className="space-y-1.5">
							<div className={labelCls}>{t("embedModel", lang)}</div>
							<Select
								value={localModel}
								onChange={(e) => setLocalModel(e.target.value)}
								className="w-full"
							>
								{(cfg?.models ?? []).map((m) => (
									<option key={m.id} value={m.id}>
										{m.label}
									</option>
								))}
							</Select>
							{cfg && !cfg.local_available && (
								<div className="text-[11px] text-[var(--color-amber)]">
									{t("embedLocalMissing", lang)}
								</div>
							)}
						</div>
					) : (
						<div className="space-y-2">
							<div>
								<div className={`${labelCls} mb-1`}>
									{t("embedBaseUrl", lang)}
								</div>
								<input
									value={baseUrl}
									onChange={(e) => setBaseUrl(e.target.value)}
									placeholder="https://api.openai.com/v1"
									className={inputCls}
								/>
							</div>
							<div>
								<div className={`${labelCls} mb-1`}>
									{t("embedModel", lang)}
								</div>
								<input
									value={apiModel}
									onChange={(e) => setApiModel(e.target.value)}
									placeholder="text-embedding-3-small"
									className={inputCls}
								/>
							</div>
							<div>
								<div className={`${labelCls} mb-1`}>
									{t("embedApiKey", lang)}
								</div>
								<input
									type="password"
									value={apiKey}
									onChange={(e) => setApiKey(e.target.value)}
									placeholder={
										cfg?.has_api_key ? t("embedApiKeySaved", lang) : "sk-…"
									}
									className={inputCls}
								/>
							</div>
						</div>
					)}

					<div className="flex items-center gap-2">
						<button
							type="button"
							disabled={busy !== null}
							onClick={() => void onTest()}
							className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] border border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] disabled:opacity-50 transition-colors"
						>
							{busy === "test" && (
								<Loader2 size={12} className="animate-spin" />
							)}
							{busy === "test"
								? t("testingConnection", lang)
								: t("testConnection", lang)}
						</button>
						<button
							type="button"
							disabled={busy !== null}
							onClick={() => void onSave()}
							className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] bg-[var(--color-accent)] text-white hover:bg-[var(--color-accent-dim)] disabled:opacity-50 transition-colors press-down"
						>
							{busy === "save" && <Loader2 size={12} className="animate-spin" />}
							{t("save", lang)}
						</button>
						{msg && (
							<span
								className={`text-[11.5px] truncate ${msg.ok ? "text-[var(--color-green)]" : "text-[var(--color-red)]"}`}
							>
								{msg.text}
							</span>
						)}
					</div>

					{/* Vector index */}
					<div className="pt-4 border-t border-[var(--color-line)]">
						<div className="flex items-center gap-2 mb-1.5">
							<Database size={13} className="text-[var(--color-fg-3)]" />
							<span className={`${labelCls} flex-1`}>
								{t("vectorIndex", lang)}
							</span>
							<span className="text-[11.5px] text-[var(--color-fg-2)]">
								{indexChipText(indexStatus, lang)}
							</span>
						</div>
						{indexStatus && indexStatus.total_chunks > 0 && (
							<div className="text-[11px] text-[var(--color-fg-3)] mb-1.5">
								{indexStatus.embedded_chunks}/{indexStatus.total_chunks}{" "}
								{t("indexChunks", lang)}
								{indexStatus.meta && (
									<>
										{" · "}
										{t("embedDim", lang)} {indexStatus.meta.dim}
										{" · "}
										{t("indexBuiltAt", lang)}{" "}
										{new Date(indexStatus.meta.built_at).toLocaleString()}
									</>
								)}
							</div>
						)}
						{running && indexStatus && (
							<div className="h-1.5 rounded-full bg-[var(--color-surface-3)] overflow-hidden mb-1.5">
								<div
									className="h-full bg-[var(--color-accent)] rounded-full transition-all"
									style={{
										width: `${indexStatus.job.total ? Math.round((indexStatus.job.done / indexStatus.job.total) * 100) : 0}%`,
									}}
								/>
							</div>
						)}
						{indexStatus?.stale && (
							<div className="text-[11px] text-[var(--color-amber)] mb-1.5">
								{t("indexStaleHint", lang)}
							</div>
						)}
						{indexStatus?.job.state === "error" && indexStatus.job.error && (
							<div className="text-[11px] text-[var(--color-red)] mb-1.5 break-all">
								{indexStatus.job.error}
							</div>
						)}
						<button
							type="button"
							disabled={
								running || !indexStatus || indexStatus.total_chunks === 0
							}
							onClick={() => void onRebuild()}
							className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] border border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] disabled:opacity-50 transition-colors"
						>
							{running ? (
								<Loader2 size={12} className="animate-spin" />
							) : (
								<RefreshCw size={12} />
							)}
							{t("rebuildIndex", lang)}
						</button>
					</div>
				</div>
				) : (
				<div className="flex-1 overflow-y-auto px-5 py-4">
					<MultimodalSettingsPanel />
				</div>
				)}
			</div>
		</div>
	);
}

/** Multimodal parse settings (spec 09 §9.5): scan OCR mode + figure vision model.
 * Self-contained panel inside the RAG settings modal's "多模态" tab. OCR test
 * persists the selected mode first (the backend probe reads stored config);
 * vision test accepts unsaved fields. The vision key is write-only. */
function MultimodalSettingsPanel() {
	const lang = useStore((s) => s.lang);
	const [ocrCfg, setOcrCfg] = useState<OcrConfigView | null>(null);
	const [ocrMode, setOcrMode] = useState<"off" | "local" | "vision">("off");
	const [visCfg, setVisCfg] = useState<VisionConfigView | null>(null);
	const [visBaseUrl, setVisBaseUrl] = useState("");
	const [visModel, setVisModel] = useState("");
	const [visKey, setVisKey] = useState("");
	const [busy, setBusy] = useState<
		"ocr-test" | "ocr-save" | "vis-test" | "vis-save" | null
	>(null);
	const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

	const errText = (e: unknown) => String(e instanceof Error ? e.message : e);

	useEffect(() => {
		api
			.getOcrConfig()
			.then((c) => {
				setOcrCfg(c);
				setOcrMode(c.mode);
			})
			.catch((e) => setMsg({ ok: false, text: String(e) }));
		api
			.getVisionConfig()
			.then((c) => {
				setVisCfg(c);
				setVisBaseUrl(c.api_base_url);
				setVisModel(c.api_model);
			})
			.catch((e) => setMsg({ ok: false, text: String(e) }));
	}, []);

	const visBody = () => ({
		api_base_url: visBaseUrl,
		api_model: visModel,
		...(visKey ? { api_key: visKey } : {}),
	});

	const onOcrSave = async () => {
		setBusy("ocr-save");
		setMsg(null);
		try {
			setOcrCfg(await api.updateOcrConfig({ mode: ocrMode }));
			setMsg({ ok: true, text: t("save", lang) });
		} catch (e) {
			setMsg({ ok: false, text: errText(e) });
		} finally {
			setBusy(null);
		}
	};

	const onOcrTest = async () => {
		setBusy("ocr-test");
		setMsg(null);
		try {
			setOcrCfg(await api.updateOcrConfig({ mode: ocrMode }));
			const r = await api.testOcrConfig();
			setMsg({
				ok: true,
				text: r.sample
					? `${t("ocrTestOk", lang)} · ${r.sample}`
					: t("ocrTestOk", lang),
			});
		} catch (e) {
			setMsg({ ok: false, text: errText(e) });
		} finally {
			setBusy(null);
		}
	};

	const onVisSave = async () => {
		setBusy("vis-save");
		setMsg(null);
		try {
			setVisCfg(await api.updateVisionConfig(visBody()));
			setVisKey("");
			setMsg({ ok: true, text: t("save", lang) });
		} catch (e) {
			setMsg({ ok: false, text: errText(e) });
		} finally {
			setBusy(null);
		}
	};

	const onVisTest = async () => {
		setBusy("vis-test");
		setMsg(null);
		try {
			const r = await api.testVisionConfig(visBody());
			setMsg({ ok: true, text: `${t("visionTestOk", lang)} · ${r.model}` });
		} catch (e) {
			setMsg({ ok: false, text: errText(e) });
		} finally {
			setBusy(null);
		}
	};

	const labelCls = "text-[11px] font-medium text-[var(--color-fg-3)]";
	const btnCls =
		"inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] border border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] disabled:opacity-50 transition-colors";
	const saveCls =
		"inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] bg-[var(--color-accent)] text-white hover:bg-[var(--color-accent-dim)] disabled:opacity-50 transition-colors press-down";

	return (
		<div className="space-y-5">
			{/* Scan OCR */}
			<div>
				<div className="flex items-center gap-2 mb-1">
					<ScanText size={13} className="text-[var(--color-fg-3)]" />
					<span className={`${labelCls} flex-1`}>{t("ocrSection", lang)}</span>
				</div>
				<div className="text-[11px] text-[var(--color-fg-4)] mb-2">
					{t("ocrDesc", lang)}
				</div>
				<div className="space-y-1.5">
					{(
						[
							["off", "ocrOff", null],
							["local", "ocrLocal", "ocrLocalDesc"],
							["vision", "ocrVision", "ocrVisionDesc"],
						] as const
					).map(([m, titleKey, descKey]) => (
						<button
							key={m}
							type="button"
							onClick={() => setOcrMode(m)}
							className={`w-full text-left flex items-start gap-2.5 px-3 py-2 rounded-lg border transition-colors ${ocrMode === m ? "border-[var(--color-accent)] bg-[var(--color-accent-soft)]/40" : "border-[var(--color-line)] hover:bg-[var(--color-surface-2)]"}`}
						>
							<span
								className={`mt-0.5 w-4 h-4 rounded-full border-2 grid place-items-center flex-shrink-0 ${ocrMode === m ? "border-[var(--color-accent)]" : "border-[var(--color-line-strong)]"}`}
							>
								{ocrMode === m && (
									<span className="w-2 h-2 rounded-full bg-[var(--color-accent)]" />
								)}
							</span>
							<span className="flex-1 min-w-0">
								<span className="block text-[12.5px] font-medium text-[var(--color-fg)]">
									{t(titleKey, lang)}
								</span>
								{descKey && (
									<span className="block text-[11px] text-[var(--color-fg-3)] mt-0.5">
										{t(descKey, lang)}
									</span>
								)}
							</span>
						</button>
					))}
				</div>
				{ocrMode === "local" && ocrCfg && !ocrCfg.local_available && (
					<div className="text-[11px] text-[var(--color-amber)] mt-1.5">
						{t("ocrLocalMissing", lang)}
					</div>
				)}
				{ocrMode === "vision" && visCfg && !visCfg.enabled && (
					<div className="text-[11px] text-[var(--color-amber)] mt-1.5">
						{t("ocrVisionNeedsConfig", lang)}
					</div>
				)}
				<div className="flex items-center gap-2 mt-2.5">
					<button
						type="button"
						disabled={busy !== null || ocrMode === "off"}
						onClick={() => void onOcrTest()}
						className={btnCls}
					>
						{busy === "ocr-test" && (
							<Loader2 size={12} className="animate-spin" />
						)}
						{busy === "ocr-test"
							? t("testingConnection", lang)
							: t("testConnection", lang)}
					</button>
					<button
						type="button"
						disabled={busy !== null}
						onClick={() => void onOcrSave()}
						className={saveCls}
					>
						{busy === "ocr-save" && (
							<Loader2 size={12} className="animate-spin" />
						)}
						{t("save", lang)}
					</button>
				</div>
			</div>

			{/* Vision model for figure captions */}
			<div className="pt-4 border-t border-[var(--color-line)]">
				<div className="flex items-center gap-2 mb-1">
					<Eye size={13} className="text-[var(--color-fg-3)]" />
					<span className={`${labelCls} flex-1`}>
						{t("visionSection", lang)}
					</span>
					<span
						className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${visCfg?.enabled ? "bg-[var(--color-green-soft)] text-[var(--color-green)]" : "bg-[var(--color-surface-3)] text-[var(--color-fg-4)]"}`}
					>
						{visCfg?.enabled ? t("visionEnabled", lang) : t("visionDisabled", lang)}
					</span>
				</div>
				<div className="text-[11px] text-[var(--color-fg-4)] mb-1.5">
					{t("visionDesc", lang)}
				</div>
				<div className="text-[10.5px] text-[var(--color-fg-4)] mb-2 italic">
					{t("visionReuseHint", lang)}
				</div>
				<div className="space-y-2">
					<div>
						<div className={`${labelCls} mb-1`}>{t("embedBaseUrl", lang)}</div>
						<input
							value={visBaseUrl}
							onChange={(e) => setVisBaseUrl(e.target.value)}
							placeholder="https://api.openai.com/v1"
							className={inputCls}
						/>
					</div>
					<div>
						<div className={`${labelCls} mb-1`}>{t("embedModel", lang)}</div>
						<input
							value={visModel}
							onChange={(e) => setVisModel(e.target.value)}
							placeholder="gpt-4o-mini"
							className={inputCls}
						/>
					</div>
					<div>
						<div className={`${labelCls} mb-1`}>{t("embedApiKey", lang)}</div>
						<input
							type="password"
							value={visKey}
							onChange={(e) => setVisKey(e.target.value)}
							placeholder={
								visCfg?.has_api_key ? t("embedApiKeySaved", lang) : "sk-…"
							}
							className={inputCls}
						/>
					</div>
				</div>
				<div className="flex items-center gap-2 mt-2.5">
					<button
						type="button"
						disabled={busy !== null}
						onClick={() => void onVisTest()}
						className={btnCls}
					>
						{busy === "vis-test" && (
							<Loader2 size={12} className="animate-spin" />
						)}
						{busy === "vis-test"
							? t("testingConnection", lang)
							: t("testConnection", lang)}
					</button>
					<button
						type="button"
						disabled={busy !== null}
						onClick={() => void onVisSave()}
						className={saveCls}
					>
						{busy === "vis-save" && (
							<Loader2 size={12} className="animate-spin" />
						)}
						{t("save", lang)}
					</button>
				</div>
			</div>

			{msg && (
				<div
					className={`text-[11.5px] break-all ${msg.ok ? "text-[var(--color-green)]" : "text-[var(--color-red)]"}`}
				>
					{msg.text}
				</div>
			)}
			<div className="text-[10.5px] text-[var(--color-fg-4)] pt-1">
				{t("reparseHint", lang)}
			</div>
		</div>
	);
}
