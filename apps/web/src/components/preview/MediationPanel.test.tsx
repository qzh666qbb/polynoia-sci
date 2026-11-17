import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type {
	CheckpointCard,
	CostSignal,
	InterventionSummary,
	MediatorUtterance,
	RunWarning,
	RunWarningsReport,
} from "../../lib/types";

const state = { lang: "zh" as const };

vi.mock("../../store", () => ({
	useStore: (selector: (snapshot: typeof state) => unknown) => selector(state),
}));

import {
	CheckpointCardView,
	CostSignalChip,
	InterventionRow,
	RunWarningsSection,
	UtteranceRow,
} from "./MediationPanel";

const iv = (over: Partial<InterventionSummary> = {}): InterventionSummary => ({
	id: "iv-1",
	response_id: "resp-1",
	checkpoint_id: "cp-1",
	conv_id: "c1",
	run_id: "r1",
	branch_id: "b1",
	agent_id: "w1",
	turn_id: "turn-1",
	injection_mode: "next_turn",
	status: "queued",
	applied: false,
	failure_reason: null,
	guidance_hash: "h",
	expected_runtime_version: 1,
	expected_lease_epoch: 0,
	queued_at: "2026-11-13T00:00:00Z",
	injected_at: null,
	acknowledged_at: null,
	expires_at: null,
	...over,
});

const card = (over: Partial<CheckpointCard> = {}): CheckpointCard => ({
	checkpoint: {
		id: "cp-1",
		session_id: "s1",
		run_id: "r1",
		branch_id: "b1",
		target_turn_id: "turn-1",
		evidence_bundle_id: null,
		trigger_kind: "policy_requires_human_consent",
		trigger_signature: "policy_requires_human_consent:cp-1",
		severity: "critical",
		score: 1.0,
		rationale_codes: [],
		status: "presented",
		suppression_reason: null,
		created_at: "2026-11-13T00:00:00Z",
	},
	request: {
		id: "req-1",
		title: "需要你的授权",
		situation_summary: "一个操作触发了权限审批，必须由你确认后才能继续。",
		question: "是否授权该操作继续?",
		response_kind: "confirm",
		options: [
			{ id: "approve", label: "授权继续", description: "允许该操作执行" },
			{ id: "deny", label: "拒绝", description: "阻止该操作，保持现状" },
		],
		recommended_option: "deny",
		consequence_summary: "默认不授权。",
		required: true,
		expires_at: null,
	},
	wait: { id: "w1", status: "waiting", wait_kind: "human" },
	status: "presented",
	answered: false,
	applied: false,
	receipt: "presented",
	interventions: [],
	...over,
});

const noop = () => {};
const renderCard = (c: CheckpointCard) =>
	renderToStaticMarkup(
		<CheckpointCardView
			card={c}
			onRespond={noop}
			onDismiss={noop}
			onSnooze={noop}
			onCancelIntervention={noop}
			busy={false}
		/>,
	);

describe("CheckpointCardView · presented", () => {
	it("offers the grounded options plus dismiss/snooze, no receipt badge yet", () => {
		const html = renderCard(card());
		expect(html).toContain("需要你的授权");
		expect(html).toContain("授权继续");
		expect(html).toContain("拒绝");
		expect(html).toContain('data-testid="cp-option"');
		expect(html).toContain('data-testid="cp-dismiss"');
		expect(html).toContain('data-testid="cp-snooze"');
		expect(html).toContain("建议");
		expect(html).not.toContain('data-testid="cp-answered"');
		expect(html).not.toContain('data-testid="cp-applied"');
	});
});

describe("CheckpointCardView · 已回答 ≠ 已应用 (§16.3, §21.5)", () => {
	const answered = card({
		status: "answered",
		answered: true,
		applied: false,
		receipt: "answered",
		checkpoint: { ...card().checkpoint, status: "answered" },
		interventions: [iv({ status: "queued" })],
	});

	it("shows 已回答 and the answered-not-applied hint, never the 已应用 badge", () => {
		const html = renderCard(answered);
		expect(html).toContain('data-testid="cp-answered"');
		expect(html).toContain("已回答");
		expect(html).toContain('data-testid="cp-answered-not-applied"');
		expect(html).toContain("已回答 ≠ 已应用");
		expect(html).not.toContain('data-testid="cp-applied"');
		// answer controls are gone once resolved
		expect(html).not.toContain('data-testid="cp-option"');
	});

	it("renders the queued intervention receipt with a withdraw action", () => {
		const html = renderCard(answered);
		expect(html).toContain('data-testid="mediation-intervention"');
		expect(html).toContain('data-status="queued"');
		expect(html).toContain("已收到，等待安全点");
		expect(html).toContain("已排队 ≠ 已执行");
		expect(html).toContain('data-testid="iv-cancel"');
	});

	it("flips to 已应用 only once acknowledged, dropping the not-applied hint", () => {
		const applied = card({
			status: "answered",
			answered: true,
			applied: true,
			receipt: "applied",
			checkpoint: { ...card().checkpoint, status: "answered" },
			interventions: [
				iv({
					status: "acknowledged",
					applied: true,
					acknowledged_at: "2026-11-13T00:01:00Z",
				}),
			],
		});
		const html = renderCard(applied);
		expect(html).toContain('data-testid="cp-applied"');
		expect(html).toContain("已应用");
		expect(html).toContain("Agent 已确认收到");
		expect(html).not.toContain('data-testid="cp-answered-not-applied"');
		expect(html).not.toContain('data-testid="iv-cancel"');
	});
});

describe("CheckpointCardView · terminal status labels", () => {
	const terminal = (status: CheckpointCard["status"]) =>
		renderCard(
			card({
				status,
				answered: false,
				applied: false,
				receipt: status,
				checkpoint: { ...card().checkpoint, status },
			}),
		);

	it("localizes dismissed/expired/canceled/suppressed rather than leaking the raw status", () => {
		// data-status keeps the raw enum for styling/tests; the visible badge is localized.
		expect(terminal("dismissed")).toContain("已关闭");
		expect(terminal("expired")).toContain("已过期");
		expect(terminal("canceled")).toContain("已取消");
		expect(terminal("suppressed")).toContain("已抑制");
	});
});

describe("InterventionRow · receipt chain", () => {
	const render_ = (s: InterventionSummary["status"], applied = false) =>
		renderToStaticMarkup(
			<InterventionRow iv={iv({ status: s, applied })} onCancel={noop} busy={false} />,
		);

	it("queued waits for a safe point and can be withdrawn", () => {
		const html = render_("queued");
		expect(html).toContain("已收到，等待安全点");
		expect(html).toContain('data-testid="iv-cancel"');
	});

	it("injected reads 已注入给 Worker and can no longer be withdrawn", () => {
		const html = render_("injected", true);
		expect(html).toContain("已注入给 Worker");
		expect(html).not.toContain('data-testid="iv-cancel"');
	});

	it("acknowledged reads Agent 已确认收到", () => {
		expect(render_("acknowledged", true)).toContain("Agent 已确认收到");
	});

	it("canceled reads 已撤回", () => {
		expect(render_("canceled")).toContain("已撤回");
	});
});

describe("UtteranceRow", () => {
	const u = (over: Partial<MediatorUtterance> = {}): MediatorUtterance => ({
		id: "u1",
		session_id: "s1",
		principal_id: "human",
		kind: "progress_answer",
		user_utterance_id: null,
		evidence_bundle_id: "eb1",
		content: "已完成 3/5 个子任务。",
		release_action: "allow",
		confidence: 1.0,
		model_id: "deterministic-shadow",
		prompt_hash: null,
		latency_ms: 12,
		created_at: "2026-11-13T00:00:00Z",
		...over,
	});

	it("renders the released content and marks the deterministic engine honestly", () => {
		const html = renderToStaticMarkup(<UtteranceRow u={u()} />);
		expect(html).toContain("已完成 3/5 个子任务。");
		expect(html).toContain("基于冻结证据");
		expect(html).toContain("确定性回退");
	});

	it("shows a live model id verbatim rather than claiming a fixed engine", () => {
		const html = renderToStaticMarkup(<UtteranceRow u={u({ model_id: "gpt-4o" })} />);
		expect(html).toContain("gpt-4o");
		expect(html).not.toContain("确定性回退");
	});
});

describe("CostSignalChip · read-only hint (CogitoAgent P0-3)", () => {
	const sig = (over: Partial<CostSignal> = {}): CostSignal => ({
		conv_id: "c1",
		day: "2026-11-13",
		kind: "cost_deviation",
		severity: "warning",
		current_cost_usd: 0.1,
		baseline_median_usd: 0.01,
		ratio: 10,
		threshold: 3,
		sample_size: 3,
		note: "只读提示：今日成本显著高于历史中位数，不阻断执行",
		...over,
	});

	it("renders the deviation ratio and the does-not-block hint", () => {
		const html = renderToStaticMarkup(<CostSignalChip signal={sig()} lang="zh" />);
		expect(html).toContain('data-testid="mediation-cost-signal"');
		expect(html).toContain("成本偏离提示");
		expect(html).toContain("10×");
		expect(html).toContain("不阻断执行");
		expect(html).toContain("历史中位数");
	});

	it("never renders a blocking/action control — it is a hint, not a gate", () => {
		const html = renderToStaticMarkup(<CostSignalChip signal={sig()} lang="zh" />);
		expect(html).not.toContain("<button");
		expect(html).not.toContain("cp-option");
	});
});

describe("RunWarningsSection · read-only inference (NodeVerdict P1-3)", () => {
	const warning = (over: Partial<RunWarning> = {}): RunWarning => ({
		op_id: "attempt-1",
		parent_id: null,
		score: 1.0,
		seed: 0.85,
		blame: 0.0,
		severity: "critical",
		ratio: null,
		duration_ms: null,
		open: false,
		error: true,
		status: "failed",
		confidence: 0.95,
		band: "inferred",
		reason_codes: ["blame_inference"],
		...over,
	});
	const report = (over: Partial<RunWarningsReport> = {}): RunWarningsReport => ({
		kind: "long_run_warnings",
		conv_id: "c1",
		run_id: "r1",
		baseline_ms: 250,
		window_ms: 10000,
		percentile: 25,
		closed_count: 3,
		open_count: 1,
		evidence_confidence: 1.0,
		warnings: [warning()],
		skipped_events: 0,
		overflow: false,
		rules_version: "long-run-observer/v1",
		labels: ["预警是因果推断不是事实"],
		...over,
	});
	const render_ = (r: RunWarningsReport) =>
		renderToStaticMarkup(<RunWarningsSection report={r} lang="zh" />);

	it("renders the title, the does-not-block hint and a warning row", () => {
		const html = render_(report());
		expect(html).toContain('data-testid="mediation-run-warnings"');
		expect(html).toContain("长运行预警");
		expect(html).toContain("不阻断执行");
		expect(html).toContain('data-testid="run-warning"');
		expect(html).toContain("attempt-1");
	});

	it("every warning badge is inferred, never fact (P0-4 ceiling)", () => {
		const html = render_(report());
		expect(html).toContain('data-testid="confidence-badge"');
		expect(html).toContain('data-band="inferred"');
		expect(html).not.toContain('data-band="fact"');
	});

	it("an open op shows 挂起中 + 时长未知, never a fabricated 0ms", () => {
		const html = render_(
			report({
				baseline_ms: null,
				closed_count: 0,
				evidence_confidence: 0,
				warnings: [warning({ open: true, error: false, severity: "warning", duration_ms: null })],
			}),
		);
		expect(html).toContain("挂起中");
		expect(html).toContain("时长未知");
		expect(html).not.toContain("0 ms");
	});

	it("a failed op reads critical severity", () => {
		const html = render_(report());
		expect(html).toContain('data-severity="critical"');
		expect(html).toContain("严重");
	});

	it("hidden entirely when there are no warnings", () => {
		expect(render_(report({ warnings: [] }))).toBe("");
	});

	it("names the lossy overflow degradation rather than silently truncating", () => {
		const html = render_(report({ overflow: true }));
		expect(html).toContain('data-testid="run-warnings-overflow"');
		expect(html).toContain("有损降级");
	});

	it("never renders a blocking/action control — it is a hint, not a gate", () => {
		const html = render_(report());
		expect(html).not.toContain("<button");
		expect(html).not.toContain("cp-option");
	});
});