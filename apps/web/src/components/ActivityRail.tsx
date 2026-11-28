import {
	Activity,
	Archive,
	BarChart3,
	BookOpen,
	FlaskConical,
	GitBranch,
	Lock,
	type LucideIcon,
	MessageSquare,
	PanelLeftClose,
	PanelLeftOpen,
	Settings,
	ShieldCheck,
	Sparkles,
	Users,
} from "lucide-react";
import { Fragment } from "react";
import { type TKey, t } from "../lib/i18n";
import { useStore } from "../store";
import { BrandIcon } from "./BrandIcon";
import { ThemeToggle } from "./ThemeToggle";

type RailView =
	| "inbox"
	| "contacts"
	| "marketplace"
	| "archive"
	| "literature"
	| "runs"
	| "lineage"
	| "trace"
	| "repro"
	| "quality"
	| "governance";

type RailItem = { view: RailView; icon: LucideIcon; label: TKey };

const HOME: RailItem = {
	view: "inbox",
	icon: MessageSquare,
	label: "conversation",
};

const GROUPS: { id: string; items: RailItem[] }[] = [
	{
		id: "core",
		items: [
			{ view: "contacts", icon: Users, label: "contacts" },
			{ view: "marketplace", icon: Sparkles, label: "createHub" },
			{ view: "archive", icon: Archive, label: "viewArchive" },
		],
	},
	{
		id: "research",
		items: [
			{ view: "literature", icon: BookOpen, label: "literature" },
			{ view: "runs", icon: FlaskConical, label: "runs" },
			{ view: "lineage", icon: GitBranch, label: "lineage" },
			{ view: "trace", icon: Activity, label: "trace" },
			{ view: "repro", icon: Lock, label: "repro" },
		],
	},
	{
		id: "governance",
		items: [
			{ view: "quality", icon: BarChart3, label: "agentQualityPanel" },
			{ view: "governance", icon: ShieldCheck, label: "governanceHub" },
		],
	},
];

const ACTIVE_TONE = "bg-[var(--color-accent-soft)] text-[var(--color-accent)]";
const IDLE_TONE =
	"text-[var(--color-sidebar-muted)] hover:bg-[var(--color-sidebar-hover)] hover:text-[var(--color-sidebar-fg)]";
const BOTTOM_TONE =
	"text-[var(--color-sidebar-muted)] hover:bg-[var(--color-sidebar-hover)] hover:text-[var(--color-sidebar-fg)]";

/** Hover label for the icon-only rail. Escapes to the right of the button; the
 * nav carries a stacking context so it paints over the sidebar / main pane. */
function RailTooltip({ label }: { label: string }) {
	return (
		<span
			aria-hidden
			className="pointer-events-none absolute left-full top-1/2 z-50 ml-2 -translate-y-1/2 whitespace-nowrap rounded-md border border-[var(--color-line)] bg-[var(--color-surface)] px-2 py-1 text-[11.5px] text-[var(--color-fg)] opacity-0 shadow-lg transition-opacity duration-100 group-hover:opacity-100"
		>
			{label}
		</span>
	);
}

/** Persistent left activity rail (VS Code / Slack style): permanently icon-only
 * with hover tooltips, grouped core / research / governance. Global concerns
 * live here — brand on top, theme / language / adapter settings at the bottom —
 * while the conversation panel to the right holds page-contextual content. */
export function ActivityRail() {
	const view = useStore((s) => s.view);
	const setView = useStore((s) => s.setView);
	const lang = useStore((s) => s.lang);
	const setLang = useStore((s) => s.setLang);
	const sidebarCollapsed = useStore((s) => s.sidebarCollapsed);
	const toggleSidebar = useStore((s) => s.toggleSidebar);
	const setAdapterManagerOpen = useStore((s) => s.setAdapterManagerOpen);
	const hasPanel = view === "inbox" || view === "chat";

	const renderItem = (item: RailItem) => {
		// The conversation home spans both the root list (inbox) and an open
		// conversation (chat); highlight HOME for either so back/escape never
		// leaves the rail without an active item.
		const active =
			item.view === "inbox"
				? view === "inbox" || view === "chat"
				: view === item.view;
		const Icon = item.icon;
		const label = t(item.label, lang);
		return (
			<button
				key={item.view}
				type="button"
				onClick={() => setView(item.view)}
				aria-label={label}
				aria-current={active ? "page" : undefined}
				className={`group relative grid h-10 w-10 flex-shrink-0 place-items-center rounded-lg transition-colors ${
					active ? ACTIVE_TONE : IDLE_TONE
				}`}
			>
				{active && (
					<span
						aria-hidden
						className="absolute -left-[7px] top-2 bottom-2 w-[3px] rounded-full bg-[var(--color-accent)]"
					/>
				)}
				<Icon size={18} />
				<RailTooltip label={label} />
			</button>
		);
	};

	return (
		<nav
			aria-label={t("pageNav", lang)}
			className="relative z-20 flex w-[52px] flex-shrink-0 flex-col items-center gap-1 border-r border-[var(--color-sidebar-line)] bg-[var(--color-sidebar)] pb-3"
		>
			{/* Brand row is exactly as tall as the panel's h-12 wordmark header, so
			    the mark and the "Polynoia" title sit on one shared centerline. */}
			<button
				type="button"
				onClick={() => setView("inbox")}
				title="Polynoia"
				aria-label="Polynoia"
				className="grid h-12 w-10 flex-shrink-0 place-items-center rounded-lg"
			>
				<BrandIcon
					concept="triad"
					platform="web"
					size={34}
					className="rounded-md"
				/>
			</button>
			{/* Permanent panel-toggle slot: same position in every view and both
			    collapsed states, so the affordance never jumps between the rail
			    and the panel header. Dimmed (not removed) on pages without a
			    panel so the page icons below never shift. */}
			<button
				type="button"
				onClick={toggleSidebar}
				disabled={!hasPanel}
				aria-label={
					hasPanel
						? sidebarCollapsed
							? t("expandSidebar", lang)
							: t("collapseSidebar", lang)
						: t("noPanelHere", lang)
				}
				className={`group relative grid h-10 w-10 flex-shrink-0 place-items-center rounded-lg transition-colors ${
					hasPanel
						? BOTTOM_TONE
						: "cursor-not-allowed text-[var(--color-sidebar-muted)] opacity-40"
				}`}
			>
				{hasPanel && !sidebarCollapsed ? (
					<PanelLeftClose size={18} />
				) : (
					<PanelLeftOpen size={18} />
				)}
				<RailTooltip
					label={
						hasPanel
							? sidebarCollapsed
								? t("expandSidebar", lang)
								: t("collapseSidebar", lang)
							: t("noPanelHere", lang)
					}
				/>
			</button>
			{renderItem(HOME)}
			{GROUPS.map((group) => (
				<Fragment key={group.id}>
					<span
						aria-hidden
						className="my-1 h-px w-6 bg-[var(--color-sidebar-line)]"
					/>
					{group.items.map(renderItem)}
				</Fragment>
			))}
			<div className="mt-auto flex flex-shrink-0 flex-col items-center gap-1">
				<ThemeToggle />
				<button
					type="button"
					onClick={() => setLang(lang === "zh" ? "en" : "zh")}
					className={`group relative grid h-7 w-7 place-items-center rounded-md font-mono text-[10.5px] transition-colors ${BOTTOM_TONE}`}
				>
					{lang === "zh" ? "中" : "EN"}
					<RailTooltip label={lang === "zh" ? "English" : "中文"} />
				</button>
				<button
					type="button"
					onClick={() => setAdapterManagerOpen(true)}
					aria-label={t("manageAdapters", lang)}
					className={`group relative grid h-7 w-7 place-items-center rounded-md transition-colors ${BOTTOM_TONE}`}
				>
					<Settings size={14} />
					<RailTooltip label={t("manageAdapters", lang)} />
				</button>
			</div>
		</nav>
	);
}
