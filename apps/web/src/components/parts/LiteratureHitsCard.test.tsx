import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { LiteratureSearchHit, ToolCallPayload } from "../../lib/types";
import { useStore } from "../../store";
import { LiteratureHitsCard } from "./LiteratureHitsCard";
import { extractLiteratureHits } from "./ToolCallPart";

const hit: LiteratureSearchHit = {
	score: 0.615,
	chunk_id: "c1",
	literature_id: "lit1",
	title: "Attention Is All You Need",
	authors: ["Vaswani", "Shazeer"],
	year: 2017,
	page: 2,
	chunk_index: 0,
	content: "self-attention replaces recurrence",
};

const makePayload = (over: Partial<ToolCallPayload> = {}): ToolCallPayload => ({
	kind: "tool-call",
	tool_call_id: "tc1",
	name: "mcp__polynoia__search_literature",
	input: { query: "self-attention" },
	state: "completed",
	...over,
});

describe("extractLiteratureHits", () => {
	it("recognizes a parsed object output", () => {
		const out = extractLiteratureHits(
			makePayload({ output: { kind: "literature_hits", results: [hit] } }),
		);
		expect(out).toEqual([hit]);
	});

	it("recognizes a JSON-string output", () => {
		const out = extractLiteratureHits(
			makePayload({
				output: JSON.stringify({ kind: "literature_hits", results: [hit] }),
			}),
		);
		expect(out).toEqual([hit]);
	});

	it("recognizes output_text as a fallback", () => {
		const out = extractLiteratureHits(
			makePayload({
				output_text: JSON.stringify({ kind: "literature_hits", results: [hit] }),
			}),
		);
		expect(out).toEqual([hit]);
	});

	it("ignores running / error / other kinds / malformed JSON", () => {
		expect(
			extractLiteratureHits(
				makePayload({ state: "running", output: { kind: "literature_hits", results: [hit] } }),
			),
		).toBeNull();
		expect(
			extractLiteratureHits(
				makePayload({ is_error: true, output: { kind: "literature_hits", results: [hit] } }),
			),
		).toBeNull();
		expect(extractLiteratureHits(makePayload({ output: { kind: "error" } }))).toBeNull();
		expect(extractLiteratureHits(makePayload({ output: "{not json" }))).toBeNull();
		expect(extractLiteratureHits(makePayload())).toBeNull();
	});
});

describe("LiteratureHitsCard", () => {
	it("renders title, page badge, relevance and authors", () => {
		const html = renderToStaticMarkup(
			<LiteratureHitsCard hits={[hit]} query="self-attention" />,
		);
		expect(html).toContain("Attention Is All You Need");
		expect(html).toContain("p.2");
		expect(html).toContain("62%");
		expect(html).toContain("Vaswani");
		expect(html).toContain("self-attention");
	});

	it("renders the no-hits hint for an empty result set", () => {
		const html = renderToStaticMarkup(<LiteratureHitsCard hits={[]} />);
		expect(html).toContain("没有匹配的片段");
	});

	it("omits the page badge when the hit has no page", () => {
		const html = renderToStaticMarkup(
			<LiteratureHitsCard hits={[{ ...hit, page: null }]} />,
		);
		expect(html).not.toContain("p.2");
	});
});

describe("literature deep link (store)", () => {
	it("openLiteratureAt switches view and sets focus; clear resets it", () => {
		useStore.getState().openLiteratureAt("lit1", 2);
		expect(useStore.getState().view).toBe("literature");
		expect(useStore.getState().literatureFocus).toEqual({ id: "lit1", page: 2 });
		useStore.getState().clearLiteratureFocus();
		expect(useStore.getState().literatureFocus).toBeNull();
	});
});