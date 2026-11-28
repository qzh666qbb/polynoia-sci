/** GovernanceView — 治理中心（rail 视图）。
 *
 * 三个 tab 汇总已有后端但此前没有产品面的治理能力：
 *   删除审计（Gatemen 擦除流水线 + 探针 + 台账）
 *   科研配置（证据抽取 API / 引用增强 / 外部检索 MCP）
 *   运行台账（UPDATE U0–U8 只读事件账本）
 */
import {
	ArrowLeft,
	Eraser,
	FlaskConical,
	History,
	ShieldCheck,
} from "lucide-react";
import { useState } from "react";
import { type TKey, t } from "../../lib/i18n";
import { useStore } from "../../store";
import { DeletionAuditPanel } from "./DeletionAuditPanel";
import { ResearchConfigPanel } from "./ResearchConfigPanel";
import { RuntimeInspectorPanel } from "./RuntimeInspectorPanel";

type GovTab = "deletion" | "research" | "runtime";

const TABS: { key: GovTab; label: TKey; icon: typeof Eraser }[] = [
	{ key: "deletion", label: "deletionTab", icon: Eraser },
	{ key: "research", label: "researchConfigTab", icon: FlaskConical },
	{ key: "runtime", label: "runtimeTab", icon: History },
];

export function GovernanceView() {
	const lang = useStore((s) => s.lang);
	const setView = useStore((s) => s.setView);
	const [tab, setTab] = useState<GovTab>("deletion");

	return (
		<div className="flex-1 min-w-0 h-full flex flex-col bg-[var(--color-bg)]">
			<div className="flex items-center gap-2 px-4 py-3 border-b border-[var(--color-line)] bg-[var(--color-surface)]/70 backdrop-blur flex-shrink-0">
				<button
					type="button"
					onClick={() => setView("chat")}
					className="p-1.5 rounded hover:bg-[var(--color-line)]/50 text-[var(--color-fg-2)]"
					aria-label={t("back", lang)}
				>
					<ArrowLeft size={16} />
				</button>
				<ShieldCheck size={16} className="text-[var(--color-accent)]" />
				<h2 className="text-[14px] font-semibold text-[var(--color-fg)]">
					{t("governanceHub", lang)}
				</h2>
				<span className="text-[11px] text-[var(--color-fg-3)] hidden md:inline">
					{t("governanceHubHint", lang)}
				</span>
			</div>

			<div className="flex gap-1 px-4 pt-3 flex-shrink-0">
				{TABS.map(({ key, label, icon: Icon }) => (
					<button
						key={key}
						type="button"
						data-testid={`gov-tab-${key}`}
						onClick={() => setTab(key)}
						className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[12px] font-medium transition-colors ${
							tab === key
								? "bg-[var(--color-accent-soft)] text-[var(--color-accent)]"
								: "text-[var(--color-fg-3)] hover:bg-[var(--color-surface-2)]"
						}`}
					>
						<Icon size={13} />
						{t(label, lang)}
					</button>
				))}
			</div>

			{tab === "deletion" ? (
				<DeletionAuditPanel />
			) : tab === "research" ? (
				<ResearchConfigPanel />
			) : (
				<RuntimeInspectorPanel />
			)}
		</div>
	);
}
