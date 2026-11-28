/** ResearchConfigPanel — 科研深配置产品面。
 *
 * 证据矩阵 / 引文核验 / 外部检索三组后端 GET/PUT(/test) 端点此前无前端入口。
 * 密钥只写不读：服务端只回 has_* 布尔，输入框留空 = 保持已存值。
 */
import {
	BookMarked,
	Check,
	FlaskConical,
	Globe,
	Loader2,
	Quote,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api } from "../../lib/api";
import { t } from "../../lib/i18n";
import type {
	CitationConfigView,
	EvidenceConfigView,
	ExternalSearchServer,
} from "../../lib/types";
import { useStore } from "../../store";

const fieldCls =
	"w-full px-2.5 py-1.5 rounded-lg border border-[var(--color-line-strong)] bg-[var(--color-bg)] text-[12px] text-[var(--color-fg)] placeholder:text-[var(--color-fg-4)] outline-none focus:border-[var(--color-accent)] transition-colors";
const labelCls = "text-[11px] font-medium text-[var(--color-fg-3)]";

function errText(e: unknown): string {
	return e instanceof Error ? e.message : String(e);
}

function SectionCard({
	icon,
	title,
	hint,
	children,
}: {
	icon: React.ReactNode;
	title: string;
	hint: string;
	children: React.ReactNode;
}) {
	return (
		<div className="rounded-xl border border-[var(--color-line)] bg-[var(--color-surface)] p-4 space-y-3">
			<div className="flex items-start gap-2">
				<span className="mt-0.5 text-[var(--color-accent)]">{icon}</span>
				<div className="min-w-0">
					<h3 className="text-[13px] font-semibold text-[var(--color-fg)]">
						{title}
					</h3>
					<p className="text-[11px] text-[var(--color-fg-3)] leading-relaxed mt-0.5">
						{hint}
					</p>
				</div>
			</div>
			{children}
		</div>
	);
}

function SavedChip({ show }: { show: boolean }) {
	const lang = useStore((s) => s.lang);
	if (!show) return null;
	return (
		<span className="inline-flex items-center gap-1 text-[11px] text-[var(--color-green)] anim-fade-up">
			<Check size={12} /> {t("rcSaved", lang)}
		</span>
	);
}

function EvidenceSection() {
	const lang = useStore((s) => s.lang);
	const [cfg, setCfg] = useState<EvidenceConfigView | null>(null);
	const [err, setErr] = useState<string | null>(null);
	const [baseUrl, setBaseUrl] = useState("");
	const [model, setModel] = useState("");
	const [key, setKey] = useState("");
	const [maxChunks, setMaxChunks] = useState(8);
	const [busy, setBusy] = useState<"save" | "test" | null>(null);
	const [saved, setSaved] = useState(false);
	const [testMsg, setTestMsg] = useState<{ ok: boolean; text: string } | null>(
		null,
	);

	const load = useCallback(async () => {
		setErr(null);
		try {
			const c = await api.getEvidenceConfig();
			setCfg(c);
			setBaseUrl(c.api_base_url);
			setModel(c.api_model);
			setMaxChunks(c.max_chunks);
		} catch (e) {
			setErr(errText(e));
		}
	}, []);
	useEffect(() => {
		void load();
	}, [load]);

	const body = () => ({
		api_base_url: baseUrl.trim(),
		api_model: model.trim(),
		...(key ? { api_key: key } : {}),
		max_chunks: maxChunks,
	});

	const onSave = async () => {
		setBusy("save");
		setTestMsg(null);
		try {
			const c = await api.updateEvidenceConfig(body());
			setCfg(c);
			setKey("");
			setSaved(true);
			window.setTimeout(() => setSaved(false), 2500);
		} catch (e) {
			setTestMsg({ ok: false, text: errText(e) });
		} finally {
			setBusy(null);
		}
	};

	const onTest = async () => {
		setBusy("test");
		setTestMsg(null);
		try {
			const r = await api.testEvidenceConfig(body());
			setTestMsg({ ok: true, text: `${t("rcTestOk", lang)} · ${r.model}` });
		} catch (e) {
			setTestMsg({ ok: false, text: errText(e) });
		} finally {
			setBusy(null);
		}
	};

	if (err) {
		return (
			<SectionCard
				icon={<FlaskConical size={15} />}
				title={t("rcEvidence", lang)}
				hint={t("rcEvidenceHint", lang)}
			>
				<div className="px-3 py-2 rounded bg-[var(--color-red-soft)] text-[11.5px] text-[var(--color-red)] border border-[var(--color-red)]/30 flex items-center gap-2">
					<span className="flex-1">{err}</span>
					<button
						type="button"
						onClick={() => void load()}
						className="underline"
					>
						{t("retryButton", lang)}
					</button>
				</div>
			</SectionCard>
		);
	}
	if (!cfg) {
		return (
			<SectionCard
				icon={<FlaskConical size={15} />}
				title={t("rcEvidence", lang)}
				hint={t("rcEvidenceHint", lang)}
			>
				<div className="skeleton h-[80px] rounded-lg" />
			</SectionCard>
		);
	}

	return (
		<SectionCard
			icon={<FlaskConical size={15} />}
			title={t("rcEvidence", lang)}
			hint={t("rcEvidenceHint", lang)}
		>
			<div className="flex items-center gap-2">
				<span
					className="px-1.5 py-0.5 rounded text-[10px] font-medium"
					style={{
						color: cfg.enabled ? "var(--color-green)" : "var(--color-fg-3)",
						background: cfg.enabled
							? "var(--color-green-soft)"
							: "var(--color-surface-2)",
					}}
				>
					{cfg.enabled ? t("rcEnabledState", lang) : t("rcDisabledState", lang)}
				</span>
				<SavedChip show={saved} />
			</div>
			<div className="grid grid-cols-1 md:grid-cols-2 gap-3">
				<div className="space-y-1">
					<span className={labelCls}>{t("rcApiBaseUrl", lang)}</span>
					<input
						data-testid="rc-evidence-url"
						value={baseUrl}
						onChange={(e) => setBaseUrl(e.target.value)}
						className={fieldCls}
						placeholder="https://api.openai.com/v1"
					/>
				</div>
				<div className="space-y-1">
					<span className={labelCls}>{t("rcApiModel", lang)}</span>
					<input
						value={model}
						onChange={(e) => setModel(e.target.value)}
						className={fieldCls}
						placeholder="gpt-4o-mini"
					/>
				</div>
				<div className="space-y-1">
					<span className={labelCls}>
						{t("rcApiKey", lang)} ·{" "}
						{cfg.has_api_key
							? t("rcApiKeyStored", lang)
							: t("rcApiKeyMissing", lang)}
					</span>
					<input
						type="password"
						value={key}
						onChange={(e) => setKey(e.target.value)}
						className={fieldCls}
						placeholder="sk-…"
						autoComplete="off"
					/>
				</div>
				<div className="space-y-1">
					<span className={labelCls}>{t("rcMaxChunks", lang)}</span>
					<input
						type="number"
						min={1}
						max={20}
						value={maxChunks}
						onChange={(e) =>
							setMaxChunks(
								Math.max(1, Math.min(20, Number(e.target.value) || 1)),
							)
						}
						className={fieldCls}
					/>
				</div>
			</div>
			<div className="flex items-center gap-2">
				<button
					type="button"
					data-testid="rc-evidence-save"
					onClick={() => void onSave()}
					disabled={busy !== null}
					className="btn-primary inline-flex items-center gap-1.5 disabled:opacity-50"
				>
					{busy === "save" && <Loader2 size={13} className="animate-spin" />}
					{t("rcSave", lang)}
				</button>
				<button
					type="button"
					data-testid="rc-evidence-test"
					onClick={() => void onTest()}
					disabled={busy !== null || !cfg.enabled}
					className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] border border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] disabled:opacity-50 transition-colors"
				>
					{busy === "test" && <Loader2 size={13} className="animate-spin" />}
					{t("rcTest", lang)}
				</button>
				{testMsg && (
					<span
						className="text-[11px]"
						style={{
							color: testMsg.ok ? "var(--color-green)" : "var(--color-red)",
						}}
					>
						{testMsg.text}
					</span>
				)}
			</div>
		</SectionCard>
	);
}

function CitationSection() {
	const lang = useStore((s) => s.lang);
	const [cfg, setCfg] = useState<CitationConfigView | null>(null);
	const [err, setErr] = useState<string | null>(null);
	const [s2Key, setS2Key] = useState("");
	const [mailto, setMailto] = useState("");
	const [busy, setBusy] = useState(false);
	const [saved, setSaved] = useState(false);
	const [msg, setMsg] = useState<string | null>(null);

	const load = useCallback(async () => {
		setErr(null);
		try {
			const c = await api.getCitationConfig();
			setCfg(c);
			setMailto(c.crossref_mailto);
		} catch (e) {
			setErr(errText(e));
		}
	}, []);
	useEffect(() => {
		void load();
	}, [load]);

	const onSave = async () => {
		setBusy(true);
		setMsg(null);
		try {
			const c = await api.updateCitationConfig({
				...(s2Key ? { s2_api_key: s2Key } : {}),
				crossref_mailto: mailto.trim(),
			});
			setCfg(c);
			setS2Key("");
			setSaved(true);
			window.setTimeout(() => setSaved(false), 2500);
		} catch (e) {
			setMsg(errText(e));
		} finally {
			setBusy(false);
		}
	};

	return (
		<SectionCard
			icon={<Quote size={15} />}
			title={t("rcCitations", lang)}
			hint={t("rcCitationsHint", lang)}
		>
			{err ? (
				<div className="px-3 py-2 rounded bg-[var(--color-red-soft)] text-[11.5px] text-[var(--color-red)] border border-[var(--color-red)]/30 flex items-center gap-2">
					<span className="flex-1">{err}</span>
					<button
						type="button"
						onClick={() => void load()}
						className="underline"
					>
						{t("retryButton", lang)}
					</button>
				</div>
			) : !cfg ? (
				<div className="skeleton h-[60px] rounded-lg" />
			) : (
				<>
					<div className="grid grid-cols-1 md:grid-cols-2 gap-3">
						<div className="space-y-1">
							<span className={labelCls}>
								{t("rcS2Key", lang)} ·{" "}
								{cfg.has_s2_api_key
									? t("rcApiKeyStored", lang)
									: t("rcApiKeyMissing", lang)}
							</span>
							<input
								type="password"
								value={s2Key}
								onChange={(e) => setS2Key(e.target.value)}
								className={fieldCls}
								autoComplete="off"
							/>
						</div>
						<div className="space-y-1">
							<span className={labelCls}>{t("rcCrossrefMailto", lang)}</span>
							<input
								data-testid="rc-citation-mailto"
								value={mailto}
								onChange={(e) => setMailto(e.target.value)}
								className={fieldCls}
								placeholder="you@lab.edu"
							/>
						</div>
					</div>
					<div className="flex items-center gap-2">
						<button
							type="button"
							data-testid="rc-citation-save"
							onClick={() => void onSave()}
							disabled={busy}
							className="btn-primary inline-flex items-center gap-1.5 disabled:opacity-50"
						>
							{busy && <Loader2 size={13} className="animate-spin" />}
							{t("rcSave", lang)}
						</button>
						<SavedChip show={saved} />
						{msg && (
							<span className="text-[11px] text-[var(--color-red)]">{msg}</span>
						)}
					</div>
				</>
			)}
		</SectionCard>
	);
}

function ExternalServerCard({ server }: { server: ExternalSearchServer }) {
	const lang = useStore((s) => s.lang);
	const [enabled, setEnabled] = useState(server.enabled);
	const [env, setEnv] = useState<Record<string, string>>({});
	const [busy, setBusy] = useState(false);
	const [saved, setSaved] = useState(false);
	const [msg, setMsg] = useState<string | null>(null);

	const onSave = async () => {
		setBusy(true);
		setMsg(null);
		try {
			const envPayload: Record<string, string> = {};
			for (const [k, v] of Object.entries(env)) {
				if (v !== "") envPayload[k] = v;
			}
			await api.updateExternalSearchConfig({
				servers: {
					[server.id]: {
						enabled,
						...(Object.keys(envPayload).length ? { env: envPayload } : {}),
					},
				},
			});
			setEnv({});
			setSaved(true);
			window.setTimeout(() => setSaved(false), 2500);
		} catch (e) {
			setMsg(errText(e));
		} finally {
			setBusy(false);
		}
	};

	return (
		<div className="rounded-lg border border-[var(--color-line)] bg-[var(--color-bg)] p-3 space-y-2.5">
			<div className="flex items-center gap-2 flex-wrap">
				<span className="text-[12px] font-medium text-[var(--color-fg)]">
					{server.label}
				</span>
				<span className="font-mono text-[10px] text-[var(--color-fg-4)]">
					{server.package}
				</span>
				<span className="px-1.5 py-0.5 rounded bg-[var(--color-surface-2)] text-[9.5px] text-[var(--color-fg-3)]">
					{t("rcServerLicense", lang)}: {server.license}
				</span>
				{server.homepage && (
					<a
						href={server.homepage}
						target="_blank"
						rel="noreferrer"
						className="text-[10.5px] text-[var(--color-accent)] hover:underline"
					>
						homepage
					</a>
				)}
				<span className="flex-1" />
				<label className="inline-flex items-center gap-1.5 text-[11px] text-[var(--color-fg-2)] cursor-pointer">
					<input
						type="checkbox"
						data-testid={`rc-ext-${server.id}-enabled`}
						checked={enabled}
						onChange={(e) => setEnabled(e.target.checked)}
						className="accent-[var(--color-accent)]"
					/>
					{enabled ? t("rcEnabled", lang) : t("rcDisabled", lang)}
				</label>
			</div>
			{server.note && (
				<p className="text-[10.5px] text-[var(--color-fg-4)] leading-relaxed">
					{server.note}
				</p>
			)}
			{server.missing_env.length > 0 && (
				<div
					className="px-2.5 py-1.5 rounded text-[10.5px]"
					style={{
						background:
							"color-mix(in oklab, var(--color-amber) 8%, transparent)",
						color: "var(--color-amber)",
					}}
				>
					{t("rcMissingEnv", lang)}: {server.missing_env.join(", ")}
				</div>
			)}
			{server.env_keys.length > 0 && (
				<div className="grid grid-cols-1 md:grid-cols-2 gap-2">
					{server.env_keys.map((k) => (
						<div key={k} className="space-y-1">
							<span className={labelCls}>
								{k} ·{" "}
								{server.has_env[k]
									? t("rcEnvSet", lang)
									: t("rcApiKeyMissing", lang)}
							</span>
							<input
								type="password"
								value={env[k] ?? ""}
								onChange={(e) =>
									setEnv((prev) => ({ ...prev, [k]: e.target.value }))
								}
								placeholder={t("rcEnvPlaceholder", lang)}
								className={fieldCls}
								autoComplete="off"
							/>
						</div>
					))}
				</div>
			)}
			<div className="flex items-center gap-2">
				<button
					type="button"
					data-testid={`rc-ext-${server.id}-save`}
					onClick={() => void onSave()}
					disabled={busy}
					className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[11.5px] border border-[var(--color-line)] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] disabled:opacity-50 transition-colors"
				>
					{busy && <Loader2 size={12} className="animate-spin" />}
					{t("rcSave", lang)}
				</button>
				<SavedChip show={saved} />
				{msg && (
					<span className="text-[11px] text-[var(--color-red)]">{msg}</span>
				)}
			</div>
		</div>
	);
}

function ExternalSearchSection() {
	const lang = useStore((s) => s.lang);
	const [servers, setServers] = useState<ExternalSearchServer[] | null>(null);
	const [err, setErr] = useState<string | null>(null);

	const load = useCallback(async () => {
		setErr(null);
		try {
			const r = await api.getExternalSearchConfig();
			setServers(r.servers);
		} catch (e) {
			setErr(errText(e));
		}
	}, []);
	useEffect(() => {
		void load();
	}, [load]);

	return (
		<SectionCard
			icon={<Globe size={15} />}
			title={t("rcExternal", lang)}
			hint={t("rcExternalHint", lang)}
		>
			{err ? (
				<div className="px-3 py-2 rounded bg-[var(--color-red-soft)] text-[11.5px] text-[var(--color-red)] border border-[var(--color-red)]/30 flex items-center gap-2">
					<span className="flex-1">{err}</span>
					<button
						type="button"
						onClick={() => void load()}
						className="underline"
					>
						{t("retryButton", lang)}
					</button>
				</div>
			) : !servers ? (
				<div className="skeleton h-[100px] rounded-lg" />
			) : (
				<div className="space-y-2.5">
					{servers.map((s) => (
						<ExternalServerCard
							key={`${s.id}-${s.enabled}-${JSON.stringify(s.has_env)}`}
							server={s}
						/>
					))}
				</div>
			)}
		</SectionCard>
	);
}

export function ResearchConfigPanel() {
	const lang = useStore((s) => s.lang);
	return (
		<div className="flex-1 overflow-y-auto p-5 space-y-4">
			<div className="flex items-start gap-2">
				<BookMarked size={15} className="mt-0.5 text-[var(--color-accent)]" />
				<p className="text-[11px] text-[var(--color-fg-3)] leading-relaxed">
					{t("researchConfigTab", lang)} · evidence-config / citation-config /
					external-search-config
				</p>
			</div>
			<EvidenceSection />
			<CitationSection />
			<ExternalSearchSection />
		</div>
	);
}
