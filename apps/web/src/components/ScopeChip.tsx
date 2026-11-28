import { FolderKanban, MessagesSquare } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../lib/api";
import { t } from "../lib/i18n";
import { useStore } from "../store";

/** Explicit, always-visible binding badge for the science views. Makes the
 * isolation perceivable: the ledger shown is exactly this project's (or, for a
 * workspace-less solo conversation, exactly this conversation's) — never a
 * global aggregate. */
export function ScopeChip() {
	const lang = useStore((s) => s.lang);
	const wsId = useStore((s) => s.activeWorkspaceId);
	const convId = useStore((s) => s.activeConvId);
	const workspaces = useStore((s) => s.workspaces);
	const wsName = workspaces.find((w) => w.id === wsId)?.name;

	const [convTitle, setConvTitle] = useState<string | null>(null);
	useEffect(() => {
		if (wsId || !convId) {
			setConvTitle(null);
			return;
		}
		let cancelled = false;
		api
			.getConv(convId)
			.then((c) => {
				if (!cancelled) setConvTitle(c.title);
			})
			.catch(() => {
				if (!cancelled) setConvTitle(null);
			});
		return () => {
			cancelled = true;
		};
	}, [wsId, convId]);

	const base =
		"inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border text-[12px] max-w-[260px]";

	if (wsId) {
		return (
			<span
				className={`${base} border-[var(--color-accent)]/30 bg-[var(--color-accent-soft)] text-[var(--color-accent)]`}
				title={t("scopeProjectHint", lang)}
			>
				<FolderKanban size={13} className="flex-shrink-0" />
				<span className="text-[10.5px] opacity-70 flex-shrink-0">
					{t("scopeProject", lang)}
				</span>
				<span className="truncate font-medium">
					{wsName ?? t("lineageNoWorkspaceShort", lang)}
				</span>
			</span>
		);
	}

	if (convId) {
		return (
			<span
				className={`${base} border-[var(--color-line-strong)] bg-[var(--color-surface-2)] text-[var(--color-fg-2)]`}
				title={t("scopeConvHint", lang)}
			>
				<MessagesSquare size={13} className="flex-shrink-0" />
				<span className="text-[10.5px] opacity-70 flex-shrink-0">
					{t("scopeConv", lang)}
				</span>
				<span className="truncate font-medium">
					{convTitle ?? convId}
				</span>
			</span>
		);
	}

	return (
		<span
			className={`${base} border-[var(--color-line)] bg-[var(--color-surface-2)] text-[var(--color-fg-4)]`}
		>
			{t("scopeNone", lang)}
		</span>
	);
}