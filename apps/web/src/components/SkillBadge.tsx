/** Skill SDK v1 governance badge (ErgalicsStudio P0-4).
 *
 * Borrowed PATTERN from ErgalicsStudio's four-level honest plugin badge (MIT),
 * rewritten for Polynoia. Renders TWO provenance signals for one skill:
 *  - the four-level capability badge (research / quasi-research / demonstration /
 *    educational), decided server-side from DECLARED structure, not verified
 *    science. A downgraded research claim carries a ↓ marker + its reason.
 *  - the Ed25519 signature/trust indicator (trusted / unknown key / demo key /
 *    unsigned / invalid).
 *
 * Honest caliber (never overclaim): the badge hint states it grades declaration,
 * not behavior; the signature title states it proves ORIGIN, not safety, and grants
 * NO permission (signature ⊥ permission). An unrated skill (no manifest) renders
 * nothing — exactly "unrated = no badge". Colors reuse the P0-3 science-output token
 * vocabulary so badges and metric strips read as one visual language.
 */
import {
	type LucideIcon,
	Shield,
	ShieldAlert,
	ShieldCheck,
	ShieldQuestion,
} from "lucide-react";
import { type Lang, type TKey, t } from "../lib/i18n";
import type {
	SkillBadge as SkillBadgeData,
	SkillGovernance,
	SkillSignature,
	SkillSignatureStatus,
} from "../lib/types";

const TIER_COLOR: Record<string, string> = {
	green: "var(--color-green)",
	blue: "var(--color-blue)",
	amber: "var(--color-amber)",
	purple: "var(--color-purple)",
};

const SIG_STYLE: Record<
	SkillSignatureStatus,
	{ color: string; icon: LucideIcon; key: TKey }
> = {
	trusted: {
		color: "var(--color-green)",
		icon: ShieldCheck,
		key: "skillSigTrusted",
	},
	unknown_key: {
		color: "var(--color-amber)",
		icon: ShieldQuestion,
		key: "skillSigUnknown",
	},
	demo_key: {
		color: "var(--color-amber)",
		icon: ShieldAlert,
		key: "skillSigDemo",
	},
	unsigned: {
		color: "var(--color-fg-4)",
		icon: Shield,
		key: "skillSigUnsigned",
	},
	invalid: {
		color: "var(--color-red)",
		icon: ShieldAlert,
		key: "skillSigInvalid",
	},
};

function TierPill({
	badge,
	permissions,
	lang,
}: {
	badge: SkillBadgeData;
	permissions?: string[];
	lang: Lang;
}) {
	const color = TIER_COLOR[badge.color] ?? "var(--color-fg-4)";
	const intent =
		permissions && permissions.length > 0
			? `\n${t("skillDeclaredPermissions", lang)}: ${permissions.join(", ")}`
			: "";
	return (
		<span
			className="inline-flex items-center gap-0.5 px-1.5 py-px rounded-full border text-[9.5px] leading-tight flex-shrink-0"
			style={{
				color,
				borderColor: `color-mix(in srgb, ${color} 40%, transparent)`,
				background: `color-mix(in srgb, ${color} 10%, transparent)`,
			}}
			title={`${badge.hint}${intent}`}
		>
			{badge.label}
			{badge.downgraded && (
				<span
					aria-label={t("skillBadgeDowngraded", lang)}
					title={t("skillBadgeDowngraded", lang)}
				>
					↓
				</span>
			)}
		</span>
	);
}

function SigPill({
	signature,
	lang,
}: {
	signature: SkillSignature;
	lang: Lang;
}) {
	const style = SIG_STYLE[signature.status] ?? SIG_STYLE.unsigned;
	const Icon = style.icon;
	const label = t(style.key, lang);
	return (
		<span
			className="inline-flex items-center gap-0.5 px-1 py-px rounded text-[9.5px] leading-tight flex-shrink-0"
			style={{ color: style.color }}
			title={`${label}: ${signature.reason}\n${t("skillSigNote", lang)}`}
		>
			<Icon size={10} />
			{label}
		</span>
	);
}

export function SkillBadge({
	governance,
	lang,
}: {
	governance?: SkillGovernance | null;
	lang: Lang;
}) {
	if (!governance) return null;
	const { badge, signature, permissions } = governance;
	if (!badge && !signature) return null;
	return (
		<span className="inline-flex items-center gap-1 flex-shrink-0">
			{badge && (
				<TierPill badge={badge} permissions={permissions} lang={lang} />
			)}
			{signature && <SigPill signature={signature} lang={lang} />}
		</span>
	);
}
