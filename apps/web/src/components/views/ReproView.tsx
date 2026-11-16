/** ReproView — 复现锁 (ErgalicsStudio P0-2)
 *
 * 把基准专用的 provenance 泛化到全实验台账：锁定一次运行的输入与契约 → 交付
 * (JSON / 单文件 HTML 页内验证器) → 检六类漂移 → 一键复现 (容差比对)。
 * 数据来自后端唯一台账 (scientific_runs) + 复现锁表 (repro_locks)。
 *
 * 诚实边界：复现=同输入重跑+指标容差比对,非位级回放（服务器从不重跑实验,只比对
 * 已记录的重跑运行）；容器 digest 恒为 unknown；版本偏斜仅警告；LLM 指标非确定性,
 * 只锁输入与契约,不计入复现判定。漂移徽章六类 (data/code/params/seed/versions/
 * dependency) × 四态 (changed/missing/added/incompatible)。
 *
 * 视觉：沿用系统暖纸编辑风 — 主题 token、语义状态色、卡片、font-display 标题。
 */
import {
	AlertTriangle,
	CheckCircle2,
	Download,
	FlaskConical,
	Info,
	Loader2,
	Lock,
	RefreshCw,
	ShieldCheck,
	Trash2,
	Upload,
	X,
} from "lucide-react";
import { type ReactNode, useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../../lib/api";
import { type TKey, t } from "../../lib/i18n";
import type {
	LineageRun,
	ReproDriftCategory,
	ReproDriftReport,
	ReproDriftState,
	ReproLockRow,
	ReproMetricComparison,
	ReproReproduceReport,
	ReproSeverity,
} from "../../lib/types";
import { useStore } from "../../store";

const CATEGORY_KEY: Record<ReproDriftCategory, TKey> = {
	data: "reproCategoryData",
	code: "reproCategoryCode",
	params: "reproCategoryParams",
	seed: "reproCategorySeed",
	versions: "reproCategoryVersions",
	dependency: "reproCategoryDependency",
};
const CATEGORIES: ReproDriftCategory[] = [
	"data",
	"code",
	"params",
	"seed",
	"versions",
	"dependency",
];
const STATE_KEY: Record<ReproDriftState, TKey> = {
	changed: "reproStateChanged",
	missing: "reproStateMissing",
	added: "reproStateAdded",
	incompatible: "reproStateIncompatible",
};
const SEVERITY_STYLE: Record<ReproSeverity, string> = {
	error: "bg-[var(--color-red-soft)] text-[var(--color-red)]",
	warning: "bg-[var(--color-amber-soft)] text-[var(--color-amber)]",
	info: "bg-[var(--color-blue)]/15 text-[var(--color-blue)]",
};
const METRIC_STATUS_KEY: Record<ReproMetricComparison["status"], TKey> = {
	match: "reproMetricMatch",
	drift: "reproMetricDrift",
	missing: "reproStateMissing",
	added: "reproStateAdded",
	non_deterministic: "reproMetricNonDet",
};
const METRIC_STATUS_STYLE: Record<ReproMetricComparison["status"], string> = {
	match: "bg-[var(--color-green-soft)] text-[var(--color-green)]",
	drift: "bg-[var(--color-red-soft)] text-[var(--color-red)]",
	missing: "bg-[var(--color-red-soft)] text-[var(--color-red)]",
	added: "bg-[var(--color-surface-3)] text-[var(--color-fg-3)]",
	non_deterministic: "bg-[var(--color-blue)]/15 text-[var(--color-blue)]",
};

const inputCls =
	"w-full px-2.5 py-1.5 rounded-lg border border-[var(--color-line-strong)] bg-[var(--color-bg)] text-[12px] text-[var(--color-fg)] placeholder:text-[var(--color-fg-4)] outline-none focus:border-[var(--color-accent)] transition-colors";
const btnCls =
	"inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] border border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] transition-colors disabled:opacity-50 disabled:pointer-events-none";

function fmtVal(v: unknown): string {
	if (v === null || v === undefined) return "—";
	if (typeof v === "object") return JSON.stringify(v);
	return String(v);
}
function shortSha(sha: string): string {
	return sha === "unknown" ? "unknown" : sha.replace(/^sha256:/, "").slice(0, 12);
}
function fmtErr(v: number | null | undefined): string {
	return v == null ? "—" : v.toExponential(2);
}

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
					<span>{opt.label}</span>
				</button>
			))}
		</div>
	);
}

function KV({ k, children }: { k: string; children: ReactNode }) {
	return (
		<div className="flex items-start gap-2 py-1 border-b border-[var(--color-line)]/60 last:border-0">
			<span className="w-[104px] flex-shrink-0 text-[11px] text-[var(--color-fg-3)] pt-0.5">
				{k}
			</span>
			<span className="flex-1 min-w-0 text-[12px] text-[var(--color-fg)] break-all font-mono">
				{children}
			</span>
		</div>
	);
}

function SeverityBadge({ severity }: { severity: ReproSeverity }) {
	const lang = useStore((s) => s.lang);
	const key: TKey =
		severity === "error"
			? "reproSeverityError"
			: severity === "warning"
				? "reproSeverityWarning"
				: "reproSeverityInfo";
	return (
		<span
			className={`px-1.5 py-0.5 rounded-full text-[10px] font-medium ${SEVERITY_STYLE[severity]}`}
		>
			{t(key, lang)}
		</span>
	);
}

/** Six-category drift summary: each category card lists its found states. */
function DriftBadges({ report }: { report: ReproDriftReport }) {
	const lang = useStore((s) => s.lang);
	return (
		<div className="grid grid-cols-2 sm:grid-cols-3 gap-1.5">
			{CATEGORIES.map((cat) => {
				const states = [...new Set(report.by_category[cat] ?? [])];
				return (
					<div
						key={cat}
						className="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] px-2.5 py-2"
					>
						<div className="text-[11px] font-medium text-[var(--color-fg-2)] mb-1">
							{t(CATEGORY_KEY[cat], lang)}
						</div>
						{states.length === 0 ? (
							<span className="text-[10.5px] text-[var(--color-green)]">
								{t("reproNoDrift", lang)}
							</span>
						) : (
							<div className="flex flex-wrap gap-1">
								{states.map((s) => (
									<span
										key={s}
										className="px-1.5 py-0.5 rounded bg-[var(--color-surface-3)] text-[10px] text-[var(--color-fg-2)]"
									>
										{t(STATE_KEY[s as ReproDriftState], lang)}
									</span>
								))}
							</div>
						)}
					</div>
				);
			})}
		</div>
	);
}

function DriftTable({ report }: { report: ReproDriftReport }) {
	const lang = useStore((s) => s.lang);
	if (report.findings.length === 0)
		return (
			<p className="text-[12px] text-[var(--color-green)] inline-flex items-center gap-1.5">
				<CheckCircle2 size={13} /> {t("reproNoDrift", lang)}
			</p>
		);
	return (
		<div className="overflow-auto rounded-lg border border-[var(--color-line)]">
			<table className="w-full text-[11.5px]">
				<thead className="bg-[var(--color-surface-2)] text-[var(--color-fg-3)]">
					<tr>
						<th className="text-left px-2 py-1.5 font-medium">{t("reproDriftSeverity", lang)}</th>
						<th className="text-left px-2 py-1.5 font-medium">{t("reproDriftCategory", lang)}</th>
						<th className="text-left px-2 py-1.5 font-medium">{t("reproDriftState", lang)}</th>
						<th className="text-left px-2 py-1.5 font-medium">{t("reproDriftKey", lang)}</th>
						<th className="text-left px-2 py-1.5 font-medium">{t("reproLockedValue", lang)}</th>
						<th className="text-left px-2 py-1.5 font-medium">{t("reproDriftCurrent", lang)}</th>
					</tr>
				</thead>
				<tbody>
					{report.findings.map((f, i) => (
						<tr key={`${f.category}-${f.key}-${i}`} className="border-t border-[var(--color-line)]/60">
							<td className="px-2 py-1.5">
								<SeverityBadge severity={f.severity} />
							</td>
							<td className="px-2 py-1.5 text-[var(--color-fg-2)]">
								{t(CATEGORY_KEY[f.category], lang)}
							</td>
							<td className="px-2 py-1.5 text-[var(--color-fg-2)]">
								{t(STATE_KEY[f.state], lang)}
							</td>
							<td className="px-2 py-1.5 font-mono text-[var(--color-fg)]">{f.key}</td>
							<td className="px-2 py-1.5 font-mono text-[var(--color-fg-3)] break-all">
								{fmtVal(f.locked)}
							</td>
							<td className="px-2 py-1.5 font-mono text-[var(--color-fg-3)] break-all">
								{fmtVal(f.current)}
							</td>
						</tr>
					))}
				</tbody>
			</table>
		</div>
	);
}

function MetricTable({ report }: { report: ReproReproduceReport["metrics"] }) {
	const lang = useStore((s) => s.lang);
	return (
		<div className="overflow-auto rounded-lg border border-[var(--color-line)]">
			<table className="w-full text-[11.5px]">
				<thead className="bg-[var(--color-surface-2)] text-[var(--color-fg-3)]">
					<tr>
						<th className="text-left px-2 py-1.5 font-medium">{t("reproMetricKey", lang)}</th>
						<th className="text-left px-2 py-1.5 font-medium">{t("reproLockedValue", lang)}</th>
						<th className="text-left px-2 py-1.5 font-medium">{t("reproFreshValue", lang)}</th>
						<th className="text-left px-2 py-1.5 font-medium">{t("reproRelError", lang)}</th>
						<th className="text-left px-2 py-1.5 font-medium">{t("reproVerdict", lang)}</th>
					</tr>
				</thead>
				<tbody>
					{report.comparisons.map((c) => (
						<tr key={c.key} className="border-t border-[var(--color-line)]/60">
							<td className="px-2 py-1.5 font-mono text-[var(--color-fg)]">{c.key}</td>
							<td className="px-2 py-1.5 font-mono text-[var(--color-fg-3)] break-all">
								{fmtVal(c.locked)}
							</td>
							<td className="px-2 py-1.5 font-mono text-[var(--color-fg-3)] break-all">
								{fmtVal(c.fresh)}
							</td>
							<td className="px-2 py-1.5 font-mono text-[var(--color-fg-3)] tabular">
								{fmtErr(c.rel_error)}
							</td>
							<td className="px-2 py-1.5">
								<span
									className={`px-1.5 py-0.5 rounded-full text-[10px] font-medium ${METRIC_STATUS_STYLE[c.status]}`}
								>
									{t(METRIC_STATUS_KEY[c.status], lang)}
								</span>
							</td>
						</tr>
					))}
				</tbody>
			</table>
		</div>
	);
}

export function ReproView() {
	const lang = useStore((s) => s.lang);
	const activeWorkspaceId = useStore((s) => s.activeWorkspaceId);
	const workspaces = useStore((s) => s.workspaces);

	const [locks, setLocks] = useState<ReproLockRow[]>([]);
	const [runs, setRuns] = useState<LineageRun[]>([]);
	const [loading, setLoading] = useState(true);
	const [err, setErr] = useState<string | null>(null);
	const [selectedRunId, setSelectedRunId] = useState<string | null>(null);

	// lock-a-run form
	const [newRunId, setNewRunId] = useState("");
	const [tolMode, setTolMode] = useState<"cpu" | "gpu">("cpu");
	const [llmText, setLlmText] = useState("");
	const [locking, setLocking] = useState(false);

	// verify / reproduce
	const [currentRunId, setCurrentRunId] = useState("");
	const [freshRunId, setFreshRunId] = useState("");
	const [drift, setDrift] = useState<ReproDriftReport | null>(null);
	const [repro, setRepro] = useState<ReproReproduceReport | null>(null);
	const [verifying, setVerifying] = useState(false);
	const [reproducing, setReproducing] = useState(false);

	// import
	const [importText, setImportText] = useState("");
	const [importErr, setImportErr] = useState<string | null>(null);
	const [importing, setImporting] = useState(false);

	const wsId = activeWorkspaceId;
	const wsName = workspaces.find((w) => w.id === activeWorkspaceId)?.name;

	const reload = useCallback(async () => {
		setLoading(true);
		setErr(null);
		try {
			const [l, r] = await Promise.all([
				api.listReproLocks({ workspaceId: wsId }),
				api.listLineageRuns({ workspaceId: wsId }),
			]);
			setLocks(l.locks);
			setRuns(r.runs);
		} catch (e) {
			setErr(String(e instanceof Error ? e.message : e));
		} finally {
			setLoading(false);
		}
	}, [wsId]);

	useEffect(() => {
		void reload();
	}, [reload]);

	const selectedLock = useMemo(
		() => locks.find((l) => l.run_id === selectedRunId) ?? null,
		[locks, selectedRunId],
	);

	const selectLock = (runId: string) => {
		setSelectedRunId(runId);
		setCurrentRunId(runId);
		setFreshRunId("");
		setDrift(null);
		setRepro(null);
	};

	const doLock = async () => {
		if (!newRunId) return;
		setLocking(true);
		setErr(null);
		try {
			const llm = llmText
				.split(",")
				.map((s) => s.trim())
				.filter(Boolean);
			const out = await api.createReproLock({
				run_id: newRunId,
				workspace_id: wsId,
				tolerance_mode: tolMode,
				llm_metrics: llm,
			});
			await reload();
			selectLock(out.lock.run_id);
			setNewRunId("");
			setLlmText("");
		} catch (e) {
			setErr(String(e instanceof Error ? e.message : e));
		} finally {
			setLocking(false);
		}
	};

	const doVerify = async () => {
		if (!selectedLock) return;
		setVerifying(true);
		try {
			const r = await api.verifyReproLock({
				run_id: selectedLock.run_id,
				workspace_id: wsId,
				current_run_id: currentRunId || selectedLock.run_id,
			});
			setDrift(r);
		} catch (e) {
			setErr(String(e instanceof Error ? e.message : e));
		} finally {
			setVerifying(false);
		}
	};

	const doReproduce = async () => {
		if (!selectedLock || !freshRunId) return;
		setReproducing(true);
		try {
			const r = await api.reproduceReproLock({
				run_id: selectedLock.run_id,
				workspace_id: wsId,
				fresh_run_id: freshRunId,
			});
			setRepro(r);
		} catch (e) {
			setErr(String(e instanceof Error ? e.message : e));
		} finally {
			setReproducing(false);
		}
	};

	const doImport = async () => {
		setImportErr(null);
		let parsed: unknown;
		try {
			parsed = JSON.parse(importText);
		} catch {
			setImportErr(t("reproImportInvalid", lang));
			return;
		}
		setImporting(true);
		try {
			const out = await api.importReproLock(parsed, { workspaceId: wsId });
			await reload();
			selectLock(out.lock.run_id);
			setImportText("");
		} catch (e) {
			setImportErr(String(e instanceof Error ? e.message : e));
		} finally {
			setImporting(false);
		}
	};

	const doDelete = async () => {
		if (!selectedLock) return;
		if (!window.confirm(t("reproDeleteConfirm", lang))) return;
		try {
			await api.deleteReproLock(selectedLock.run_id, { workspaceId: wsId });
			setSelectedRunId(null);
			setDrift(null);
			setRepro(null);
			await reload();
		} catch (e) {
			setErr(String(e instanceof Error ? e.message : e));
		}
	};

	const runOptions = runs.map((r) => ({
		value: r.run_id,
		label: `${r.label} · ${r.run_id}`,
	}));

	return (
		<main className="flex-1 flex flex-col min-w-0 bg-[var(--color-bg)]">
			{/* Header */}
			<div className="flex-shrink-0 border-b border-[var(--color-line)] bg-[var(--color-surface)]">
				<div className="flex items-center gap-2.5 px-5 pt-3.5 pb-2.5">
					<Lock size={17} className="text-[var(--color-accent)]" />
					<h1 className="font-display text-[17px] font-medium tracking-wide text-[var(--color-fg)]">
						{t("repro", lang)}
					</h1>
					<span className="text-[11px] text-[var(--color-fg-3)] bg-[var(--color-surface-2)] rounded-full px-2 py-0.5 tabular">
						{locks.length} {t("reproLockCountSuffix", lang)}
					</span>
					<div className="flex-1" />
					<button
						type="button"
						onClick={() => void reload()}
						aria-label={t("refresh", lang)}
						className="p-2 rounded-lg border border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] hover:text-[var(--color-fg)] transition-colors"
					>
						<RefreshCw size={14} />
					</button>
					<span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border border-[var(--color-line)] bg-[var(--color-surface-2)] text-[12px] text-[var(--color-fg-2)] max-w-[220px]">
						<span className="truncate">
							{wsName ?? t("lineageNoWorkspaceShort", lang)}
						</span>
					</span>
				</div>
			</div>

			{/* Honest boundary banner */}
			<div className="flex-shrink-0 flex items-start gap-2 px-5 py-2 border-b border-[var(--color-line)] bg-[var(--color-amber-soft)]/40 text-[11.5px] text-[var(--color-amber)]">
				<Info size={13} className="mt-0.5 flex-shrink-0" />
				<span>{t("reproHonestLabel", lang)}</span>
			</div>

			{/* Body */}
			<div className="flex-1 flex min-h-0">
				{/* Left: lock-a-run + lock list + import */}
				<div className="w-[320px] flex-shrink-0 border-r border-[var(--color-line)] overflow-auto bg-[var(--color-surface)]/40">
					{err && (
						<div className="m-3 p-2.5 rounded-lg border border-[var(--color-red)]/30 bg-[var(--color-red-soft)] text-[11.5px] text-[var(--color-red)]">
							{err}
						</div>
					)}
					{/* Lock a run */}
					<div className="p-3 border-b border-[var(--color-line)]">
						<div className="text-[12px] font-medium text-[var(--color-fg-2)] mb-2 inline-flex items-center gap-1.5">
							<FlaskConical size={13} /> {t("reproLockRun", lang)}
						</div>
						{runs.length === 0 ? (
							<p className="text-[11.5px] text-[var(--color-fg-3)]">
								{wsId ? t("reproNoRuns", lang) : t("reproNoWorkspace", lang)}
							</p>
						) : (
							<div className="space-y-2">
								<select
									value={newRunId}
									onChange={(e) => setNewRunId(e.target.value)}
									className={inputCls}
									aria-label={t("reproSelectRun", lang)}
								>
									<option value="">{t("reproSelectRun", lang)}</option>
									{runOptions.map((o) => (
										<option key={o.value} value={o.value}>
											{o.label}
										</option>
									))}
								</select>
								<Segmented
									value={tolMode}
									onChange={(v) => setTolMode(v as "cpu" | "gpu")}
									options={[
										{ value: "cpu", label: "CPU 1e-9" },
										{ value: "gpu", label: "GPU 1e-6" },
									]}
								/>
								<input
									value={llmText}
									onChange={(e) => setLlmText(e.target.value)}
									placeholder={t("reproLlmMetrics", lang)}
									className={inputCls}
								/>
								<button
									type="button"
									onClick={() => void doLock()}
									disabled={!newRunId || locking}
									className={`${btnCls} w-full justify-center !text-[var(--color-accent)] !border-[var(--color-accent)]/40`}
								>
									{locking ? <Loader2 size={13} className="animate-spin" /> : <Lock size={13} />}
									{t("reproLock", lang)}
								</button>
							</div>
						)}
					</div>

					{/* Lock list */}
					<div className="p-3">
						<div className="text-[12px] font-medium text-[var(--color-fg-2)] mb-2">
							{t("repro", lang)} · {locks.length}
						</div>
						{loading ? (
							<div className="space-y-1.5">
								{[0, 1, 2].map((i) => (
									<div key={i} className="skeleton h-[64px] rounded-lg" />
								))}
							</div>
						) : locks.length === 0 ? (
							<p className="text-[11.5px] text-[var(--color-fg-3)] py-4 text-center">
								{wsId ? t("reproEmpty", lang) : t("reproNoWorkspace", lang)}
							</p>
						) : (
							<ul className="space-y-1.5">
								{locks.map((l) => (
									<li key={l.run_id}>
										<button
											type="button"
											onClick={() => selectLock(l.run_id)}
											className={`w-full text-left rounded-lg border px-2.5 py-2 transition-colors ${
												selectedRunId === l.run_id
													? "border-[var(--color-accent)]/50 bg-[var(--color-accent-soft)]"
													: "border-[var(--color-line)] bg-[var(--color-surface)] hover:bg-[var(--color-surface-2)]"
											}`}
										>
											<div className="text-[12.5px] font-medium text-[var(--color-fg)] truncate">
												{l.label}
											</div>
											<div className="flex items-center gap-1.5 mt-0.5 text-[10.5px] text-[var(--color-fg-3)]">
												<span className="font-mono truncate">{l.run_id}</span>
												<span className="flex-shrink-0">·</span>
												<span className="font-mono flex-shrink-0">
													{shortSha(l.lock_hash)}
												</span>
											</div>
										</button>
									</li>
								))}
							</ul>
						)}
					</div>

					{/* Import */}
					<div className="p-3 border-t border-[var(--color-line)]">
						<div className="text-[12px] font-medium text-[var(--color-fg-2)] mb-2 inline-flex items-center gap-1.5">
							<Upload size={13} /> {t("reproImport", lang)}
						</div>
						<textarea
							value={importText}
							onChange={(e) => setImportText(e.target.value)}
							placeholder={t("reproImportPlaceholder", lang)}
							className={`${inputCls} min-h-[72px] font-mono resize-y`}
						/>
						{importErr && (
							<p className="text-[11px] text-[var(--color-red)] mt-1">{importErr}</p>
						)}
						<button
							type="button"
							onClick={() => void doImport()}
							disabled={!importText.trim() || importing}
							className={`${btnCls} w-full justify-center mt-2`}
						>
							{importing ? <Loader2 size={13} className="animate-spin" /> : <Upload size={13} />}
							{t("reproImport", lang)}
						</button>
					</div>
				</div>

				{/* Right: selected lock detail */}
				<div className="flex-1 overflow-auto min-w-0">
					{!selectedLock ? (
						<div className="grid place-items-center py-20 anim-fade-up">
							<div className="text-center max-w-[340px]">
								<div className="w-14 h-14 mx-auto mb-3 rounded-2xl bg-[var(--color-surface-2)] border border-[var(--color-line)] grid place-items-center">
									<ShieldCheck size={24} className="text-[var(--color-fg-4)]" />
								</div>
								<p className="text-[13px] text-[var(--color-fg-3)]">
									{t("reproSelectLock", lang)}
								</p>
							</div>
						</div>
					) : (
						<div key={selectedLock.run_id} className="p-5 space-y-5 anim-fade-up max-w-[820px]">
							{/* Summary */}
							<section>
								<div className="flex items-center gap-2 mb-2">
									<h2 className="font-display text-[15px] font-medium text-[var(--color-fg)]">
										{selectedLock.label}
									</h2>
									<span className="px-1.5 py-0.5 rounded bg-[var(--color-surface-3)] text-[10px] text-[var(--color-fg-2)]">
										{selectedLock.source}
									</span>
									<div className="flex-1" />
									<button
										type="button"
										onClick={() => api.exportReproLock(selectedLock.run_id, "json", { workspaceId: wsId })}
										className={btnCls}
									>
										<Download size={13} /> JSON
									</button>
									<button
										type="button"
										onClick={() => api.exportReproLock(selectedLock.run_id, "html", { workspaceId: wsId })}
										className={btnCls}
									>
										<Download size={13} /> {t("reproExportHtml", lang)}
									</button>
									<button
										type="button"
										onClick={() => void doDelete()}
										aria-label={t("reproDeleteConfirm", lang)}
										className="p-1.5 rounded-lg border border-[var(--color-line)] text-[var(--color-fg-3)] hover:text-[var(--color-red)] hover:bg-[var(--color-red-soft)] transition-colors"
									>
										<Trash2 size={14} />
									</button>
								</div>
								<div className="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-3 py-2">
									<KV k={t("reproLockHash", lang)}>{selectedLock.lock_hash}</KV>
									<KV k={t("lineageRun", lang)}>
										<span className="font-mono">{selectedLock.run_id}</span>
									</KV>
									<KV k={t("reproToleranceMode", lang)}>
										{selectedLock.lock.tolerance_mode === "gpu" ? "GPU 1e-6" : "CPU 1e-9"}
									</KV>
									<KV k={t("reproLockedAt", lang)}>{selectedLock.created_at || "—"}</KV>
									<KV k="container">
										<span className="inline-flex items-center gap-1 text-[var(--color-amber)]">
											<AlertTriangle size={11} /> {t("reproContainerUnknown", lang)}
										</span>
									</KV>
								</div>
							</section>

							{/* Six anchors */}
							<section>
								<h3 className="text-[12.5px] font-medium text-[var(--color-fg-2)] mb-2">
									{t("reproAnchors", lang)}
								</h3>
								<div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
									{CATEGORIES.map((cat) => {
										const val =
											cat === "seed"
												? selectedLock.lock.seed
												: selectedLock.lock[cat];
										return (
											<div
												key={cat}
												className="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-2.5 py-2"
											>
												<div className="text-[11px] font-medium text-[var(--color-fg-3)] mb-1">
													{t(CATEGORY_KEY[cat], lang)}
												</div>
												<pre className="text-[10.5px] font-mono text-[var(--color-fg-2)] whitespace-pre-wrap break-all max-h-[120px] overflow-auto">
													{cat === "seed" ? fmtVal(val) : JSON.stringify(val, null, 1)}
												</pre>
											</div>
										);
									})}
								</div>
							</section>

							{/* Verify drift */}
							<section>
								<div className="flex items-center gap-2 mb-2 flex-wrap">
									<h3 className="text-[12.5px] font-medium text-[var(--color-fg-2)]">
										{t("reproVerify", lang)}
									</h3>
									<select
										value={currentRunId}
										onChange={(e) => setCurrentRunId(e.target.value)}
										className={`${inputCls} !w-auto max-w-[240px]`}
										aria-label={t("reproCurrentRun", lang)}
									>
										{runOptions.map((o) => (
											<option key={o.value} value={o.value}>
												{o.label}
											</option>
										))}
									</select>
									<button
										type="button"
										onClick={() => void doVerify()}
										disabled={verifying}
										className={btnCls}
									>
										{verifying ? <Loader2 size={13} className="animate-spin" /> : <ShieldCheck size={13} />}
										{t("reproVerify", lang)}
									</button>
									<span className="text-[10.5px] text-[var(--color-fg-4)]">
										{t("reproVersionSkewWarn", lang)}
									</span>
								</div>
								{drift && (
									<div className="space-y-2">
										<div className="flex items-center gap-2 flex-wrap">
											<span
												className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[12px] font-medium ${
													drift.clean
														? "bg-[var(--color-green-soft)] text-[var(--color-green)]"
														: "bg-[var(--color-red-soft)] text-[var(--color-red)]"
												}`}
											>
												{drift.clean ? <CheckCircle2 size={13} /> : <AlertTriangle size={13} />}
												{drift.clean ? t("reproClean", lang) : t("reproBlocked", lang)}
											</span>
											<span className="text-[11px] text-[var(--color-fg-3)] tabular">
												error {drift.error_count} · warning {drift.warning_count} · info {drift.info_count}
											</span>
										</div>
										<DriftBadges report={drift} />
										<DriftTable report={drift} />
									</div>
								)}
							</section>

							{/* Reproduce */}
							<section>
								<div className="flex items-center gap-2 mb-2 flex-wrap">
									<h3 className="text-[12.5px] font-medium text-[var(--color-fg-2)]">
										{t("reproReproduce", lang)}
									</h3>
									<select
										value={freshRunId}
										onChange={(e) => setFreshRunId(e.target.value)}
										className={`${inputCls} !w-auto max-w-[240px]`}
										aria-label={t("reproFreshRun", lang)}
									>
										<option value="">{t("reproFreshRun", lang)}</option>
										{runOptions.map((o) => (
											<option key={o.value} value={o.value}>
												{o.label}
											</option>
										))}
									</select>
									<button
										type="button"
										onClick={() => void doReproduce()}
										disabled={!freshRunId || reproducing}
										className={btnCls}
									>
										{reproducing ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />}
										{t("reproReproduce", lang)}
									</button>
								</div>
								{repro && (
									<div className="space-y-2">
										<div className="flex items-center gap-2 flex-wrap">
											<span
												className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[12px] font-medium ${
													repro.reproduced
														? "bg-[var(--color-green-soft)] text-[var(--color-green)]"
														: "bg-[var(--color-red-soft)] text-[var(--color-red)]"
												}`}
											>
												{repro.reproduced ? <CheckCircle2 size={13} /> : <X size={13} />}
												{repro.reproduced ? t("reproReproduced", lang) : t("reproNotReproduced", lang)}
											</span>
											<span className="text-[11px] text-[var(--color-fg-3)] tabular">
												{t("reproDeterministic", lang)} {repro.metrics.deterministic_matched}/{repro.metrics.deterministic_total}
											</span>
											{repro.metrics.llm_count > 0 && (
												<span className="text-[10.5px] text-[var(--color-blue)]">
													{t("reproLlmExcluded", lang)} ({repro.metrics.llm_count})
												</span>
											)}
										</div>
										<MetricTable report={repro.metrics} />
										{!repro.drift.clean && <DriftTable report={repro.drift} />}
									</div>
								)}
							</section>
						</div>
					)}
				</div>
			</div>
		</main>
	);
}