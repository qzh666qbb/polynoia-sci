import { describe, expect, it } from "vitest";
import { parseSweepPlan, parseSweepSurface, sweepArtifactKind } from "./sweep";

const PLAN = {
	kind: "sweep_plan",
	method: "grid",
	axes: [{ name: "lr", values: [0.1, 0.2] }],
	cells: [
		{ params: { lr: 0.1 }, cell_key: "aaa" },
		{ params: { lr: 0.2 }, cell_key: "bbb" },
	],
	n_cells: 2,
	seed: null,
	label: "扫描只生成参数组合不执行",
};

const SURFACE = {
	kind: "sweep_surface",
	x_axis: "lr",
	y_axis: null,
	metric: "acc",
	points: [{ x: 0.1, y: null, mean: 0.9, n: 2, min: 0.8, max: 1.0 }],
	n_cells: 2,
	n_used: 2,
	n_skipped: 0,
	label: "响应面是均值聚合非拟合曲面",
};

describe("parseSweepPlan — valid", () => {
	it("parses the kind-wrapped tool output", () => {
		const r = parseSweepPlan(JSON.stringify(PLAN));
		expect(r.ok).toBe(true);
		if (!r.ok) return;
		expect(r.value.method).toBe("grid");
		expect(r.value.cells).toHaveLength(2);
		expect(r.value.n_cells).toBe(2);
		expect(r.value.axes[0].name).toBe("lr");
		expect(r.value.label).toContain("不执行");
	});

	it("parses a bare plan (no kind wrapper)", () => {
		const { kind: _kind, ...bare } = PLAN;
		const r = parseSweepPlan(JSON.stringify(bare));
		expect(r.ok).toBe(true);
		if (r.ok) expect(r.value.cells[0].cell_key).toBe("aaa");
	});

	it("derives n_cells from cells when absent", () => {
		const { n_cells: _n, ...rest } = PLAN;
		const r = parseSweepPlan(JSON.stringify(rest));
		expect(r.ok).toBe(true);
		if (r.ok) expect(r.value.n_cells).toBe(2);
	});

	it("parses resume block (breakpoint continuation)", () => {
		const withResume = {
			...PLAN,
			resume: {
				n_done: 1,
				n_pending: 1,
				pending: [{ params: { lr: 0.2 }, cell_key: "bbb" }],
			},
		};
		const r = parseSweepPlan(JSON.stringify(withResume));
		expect(r.ok).toBe(true);
		if (!r.ok) return;
		expect(r.value.resume?.n_done).toBe(1);
		expect(r.value.resume?.pending).toHaveLength(1);
	});

	it("lhs axis low/high preserved, seed kept", () => {
		const lhs = {
			method: "lhs",
			axes: [{ name: "lr", low: 0.01, high: 0.5 }],
			cells: [{ params: { lr: 0.123 }, cell_key: "c0" }],
			seed: 42,
		};
		const r = parseSweepPlan(JSON.stringify(lhs));
		expect(r.ok).toBe(true);
		if (!r.ok) return;
		expect(r.value.seed).toBe(42);
		expect(r.value.axes[0].low).toBe(0.01);
		expect(r.value.axes[0].high).toBe(0.5);
	});
});

describe("parseSweepPlan — honest rejection", () => {
	it("rejects invalid JSON", () => {
		const r = parseSweepPlan("{not json");
		expect(r.ok).toBe(false);
	});

	it("rejects a non-object root", () => {
		expect(parseSweepPlan("[1,2]").ok).toBe(false);
		expect(parseSweepPlan("null").ok).toBe(false);
	});

	it("rejects missing / unknown method", () => {
		const { method: _m, ...rest } = PLAN;
		expect(parseSweepPlan(JSON.stringify(rest)).ok).toBe(false);
		expect(
			parseSweepPlan(JSON.stringify({ ...PLAN, method: "bogus" })).ok,
		).toBe(false);
	});

	it("rejects cells that are not an array", () => {
		expect(parseSweepPlan(JSON.stringify({ ...PLAN, cells: "nope" })).ok).toBe(
			false,
		);
	});

	it("rejects a malformed cell (never silently dropped)", () => {
		const bad = {
			...PLAN,
			cells: [{ params: { lr: 0.1 }, cell_key: "aaa" }, { params: {} }],
		};
		const r = parseSweepPlan(JSON.stringify(bad));
		expect(r.ok).toBe(false);
		if (!r.ok) expect(r.error).toContain("cells[1]");
	});

	it("rejects a cell with non-object params", () => {
		const bad = { ...PLAN, cells: [{ params: 5, cell_key: "x" }] };
		expect(parseSweepPlan(JSON.stringify(bad)).ok).toBe(false);
	});

	it("rejects malformed axes / resume", () => {
		expect(parseSweepPlan(JSON.stringify({ ...PLAN, axes: "nope" })).ok).toBe(
			false,
		);
		expect(
			parseSweepPlan(JSON.stringify({ ...PLAN, axes: [{ values: [1] }] })).ok,
		).toBe(false);
		expect(
			parseSweepPlan(JSON.stringify({ ...PLAN, resume: { n_done: 1 } })).ok,
		).toBe(false);
	});
});

describe("parseSweepSurface — valid", () => {
	it("parses the kind-wrapped tool output", () => {
		const r = parseSweepSurface(JSON.stringify(SURFACE));
		expect(r.ok).toBe(true);
		if (!r.ok) return;
		expect(r.value.x_axis).toBe("lr");
		expect(r.value.y_axis).toBeNull();
		expect(r.value.metric).toBe("acc");
		expect(r.value.points[0].mean).toBe(0.9);
		expect(r.value.n_used).toBe(2);
	});

	it("parses a bare surface + 2-axis y_axis", () => {
		const { kind: _k, ...bare } = SURFACE;
		const two = {
			...bare,
			y_axis: "bs",
			points: [{ x: 0.1, y: 32, mean: 0.9, n: 1, min: 0.9, max: 0.9 }],
		};
		const r = parseSweepSurface(JSON.stringify(two));
		expect(r.ok).toBe(true);
		if (r.ok) expect(r.value.y_axis).toBe("bs");
	});

	it("defaults n_skipped to 0 and n_used to point count when absent", () => {
		const { n_cells: _c, n_used: _u, n_skipped: _s, ...rest } = SURFACE;
		const r = parseSweepSurface(JSON.stringify(rest));
		expect(r.ok).toBe(true);
		if (!r.ok) return;
		expect(r.value.n_skipped).toBe(0);
		expect(r.value.n_used).toBe(1);
	});

	it("accepts an empty point list (honest empty surface)", () => {
		const r = parseSweepSurface(JSON.stringify({ ...SURFACE, points: [] }));
		expect(r.ok).toBe(true);
		if (r.ok) expect(r.value.points).toHaveLength(0);
	});
});

describe("parseSweepSurface — honest rejection", () => {
	it("rejects invalid JSON / non-object", () => {
		expect(parseSweepSurface("{bad").ok).toBe(false);
		expect(parseSweepSurface("[]").ok).toBe(false);
	});

	it("rejects missing x_axis / metric", () => {
		const { x_axis: _x, ...noX } = SURFACE;
		expect(parseSweepSurface(JSON.stringify(noX)).ok).toBe(false);
		const { metric: _m, ...noM } = SURFACE;
		expect(parseSweepSurface(JSON.stringify(noM)).ok).toBe(false);
	});

	it("rejects an empty-string y_axis (must be non-empty or null)", () => {
		expect(
			parseSweepSurface(JSON.stringify({ ...SURFACE, y_axis: "" })).ok,
		).toBe(false);
	});

	it("rejects points that are not an array / malformed point", () => {
		expect(
			parseSweepSurface(JSON.stringify({ ...SURFACE, points: "x" })).ok,
		).toBe(false);
		const bad = {
			...SURFACE,
			points: [{ x: 0.1, mean: "high", n: 1, min: 0, max: 1 }],
		};
		const r = parseSweepSurface(JSON.stringify(bad));
		expect(r.ok).toBe(false);
		if (!r.ok) expect(r.error).toContain("points[0]");
	});
});

describe("sweepArtifactKind — detection", () => {
	it("detects by kind wrapper", () => {
		expect(sweepArtifactKind(JSON.stringify(PLAN))).toBe("plan");
		expect(sweepArtifactKind(JSON.stringify(SURFACE))).toBe("surface");
	});

	it("detects bare plan / surface by core shape", () => {
		const { kind: _k, ...barePlan } = PLAN;
		const { kind: _k2, ...bareSurface } = SURFACE;
		expect(sweepArtifactKind(JSON.stringify(barePlan))).toBe("plan");
		expect(sweepArtifactKind(JSON.stringify(bareSurface))).toBe("surface");
	});

	it("returns null for non-artifacts / invalid JSON", () => {
		expect(sweepArtifactKind("{bad")).toBeNull();
		expect(sweepArtifactKind(JSON.stringify({ foo: 1 }))).toBeNull();
		expect(sweepArtifactKind("[]")).toBeNull();
	});
});
