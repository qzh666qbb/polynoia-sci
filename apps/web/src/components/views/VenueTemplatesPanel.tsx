/** VenueTemplatesPanel — 刊物模版库（科研工作流 08 §8.2–8.9）。
 *
 * 后端 templates CRUD / 匹配 / 确认 / 归档 / 上传全部就绪，这里是其产品面：
 * 列表 + 详情 + 匹配（ISSN→名称→别名→语义）+ 新建/编辑/上传。
 * 诚实口径：仅「已确认」模版参与匹配；空结果是诚实未命中，不伪造近似。
 * 视觉沿用文献库暖纸编辑风（主题 token / modal-card / font-display）。
 */
import {
	Archive,
	BadgeCheck,
	ChevronDown,
	FileText,
	Loader2,
	MoreHorizontal,
	Pencil,
	Plus,
	RefreshCw,
	Search,
	Trash2,
	Upload,
	X,
} from "lucide-react";
import {
	type ReactNode,
	useCallback,
	useEffect,
	useRef,
	useState,
} from "react";
import { api } from "../../lib/api";
import { type TKey, t } from "../../lib/i18n";
import type {
	TemplateMatch,
	VenueTemplate,
	VenueTemplateDetail,
	VenueTemplateStatus,
	VenueTemplateType,
} from "../../lib/types";
import { useStore } from "../../store";
import { ConfirmDialog } from "../ConfirmDialog";
import { Select } from "../Select";

const TYPE_KEY: Record<VenueTemplateType, TKey> = {
	latex: "tplTypeLatex",
	docx: "tplTypeDocx",
	"pdf-guideline": "tplTypePdfGuideline",
	"sample-paper": "tplTypeSamplePaper",
	csl: "tplTypeCsl",
};

const STATUS_KEY: Record<VenueTemplateStatus, TKey> = {
	draft: "tplStatusDraft",
	confirmed: "tplStatusConfirmed",
	archived: "tplStatusArchived",
};

const STATUS_STYLE: Record<VenueTemplateStatus, string> = {
	draft: "bg-[var(--color-surface-3)] text-[var(--color-fg-3)]",
	confirmed: "bg-[var(--color-green-soft)] text-[var(--color-green)]",
	archived: "bg-[var(--color-red-soft)] text-[var(--color-red)]",
};

const MATCH_TYPE_KEY: Record<TemplateMatch["match_type"], TKey> = {
	issn: "tplMatchIssn",
	name: "tplMatchName",
	alias: "tplMatchAlias",
	semantic: "tplMatchSemantic",
};

const inputCls =
	"w-full px-2.5 py-1.5 rounded-lg border border-[var(--color-line-strong)] bg-[var(--color-bg)] text-[12px] text-[var(--color-fg)] placeholder:text-[var(--color-fg-4)] outline-none focus:border-[var(--color-accent)] transition-colors";
const labelCls = "text-[11px] font-medium text-[var(--color-fg-3)]";

function errText(e: unknown): string {
	return e instanceof Error ? e.message : String(e);
}

function StatusBadge({ status }: { status: VenueTemplateStatus }) {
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

function TypeBadge({ type }: { type: VenueTemplateType }) {
	const lang = useStore((s) => s.lang);
	return (
		<span className="inline-flex items-center px-1.5 py-0.5 rounded bg-[var(--color-accent-soft)] text-[var(--color-accent)] text-[10px] font-medium flex-shrink-0">
			{t(TYPE_KEY[type], lang)}
		</span>
	);
}

/** Toolbar dropdown: one trigger, a short list of real actions. Closes on
 * outside click / Escape so it never traps the pointer. */
function DropMenu({
	trigger,
	triggerClassName,
	triggerTestId,
	items,
}: {
	trigger: ReactNode;
	triggerClassName: string;
	triggerTestId?: string;
	items: {
		key: string;
		icon: ReactNode;
		label: string;
		hint?: string;
		busy?: boolean;
		testId?: string;
		onSelect: () => void;
	}[];
}) {
	const [open, setOpen] = useState(false);
	const ref = useRef<HTMLDivElement | null>(null);
	useEffect(() => {
		if (!open) return;
		const onDown = (e: MouseEvent) => {
			if (!ref.current?.contains(e.target as Node)) setOpen(false);
		};
		const onKey = (e: KeyboardEvent) => {
			if (e.key === "Escape") setOpen(false);
		};
		window.addEventListener("mousedown", onDown);
		window.addEventListener("keydown", onKey);
		return () => {
			window.removeEventListener("mousedown", onDown);
			window.removeEventListener("keydown", onKey);
		};
	}, [open]);
	return (
		<div ref={ref} className="relative flex-shrink-0">
			<button
				type="button"
				data-testid={triggerTestId}
				onClick={() => setOpen((v) => !v)}
				aria-expanded={open}
				className={triggerClassName}
			>
				{trigger}
			</button>
			{open && (
				<div
					role="menu"
					className="absolute right-0 top-full mt-1 z-40 w-60 rounded-xl border border-[var(--color-line)] bg-[var(--color-surface)] shadow-xl p-1 anim-fade-up"
				>
					{items.map((it) => (
						<button
							key={it.key}
							type="button"
							role="menuitem"
							data-testid={it.testId}
							disabled={it.busy}
							onClick={() => {
								setOpen(false);
								it.onSelect();
							}}
							className="w-full flex items-start gap-2.5 px-2.5 py-2 rounded-lg text-left hover:bg-[var(--color-surface-2)] disabled:opacity-50 transition-colors"
						>
							<span className="mt-0.5 text-[var(--color-fg-3)] flex-shrink-0">
								{it.busy ? (
									<Loader2 size={14} className="animate-spin" />
								) : (
									it.icon
								)}
							</span>
							<span className="min-w-0">
								<span className="block text-[12px] text-[var(--color-fg)]">
									{it.label}
								</span>
								{it.hint && (
									<span className="block text-[10.5px] text-[var(--color-fg-4)] mt-0.5">
										{it.hint}
									</span>
								)}
							</span>
						</button>
					))}
				</div>
			)}
		</div>
	);
}

/** profile_json 的区块值可能是字符串 / 数组 / 嵌套对象——按形态渲染，不臆造结构。 */
function ProfileValue({ value }: { value: unknown }) {
	if (typeof value === "string") {
		return (
			<p className="text-[12px] text-[var(--color-fg-2)] leading-relaxed whitespace-pre-line">
				{value}
			</p>
		);
	}
	if (Array.isArray(value)) {
		return (
			<ul className="list-disc pl-4 space-y-0.5 text-[12px] text-[var(--color-fg-2)]">
				{value.map((v, i) => (
					<li key={`${i}-${String(v).slice(0, 24)}`}>
						{typeof v === "object" ? JSON.stringify(v) : String(v)}
					</li>
				))}
			</ul>
		);
	}
	if (value && typeof value === "object") {
		return (
			<pre className="text-[11px] font-mono text-[var(--color-fg-2)] bg-[var(--color-surface-2)] rounded-lg p-2.5 overflow-x-auto">
				{JSON.stringify(value, null, 2)}
			</pre>
		);
	}
	return (
		<p className="text-[12px] text-[var(--color-fg-3)]">
			{String(value ?? "—")}
		</p>
	);
}

type FormState = {
	venue_name: string;
	aliases: string;
	publisher: string;
	issn: string;
	template_type: VenueTemplateType;
	year_edition: string;
	profile_md: string;
};

const EMPTY_FORM: FormState = {
	venue_name: "",
	aliases: "",
	publisher: "",
	issn: "",
	template_type: "pdf-guideline",
	year_edition: "",
	profile_md: "",
};

function TemplateFormModal({
	title,
	initial,
	busy,
	onClose,
	onSubmit,
}: {
	title: string;
	initial: FormState;
	busy: boolean;
	onClose: () => void;
	onSubmit: (form: FormState) => void;
}) {
	const lang = useStore((s) => s.lang);
	const [form, setForm] = useState<FormState>(initial);
	const [err, setErr] = useState<string | null>(null);
	const set = (k: keyof FormState, v: string) =>
		setForm((f) => ({ ...f, [k]: v }));

	useEffect(() => {
		const h = (e: KeyboardEvent) => {
			if (e.key === "Escape") onClose();
		};
		window.addEventListener("keydown", h);
		return () => window.removeEventListener("keydown", h);
	}, [onClose]);

	const submit = () => {
		if (!form.venue_name.trim()) {
			setErr(t("tplVenueNameRequired", lang));
			return;
		}
		setErr(null);
		onSubmit(form);
	};

	return (
		<div
			className="fixed inset-0 z-50 bg-black/40 anim-backdrop-in flex items-center justify-center p-4"
			onClick={onClose}
			onKeyDown={(e) => {
				if (e.key === "Escape") onClose();
			}}
			role="dialog"
			aria-modal="true"
		>
			<div
				className="modal-card anim-modal-in w-full max-w-[560px] max-h-[88vh] flex flex-col"
				onClick={(e) => e.stopPropagation()}
				onKeyDown={(e) => e.stopPropagation()}
			>
				<div className="flex items-center gap-2.5 px-5 py-4 border-b border-[var(--color-line)] flex-shrink-0">
					<FileText size={15} className="text-[var(--color-accent)]" />
					<span className="font-display text-[18px] font-medium tracking-wide text-[var(--color-fg)] flex-1">
						{title}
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
				<div className="flex-1 overflow-y-auto px-5 py-4 space-y-3">
					<div className="space-y-1">
						<span className={labelCls}>{t("tplVenueName", lang)} *</span>
						<input
							data-testid="tpl-form-venue"
							value={form.venue_name}
							onChange={(e) => set("venue_name", e.target.value)}
							className={inputCls}
							placeholder="Nature Machine Intelligence"
						/>
					</div>
					<div className="grid grid-cols-2 gap-3">
						<div className="space-y-1">
							<span className={labelCls}>{t("tplType", lang)}</span>
							<Select
								value={form.template_type}
								onChange={(e) => set("template_type", e.target.value)}
								className="w-full"
							>
								{(Object.keys(TYPE_KEY) as VenueTemplateType[]).map((ty) => (
									<option key={ty} value={ty}>
										{t(TYPE_KEY[ty], lang)}
									</option>
								))}
							</Select>
						</div>
						<div className="space-y-1">
							<span className={labelCls}>{t("tplYear", lang)}</span>
							<input
								value={form.year_edition}
								onChange={(e) => set("year_edition", e.target.value)}
								className={inputCls}
								placeholder="2026"
							/>
						</div>
					</div>
					<div className="grid grid-cols-2 gap-3">
						<div className="space-y-1">
							<span className={labelCls}>{t("tplIssn", lang)}</span>
							<input
								value={form.issn}
								onChange={(e) => set("issn", e.target.value)}
								className={inputCls}
								placeholder="2522-5839"
							/>
						</div>
						<div className="space-y-1">
							<span className={labelCls}>{t("tplPublisher", lang)}</span>
							<input
								value={form.publisher}
								onChange={(e) => set("publisher", e.target.value)}
								className={inputCls}
								placeholder="Springer Nature"
							/>
						</div>
					</div>
					<div className="space-y-1">
						<span className={labelCls}>{t("tplAliases", lang)}</span>
						<input
							value={form.aliases}
							onChange={(e) => set("aliases", e.target.value)}
							className={inputCls}
							placeholder="NMI, Nat Mach Intell"
						/>
					</div>
					<div className="space-y-1">
						<span className={labelCls}>{t("tplProfileMd", lang)}</span>
						<textarea
							value={form.profile_md}
							onChange={(e) => set("profile_md", e.target.value)}
							rows={8}
							className={`${inputCls} font-mono text-[11.5px] resize-y`}
							placeholder={"## 基本信息\n…"}
						/>
						<p className="text-[10.5px] text-[var(--color-fg-4)] leading-relaxed">
							{t("tplProfileMdHint", lang)}
						</p>
					</div>
					{err && (
						<div className="px-3 py-2 rounded-lg border border-[var(--color-red)]/30 bg-[var(--color-red-soft)] text-[12px] text-[var(--color-red)]">
							{err}
						</div>
					)}
				</div>
				<div className="px-5 py-4 border-t border-[var(--color-line)] flex items-center justify-end gap-3 flex-shrink-0">
					<button
						type="button"
						onClick={onClose}
						className="text-[13px] text-[var(--color-fg-3)] hover:text-[var(--color-fg)] hover:underline transition"
					>
						{t("cancel", lang)}
					</button>
					<button
						type="button"
						data-testid="tpl-form-submit"
						onClick={submit}
						disabled={busy}
						className="btn-primary inline-flex items-center gap-1.5 disabled:opacity-50"
					>
						{busy && <Loader2 size={13} className="animate-spin" />}
						{t("save", lang)}
					</button>
				</div>
			</div>
		</div>
	);
}

function UploadModal({
	busy,
	onClose,
	onSubmit,
}: {
	busy: boolean;
	onClose: () => void;
	onSubmit: (
		file: File,
		meta: {
			venue_name: string;
			template_type: VenueTemplateType;
			year_edition: string;
			issn: string;
		},
	) => void;
}) {
	const lang = useStore((s) => s.lang);
	const [file, setFile] = useState<File | null>(null);
	const [venue, setVenue] = useState("");
	const [type, setType] = useState<VenueTemplateType>("pdf-guideline");
	const [year, setYear] = useState("");
	const [issn, setIssn] = useState("");
	const fileRef = useRef<HTMLInputElement | null>(null);

	useEffect(() => {
		const h = (e: KeyboardEvent) => {
			if (e.key === "Escape") onClose();
		};
		window.addEventListener("keydown", h);
		return () => window.removeEventListener("keydown", h);
	}, [onClose]);

	return (
		<div
			className="fixed inset-0 z-50 bg-black/40 anim-backdrop-in flex items-center justify-center p-4"
			onClick={onClose}
			onKeyDown={(e) => {
				if (e.key === "Escape") onClose();
			}}
			role="dialog"
			aria-modal="true"
		>
			<div
				className="modal-card anim-modal-in w-full max-w-[480px] flex flex-col"
				onClick={(e) => e.stopPropagation()}
				onKeyDown={(e) => e.stopPropagation()}
			>
				<div className="flex items-center gap-2.5 px-5 py-4 border-b border-[var(--color-line)]">
					<Upload size={15} className="text-[var(--color-accent)]" />
					<span className="font-display text-[18px] font-medium tracking-wide text-[var(--color-fg)] flex-1">
						{t("tplUploadTitle", lang)}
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
				<div className="px-5 py-4 space-y-3">
					<button
						type="button"
						onClick={() => fileRef.current?.click()}
						className="w-full px-3 py-4 rounded-lg border border-dashed border-[var(--color-line-strong)] text-[12px] text-[var(--color-fg-3)] hover:border-[var(--color-accent)] hover:text-[var(--color-accent)] transition-colors"
					>
						{file ? file.name : "PDF / DOCX / LaTeX / CSL / zip"}
					</button>
					<input
						ref={fileRef}
						type="file"
						className="hidden"
						onChange={(e) => setFile(e.target.files?.[0] ?? null)}
					/>
					<div className="space-y-1">
						<span className={labelCls}>{t("tplVenueName", lang)}</span>
						<input
							value={venue}
							onChange={(e) => setVenue(e.target.value)}
							className={inputCls}
							placeholder={file?.name ?? ""}
						/>
					</div>
					<div className="grid grid-cols-3 gap-3">
						<div className="space-y-1">
							<span className={labelCls}>{t("tplType", lang)}</span>
							<Select
								value={type}
								onChange={(e) => setType(e.target.value as VenueTemplateType)}
								className="w-full"
							>
								{(Object.keys(TYPE_KEY) as VenueTemplateType[]).map((ty) => (
									<option key={ty} value={ty}>
										{t(TYPE_KEY[ty], lang)}
									</option>
								))}
							</Select>
						</div>
						<div className="space-y-1">
							<span className={labelCls}>{t("tplYear", lang)}</span>
							<input
								value={year}
								onChange={(e) => setYear(e.target.value)}
								className={inputCls}
							/>
						</div>
						<div className="space-y-1">
							<span className={labelCls}>{t("tplIssn", lang)}</span>
							<input
								value={issn}
								onChange={(e) => setIssn(e.target.value)}
								className={inputCls}
							/>
						</div>
					</div>
				</div>
				<div className="px-5 py-4 border-t border-[var(--color-line)] flex items-center justify-end gap-3">
					<button
						type="button"
						onClick={onClose}
						className="text-[13px] text-[var(--color-fg-3)] hover:text-[var(--color-fg)] hover:underline transition"
					>
						{t("cancel", lang)}
					</button>
					<button
						type="button"
						data-testid="tpl-upload-submit"
						onClick={() =>
							file &&
							onSubmit(file, {
								venue_name: venue,
								template_type: type,
								year_edition: year,
								issn,
							})
						}
						disabled={busy || !file}
						className="btn-primary inline-flex items-center gap-1.5 disabled:opacity-50"
					>
						{busy && <Loader2 size={13} className="animate-spin" />}
						{t("tplUpload", lang)}
					</button>
				</div>
			</div>
		</div>
	);
}

export function VenueTemplatesPanel() {
	const lang = useStore((s) => s.lang);
	const activeWorkspaceId = useStore((s) => s.activeWorkspaceId);

	const [items, setItems] = useState<VenueTemplate[]>([]);
	const [loading, setLoading] = useState(true);
	const [err, setErr] = useState<string | null>(null);
	const [statusFilter, setStatusFilter] = useState<"" | VenueTemplateStatus>(
		"",
	);
	const [scope, setScope] = useState<"all" | "global" | "project">("all");
	const [q, setQ] = useState("");
	const [debouncedQ, setDebouncedQ] = useState("");
	const [selectedId, setSelectedId] = useState<string | null>(null);
	const [detail, setDetail] = useState<VenueTemplateDetail | null>(null);
	const [detailLoading, setDetailLoading] = useState(false);

	const [matching, setMatching] = useState(false);
	const [matches, setMatches] = useState<TemplateMatch[] | null>(null);
	const [matchErr, setMatchErr] = useState<string | null>(null);

	const [modal, setModal] = useState<
		| { kind: "create" }
		| { kind: "edit"; tpl: VenueTemplate; initial: FormState }
		| { kind: "upload" }
		| null
	>(null);
	const [formBusy, setFormBusy] = useState(false);
	const [confirmDelete, setConfirmDelete] = useState<VenueTemplate | null>(
		null,
	);
	const [busy, setBusy] = useState<string | null>(null);
	const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(
		null,
	);

	useEffect(() => {
		const timer = window.setTimeout(() => setDebouncedQ(q), 300);
		return () => window.clearTimeout(timer);
	}, [q]);

	useEffect(() => {
		if (!notice) return;
		const timer = window.setTimeout(() => setNotice(null), 3500);
		return () => window.clearTimeout(timer);
	}, [notice]);

	const reload = useCallback(async () => {
		setLoading(true);
		setErr(null);
		try {
			const list = await api.listTemplates({
				status: statusFilter || undefined,
				q: debouncedQ || undefined,
			});
			setItems(list);
		} catch (e) {
			setErr(errText(e));
		} finally {
			setLoading(false);
		}
	}, [statusFilter, debouncedQ]);

	useEffect(() => {
		void reload();
	}, [reload]);

	const loadDetail = useCallback(async (id: string) => {
		setDetailLoading(true);
		try {
			setDetail(await api.getTemplate(id));
		} catch (e) {
			setNotice({ ok: false, text: errText(e) });
			setDetail(null);
		} finally {
			setDetailLoading(false);
		}
	}, []);

	useEffect(() => {
		if (selectedId) void loadDetail(selectedId);
		else setDetail(null);
	}, [selectedId, loadDetail]);

	const visible = items.filter((it) =>
		scope === "all"
			? true
			: scope === "global"
				? it.workspace_id === null
				: it.workspace_id === activeWorkspaceId,
	);

	const refreshRow = (tpl: VenueTemplate) => {
		setItems((prev) => {
			const i = prev.findIndex((p) => p.id === tpl.id);
			if (i === -1) return [tpl, ...prev];
			const next = [...prev];
			next[i] = tpl;
			return next;
		});
		if (selectedId === tpl.id) void loadDetail(tpl.id);
	};

	const onMatch = async () => {
		const query = q.trim();
		if (!query) return;
		// A bare ISSN routes to the exact-match lane; anything else is a name /
		// alias / semantic query. One box, both behaviors.
		const isIssn = /^\d{4}-\d{3}[\dXx]$/.test(query);
		setMatching(true);
		setMatchErr(null);
		try {
			const r = await api.searchTemplates({
				q: isIssn ? undefined : query,
				issn: isIssn ? query : undefined,
				workspace_id: scope === "project" ? activeWorkspaceId : undefined,
				top_k: 8,
			});
			setMatches(r.results);
		} catch (e) {
			setMatches(null);
			setMatchErr(errText(e));
		} finally {
			setMatching(false);
		}
	};

	const openMatch = async (m: TemplateMatch) => {
		setSelectedId(m.template_id);
		if (!items.some((it) => it.id === m.template_id)) {
			try {
				const d = await api.getTemplate(m.template_id);
				setItems((prev) => [d, ...prev]);
			} catch {
				// detail loader surfaces the error
			}
		}
	};

	const onConfirmTpl = async (tpl: VenueTemplate) => {
		setBusy(`confirm-${tpl.id}`);
		try {
			const updated = await api.confirmTemplate(tpl.id);
			refreshRow(updated);
			setNotice({ ok: true, text: t("tplConfirmedToast", lang) });
		} catch (e) {
			setNotice({ ok: false, text: errText(e) });
		} finally {
			setBusy(null);
		}
	};

	const onArchiveTpl = async (tpl: VenueTemplate) => {
		setBusy(`archive-${tpl.id}`);
		try {
			refreshRow(await api.archiveTemplate(tpl.id));
			setNotice({ ok: true, text: t("tplArchivedToast", lang) });
		} catch (e) {
			setNotice({ ok: false, text: errText(e) });
		} finally {
			setBusy(null);
		}
	};

	const onDeleteTpl = async () => {
		const tpl = confirmDelete;
		if (!tpl) return;
		setConfirmDelete(null);
		setBusy(`delete-${tpl.id}`);
		try {
			await api.deleteTemplate(tpl.id);
			setItems((prev) => prev.filter((p) => p.id !== tpl.id));
			if (selectedId === tpl.id) setSelectedId(null);
			setNotice({ ok: true, text: t("tplDeletedToast", lang) });
		} catch (e) {
			setNotice({ ok: false, text: errText(e) });
		} finally {
			setBusy(null);
		}
	};

	const openEdit = async (tpl: VenueTemplate) => {
		const initial: FormState = {
			venue_name: tpl.venue_name,
			aliases: tpl.aliases.join(", "),
			publisher: tpl.publisher ?? "",
			issn: tpl.issn ?? "",
			template_type: tpl.template_type,
			year_edition: tpl.year_edition ?? "",
			profile_md: "",
		};
		// Best-effort prefill of the current profile.md (raw file endpoint).
		if (tpl.profile_path) {
			try {
				const res = await fetch(api.templateFileUrl(tpl.id, "profile.md"));
				if (res.ok) initial.profile_md = await res.text();
			} catch {
				// profile prefill is advisory
			}
		}
		setModal({ kind: "edit", tpl, initial });
	};

	const splitAliases = (s: string) =>
		s
			.split(/[,，]/)
			.map((x) => x.trim())
			.filter(Boolean);

	const onFormSubmit = async (form: FormState) => {
		if (!modal || modal.kind === "upload") return;
		setFormBusy(true);
		try {
			const body = {
				venue_name: form.venue_name.trim(),
				aliases: splitAliases(form.aliases),
				publisher: form.publisher.trim() || null,
				issn: form.issn.trim() || null,
				template_type: form.template_type,
				year_edition: form.year_edition.trim() || null,
				profile_md: form.profile_md.trim() || null,
			};
			if (modal.kind === "create") {
				const created = await api.createTemplate({
					...body,
					workspace_id: scope === "project" ? activeWorkspaceId : null,
				});
				setItems((prev) => [created, ...prev]);
				setSelectedId(created.id);
			} else {
				refreshRow(await api.updateTemplate(modal.tpl.id, body));
			}
			setNotice({ ok: true, text: t("tplSaved", lang) });
			setModal(null);
		} catch (e) {
			setNotice({ ok: false, text: errText(e) });
		} finally {
			setFormBusy(false);
		}
	};

	const onUploadSubmit = async (
		file: File,
		meta: {
			venue_name: string;
			template_type: VenueTemplateType;
			year_edition: string;
			issn: string;
		},
	) => {
		setFormBusy(true);
		try {
			const created = await api.uploadTemplate(file, {
				workspace_id: scope === "project" ? activeWorkspaceId : null,
				venue_name: meta.venue_name.trim() || undefined,
				template_type: meta.template_type,
				year_edition: meta.year_edition.trim() || undefined,
				issn: meta.issn.trim() || undefined,
			});
			setItems((prev) => [created, ...prev]);
			setSelectedId(created.id);
			setNotice({ ok: true, text: t("tplUploadedToast", lang) });
			setModal(null);
		} catch (e) {
			setNotice({ ok: false, text: errText(e) });
		} finally {
			setFormBusy(false);
		}
	};

	const onReindex = async () => {
		setBusy("reindex");
		try {
			const r = await api.reindexTemplates();
			setNotice({
				ok: true,
				text: `${t("tplReindexDone", lang)} · ${r.done}/${r.total}`,
			});
		} catch (e) {
			setNotice({ ok: false, text: errText(e) });
		} finally {
			setBusy(null);
		}
	};

	const onRebuild = async () => {
		setBusy("rebuild");
		try {
			const r = await api.rebuildTemplates();
			setNotice({
				ok: true,
				text: `${t("tplRebuildDone", lang)} · ${r.restored}`,
			});
			await reload();
		} catch (e) {
			setNotice({ ok: false, text: errText(e) });
		} finally {
			setBusy(null);
		}
	};

	const profileEntries = detail
		? Object.entries(detail.profile_json ?? {})
		: [];

	return (
		<div className="flex-1 flex flex-col min-w-0 min-h-0">
			{/* One toolbar: search (live filter + Enter to match), scope, status,
			    add + maintenance. Matching is a utility inside the search box,
			    not a second row of inputs. */}
			<div className="flex-shrink-0 px-5 py-2.5 flex items-center gap-2 flex-wrap border-b border-[var(--color-line)]/60">
				<div className="relative flex-1 min-w-[220px] max-w-[380px]">
					<Search
						size={13}
						className="absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--color-fg-4)]"
					/>
					<input
						data-testid="tpl-match-q"
						value={q}
						onChange={(e) => setQ(e.target.value)}
						onKeyDown={(e) => {
							if (e.key === "Enter") void onMatch();
						}}
						placeholder={t("tplUnifiedSearch", lang)}
						className={`${inputCls} pl-8 pr-[76px]`}
					/>
					{q.trim() && (
						<span className="absolute right-1.5 top-1/2 -translate-y-1/2 flex items-center gap-0.5">
							<button
								type="button"
								data-testid="tpl-match-run"
								onClick={() => void onMatch()}
								disabled={matching}
								title={t("tplConfirmedOnly", lang)}
								className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md text-[11px] font-medium text-[var(--color-accent)] hover:bg-[var(--color-accent-soft)] disabled:opacity-50 transition-colors"
							>
								{matching && <Loader2 size={11} className="animate-spin" />}
								{matching ? t("tplMatching", lang) : t("tplMatch", lang)}
							</button>
							<button
								type="button"
								onClick={() => {
									setQ("");
									setMatches(null);
								}}
								aria-label={t("cancel", lang)}
								className="p-0.5 rounded text-[var(--color-fg-4)] hover:text-[var(--color-fg)]"
							>
								<X size={12} />
							</button>
						</span>
					)}
				</div>
				<div className="inline-flex items-center gap-0.5 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] p-0.5">
					{(
						[
							["all", "tplScopeAll"],
							["global", "tplGlobal"],
							["project", "tplThisProject"],
						] as const
					).map(([v, key]) => (
						<button
							key={v}
							type="button"
							onClick={() => setScope(v)}
							className={`px-2.5 py-1 rounded-md text-[12px] transition-colors ${
								scope === v
									? "bg-[var(--color-surface)] text-[var(--color-accent)] shadow-sm font-medium"
									: "text-[var(--color-fg-3)] hover:text-[var(--color-fg)]"
							}`}
						>
							{t(key, lang)}
						</button>
					))}
				</div>
				<Select
					value={statusFilter}
					onChange={(e) =>
						setStatusFilter(e.target.value as "" | VenueTemplateStatus)
					}
				>
					<option value="">{t("tplAllStatuses", lang)}</option>
					{(Object.keys(STATUS_KEY) as VenueTemplateStatus[]).map((s) => (
						<option key={s} value={s}>
							{t(STATUS_KEY[s], lang)}
						</option>
					))}
				</Select>
				<span className="text-[11px] text-[var(--color-fg-3)] tabular">
					{visible.length} {t("tplCount", lang)}
				</span>
				<div className="flex-1" />
				<DropMenu
					trigger={
						<>
							<Plus size={13} /> {t("tplAdd", lang)}
							<ChevronDown size={12} className="opacity-70" />
						</>
					}
					triggerClassName="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] bg-[var(--color-accent)] text-white hover:bg-[var(--color-accent-dim)] transition-colors press-down"
					items={[
						{
							key: "upload",
							icon: <Upload size={14} />,
							label: t("tplUpload", lang),
							hint: t("tplAddUploadHint", lang),
							onSelect: () => setModal({ kind: "upload" }),
						},
						{
							key: "create",
							icon: <FileText size={14} />,
							label: t("tplNew", lang),
							hint: t("tplAddManualHint", lang),
							testId: "tpl-new",
							onSelect: () => setModal({ kind: "create" }),
						},
					]}
				/>
				<DropMenu
					trigger={<MoreHorizontal size={15} />}
					triggerClassName="p-1.5 rounded-lg border border-[var(--color-line)] text-[var(--color-fg-3)] hover:bg-[var(--color-surface-2)] hover:text-[var(--color-fg)] transition-colors"
					items={[
						{
							key: "rebuild",
							icon: <RefreshCw size={14} />,
							label: t("tplRebuild", lang),
							busy: busy === "rebuild",
							onSelect: () => void onRebuild(),
						},
						{
							key: "reindex",
							icon: <RefreshCw size={14} />,
							label: t("tplReindex", lang),
							busy: busy === "reindex",
							onSelect: () => void onReindex(),
						},
					]}
				/>
			</div>

			{/* Notice */}
			{notice && (
				<div
					data-testid="tpl-notice"
					className={`mx-5 mt-2 px-3 py-2 rounded-lg border text-[12px] flex-shrink-0 ${
						notice.ok
							? "border-[var(--color-green)]/30 bg-[var(--color-green-soft)] text-[var(--color-green)]"
							: "border-[var(--color-red)]/30 bg-[var(--color-red-soft)] text-[var(--color-red)]"
					}`}
				>
					{notice.text}
				</div>
			)}

			{/* Match results */}
			{matches !== null && (
				<div className="flex-shrink-0 mx-5 mt-2 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] overflow-hidden">
					<div className="px-3 py-1.5 bg-[var(--color-surface-2)] text-[11px] font-medium text-[var(--color-fg-3)] flex items-center gap-2">
						{t("tplMatchResults", lang)} · {matches.length}
						<span className="font-normal text-[10px] text-[var(--color-fg-4)]">
							{t("tplConfirmedOnly", lang)}
						</span>
						<button
							type="button"
							onClick={() => setMatches(null)}
							aria-label={t("cancel", lang)}
							className="ml-auto p-0.5 rounded hover:bg-[var(--color-line)] text-[var(--color-fg-3)]"
						>
							<X size={12} />
						</button>
					</div>
					{matchErr ? (
						<div className="px-3 py-2 text-[12px] text-[var(--color-red)]">
							{matchErr}
						</div>
					) : matches.length === 0 ? (
						<div className="px-3 py-3 text-[11.5px] text-[var(--color-fg-3)] leading-relaxed">
							{t("tplNoMatch", lang)}
						</div>
					) : (
						<div className="max-h-[180px] overflow-y-auto divide-y divide-[var(--color-line)]/60">
							{matches.map((m) => (
								<button
									key={m.template_id}
									type="button"
									onClick={() => void openMatch(m)}
									className="w-full text-left px-3 py-2 hover:bg-[var(--color-surface-2)] transition-colors flex items-center gap-2"
								>
									<span className="text-[12px] font-medium text-[var(--color-fg)] truncate flex-1">
										{m.venue_name}
									</span>
									<TypeBadge type={m.template_type} />
									<span className="text-[10px] px-1.5 py-0.5 rounded bg-[var(--color-blue-soft)] text-[var(--color-blue)] flex-shrink-0">
										{t(MATCH_TYPE_KEY[m.match_type], lang)}
									</span>
									<span className="text-[10.5px] font-mono text-[var(--color-fg-3)] flex-shrink-0">
										{m.score.toFixed(2)}
									</span>
									{m.warning && (
										<span
											className="text-[10px] text-[var(--color-amber)] truncate max-w-[160px]"
											title={m.warning}
										>
											{m.warning}
										</span>
									)}
								</button>
							))}
						</div>
					)}
				</div>
			)}

			{/* Master–detail body */}
			<div className="flex-1 flex min-h-0 border-t border-[var(--color-line)]">
				<div className="w-[320px] flex-shrink-0 border-r border-[var(--color-line)] overflow-y-auto">
					{err && (
						<div className="m-3 p-3 rounded-lg border border-[var(--color-red)]/30 bg-[var(--color-red-soft)] text-[12px] text-[var(--color-red)]">
							{err}
							<button
								type="button"
								onClick={() => void reload()}
								className="ml-2 underline"
							>
								{t("retryButton", lang)}
							</button>
						</div>
					)}
					{loading ? (
						<div className="p-3 space-y-1.5">
							{[0, 1, 2, 3].map((i) => (
								<div key={i} className="skeleton h-[64px] rounded-lg" />
							))}
						</div>
					) : visible.length === 0 ? (
						<div className="grid place-items-center py-14 px-4">
							<div className="text-center">
								<div className="w-12 h-12 mx-auto mb-3 rounded-2xl bg-[var(--color-surface-2)] border border-[var(--color-line)] grid place-items-center">
									<FileText size={20} className="text-[var(--color-fg-4)]" />
								</div>
								<div className="text-[12px] text-[var(--color-fg-3)] leading-relaxed">
									{t("tplEmpty", lang)}
								</div>
								<div className="mt-3 flex items-center justify-center gap-2">
									<button
										type="button"
										onClick={() => setModal({ kind: "upload" })}
										className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] bg-[var(--color-accent)] text-white hover:bg-[var(--color-accent-dim)] transition-colors press-down"
									>
										<Upload size={13} /> {t("tplUpload", lang)}
									</button>
									<button
										type="button"
										onClick={() => setModal({ kind: "create" })}
										className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] border border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] transition-colors"
									>
										<Plus size={13} /> {t("tplNew", lang)}
									</button>
								</div>
							</div>
						</div>
					) : (
						<div className="p-2 space-y-1">
							{visible.map((it) => (
								<button
									key={it.id}
									type="button"
									data-testid={`tpl-row-${it.id}`}
									onClick={() => setSelectedId(it.id)}
									className={`w-full text-left px-3 py-2.5 rounded-lg border transition-colors ${
										selectedId === it.id
											? "border-[var(--color-accent)] bg-[var(--color-accent-soft)]/40"
											: "border-transparent hover:bg-[var(--color-surface-2)]"
									}`}
								>
									<div className="flex items-center gap-2">
										<span className="text-[12.5px] font-medium text-[var(--color-fg)] truncate flex-1">
											{it.venue_name}
										</span>
										<StatusBadge status={it.status} />
									</div>
									<div className="mt-1 flex items-center gap-1.5 flex-wrap">
										<TypeBadge type={it.template_type} />
										{it.issn && (
											<span className="text-[10px] font-mono text-[var(--color-fg-3)]">
												{it.issn}
											</span>
										)}
										{it.year_edition && (
											<span className="text-[10px] text-[var(--color-fg-3)]">
												{it.year_edition}
											</span>
										)}
										<span className="text-[10px] text-[var(--color-fg-4)]">
											v{it.version} ·{" "}
											{it.workspace_id === null
												? t("tplGlobal", lang)
												: t("tplThisProject", lang)}
										</span>
									</div>
								</button>
							))}
						</div>
					)}
				</div>

				{/* Detail */}
				<div className="flex-1 min-w-0 overflow-y-auto">
					{detailLoading ? (
						<div className="p-5 space-y-2">
							{[0, 1, 2].map((i) => (
								<div key={i} className="skeleton h-[18px] rounded" />
							))}
						</div>
					) : !detail ? (
						<div className="h-full grid place-items-center text-[12px] text-[var(--color-fg-4)]">
							{t("tplSelectHint", lang)}
						</div>
					) : (
						<div className="p-5 space-y-4 anim-fade-up">
							<div className="flex items-start gap-3">
								<div className="min-w-0 flex-1">
									<h2 className="font-display text-[19px] font-medium tracking-wide text-[var(--color-fg)] leading-snug">
										{detail.venue_name}
									</h2>
									<div className="mt-1.5 flex items-center gap-2 flex-wrap">
										<StatusBadge status={detail.status} />
										<TypeBadge type={detail.template_type} />
										<span className="text-[11px] text-[var(--color-fg-3)]">
											{t("tplVersion", lang)} v{detail.version}
										</span>
										{detail.aliases.length > 0 && (
											<span className="text-[11px] text-[var(--color-fg-3)]">
												{detail.aliases.join(" · ")}
											</span>
										)}
									</div>
								</div>
								<div className="flex items-center gap-1.5 flex-shrink-0">
									{detail.status === "draft" && (
										<button
											type="button"
											data-testid="tpl-confirm"
											onClick={() => void onConfirmTpl(detail)}
											disabled={busy !== null}
											title={t("tplConfirmHint", lang)}
											className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-[11.5px] bg-[var(--color-green)] text-white hover:opacity-90 disabled:opacity-50 transition"
										>
											{busy === `confirm-${detail.id}` ? (
												<Loader2 size={12} className="animate-spin" />
											) : (
												<BadgeCheck size={12} />
											)}
											{t("tplConfirm", lang)}
										</button>
									)}
									{detail.status !== "archived" && (
										<button
											type="button"
											onClick={() => void onArchiveTpl(detail)}
											disabled={busy !== null}
											className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-[11.5px] border border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] disabled:opacity-50 transition-colors"
										>
											<Archive size={12} /> {t("tplArchive", lang)}
										</button>
									)}
									<button
										type="button"
										data-testid="tpl-edit"
										onClick={() => void openEdit(detail)}
										title={t("tplEditUnconfirms", lang)}
										className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-[11.5px] border border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] transition-colors"
									>
										<Pencil size={12} /> {t("tplEditTitle", lang)}
									</button>
									<button
										type="button"
										data-testid="tpl-delete"
										onClick={() => setConfirmDelete(detail)}
										className="p-1.5 rounded-lg border border-[var(--color-line)] text-[var(--color-fg-3)] hover:bg-[var(--color-red-soft)] hover:text-[var(--color-red)] transition-colors"
										aria-label={t("tplDeleteConfirm", lang)}
									>
										<Trash2 size={13} />
									</button>
								</div>
							</div>

							{/* Facts strip — only fields that actually have a value;
							    no "—" placeholder cards for profile-only templates. */}
							{(() => {
								const facts = (
									[
										detail.issn && [t("tplIssn", lang), detail.issn],
										detail.publisher && [
											t("tplPublisher", lang),
											detail.publisher,
										],
										detail.year_edition && [
											t("tplYear", lang),
											detail.year_edition,
										],
										detail.versions.length > 1 && [
											t("tplVersions", lang),
											detail.versions.join(", "),
										],
									] as ([string, string] | false | null)[]
								).filter((x): x is [string, string] => Boolean(x));
								if (facts.length === 0) return null;
								return (
									<div className="flex flex-wrap gap-x-5 gap-y-1.5 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-3.5 py-2.5">
										{facts.map(([label, value]) => (
											<span
												key={label}
												className="inline-flex items-baseline gap-1.5 min-w-0"
											>
												<span className="text-[10.5px] text-[var(--color-fg-4)] flex-shrink-0">
													{label}
												</span>
												<span
													className="text-[12px] font-mono text-[var(--color-fg-2)] truncate"
													title={value}
												>
													{value}
												</span>
											</span>
										))}
									</div>
								);
							})()}

							{/* Profile blocks */}
							<div>
								<div className="flex items-center gap-2 mb-2">
									<h3 className="text-[12.5px] font-semibold text-[var(--color-fg)]">
										{t("tplProfile", lang)}
									</h3>
									{detail.profile_path && (
										<a
											href={api.templateFileUrl(detail.id, "profile.md")}
											download
											className="text-[11px] text-[var(--color-accent)] hover:underline"
										>
											{t("tplDownloadProfile", lang)}
										</a>
									)}
								</div>
								{profileEntries.length === 0 ? (
									<div className="flex items-center gap-2 text-[11.5px] text-[var(--color-fg-4)] border border-dashed border-[var(--color-line)] rounded-lg px-4 py-3">
										{t("tplProfileEmpty", lang)}
										<button
											type="button"
											onClick={() => void openEdit(detail)}
											className="text-[var(--color-accent)] hover:underline"
										>
											{t("tplFillProfile", lang)}
										</button>
									</div>
								) : (
									<div className="space-y-2.5">
										{profileEntries.map(([key, value]) => (
											<div
												key={key}
												className="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-3.5 py-2.5"
											>
												<div className="text-[10.5px] font-mono uppercase tracking-wider text-[var(--color-accent)] mb-1">
													{key}
												</div>
												<ProfileValue value={value} />
											</div>
										))}
									</div>
								)}
							</div>

							{/* Source files */}
							<div>
								<h3 className="text-[12.5px] font-semibold text-[var(--color-fg)] mb-2">
									{t("tplFiles", lang)}
								</h3>
								{detail.source_files.length === 0 ? (
									<div className="text-[11.5px] text-[var(--color-fg-4)]">
										{t("tplNoFiles", lang)}
									</div>
								) : (
									<div className="flex flex-wrap gap-1.5">
										{detail.source_files.map((f) => (
											<a
												key={f}
												href={api.templateFileUrl(detail.id, f)}
												download
												className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] text-[11.5px] text-[var(--color-fg-2)] hover:border-[var(--color-accent)] hover:text-[var(--color-accent)] transition-colors"
											>
												<FileText size={12} />
												{f.split("/").pop()}
											</a>
										))}
									</div>
								)}
							</div>
						</div>
					)}
				</div>
			</div>

			{/* Modals */}
			{modal?.kind === "create" && (
				<TemplateFormModal
					title={t("tplCreateTitle", lang)}
					initial={EMPTY_FORM}
					busy={formBusy}
					onClose={() => setModal(null)}
					onSubmit={(f) => void onFormSubmit(f)}
				/>
			)}
			{modal?.kind === "edit" && (
				<TemplateFormModal
					title={t("tplEditTitle", lang)}
					initial={modal.initial}
					busy={formBusy}
					onClose={() => setModal(null)}
					onSubmit={(f) => void onFormSubmit(f)}
				/>
			)}
			{modal?.kind === "upload" && (
				<UploadModal
					busy={formBusy}
					onClose={() => setModal(null)}
					onSubmit={(file, meta) => void onUploadSubmit(file, meta)}
				/>
			)}
			{confirmDelete && (
				<ConfirmDialog
					title={t("tplDeleteConfirm", lang)}
					body={confirmDelete.venue_name}
					confirmLabel={t("delete", lang)}
					cancelLabel={t("cancel", lang)}
					danger
					onConfirm={() => void onDeleteTpl()}
					onCancel={() => setConfirmDelete(null)}
				/>
			)}
		</div>
	);
}
