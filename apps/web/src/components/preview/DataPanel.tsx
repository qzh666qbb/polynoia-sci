/** DataPanel — experiment artifact inspector (MVP, strictly read-only).
 *
 * Renders what agents wrote into the workspace, per the preview-system design
 * (agent writes artifacts, frontend renders lightly — no analysis engine, no
 * script execution, no data mutation, no new backend endpoints):
 *   1. 数据体检   uploads/*.csv|tsv → SheetJS client-side column stats
 *   2. 口径契约   baselines/*\/metric_contract.json → status cards
 *   3. Schema    analysis/*schema*.json → infer_schema report (heuristic types/
 *      keys/deps/correlations + advisory drift), read-only candidate display
 *   4. 数据整理   analysis/*etl*.json → run_etl step chain + rows/ms trace +
 *      pandas/R/SQL export (faithful starting point, not bit-level repro)
 *   5. 图表廊     analysis/figures/* → thumbnail grid (blob endpoint URLs)
 *   6. 图表预检   analysis/*figure-check*.json → check_figure four-group
 *      submission checklist (fix_key/locator, unknown≠pass, advises never gates)
 *   7. 运行台账   runs/ledger.csv → read-only table
 *   8. 报告入口   analyze.py / results.csv / R-*.md / 对齐表 / root *.md →
 *      openCenterFile (existing preview route)
 * Every section shows an honest empty state when its source is absent — never
 * fabricated data. Refreshes on store.workspaceFilesTick.
 */
import { FileText, Loader2, Maximize2, RefreshCw, Table2 } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../../lib/api";
import { type Lang, t } from "../../lib/i18n";
import { assetUrl } from "../../lib/runtime-config";
import { useStore } from "../../store";
import {
	type ColumnKind,
	type ContractSummary,
	type EtlSummary,
	type FigureCheckSummary,
	type SchemaSummary,
	type SheetSummary,
	isEtlFile,
	isFigureCheckFile,
	isFigureFile,
	isRunReport,
	isSchemaFile,
	isSheetFile,
	parseEtlArtifact,
	parseFigureCheckArtifact,
	parseMetricContract,
	parseSchemaArtifact,
	parseSheetRows,
	summarizeSheet,
} from "./dataPanelUtils";

type DirEntry = {
	name: string;
	type: "file" | "dir";
	size: number | null;
	modified: number;
};

type UploadCard = {
	path: string;
	name: string;
	summary: SheetSummary | null;
	error: string | null;
};
type ContractCard = { path: string; summary: ContractSummary };
type SchemaCard = { path: string; name: string; summary: SchemaSummary };
type EtlCard = { path: string; name: string; summary: EtlSummary };
type FigureCheckCard = {
	path: string;
	name: string;
	summary: FigureCheckSummary;
};
type FigureItem = { path: string; name: string };
type LedgerTable = { header: string[]; rows: string[][] };

export type PanelData = {
	uploads: UploadCard[];
	contracts: ContractCard[];
	schemas: SchemaCard[];
	etls: EtlCard[];
	figureChecks: FigureCheckCard[];
	figures: FigureItem[];
	ledger: LedgerTable | null;
	ledgerError: string | null;
	reports: string[];
};

/** /files/blob serves the real image media type, so the endpoint URL renders
 * directly in <img> and opens as the original in a new tab (same route the
 * existing image preview uses — no bytes re-fetch, no object-URL lifecycle). */
function figureUrl(workspaceId: string, path: string): string {
	return assetUrl(
		`/api/workspaces/${encodeURIComponent(workspaceId)}/files/blob?path=${encodeURIComponent(path)}`,
	);
}

/** Fetch all eight sections. Directory listings are single-level (backend
 * contract); a 404 dir means "not produced yet" → honest empty, not an error. */
async function fetchPanelData(workspaceId: string): Promise<PanelData> {
	const listDir = async (path: string): Promise<DirEntry[]> => {
		try {
			return (await api.workspaceFiles(workspaceId, path)).entries;
		} catch {
			return [];
		}
	};
	const files = (entries: DirEntry[]) =>
		entries.filter((e) => e.type === "file");

	const [root, uploads, baselines, analysis, figuresDir, runs, docs] =
		await Promise.all([
			listDir(""),
			listDir("uploads"),
			listDir("baselines"),
			listDir("analysis"),
			listDir("analysis/figures"),
			listDir("runs"),
			listDir("docs"),
		]);

	const uploadCards: UploadCard[] = await Promise.all(
		files(uploads)
			.filter((e) => isSheetFile(e.name))
			.map(async (e) => {
				const path = `uploads/${e.name}`;
				try {
					const { content } = await api.workspaceFileRead(workspaceId, path);
					const { rows, error } = parseSheetRows(content);
					if (error) return { path, name: e.name, summary: null, error };
					return {
						path,
						name: e.name,
						summary: summarizeSheet(rows),
						error: null,
					};
				} catch (readErr) {
					return {
						path,
						name: e.name,
						summary: null,
						error: String(readErr),
					};
				}
			}),
	);

	const contractCards: ContractCard[] = await Promise.all(
		baselines
			.filter((e) => e.type === "dir")
			.map(async (e) => {
				const path = `baselines/${e.name}/metric_contract.json`;
				try {
					const { content } = await api.workspaceFileRead(workspaceId, path);
					return { path, summary: parseMetricContract(content, e.name) };
				} catch (readErr) {
					return {
						path,
						summary: {
							ok: false,
							error: String(readErr),
							baselineId: e.name,
							status: "other" as const,
							statusRaw: null,
							decisionRef: null,
							primaryMetric: null,
							metrics: [],
						},
					};
				}
			}),
	);

	const schemaCards: SchemaCard[] = await Promise.all(
		files(analysis)
			.filter((e) => isSchemaFile(e.name))
			.map(async (e) => {
				const path = `analysis/${e.name}`;
				try {
					const { content } = await api.workspaceFileRead(workspaceId, path);
					return { path, name: e.name, summary: parseSchemaArtifact(content) };
				} catch (readErr) {
					return {
						path,
						name: e.name,
						summary: {
							ok: false,
							error: String(readErr),
							rowCount: 0,
							columns: [],
							primaryKeyCandidates: [],
							fdCount: 0,
							correlationCount: 0,
							drift: null,
						},
					};
				}
			}),
	);

	const etlCards: EtlCard[] = await Promise.all(
		files(analysis)
			.filter((e) => isEtlFile(e.name))
			.map(async (e) => {
				const path = `analysis/${e.name}`;
				try {
					const { content } = await api.workspaceFileRead(workspaceId, path);
					return { path, name: e.name, summary: parseEtlArtifact(content) };
				} catch (readErr) {
					return {
						path,
						name: e.name,
						summary: {
							ok: false,
							error: String(readErr),
							pipelineOk: false,
							pipelineError: null,
							rowCount: 0,
							rowsTruncated: false,
							steps: [],
							trace: [],
							code: [],
						},
					};
				}
			}),
	);

	const figureCheckCards: FigureCheckCard[] = await Promise.all(
		files(analysis)
			.filter((e) => isFigureCheckFile(e.name))
			.map(async (e) => {
				const path = `analysis/${e.name}`;
				try {
					const { content } = await api.workspaceFileRead(workspaceId, path);
					return {
						path,
						name: e.name,
						summary: parseFigureCheckArtifact(content),
					};
				} catch (readErr) {
					return {
						path,
						name: e.name,
						summary: {
							ok: false,
							error: String(readErr),
							template: null,
							checkOk: false,
							errorCount: 0,
							warningCount: 0,
							infoCount: 0,
							unknownCount: 0,
							issues: [],
							caption: null,
							format: null,
							runId: null,
							hasTemplateCode: false,
						},
					};
				}
			}),
	);

	const figures: FigureItem[] = files(figuresDir)
		.filter((e) => isFigureFile(e.name))
		.map((e) => ({ path: `analysis/figures/${e.name}`, name: e.name }));

	let ledger: LedgerTable | null = null;
	let ledgerError: string | null = null;
	if (files(runs).some((e) => e.name === "ledger.csv")) {
		try {
			const { content } = await api.workspaceFileRead(
				workspaceId,
				"runs/ledger.csv",
			);
			const { rows, error } = parseSheetRows(content);
			if (error) ledgerError = error;
			else
				ledger = {
					header: (rows[0] ?? []).map(String),
					rows: rows.slice(1).map((r) => r.map(String)),
				};
		} catch (readErr) {
			ledgerError = String(readErr);
		}
	}

	const reports: string[] = [];
	for (const e of files(analysis)) {
		if (e.name === "analyze.py" || e.name === "results.csv")
			reports.push(`analysis/${e.name}`);
	}
	for (const e of files(runs)) {
		if (isRunReport(e.name)) reports.push(`runs/${e.name}`);
	}
	for (const e of files(docs)) {
		if (e.name === "主张-证据对齐表.md") reports.push(`docs/${e.name}`);
	}
	for (const e of files(root)) {
		if (/\.md$/i.test(e.name)) reports.push(e.name);
	}

	return {
		uploads: uploadCards,
		contracts: contractCards,
		schemas: schemaCards,
		etls: etlCards,
		figureChecks: figureCheckCards,
		figures,
		ledger,
		ledgerError,
		reports,
	};
}

function SectionTitle({ children }: { children: React.ReactNode }) {
	return (
		<div className="px-2 py-1 text-[10px] font-semibold uppercase tracking-wider text-[var(--color-fg-3)]">
			{children}
		</div>
	);
}

function EmptyHint({ text }: { text: string }) {
	return (
		<div className="px-3 py-2 text-[11px] text-[var(--color-fg-4)]">{text}</div>
	);
}

function ErrorNote({ label, detail }: { label: string; detail: string }) {
	return (
		<div className="rounded-md border border-[color-mix(in_oklab,var(--color-red)_40%,transparent)] bg-[color-mix(in_oklab,var(--color-red)_8%,transparent)] px-2 py-1.5">
			<div className="text-[10.5px] font-medium text-[var(--color-red)]">
				{label}
			</div>
			<div className="mt-0.5 break-all text-[10px] leading-relaxed text-[var(--color-fg-3)]">
				{detail}
			</div>
		</div>
	);
}

/** Panel-wide honest empty state — no artifact anywhere in the workspace. */
export function DataPanelEmptyState({ lang }: { lang: Lang }) {
	return (
		<div
			data-testid="data-panel-empty"
			className="px-4 py-10 text-center text-[12px] text-[var(--color-fg-3)]"
		>
			<Table2 size={20} className="mx-auto mb-2 text-[var(--color-fg-4)]" />
			{t("dataPanelEmpty", lang)}
			<div className="mt-1.5 text-[10.5px] leading-relaxed text-[var(--color-fg-4)]">
				{t("dataPanelEmptyHint", lang)}
			</div>
		</div>
	);
}

function kindLabel(kind: ColumnKind, lang: Lang): string {
	switch (kind) {
		case "number":
			return t("dataPanelTypeNumber", lang);
		case "boolean":
			return t("dataPanelTypeBoolean", lang);
		case "date":
			return t("dataPanelTypeDate", lang);
		case "empty":
			return t("dataPanelTypeEmpty", lang);
		case "mixed":
			return t("dataPanelTypeMixed", lang);
		default:
			return t("dataPanelTypeText", lang);
	}
}

export function UploadHealthCard({
	card,
	lang,
}: {
	card: UploadCard;
	lang: Lang;
}) {
	return (
		<div
			data-testid="data-upload-card"
			className="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-2.5 py-2"
		>
			<div className="flex flex-wrap items-center gap-1.5">
				<span className="min-w-0 truncate font-mono text-[11.5px] font-medium text-[var(--color-fg)]">
					{card.name}
				</span>
				{card.summary && (
					<span className="rounded bg-[var(--color-surface-2)] px-1.5 py-0.5 text-[9.5px] text-[var(--color-fg-3)]">
						{card.summary.rowCount} {t("dataPanelRows", lang)} ·{" "}
						{card.summary.colCount} {t("dataPanelCols", lang)}
					</span>
				)}
			</div>
			{card.error ? (
				<div className="mt-1.5">
					<ErrorNote
						label={t("dataPanelParseError", lang)}
						detail={card.error}
					/>
				</div>
			) : card.summary && card.summary.columns.length > 0 ? (
				<table className="mt-1.5 w-full text-[10.5px]">
					<thead>
						<tr className="text-left text-[var(--color-fg-4)]">
							<th className="py-0.5 pr-2 font-medium">
								{t("dataPanelColName", lang)}
							</th>
							<th className="py-0.5 pr-2 font-medium">
								{t("dataPanelColType", lang)}
							</th>
							<th className="py-0.5 pr-2 font-medium">
								{t("dataPanelColMissing", lang)}
							</th>
							<th className="py-0.5 font-medium">
								{t("dataPanelColUnique", lang)}
							</th>
						</tr>
					</thead>
					<tbody>
						{card.summary.columns.map((col, ci) => (
							<tr
								// biome-ignore lint/suspicious/noArrayIndexKey: CSV headers may repeat; columns are positional
								key={ci}
								className="border-t border-[var(--color-line)] text-[var(--color-fg-2)]"
							>
								<td className="max-w-[140px] truncate py-0.5 pr-2 font-mono">
									{col.name}
								</td>
								<td className="py-0.5 pr-2">{kindLabel(col.kind, lang)}</td>
								<td
									className={`py-0.5 pr-2 ${
										col.missing > 0 ? "text-[var(--color-amber)]" : ""
									}`}
								>
									{(col.missingRate * 100).toFixed(1)}%
								</td>
								<td className="py-0.5">{col.unique}</td>
							</tr>
						))}
					</tbody>
				</table>
			) : (
				<div className="mt-1 text-[10.5px] text-[var(--color-fg-4)]">
					{t("emptyTable", lang)}
				</div>
			)}
		</div>
	);
}

function statusLabel(status: ContractSummary["status"], lang: Lang): string {
	switch (status) {
		case "confirmed":
			return t("dataPanelStatusConfirmed", lang);
		case "waived":
			return t("dataPanelStatusWaived", lang);
		default:
			return t("dataPanelStatusOther", lang);
	}
}

function statusTone(status: ContractSummary["status"]): string {
	switch (status) {
		case "confirmed":
			return "bg-[color-mix(in_oklab,var(--color-green)_18%,transparent)] text-[var(--color-green)]";
		case "waived":
			return "bg-[color-mix(in_oklab,var(--color-amber)_18%,transparent)] text-[var(--color-amber)]";
		default:
			return "bg-[var(--color-surface-2)] text-[var(--color-fg-3)]";
	}
}

export function ContractStatusCard({
	summary,
	lang,
}: {
	summary: ContractSummary;
	lang: Lang;
}) {
	return (
		<div
			data-testid="data-contract-card"
			data-status={summary.status}
			className="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-2.5 py-2"
		>
			<div className="flex flex-wrap items-center gap-1.5">
				<span className="min-w-0 truncate font-mono text-[11.5px] font-medium text-[var(--color-fg)]">
					{summary.baselineId}
				</span>
				<span
					data-testid="data-contract-status"
					className={`rounded px-1.5 py-0.5 text-[9.5px] font-medium ${statusTone(summary.status)}`}
				>
					{statusLabel(summary.status, lang)}
					{summary.status === "other" && summary.statusRaw
						? ` · ${summary.statusRaw}`
						: ""}
				</span>
			</div>
			{!summary.ok ? (
				<div className="mt-1.5">
					<ErrorNote
						label={t("dataPanelParseError", lang)}
						detail={summary.error ?? ""}
					/>
				</div>
			) : (
				<>
					<div className="mt-1 text-[10.5px] text-[var(--color-fg-3)]">
						{t("dataPanelDecisionRef", lang)}:{" "}
						{summary.decisionRef ? (
							<span className="font-mono text-[var(--color-fg-2)]">
								{summary.decisionRef}
							</span>
						) : (
							<span className="text-[var(--color-amber)]">
								{t("dataPanelNoDecisionRef", lang)}
							</span>
						)}
					</div>
					{summary.metrics.length > 0 && (
						<div className="mt-1.5 flex flex-col gap-0.5">
							<div className="text-[9.5px] uppercase tracking-wider text-[var(--color-fg-4)]">
								{t("dataPanelMetrics", lang)} · {summary.metrics.length}
							</div>
							{summary.metrics.map((m) => (
								<div
									key={m.id}
									className="flex flex-wrap items-baseline gap-1.5 text-[10.5px]"
								>
									<span className="font-mono text-[var(--color-fg-2)]">
										{m.id}
									</span>
									{summary.primaryMetric === m.id && (
										<span className="rounded bg-[color-mix(in_oklab,var(--color-accent)_14%,transparent)] px-1 py-0.5 text-[9px] text-[var(--color-accent)]">
											{t("dataPanelPrimaryMetric", lang)}
										</span>
									)}
									{m.description && (
										<span className="min-w-0 text-[var(--color-fg-4)]">
											{m.description}
										</span>
									)}
								</div>
							))}
						</div>
					)}
				</>
			)}
		</div>
	);
}

function driftTone(severity: string): string {
	switch (severity) {
		case "error":
		case "fatal":
			return "text-[var(--color-red)]";
		case "warning":
			return "text-[var(--color-amber)]";
		default:
			return "text-[var(--color-fg-3)]";
	}
}

export function SchemaCard({ card, lang }: { card: SchemaCard; lang: Lang }) {
	const s = card.summary;
	return (
		<div
			data-testid="data-schema-card"
			className="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-2.5 py-2"
		>
			<div className="flex flex-wrap items-center gap-1.5">
				<span className="min-w-0 truncate font-mono text-[11.5px] font-medium text-[var(--color-fg)]">
					{card.name}
				</span>
				{s.ok && (
					<span className="rounded bg-[var(--color-surface-2)] px-1.5 py-0.5 text-[9.5px] text-[var(--color-fg-3)]">
						{s.rowCount} {t("dataPanelRows", lang)} · {s.columns.length}{" "}
						{t("dataPanelCols", lang)}
					</span>
				)}
			</div>
			{!s.ok ? (
				<div className="mt-1.5">
					<ErrorNote
						label={t("dataPanelParseError", lang)}
						detail={s.error ?? ""}
					/>
				</div>
			) : (
				<>
					<div className="mt-1 text-[10px] leading-relaxed text-[var(--color-fg-4)]">
						{t("dataPanelSchemaHeuristic", lang)}
					</div>
					{s.columns.length > 0 && (
						<table className="mt-1.5 w-full text-[10.5px]">
							<thead>
								<tr className="text-left text-[var(--color-fg-4)]">
									<th className="py-0.5 pr-2 font-medium">
										{t("dataPanelColName", lang)}
									</th>
									<th className="py-0.5 pr-2 font-medium">
										{t("dataPanelColType", lang)}
									</th>
									<th className="py-0.5 pr-2 font-medium">
										{t("dataPanelSchemaNullable", lang)}
									</th>
									<th className="py-0.5 pr-2 font-medium">
										{t("dataPanelSchemaNulls", lang)}
									</th>
									<th className="py-0.5 pr-2 font-medium">
										{t("dataPanelColUnique", lang)}
									</th>
									<th className="py-0.5 font-medium">
										{t("dataPanelSchemaFingerprint", lang)}
									</th>
								</tr>
							</thead>
							<tbody>
								{s.columns.map((col) => (
									<tr
										key={col.name}
										className="border-t border-[var(--color-line)] text-[var(--color-fg-2)]"
									>
										<td className="max-w-[140px] truncate py-0.5 pr-2 font-mono">
											{col.pkCandidate && (
												<span
													className="mr-1 text-[var(--color-accent)]"
													title={t("dataPanelSchemaPk", lang)}
												>
													◆
												</span>
											)}
											{col.name}
										</td>
										<td className="py-0.5 pr-2 font-mono">{col.type}</td>
										<td className="py-0.5 pr-2">{col.nullable ? "✓" : "—"}</td>
										<td
											className={`py-0.5 pr-2 ${
												col.nullCount > 0 ? "text-[var(--color-amber)]" : ""
											}`}
										>
											{col.nullCount}
										</td>
										<td className="py-0.5 pr-2">{col.distinctCount}</td>
										<td className="py-0.5 font-mono text-[var(--color-fg-4)]">
											{col.fingerprint ?? "—"}
										</td>
									</tr>
								))}
							</tbody>
						</table>
					)}
					<div className="mt-1.5 flex flex-wrap gap-1.5 text-[9.5px]">
						<span className="rounded bg-[var(--color-surface-2)] px-1.5 py-0.5 text-[var(--color-fg-3)]">
							{t("dataPanelSchemaPk", lang)}:{" "}
							{s.primaryKeyCandidates.length > 0
								? s.primaryKeyCandidates.join(", ")
								: "—"}
						</span>
						<span className="rounded bg-[var(--color-surface-2)] px-1.5 py-0.5 text-[var(--color-fg-3)]">
							{t("dataPanelSchemaFd", lang)}: {s.fdCount}
						</span>
						<span className="rounded bg-[var(--color-surface-2)] px-1.5 py-0.5 text-[var(--color-fg-3)]">
							{t("dataPanelSchemaCorr", lang)}: {s.correlationCount}
						</span>
					</div>
					{s.drift && (
						<div
							data-testid="data-schema-drift"
							className="mt-1.5 rounded-md border border-[var(--color-line)] px-2 py-1.5"
						>
							<div className="flex flex-wrap items-center gap-1.5">
								<span className="text-[9.5px] uppercase tracking-wider text-[var(--color-fg-4)]">
									{t("dataPanelSchemaDrift", lang)}
								</span>
								<span
									className={`rounded px-1.5 py-0.5 text-[9.5px] font-medium ${
										s.drift.ok
											? "bg-[color-mix(in_oklab,var(--color-green)_18%,transparent)] text-[var(--color-green)]"
											: "bg-[color-mix(in_oklab,var(--color-red)_18%,transparent)] text-[var(--color-red)]"
									}`}
								>
									{s.drift.ok
										? t("dataPanelSchemaDriftOk", lang)
										: t("dataPanelSchemaDriftBad", lang)}
								</span>
								<span className="text-[9.5px] text-[var(--color-red)]">
									{t("dataPanelDriftErrors", lang)} {s.drift.errorCount}
								</span>
								<span className="text-[9.5px] text-[var(--color-amber)]">
									{t("dataPanelDriftWarnings", lang)} {s.drift.warningCount}
								</span>
								<span className="text-[9.5px] text-[var(--color-fg-3)]">
									{t("dataPanelDriftInfos", lang)} {s.drift.infoCount}
								</span>
							</div>
							{s.drift.issues.length > 0 && (
								<div className="mt-1 flex flex-col gap-0.5">
									{s.drift.issues.map((it, i) => (
										<div
											// biome-ignore lint/suspicious/noArrayIndexKey: drift issues are positional, column+kind may repeat
											key={i}
											className="flex flex-wrap items-baseline gap-1.5 text-[10px]"
										>
											<span className={`font-medium ${driftTone(it.severity)}`}>
												{it.severity}
											</span>
											<span className="font-mono text-[var(--color-fg-2)]">
												{it.column}
											</span>
											<span className="min-w-0 text-[var(--color-fg-4)]">
												{it.message}
											</span>
										</div>
									))}
								</div>
							)}
						</div>
					)}
				</>
			)}
		</div>
	);
}

export function EtlCard({ card, lang }: { card: EtlCard; lang: Lang }) {
	const s = card.summary;
	return (
		<div
			data-testid="data-etl-card"
			className="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-2.5 py-2"
		>
			<div className="flex flex-wrap items-center gap-1.5">
				<span className="min-w-0 truncate font-mono text-[11.5px] font-medium text-[var(--color-fg)]">
					{card.name}
				</span>
				{s.ok && (
					<span className="rounded bg-[var(--color-surface-2)] px-1.5 py-0.5 text-[9.5px] text-[var(--color-fg-3)]">
						{s.rowCount} {t("dataPanelRows", lang)} · {s.steps.length}{" "}
						{t("dataPanelEtlSteps", lang)}
					</span>
				)}
				{s.ok && (
					<span
						data-testid="data-etl-status"
						className={`rounded px-1.5 py-0.5 text-[9.5px] font-medium ${
							s.pipelineOk
								? "bg-[color-mix(in_oklab,var(--color-green)_18%,transparent)] text-[var(--color-green)]"
								: "bg-[color-mix(in_oklab,var(--color-red)_18%,transparent)] text-[var(--color-red)]"
						}`}
					>
						{s.pipelineOk
							? t("dataPanelEtlRanClean", lang)
							: t("dataPanelEtlStopped", lang)}
					</span>
				)}
				{s.ok && s.rowsTruncated && (
					<span className="rounded bg-[color-mix(in_oklab,var(--color-amber)_18%,transparent)] px-1.5 py-0.5 text-[9.5px] text-[var(--color-amber)]">
						{t("dataPanelEtlTruncated", lang)}
					</span>
				)}
			</div>
			{!s.ok ? (
				<div className="mt-1.5">
					<ErrorNote
						label={t("dataPanelParseError", lang)}
						detail={s.error ?? ""}
					/>
				</div>
			) : (
				<>
					<div className="mt-1 text-[10px] leading-relaxed text-[var(--color-fg-4)]">
						{t("dataPanelEtlNotice", lang)}
					</div>
					{!s.pipelineOk && s.pipelineError && (
						<div className="mt-1.5">
							<ErrorNote
								label={t("dataPanelEtlStopped", lang)}
								detail={s.pipelineError}
							/>
						</div>
					)}
					{s.steps.length > 0 && (
						<div className="mt-1.5">
							<div className="text-[9.5px] uppercase tracking-wider text-[var(--color-fg-4)]">
								{t("dataPanelEtlStepChain", lang)}
							</div>
							<div className="mt-1 flex flex-col gap-1">
								{s.steps.map((step, i) => {
									const tr = s.trace.find((x) => x.index === i) ?? s.trace[i];
									const params = JSON.stringify(step.params);
									return (
										<div
											// biome-ignore lint/suspicious/noArrayIndexKey: steps are positional in the chain
											key={i}
											data-testid="data-etl-step"
											className="rounded-md border border-[var(--color-line)] px-2 py-1"
										>
											<div className="flex flex-wrap items-baseline gap-1.5 text-[10.5px]">
												<span className="font-mono text-[var(--color-fg-4)]">
													{i}
												</span>
												<span className="font-mono font-medium text-[var(--color-fg-2)]">
													{step.kind}
												</span>
												{step.label && (
													<span className="min-w-0 truncate text-[var(--color-fg-4)]">
														{step.label}
													</span>
												)}
												{tr && (
													<span
														className={`ml-auto font-medium ${
															tr.ok
																? "text-[var(--color-green)]"
																: "text-[var(--color-red)]"
														}`}
													>
														{tr.ok ? "✓" : "✗"}
													</span>
												)}
											</div>
											{tr && (
												<div className="mt-0.5 flex flex-wrap gap-2 text-[9.5px] text-[var(--color-fg-3)]">
													<span>
														{t("dataPanelEtlInOut", lang)}: {tr.rowsIn} →{" "}
														{tr.rowsOut}
													</span>
													<span>{tr.ms}ms</span>
												</div>
											)}
											{tr && !tr.ok && tr.error && (
												<div className="mt-0.5 break-all text-[9.5px] text-[var(--color-red)]">
													{tr.error}
												</div>
											)}
											<div
												className="mt-0.5 truncate font-mono text-[9px] text-[var(--color-fg-4)]"
												title={`${t("dataPanelEtlParams", lang)}: ${params}`}
											>
												{params}
											</div>
										</div>
									);
								})}
							</div>
						</div>
					)}
					{s.code.length > 0 && (
						<div className="mt-1.5">
							<div className="text-[9.5px] uppercase tracking-wider text-[var(--color-fg-4)]">
								{t("dataPanelEtlCode", lang)}
							</div>
							<div className="mt-1 flex flex-col gap-1">
								{s.code.map((c) => (
									<details
										key={c.dialect}
										data-testid="data-etl-code"
										className="rounded-md border border-[var(--color-line)]"
									>
										<summary className="cursor-pointer px-2 py-1 font-mono text-[10px] text-[var(--color-fg-2)]">
											{c.dialect}
										</summary>
										<pre className="max-h-64 overflow-auto border-t border-[var(--color-line)] px-2 py-1.5 font-mono text-[9.5px] leading-relaxed text-[var(--color-fg-3)]">
											{c.source}
										</pre>
									</details>
								))}
							</div>
						</div>
					)}
				</>
			)}
		</div>
	);
}

const FIGURE_CHECK_GROUP_ORDER = ["image", "annotation", "text", "metadata"];

function figureCheckGroupLabel(group: string, lang: Lang): string {
	switch (group) {
		case "image":
			return t("dataPanelFigureCheckGroupImage", lang);
		case "annotation":
			return t("dataPanelFigureCheckGroupAnnotation", lang);
		case "text":
			return t("dataPanelFigureCheckGroupText", lang);
		case "metadata":
			return t("dataPanelFigureCheckGroupMetadata", lang);
		default:
			return group;
	}
}

export function FigureCheckCard({
	card,
	lang,
}: {
	card: FigureCheckCard;
	lang: Lang;
}) {
	const s = card.summary;
	// Fixed four-group checklist order; any unexpected group is appended so no
	// issue is silently dropped. Empty groups render an honest "clear" line.
	const groups = [...FIGURE_CHECK_GROUP_ORDER];
	for (const it of s.issues) {
		if (!groups.includes(it.group)) groups.push(it.group);
	}
	return (
		<div
			data-testid="data-figure-check-card"
			className="rounded-lg border border-[var(--color-line)] bg-[var(--color-surface)] px-2.5 py-2"
		>
			<div className="flex flex-wrap items-center gap-1.5">
				<span className="min-w-0 truncate font-mono text-[11.5px] font-medium text-[var(--color-fg)]">
					{card.name}
				</span>
				{s.ok && s.template && (
					<span className="rounded bg-[var(--color-surface-2)] px-1.5 py-0.5 text-[9.5px] text-[var(--color-fg-3)]">
						{t("dataPanelFigureCheckTemplate", lang)}: {s.template}
					</span>
				)}
				{s.ok && s.format && (
					<span className="rounded bg-[var(--color-surface-2)] px-1.5 py-0.5 font-mono text-[9.5px] text-[var(--color-fg-3)]">
						{s.format}
					</span>
				)}
				{s.ok && s.runId && (
					<span className="rounded bg-[var(--color-surface-2)] px-1.5 py-0.5 font-mono text-[9.5px] text-[var(--color-fg-3)]">
						{s.runId}
					</span>
				)}
				{s.ok && (
					<span
						data-testid="data-figure-check-status"
						className={`rounded px-1.5 py-0.5 text-[9.5px] font-medium ${
							s.checkOk
								? "bg-[color-mix(in_oklab,var(--color-green)_18%,transparent)] text-[var(--color-green)]"
								: "bg-[color-mix(in_oklab,var(--color-red)_18%,transparent)] text-[var(--color-red)]"
						}`}
					>
						{s.checkOk
							? t("dataPanelFigureCheckPass", lang)
							: `${s.errorCount} ${t("dataPanelFigureCheckDefects", lang)}`}
					</span>
				)}
				{s.ok && s.hasTemplateCode && (
					<span className="rounded bg-[color-mix(in_oklab,var(--color-accent)_16%,transparent)] px-1.5 py-0.5 text-[9.5px] text-[var(--color-accent)]">
						{t("dataPanelFigureCheckHasCode", lang)}
					</span>
				)}
			</div>
			{!s.ok ? (
				<div className="mt-1.5">
					<ErrorNote
						label={t("dataPanelParseError", lang)}
						detail={s.error ?? ""}
					/>
				</div>
			) : (
				<>
					<div className="mt-1 text-[10px] leading-relaxed text-[var(--color-fg-4)]">
						{t("dataPanelFigureCheckNotice", lang)}
					</div>
					<div className="mt-1.5 flex flex-wrap gap-2 text-[9.5px]">
						<span className="text-[var(--color-red)]">
							{t("dataPanelDriftErrors", lang)} {s.errorCount}
						</span>
						<span className="text-[var(--color-amber)]">
							{t("dataPanelDriftWarnings", lang)} {s.warningCount}
						</span>
						<span className="text-[var(--color-fg-3)]">
							{t("dataPanelDriftInfos", lang)} {s.infoCount}
						</span>
						<span className="text-[var(--color-fg-4)]">
							{t("dataPanelFigureCheckUnknown", lang)} {s.unknownCount}
						</span>
					</div>
					{!s.checkOk && (
						<div className="mt-1.5">
							<ErrorNote
								label={`${s.errorCount} ${t("dataPanelFigureCheckDefects", lang)}`}
								detail={t("dataPanelFigureCheckNotice", lang)}
							/>
						</div>
					)}
					<div className="mt-1.5 flex flex-col gap-1">
						{groups.map((group) => {
							const items = s.issues.filter((it) => it.group === group);
							return (
								<div
									key={group}
									data-testid="data-figure-check-group"
									className="rounded-md border border-[var(--color-line)] px-2 py-1"
								>
									<div className="flex flex-wrap items-baseline gap-1.5">
										<span className="text-[9.5px] uppercase tracking-wider text-[var(--color-fg-3)]">
											{figureCheckGroupLabel(group, lang)}
										</span>
										{items.length === 0 ? (
											<span className="text-[9.5px] text-[var(--color-green)]">
												{t("dataPanelFigureCheckGroupClear", lang)}
											</span>
										) : (
											<span className="font-mono text-[9px] text-[var(--color-fg-4)]">
												{items.length}
											</span>
										)}
									</div>
									{items.length > 0 && (
										<div className="mt-0.5 flex flex-col gap-0.5">
											{items.map((it, i) => (
												<div
													// biome-ignore lint/suspicious/noArrayIndexKey: issues are positional; code+group may repeat
													key={i}
													data-testid="data-figure-check-issue"
												>
													<div className="flex flex-wrap items-baseline gap-1.5 text-[10px]">
														<span
															className={`font-medium ${driftTone(it.severity)}`}
														>
															{it.severity}
														</span>
														<span className="font-mono text-[var(--color-fg-2)]">
															{it.code}
														</span>
														<span className="min-w-0 text-[var(--color-fg-4)]">
															{it.message}
														</span>
													</div>
													{(it.fixKey || it.locator) && (
														<div className="mt-0.5 font-mono text-[9px] text-[var(--color-fg-4)]">
															{t("dataPanelFigureCheckFix", lang)}:{" "}
															{it.fixKey || "—"}
															{it.locator ? ` · ${it.locator}` : ""}
														</div>
													)}
												</div>
											))}
										</div>
									)}
								</div>
							);
						})}
					</div>
					{s.caption && (
						<div className="mt-1.5">
							<div className="text-[9.5px] uppercase tracking-wider text-[var(--color-fg-4)]">
								{t("dataPanelFigureCheckCaption", lang)}
							</div>
							<div className="mt-0.5 text-[10px] leading-relaxed text-[var(--color-fg-2)]">
								{s.caption}
							</div>
						</div>
					)}
				</>
			)}
		</div>
	);
}

export function DataPanel({
	workspaceId,
	onExpand,
}: {
	workspaceId: string;
	/** Right-rail mode only: promote the panel to the reserved center tab. */
	onExpand?: () => void;
}) {
	const lang = useStore((s) => s.lang);
	const filesTick = useStore((s) => s.workspaceFilesTick);
	const openCenterFile = useStore((s) => s.openCenterFile);
	const [data, setData] = useState<PanelData | null>(null);
	const [loading, setLoading] = useState(false);
	const [err, setErr] = useState<string | null>(null);
	const [refreshTick, setRefreshTick] = useState(0);

	// biome-ignore lint/correctness/useExhaustiveDependencies: filesTick/refreshTick are reload triggers.
	useEffect(() => {
		let alive = true;
		setData(null);
		setLoading(true);
		setErr(null);
		fetchPanelData(workspaceId)
			.then((d) => {
				if (alive) setData(d);
			})
			.catch((e) => {
				if (alive) setErr(String(e));
			})
			.finally(() => {
				if (alive) setLoading(false);
			});
		return () => {
			alive = false;
		};
	}, [workspaceId, filesTick, refreshTick]);

	const hasAny =
		!!data &&
		(data.uploads.length > 0 ||
			data.contracts.length > 0 ||
			data.schemas.length > 0 ||
			data.etls.length > 0 ||
			data.figureChecks.length > 0 ||
			data.figures.length > 0 ||
			!!data.ledger ||
			!!data.ledgerError ||
			data.reports.length > 0);

	return (
		<div data-testid="data-panel" className="h-full overflow-y-auto px-1 py-2">
			<div className="flex items-center gap-1 px-2 py-1">
				<Table2
					size={12}
					className="flex-shrink-0 text-[var(--color-accent)]"
				/>
				<span className="min-w-0 flex-1 truncate text-[10px] font-semibold uppercase tracking-wider text-[var(--color-fg-3)]">
					{t("dataPanel", lang)}
				</span>
				<span className="rounded bg-[var(--color-surface-2)] px-1.5 py-0.5 text-[9.5px] text-[var(--color-fg-3)]">
					{t("dataPanelReadOnly", lang)}
				</span>
				{onExpand && (
					<button
						type="button"
						data-testid="data-panel-expand"
						onClick={onExpand}
						className="rounded p-0.5 text-[var(--color-fg-3)] hover:bg-[var(--color-line)] hover:text-[var(--color-fg)]"
						title={t("dataPanelExpand", lang)}
						aria-label={t("dataPanelExpand", lang)}
					>
						<Maximize2 size={10} />
					</button>
				)}
				<button
					type="button"
					data-testid="data-panel-refresh"
					onClick={() => setRefreshTick((n) => n + 1)}
					disabled={loading}
					className="rounded p-0.5 text-[var(--color-fg-3)] hover:bg-[var(--color-line)] hover:text-[var(--color-fg)]"
					title={loading ? t("refreshing", lang) : t("refresh", lang)}
					aria-label={t("refresh", lang)}
				>
					<RefreshCw size={10} className={loading ? "animate-spin" : ""} />
				</button>
			</div>

			{/* Positioning statement — read-only inspector, always visible. */}
			<div className="px-2 pb-1 text-[10px] leading-relaxed text-[var(--color-fg-4)]">
				{t("dataPanelTagline", lang)}
			</div>

			{err && (
				<div className="mx-2 my-1.5">
					<ErrorNote label={t("dataPanelParseError", lang)} detail={err} />
				</div>
			)}

			{!data ? (
				<div className="grid h-40 place-items-center text-[var(--color-fg-3)]">
					<Loader2 size={16} className="animate-spin" />
				</div>
			) : !hasAny ? (
				<DataPanelEmptyState lang={lang} />
			) : (
				<div className="flex flex-col gap-3 px-1 pt-1">
					{/* 1. Data health */}
					<section>
						<SectionTitle>
							{t("dataPanelHealth", lang)}
							{data.uploads.length > 0 ? ` · ${data.uploads.length}` : ""}
						</SectionTitle>
						{data.uploads.length === 0 ? (
							<EmptyHint text={t("dataPanelNoUploads", lang)} />
						) : (
							<div className="flex flex-col gap-1.5 px-1">
								{data.uploads.map((card) => (
									<UploadHealthCard key={card.path} card={card} lang={lang} />
								))}
							</div>
						)}
					</section>

					{/* 2. Metric contracts & baselines */}
					<section>
						<SectionTitle>
							{t("dataPanelContracts", lang)}
							{data.contracts.length > 0 ? ` · ${data.contracts.length}` : ""}
						</SectionTitle>
						{data.contracts.length === 0 ? (
							<EmptyHint text={t("dataPanelNoContracts", lang)} />
						) : (
							<div className="flex flex-col gap-1.5 px-1">
								{data.contracts.map((card) => (
									<ContractStatusCard
										key={card.path}
										summary={card.summary}
										lang={lang}
									/>
								))}
							</div>
						)}
					</section>

					{/* 3. Schema inference (infer_schema artifacts) */}
					<section>
						<SectionTitle>
							{t("dataPanelSchema", lang)}
							{data.schemas.length > 0 ? ` · ${data.schemas.length}` : ""}
						</SectionTitle>
						{data.schemas.length === 0 ? (
							<EmptyHint text={t("dataPanelNoSchema", lang)} />
						) : (
							<div className="flex flex-col gap-1.5 px-1">
								{data.schemas.map((card) => (
									<SchemaCard key={card.path} card={card} lang={lang} />
								))}
							</div>
						)}
					</section>

					{/* 4. ETL step chain (run_etl artifacts) */}
					<section>
						<SectionTitle>
							{t("dataPanelEtl", lang)}
							{data.etls.length > 0 ? ` · ${data.etls.length}` : ""}
						</SectionTitle>
						{data.etls.length === 0 ? (
							<EmptyHint text={t("dataPanelNoEtl", lang)} />
						) : (
							<div className="flex flex-col gap-1.5 px-1">
								{data.etls.map((card) => (
									<EtlCard key={card.path} card={card} lang={lang} />
								))}
							</div>
						)}
					</section>

					{/* 5. Figure gallery */}
					<section>
						<SectionTitle>
							{t("dataPanelFigures", lang)}
							{data.figures.length > 0 ? ` · ${data.figures.length}` : ""}
						</SectionTitle>
						{data.figures.length === 0 ? (
							<EmptyHint text={t("dataPanelNoFigures", lang)} />
						) : (
							<div className="grid grid-cols-[repeat(auto-fill,minmax(96px,1fr))] gap-1.5 px-1">
								{data.figures.map((fig) => (
									<button
										key={fig.path}
										type="button"
										data-testid="data-figure"
										onClick={() =>
											window.open(
												figureUrl(workspaceId, fig.path),
												"_blank",
												"noopener,noreferrer",
											)
										}
										title={`${fig.name} — ${t("dataPanelOpenFigure", lang)}`}
										className="group overflow-hidden rounded-md border border-[var(--color-line)] bg-[var(--color-surface-2)] text-left hover:border-[var(--color-accent)]"
									>
										<img
											src={figureUrl(workspaceId, fig.path)}
											alt={fig.name}
											loading="lazy"
											className="h-20 w-full object-contain"
										/>
										<div className="truncate border-t border-[var(--color-line)] px-1.5 py-1 font-mono text-[9.5px] text-[var(--color-fg-3)] group-hover:text-[var(--color-fg)]">
											{fig.name}
										</div>
									</button>
								))}
							</div>
						)}
					</section>

					{/* 6. Figure precheck (check_figure artifacts) */}
					<section>
						<SectionTitle>
							{t("dataPanelFigureCheck", lang)}
							{data.figureChecks.length > 0
								? ` · ${data.figureChecks.length}`
								: ""}
						</SectionTitle>
						{data.figureChecks.length === 0 ? (
							<EmptyHint text={t("dataPanelNoFigureCheck", lang)} />
						) : (
							<div className="flex flex-col gap-1.5 px-1">
								{data.figureChecks.map((card) => (
									<FigureCheckCard key={card.path} card={card} lang={lang} />
								))}
							</div>
						)}
					</section>

					{/* 7. Run ledger */}
					<section>
						<SectionTitle>{t("dataPanelLedger", lang)}</SectionTitle>
						{data.ledgerError ? (
							<div className="px-1">
								<ErrorNote
									label={t("dataPanelParseError", lang)}
									detail={data.ledgerError}
								/>
							</div>
						) : !data.ledger ? (
							<EmptyHint text={t("dataPanelNoLedger", lang)} />
						) : data.ledger.rows.length === 0 ? (
							<EmptyHint text={t("emptyTable", lang)} />
						) : (
							<div className="mx-1 max-h-72 overflow-auto rounded-md border border-[var(--color-line)]">
								<table
									data-testid="data-ledger-table"
									className="w-full text-[10.5px]"
								>
									<thead className="sticky top-0 bg-[var(--color-surface-2)]">
										<tr className="text-left text-[var(--color-fg-3)]">
											{data.ledger.header.map((h, i) => (
												<th
													// biome-ignore lint/suspicious/noArrayIndexKey: ledger headers are positional CSV cells
													key={i}
													className="whitespace-nowrap px-2 py-1 font-medium"
												>
													{h}
												</th>
											))}
										</tr>
									</thead>
									<tbody>
										{data.ledger.rows.map((row, ri) => (
											<tr
												// biome-ignore lint/suspicious/noArrayIndexKey: ledger rows are positional CSV records
												key={ri}
												className="border-t border-[var(--color-line)] text-[var(--color-fg-2)]"
											>
												{data.ledger?.header.map((_, ci) => (
													<td
														// biome-ignore lint/suspicious/noArrayIndexKey: positional CSV cells
														key={ci}
														className="max-w-[220px] truncate px-2 py-1 font-mono"
														title={row[ci] ?? ""}
													>
														{row[ci] ?? ""}
													</td>
												))}
											</tr>
										))}
									</tbody>
								</table>
							</div>
						)}
					</section>

					{/* 8. Reports & scripts — open through the existing preview route */}
					<section>
						<SectionTitle>
							{t("dataPanelReports", lang)}
							{data.reports.length > 0 ? ` · ${data.reports.length}` : ""}
						</SectionTitle>
						{data.reports.length === 0 ? (
							<EmptyHint text={t("dataPanelNoReports", lang)} />
						) : (
							<div className="flex flex-col gap-0.5 px-1">
								{data.reports.map((path) => (
									<button
										key={path}
										type="button"
										data-testid="data-report"
										onClick={() => openCenterFile(path)}
										className="flex items-center gap-1.5 rounded-md px-2 py-1 text-left text-[11px] text-[var(--color-fg-2)] hover:bg-[var(--color-surface-2)] hover:text-[var(--color-fg)]"
										title={path}
									>
										<FileText
											size={11}
											className="flex-shrink-0 text-[var(--color-fg-4)]"
										/>
										<span className="truncate font-mono">{path}</span>
									</button>
								))}
							</div>
						)}
					</section>
				</div>
			)}
		</div>
	);
}
