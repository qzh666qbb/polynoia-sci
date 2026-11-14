import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { FilesPayload } from "../../lib/types";
import { FilesPanelPart } from "./FilesPanelPart";

const make = (over: Partial<FilesPayload> = {}): FilesPayload => ({
	kind: "files",
	files: [{ src: "/api/workspaces/ws/files/download?path=paper.docx", name: "paper.docx" }],
	...over,
});

describe("FilesPanelPart · AI disclosure (blueprint §9)", () => {
	it("renders no disclosure footer when absent", () => {
		const html = renderToStaticMarkup(<FilesPanelPart payload={make()} />);
		expect(html).not.toContain("AI 生成披露");
	});

	it("renders the footer with scope / date / data-locality", () => {
		const html = renderToStaticMarkup(
			<FilesPanelPart
				payload={make({
					ai_disclosure: {
						scope: "AI 辅助起草（人类始终在环）",
						generated_at: "2026-11-13",
						data_local: true,
						human_review: { status: "unspecified" },
					},
				})}
			/>,
		);
		expect(html).toContain("AI 生成披露");
		expect(html).toContain("2026-11-13");
		expect(html).toContain("数据不出本机");
		expect(html).toContain("未标注");
	});

	it("approved review reads green and shows the gate reference", () => {
		const html = renderToStaticMarkup(
			<FilesPanelPart
				payload={make({
					ai_disclosure: { human_review: { status: "approved", ref: "G14" } },
				})}
			/>,
		);
		expect(html).toContain("已批准");
		expect(html).toContain("G14");
		expect(html).toContain("--color-green");
	});

	it("unspecified review never implies approval", () => {
		const html = renderToStaticMarkup(
			<FilesPanelPart
				payload={make({ ai_disclosure: { human_review: { status: "unspecified" } } })}
			/>,
		);
		expect(html).toContain("未标注");
		expect(html).not.toContain("已批准");
	});

	it("pending review is labelled, not approved", () => {
		const html = renderToStaticMarkup(
			<FilesPanelPart
				payload={make({ ai_disclosure: { human_review: { status: "pending" } } })}
			/>,
		);
		expect(html).toContain("进行中");
		expect(html).not.toContain("已批准");
	});
});
