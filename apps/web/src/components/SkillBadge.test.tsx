import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { SkillGovernance, SkillSignatureStatus } from "../lib/types";
import { SkillBadge } from "./SkillBadge";

// renderToStaticMarkup keeps these tests jsdom-free — SkillBadge is a pure
// presentational component (no hooks/store), so static markup asserts the honest
// four-level badge + signature/trust indicator and their caliber titles.

function gov(overrides: Partial<SkillGovernance> = {}): SkillGovernance {
	return {
		version: "1.0.0",
		tier: "research",
		badge: {
			tier: "research",
			label: "科研级",
			color: "green",
			severity_key: "scienceSeverityOk",
			hint: "按声明结构判定,非科学验证",
			downgraded: false,
		},
		signature: null,
		...overrides,
	};
}

function sig(status: SkillSignatureStatus) {
	return {
		status,
		valid: status !== "unsigned" && status !== "invalid",
		trusted: status === "trusted",
		needs_trust_confirmation: status === "unsigned" || status === "unknown_key",
		fingerprint: "ed25519:abc",
		reason: "test reason",
	};
}

describe("SkillBadge", () => {
	it("renders nothing without governance", () => {
		expect(renderToStaticMarkup(<SkillBadge lang="zh" />)).toBe("");
		expect(
			renderToStaticMarkup(<SkillBadge governance={null} lang="zh" />),
		).toBe("");
	});

	it("renders nothing when unrated (no badge, no signature)", () => {
		const markup = renderToStaticMarkup(
			<SkillBadge
				governance={gov({ tier: "unrated", badge: null, signature: null })}
				lang="zh"
			/>,
		);
		expect(markup).toBe("");
	});

	it("research badge shows label + green + caliber hint, no downgrade", () => {
		const markup = renderToStaticMarkup(
			<SkillBadge governance={gov()} lang="zh" />,
		);
		expect(markup).toContain("科研级");
		expect(markup).toContain("var(--color-green)");
		expect(markup).toContain("按声明结构判定,非科学验证");
		expect(markup).not.toContain("↓");
	});

	it("downgraded badge shows ↓ marker + reason", () => {
		const markup = renderToStaticMarkup(
			<SkillBadge
				governance={gov({
					tier: "quasi-research",
					badge: {
						tier: "quasi-research",
						label: "准科研级",
						color: "blue",
						severity_key: "reproSeverityInfo",
						hint: "按声明结构判定,非科学验证;claimed research but missing reproducibility flag",
						downgraded: true,
					},
				})}
				lang="zh"
			/>,
		);
		expect(markup).toContain("准科研级");
		expect(markup).toContain("var(--color-blue)");
		expect(markup).toContain("↓");
		expect(markup).toContain("missing reproducibility flag");
	});

	it("localizes the badge label via the server-provided lang", () => {
		const markup = renderToStaticMarkup(
			<SkillBadge
				governance={gov({
					badge: {
						tier: "research",
						label: "research",
						color: "green",
						severity_key: "scienceSeverityOk",
						hint: "graded from declaration, not verified science",
						downgraded: false,
					},
				})}
				lang="en"
			/>,
		);
		expect(markup).toContain(">research<");
	});

	it("declared permissions appear in the badge title as intent, not grants", () => {
		const markup = renderToStaticMarkup(
			<SkillBadge
				governance={gov({ permissions: ["Bash", "Read"] })}
				lang="zh"
			/>,
		);
		expect(markup).toContain("声明意图: Bash, Read");
	});

	it.each([
		["trusted", "签名可信", "var(--color-green)"],
		["unknown_key", "未知签名键", "var(--color-amber)"],
		["demo_key", "演示密钥", "var(--color-amber)"],
		["unsigned", "未签名", "var(--color-fg-4)"],
		["invalid", "签名无效", "var(--color-red)"],
	] as const)(
		"signature %s shows label + color + honest note",
		(status, label, color) => {
			const markup = renderToStaticMarkup(
				<SkillBadge
					governance={gov({ badge: null, signature: sig(status) })}
					lang="zh"
				/>,
			);
			expect(markup).toContain(label);
			expect(markup).toContain(color);
			// signature ⊥ permission: the title always carries the honest caliber.
			expect(markup).toContain("签名只证来源,不证行为安全;不授予任何权限");
			expect(markup).toContain("test reason");
		},
	);

	it("renders both badge and signature together", () => {
		const markup = renderToStaticMarkup(
			<SkillBadge governance={gov({ signature: sig("trusted") })} lang="zh" />,
		);
		expect(markup).toContain("科研级");
		expect(markup).toContain("签名可信");
	});
});
