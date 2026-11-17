import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { analyzeTraceText } from "../../lib/streaming/traceAnalyzer";

const mocks = vi.hoisted(() => ({
	store: { lang: "zh" as "zh" | "en" },
	hook: {
		state: {
			status: "idle",
			progress: null,
			result: null,
			error: null,
			fileName: null,
			streamed: false,
		} as {
			status: string;
			progress: { ratio: number; bytesRead: number; eventCount: number } | null;
			result: ReturnType<typeof analyzeTraceText> | null;
			error: string | null;
			fileName: string | null;
			streamed: boolean;
		},
		analyze: () => {},
		reset: () => {},
	},
}));

vi.mock("../../store", () => ({
	useStore: (selector: (s: typeof mocks.store) => unknown) => selector(mocks.store),
}));
vi.mock("../../lib/streaming/useStreamingTraceFile", () => ({
	useStreamingTraceFile: () => mocks.hook,
}));

import { TraceImportPanel } from "./TraceImportPanel";

const render = () => renderToStaticMarkup(<TraceImportPanel />);
const setState = (over: Partial<typeof mocks.hook.state>) => {
	mocks.hook.state = { status: "idle", progress: null, result: null, error: null, fileName: null, streamed: false, ...over };
};

const closedEvents = [
	{ op_id: "a", phase: "start", ts_ms: 100, lane: "root", label: "A" },
	{ op_id: "b", phase: "start", ts_ms: 150, lane: "w1", parent_id: "a" },
	{ op_id: "b", phase: "end", ts_ms: 250, status: "completed" },
	{ op_id: "a", phase: "end", ts_ms: 400, status: "completed" },
];

describe("TraceImportPanel · idle", () => {
	it("offers the picker + the external-only boundary hint, no stats yet", () => {
		setState({ status: "idle" });
		const html = render();
		expect(html).toContain('data-testid="trace-import-pick"');
		expect(html).toContain('data-testid="trace-import-input"');
		expect(html).toContain("不替换 SQLite 台账读取路径");
		expect(html).toContain("选择或拖入一个 .json 外部 trace 文件");
		expect(html).not.toContain('data-testid="trace-import-stats"');
	});
});

describe("TraceImportPanel · aggregate first, detail on demand", () => {
	it("renders FULL aggregate stats + histogram + lanes, but NOT the waterfall until toggled", () => {
		setState({ status: "done", fileName: "trace.json", result: analyzeTraceText(JSON.stringify(closedEvents)) });
		const html = render();
		expect(html).toContain('data-testid="trace-import-stats"');
		expect(html).toContain('data-testid="trace-import-durations"');
		expect(html).toContain('data-testid="trace-import-lanes"');
		expect(html).toContain("事件数组（流式）");
		expect(html).toContain("聚合先行 · 明细按需");
		expect(html).toContain('data-testid="trace-import-toggle-detail"');
		expect(html).toContain("显示瀑布明细");
		// detail is on demand — not rendered in the initial aggregate-first view
		expect(html).not.toContain('data-testid="trace-import-detail"');
		// not truncated → no lossy banner
		expect(html).not.toContain('data-testid="trace-import-truncated"');
	});

	it("surfaces the external-view honesty label (closed=fact, open=inferred, never fake 0)", () => {
		setState({ status: "done", result: analyzeTraceText(JSON.stringify(closedEvents)) });
		const html = render();
		expect(html).toContain("外部文件视图 · 非治理投影");
		expect(html).toContain("未闭合=推断");
		expect(html).toContain("不伪造 0");
	});

	it("names retained-cap truncation while aggregates still cover the full stream", () => {
		const many: unknown[] = [];
		for (let i = 0; i < 6; i++) {
			many.push({ op_id: `s${i}`, phase: "start", ts_ms: i * 10 });
			many.push({ op_id: `s${i}`, phase: "end", ts_ms: i * 10 + 5 });
		}
		setState({ status: "done", result: analyzeTraceText(JSON.stringify(many), { retainedCap: 2 }) });
		const html = render();
		expect(html).toContain('data-testid="trace-import-truncated"');
		expect(html).toContain("聚合统计仍覆盖全量");
		expect(html).toContain("非静默截断");
	});

	it("labels an OTel object root as parsed-in-full, not streamed (supported, not rejected)", () => {
		const otel = { resourceSpans: [{ scopeSpans: [{ spans: [{ spanId: "s1", name: "op", startTimeUnixNano: 1e9, endTimeUnixNano: 2e9 }] }] }] };
		setState({ status: "done", result: analyzeTraceText(JSON.stringify(otel)) });
		const html = render();
		expect(html).toContain("OTel 对象（整体解析，非流式）");
	});
});

describe("TraceImportPanel · loading / error", () => {
	it("shows the Worker streaming progress with bytes read", () => {
		setState({ status: "loading", streamed: true, fileName: "big.json", progress: { ratio: 0.42, bytesRead: 8_000_000, eventCount: 1234 } });
		const html = render();
		expect(html).toContain('data-testid="trace-import-progress"');
		expect(html).toContain("Worker 流式解析中");
		expect(html).toContain("8.0MB");
		expect(html).toContain("1234");
	});

	it("shows the fast-path label for a small file", () => {
		setState({ status: "loading", streamed: false, progress: null });
		expect(render()).toContain("快速解析（小文件）");
	});

	it("renders an honest error banner with the message", () => {
		setState({ status: "error", error: "unrecognized trace object", fileName: "bad.json" });
		const html = render();
		expect(html).toContain('data-testid="trace-import-error"');
		expect(html).toContain("导入失败");
		expect(html).toContain("unrecognized trace object");
	});
});