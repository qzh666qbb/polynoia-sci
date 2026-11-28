import { ChevronDown } from "lucide-react";
import type { SelectHTMLAttributes } from "react";

/** Themed native select: appearance-none with a palette-colored chevron pinned
 * to a fixed right inset, so the arrow never collides with the label text the
 * way OS-drawn arrows do inside our tight px-2.5 fields. Layout classes
 * (w-full / max-w-* / flex-1) go on the wrapper via className; the field itself
 * always fills the wrapper. */
export function Select({
	className = "",
	children,
	...rest
}: SelectHTMLAttributes<HTMLSelectElement>) {
	return (
		<div className={`group relative inline-block align-middle ${className}`}>
			<select
				{...rest}
				className="w-full appearance-none pl-2.5 pr-7 py-1.5 rounded-lg border border-[var(--color-line-strong)] bg-[var(--color-bg)] text-[12px] text-[var(--color-fg)] cursor-pointer outline-none focus:border-[var(--color-accent)] transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
			>
				{children}
			</select>
			<ChevronDown
				size={13}
				aria-hidden
				className="pointer-events-none absolute right-2 top-1/2 -translate-y-1/2 text-[var(--color-fg-4)] transition-colors group-focus-within:text-[var(--color-accent)] group-hover:text-[var(--color-fg-2)]"
			/>
		</div>
	);
}