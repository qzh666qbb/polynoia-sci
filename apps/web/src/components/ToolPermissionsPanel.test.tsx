import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
	type ApprovalMode,
	type ToolApproval,
	type ToolPermissionsSnapshot,
	api,
} from "../lib/api";
import { type Lang, t } from "../lib/i18n";
import {
	ToolPermissionsAlerts,
	ToolPermissionsMenu,
	ToolPermissionsModeList,
	type ToolPermissionsState,
	createToolPermissionsSession,
} from "./ToolPermissionsPanel";

const runtime = vi.hoisted(() => ({ lang: "zh" as Lang }));
vi.mock("../store", () => ({
	useStore: (
		selector: (state: {
			lang: Lang;
			agents: { id: string; name: string }[];
		}) => unknown,
	) =>
		selector({
			lang: runtime.lang,
			agents: [{ id: "agent-1", name: "Alice" }],
		}),
}));
vi.mock("../lib/runtime-config", () => ({ getServerHttpBase: () => "" }));

const command = `printf '${"full command argument ".repeat(200)}END-OF-COMMAND' && cat /host/private.txt`;
const approval: ToolApproval = {
	id: "approval-1",
	conv_id: "conv-1",
	agent_id: "agent-1",
	tool_name: "run_shell",
	args: {
		command,
		cwd: "/workspace",
		nested: { flags: ["--all", "--verbose"] },
	},
	mode: "auto",
	reason: "shell_command",
	status: "pending",
	created_at: "2026-11-01T00:00:00Z",
	expires_at: "2026-11-01T00:10:00Z",
};
const snapshot = (
	mode: ApprovalMode = "auto",
	pending: ToolApproval[] = [],
): ToolPermissionsSnapshot => ({
	mode,
	sandbox: "workspace-only",
	pending,
});
const initial = (): ToolPermissionsState => ({
	snapshot: null,
	loading: true,
	busy: false,
	loadError: null,
	actionError: null,
});
function deferred<T>() {
	let resolve!: (value: T) => void;
	let reject!: (error: unknown) => void;
	const promise = new Promise<T>((yes, no) => {
		resolve = yes;
		reject = no;
	});
	return { promise, resolve, reject };
}
const sessions: ReturnType<typeof createToolPermissionsSession>[] = [];
function mount(convId = "conv-1") {
	let state = initial();
	const changed = vi.fn((next: ToolPermissionsState) => {
		state = next;
	});
	const session = createToolPermissionsSession(convId, changed);
	sessions.push(session);
	return {
		session,
		changed,
		get state() {
			return state;
		},
	};
}
const flush = () => vi.advanceTimersByTimeAsync(0);
function render(state: ToolPermissionsState, lang: Lang = "zh") {
	return renderToStaticMarkup(
		<ToolPermissionsAlerts
			convId="conv-1"
			state={state}
			lang={lang}
			agents={[{ id: "agent-1", name: "Alice" }]}
			onDecision={() => undefined}
		/>,
	);
}
function menu(state: ToolPermissionsState, lang: Lang = "zh") {
	return renderToStaticMarkup(
		<ToolPermissionsMenu
			state={state}
			lang={lang}
			onModeChange={() => undefined}
		/>,
	);
}
function modeList(mode: ApprovalMode | null, lang: Lang = "zh") {
	return renderToStaticMarkup(
		<ToolPermissionsModeList
			mode={mode}
			lang={lang}
			busy={false}
			onPick={() => undefined}
		/>,
	);
}

beforeEach(() => {
	vi.useFakeTimers();
	runtime.lang = "zh";
	vi.spyOn(api, "getToolPermissions").mockResolvedValue(snapshot());
	vi.spyOn(api, "updateToolPermissions").mockResolvedValue(snapshot("manual"));
	vi.spyOn(api, "decideToolApproval").mockResolvedValue({
		...approval,
		status: "approved",
	});
	vi.stubGlobal("window", { confirm: vi.fn(() => true) });
});
afterEach(() => {
	for (const session of sessions.splice(0)) session.stop();
	vi.clearAllTimers();
	vi.useRealTimers();
	vi.restoreAllMocks();
	vi.unstubAllGlobals();
});

describe("tool permissions rendering (ReactDOM, no testing-library)", () => {
	it.each([
		["zh", "每次询问", "自动审批", "完全访问"],
		["en", "Ask each time", "Auto approve", "Full access"],
	] as const)(
		"renders %s mode labels, hints and warning in the dropdown list",
		(lang, manual, auto, full) => {
			runtime.lang = lang;
			const html = modeList(null, lang);
			for (const text of [manual, auto, full]) expect(html).toContain(text);
			expect(html).toContain(t("toolPermissionsScope", lang));
			expect(html).toContain(t("toolPermissionsWarning", lang));
			for (const key of [
				"toolPermissionsManualHint",
				"toolPermissionsAutoHint",
				"toolPermissionsFullAccessHint",
			] as const) {
				expect(html).toContain(t(key, lang));
			}
			// While no snapshot exists the trigger must not pretend a mode.
			const trigger = menu({ ...initial(), loading: false }, lang);
			expect(trigger).toContain(t("toolPermissionsWaiting", lang));
			expect(trigger).toContain('disabled=""');
			expect(trigger).not.toContain(auto);
			expect(menu(initial(), lang)).toContain(t("loading", lang));
		},
	);

	it("trigger reflects the active mode and flags full access as danger", () => {
		const auto = menu(
			{ ...initial(), loading: false, snapshot: snapshot("auto") },
			"zh",
		);
		expect(auto).toContain(t("toolPermissionsAuto", "zh"));
		expect(auto).not.toContain("var(--color-red)");
		const full = menu(
			{ ...initial(), loading: false, snapshot: snapshot("full_access") },
			"zh",
		);
		expect(full).toContain(t("toolPermissionsFullAccess", "zh"));
		expect(full).toContain("var(--color-red)");
		const checked = modeList("full_access", "zh");
		expect(checked).toContain('aria-checked="true"');
	});

	it("alerts surface stays hidden until there is an error or a pending approval", () => {
		expect(
			render({ ...initial(), loading: false, snapshot: snapshot("auto") }),
		).toBe("");
		expect(
			render({
				...initial(),
				loading: false,
				snapshot: snapshot("auto", [approval]),
			}),
		).toContain("run_shell");
	});

	it.each(["zh", "en"] as const)(
		"renders agent, localized reason and ALL arguments in %s",
		(lang) => {
			const html = render(
				{
					...initial(),
					loading: false,
					snapshot: snapshot("auto", [approval]),
				},
				lang,
			);
			expect(html).toContain("run_shell");
			expect(html).toContain("Alice");
			expect(html).toContain(t("toolReasonShellCommand", lang));
			expect(html).toContain(
				renderToStaticMarkup(JSON.stringify(approval.args, null, 2)),
			);
			expect(html).toContain("END-OF-COMMAND");
			expect(html).toContain(t("toolPermissionsArgs", lang));
			expect(html).toContain("max-h-[40vh]");
			expect(html).toContain("max-h-40 max-w-full overflow-auto");
			expect(html).toContain("min-h-11");
			expect(html.match(/<button /g)).toHaveLength(2);
			expect(html).toContain(t("toolPermissionsAllowOnce", lang));
			expect(html).toContain(t("toolPermissionsReject", lang));
		},
	);

	it("maps every stable backend reason in both languages, with a safe unknown-code fallback", () => {
		const reasons = {
			read_only: "toolReasonReadOnly",
			collaboration: "toolReasonCollaboration",
			workspace_edit: "toolReasonWorkspaceEdit",
			shell_command: "toolReasonShellCommand",
			sensitive_path: "toolReasonSensitivePath",
			unknown_tool: "toolReasonUnknownTool",
			process_control: "toolReasonProcessControl",
			conflict_write: "toolReasonConflictWrite",
			unrestricted: "toolReasonUnrestricted",
		} as const;
		for (const lang of ["zh", "en"] as const) {
			for (const [reason, key] of Object.entries(reasons)) {
				expect(
					render(
						{
							...initial(),
							snapshot: snapshot("auto", [{ ...approval, reason }]),
						},
						lang,
					),
				).toContain(t(key, lang));
			}
			expect(
				render(
					{
						...initial(),
						snapshot: snapshot("auto", [
							{ ...approval, reason: "future_code" },
						]),
					},
					lang,
				),
			).toContain(
				t("toolReasonOther", lang).replace("{reason}", "future_code"),
			);
		}
	});

	it("hides all terminal statuses and other-conversation approvals", () => {
		const terminal = (
			["approved", "rejected", "expired", "cancelled", "consumed"] as const
		).map((status) => ({ ...approval, id: status, status }));
		const html = render({
			...initial(),
			snapshot: snapshot("auto", [
				...terminal,
				{ ...approval, conv_id: "other" },
			]),
		});
		expect(html).not.toContain("run_shell");
		expect(html).not.toContain("<button");
	});
});

describe("tool permissions session used by the panel", () => {
	it.each(["zh", "en"] as const)(
		"cancelling Full access in %s never writes",
		async (lang) => {
			const panel = mount();
			await flush();
			vi.mocked(window.confirm).mockReturnValue(false);
			await panel.session.changeMode("full_access", lang);
			expect(window.confirm).toHaveBeenCalledWith(
				`${t("toolPermissionsConfirmFullAccess", lang)}\n\n${t("toolPermissionsWarning", lang)}`,
			);
			expect(api.updateToolPermissions).not.toHaveBeenCalled();
			expect(panel.state.snapshot?.mode).toBe("auto");
			expect(panel.state.busy).toBe(false);
		},
	);

	it("sends the explicit confirmation flag and waits for PATCH success to show Full access", async () => {
		const panel = mount();
		await flush();
		const patch = deferred<ToolPermissionsSnapshot>();
		vi.mocked(api.updateToolPermissions).mockReturnValue(patch.promise);
		const writing = panel.session.changeMode("full_access", "zh");
		expect(api.updateToolPermissions).toHaveBeenCalledWith("conv-1", {
			mode: "full_access",
			confirm_full_access: true,
		});
		expect(panel.state.snapshot?.mode).toBe("auto");
		expect(menu(panel.state)).toContain(t("toolPermissionsAuto", "zh"));
		expect(panel.state.busy).toBe(true);
		vi.mocked(api.getToolPermissions).mockResolvedValue(
			snapshot("full_access"),
		);
		patch.resolve(snapshot("full_access"));
		await writing;
		await flush();
		expect(panel.state.snapshot?.mode).toBe("full_access");
	});

	it("sends manual/auto without a confirmation flag or dialog", async () => {
		const panel = mount();
		await flush();
		vi.mocked(api.getToolPermissions).mockResolvedValue(snapshot("manual"));
		await panel.session.changeMode("manual", "en");
		await flush();
		expect(api.updateToolPermissions).toHaveBeenLastCalledWith("conv-1", {
			mode: "manual",
		});
		vi.mocked(api.updateToolPermissions).mockResolvedValue(snapshot());
		vi.mocked(api.getToolPermissions).mockResolvedValue(snapshot());
		await panel.session.changeMode("auto", "en");
		expect(api.updateToolPermissions).toHaveBeenLastCalledWith("conv-1", {
			mode: "auto",
		});
		expect(window.confirm).not.toHaveBeenCalled();
	});

	it("keeps the confirmed mode on failure and preserves the visible write error through successful polls", async () => {
		const panel = mount();
		await flush();
		vi.mocked(api.updateToolPermissions).mockRejectedValue(
			new Error("permission denied"),
		);
		await panel.session.changeMode("full_access", "en");
		await vi.advanceTimersByTimeAsync(2000);
		expect(panel.state.snapshot?.mode).toBe("auto");
		expect(panel.state.actionError).toBe("permission denied");
		expect(render(panel.state, "en")).toContain('role="alert"');
		expect(render(panel.state, "en")).toContain("permission denied");
	});

	it.each(["approve", "reject"] as const)(
		"keeps a card until the %s decision succeeds",
		async (decision) => {
			vi.mocked(api.getToolPermissions).mockResolvedValue(
				snapshot("auto", [approval]),
			);
			const panel = mount();
			await flush();
			const response = deferred<ToolApproval>();
			vi.mocked(api.decideToolApproval).mockReturnValue(response.promise);
			const writing = panel.session.decide(approval.id, decision);
			expect(api.decideToolApproval).toHaveBeenCalledWith(
				"conv-1",
				"approval-1",
				decision,
			);
			expect(panel.state.snapshot?.pending).toEqual([approval]);
			vi.mocked(api.getToolPermissions).mockResolvedValue(snapshot());
			response.resolve({
				...approval,
				status: decision === "approve" ? "approved" : "rejected",
			});
			await writing;
			await flush();
			expect(panel.state.snapshot?.pending).toEqual([]);
			expect(panel.state.snapshot?.mode).toBe("auto");
		},
	);

	it("retains a failed approval and its error so the user can retry", async () => {
		vi.mocked(api.getToolPermissions).mockResolvedValue(
			snapshot("auto", [approval]),
		);
		vi.mocked(api.decideToolApproval).mockRejectedValue(
			new Error("decision failed"),
		);
		const panel = mount();
		await flush();
		await panel.session.decide(approval.id, "approve");
		await flush();
		expect(panel.state.snapshot?.pending).toEqual([approval]);
		expect(panel.state.busy).toBe(false);
		expect(render(panel.state)).toContain("decision failed");
	});

	it("GETs immediately, waits two seconds after settlement and never overlaps GETs", async () => {
		const first = deferred<ToolPermissionsSnapshot>();
		vi.mocked(api.getToolPermissions).mockReturnValueOnce(first.promise);
		mount();
		expect(api.getToolPermissions).toHaveBeenCalledTimes(1);
		await vi.advanceTimersByTimeAsync(10000);
		expect(api.getToolPermissions).toHaveBeenCalledTimes(1);
		first.resolve(snapshot());
		await flush();
		await vi.advanceTimersByTimeAsync(1999);
		expect(api.getToolPermissions).toHaveBeenCalledTimes(1);
		await vi.advanceTimersByTimeAsync(1);
		expect(api.getToolPermissions).toHaveBeenCalledTimes(2);
	});

	it("silently retries a virtual DM's 404 without pretending auto is confirmed", async () => {
		vi.mocked(api.getToolPermissions).mockRejectedValueOnce(
			Object.assign(new Error("not found"), { status: 404 }),
		);
		const panel = mount();
		await flush();
		expect(panel.state.snapshot).toBeNull();
		expect(panel.state.loadError).toBeNull();
		expect(render(panel.state)).not.toContain('role="alert"');
		expect(menu(panel.state)).toContain(t("toolPermissionsWaiting", "zh"));
		await panel.session.changeMode("manual", "zh");
		expect(api.updateToolPermissions).not.toHaveBeenCalled();
		await vi.advanceTimersByTimeAsync(2000);
		expect(panel.state.snapshot?.mode).toBe("auto");
	});

	it("shows non-404 load errors and clears them only after a successful poll", async () => {
		vi.mocked(api.getToolPermissions).mockRejectedValueOnce(
			new Error("server unavailable"),
		);
		const panel = mount();
		await flush();
		expect(render(panel.state, "en")).toContain("server unavailable");
		await vi.advanceTimersByTimeAsync(2000);
		expect(panel.state.loadError).toBeNull();
	});

	it.each(["patch", "decide"] as const)(
		"does not let a stale poll overwrite a successful %s",
		async (action) => {
			vi.mocked(api.getToolPermissions).mockResolvedValue(
				snapshot("auto", [approval]),
			);
			const panel = mount();
			await flush();
			const stale = deferred<ToolPermissionsSnapshot>();
			vi.mocked(api.getToolPermissions).mockReturnValueOnce(stale.promise);
			await vi.advanceTimersByTimeAsync(2000);
			if (action === "patch") await panel.session.changeMode("manual", "zh");
			else await panel.session.decide(approval.id, "approve");
			const confirmed = panel.state.snapshot;
			stale.resolve(snapshot("full_access", [approval]));
			await flush();
			expect(panel.state.snapshot).toBe(confirmed);
			expect(api.getToolPermissions).toHaveBeenCalledTimes(2);
		},
	);

	it("suppresses stale poll errors, serializes writes and pauses polls during mutation", async () => {
		vi.mocked(api.getToolPermissions).mockResolvedValue(
			snapshot("auto", [approval]),
		);
		const panel = mount();
		await flush();
		const stale = deferred<ToolPermissionsSnapshot>();
		const patch = deferred<ToolPermissionsSnapshot>();
		vi.mocked(api.getToolPermissions).mockReturnValueOnce(stale.promise);
		await vi.advanceTimersByTimeAsync(2000);
		vi.mocked(api.updateToolPermissions).mockReturnValue(patch.promise);
		const writing = panel.session.changeMode("manual", "zh");
		await panel.session.changeMode("full_access", "zh");
		await panel.session.decide(approval.id, "reject");
		expect(api.updateToolPermissions).toHaveBeenCalledTimes(1);
		expect(api.decideToolApproval).not.toHaveBeenCalled();
		expect(window.confirm).not.toHaveBeenCalled();
		stale.reject(new Error("obsolete poll error"));
		await vi.advanceTimersByTimeAsync(6000);
		expect(panel.state.loadError).toBeNull();
		expect(api.getToolPermissions).toHaveBeenCalledTimes(2);
		vi.mocked(api.getToolPermissions).mockResolvedValue(snapshot("manual"));
		patch.resolve(snapshot("manual"));
		await writing;
		await flush();
		expect(api.getToolPermissions).toHaveBeenCalledTimes(3);
		expect(panel.state.snapshot?.mode).toBe("manual");
	});

	it.each(["get", "patch", "decide"] as const)(
		"ignores the old conversation's late %s and stops polling after unmount",
		async (action) => {
			const lateGet = deferred<ToolPermissionsSnapshot>();
			const latePatch = deferred<ToolPermissionsSnapshot>();
			const lateDecision = deferred<ToolApproval>();
			vi.mocked(api.getToolPermissions).mockResolvedValue(
				snapshot("auto", [approval]),
			);
			if (action === "get")
				vi.mocked(api.getToolPermissions).mockReturnValueOnce(lateGet.promise);
			const old = mount();
			await flush();
			let writing: Promise<void> | undefined;
			if (action === "patch") {
				vi.mocked(api.updateToolPermissions).mockReturnValue(latePatch.promise);
				writing = old.session.changeMode("manual", "zh");
			} else if (action === "decide") {
				vi.mocked(api.decideToolApproval).mockReturnValue(lateDecision.promise);
				writing = old.session.decide(approval.id, "approve");
			}
			old.session.stop();
			const notifications = old.changed.mock.calls.length;
			vi.mocked(api.getToolPermissions).mockResolvedValue(
				snapshot("full_access"),
			);
			const next = mount("conv-2");
			await flush();
			lateGet.resolve(snapshot("manual", [approval]));
			latePatch.resolve(snapshot("manual", [approval]));
			lateDecision.resolve({ ...approval, status: "approved" });
			await writing;
			await flush();
			expect(old.changed).toHaveBeenCalledTimes(notifications);
			expect(next.state.snapshot).toEqual(snapshot("full_access"));
			next.session.stop();
			const reads = vi.mocked(api.getToolPermissions).mock.calls.length;
			await vi.advanceTimersByTimeAsync(10000);
			expect(api.getToolPermissions).toHaveBeenCalledTimes(reads);
		},
	);
});

describe("tool permission HTTP contract", () => {
	it("uses the exact GET, PATCH and decision paths and bodies", async () => {
		vi.restoreAllMocks();
		const fetchMock = vi
			.fn()
			.mockResolvedValue(
				new Response(JSON.stringify(snapshot()), { status: 200 }),
			);
		vi.stubGlobal("fetch", fetchMock);
		await expect(api.getToolPermissions("conv/1")).resolves.toEqual(snapshot());
		expect(fetchMock.mock.calls[0][0]).toBe(
			"/api/conversations/conv%2F1/tool-permissions",
		);
		fetchMock.mockResolvedValueOnce(
			new Response(JSON.stringify(snapshot("full_access")), { status: 200 }),
		);
		await expect(
			api.updateToolPermissions("conv/1", {
				mode: "full_access",
				confirm_full_access: true,
			}),
		).resolves.toEqual(snapshot("full_access"));
		expect(fetchMock.mock.calls[1]).toEqual([
			"/api/conversations/conv%2F1/tool-permissions",
			expect.objectContaining({
				method: "PATCH",
				body: JSON.stringify({
					mode: "full_access",
					confirm_full_access: true,
				}),
			}),
		]);
		for (const decision of ["approve", "reject"] as const) {
			fetchMock.mockResolvedValueOnce(
				new Response(JSON.stringify({ ...approval, status: "consumed" }), {
					status: 200,
				}),
			);
			await expect(
				api.decideToolApproval("conv/1", "approval/1", decision),
			).resolves.toMatchObject({ status: "consumed" });
			expect(fetchMock).toHaveBeenLastCalledWith(
				"/api/conversations/conv%2F1/tool-approvals/approval%2F1/decide",
				expect.objectContaining({
					method: "POST",
					body: JSON.stringify({ decision }),
				}),
			);
		}
	});

	it("preserves HTTP status for precise silent-404 handling", async () => {
		vi.restoreAllMocks();
		vi.stubGlobal(
			"fetch",
			vi.fn().mockResolvedValue(
				new Response(JSON.stringify({ detail: "Conversation missing" }), {
					status: 404,
				}),
			),
		);
		await expect(api.getToolPermissions("new-dm")).rejects.toMatchObject({
			status: 404,
			message: "Conversation missing",
		});
	});
});
