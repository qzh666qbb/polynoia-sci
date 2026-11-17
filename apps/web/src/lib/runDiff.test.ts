import { describe, expect, it } from "vitest";
import { DIFF_SECTIONS, DIFF_STATUSES, diffRuns } from "./runDiff";

function run(
	params: Record<string, unknown> = {},
	metrics: Record<string, unknown> = {},
): Record<string, unknown> {
	return { params, metrics };
}

describe("diffRuns — status categories", () => {
	it("same / changed / added / removed against reference a", () => {
		const a = run({ lr: 0.1, seed: 7, gone: "x" }, { acc: 0.9 });
		const b = run({ lr: 0.2, seed: 7, fresh: "y" }, { acc: 0.9 });
		const d = diffRuns(a, b);
		const by = Object.fromEntries(d.entries.map((e) => [e.key, e]));
		expect(by.lr.status).toBe("changed");
		expect(by.seed.status).toBe("same");
		expect(by.gone.status).toBe("removed"); // only in a
		expect(by.fresh.status).toBe("added"); // only in b
		expect(by.acc.status).toBe("same");
	});

	it("counts tally every status", () => {
		const a = run({ x: 1, y: 2, z: 3 });
		const b = run({ x: 1, y: 9, w: 4 });
		const d = diffRuns(a, b);
		expect(d.counts).toEqual({ same: 1, changed: 1, added: 1, removed: 1 });
		const total = DIFF_STATUSES.reduce((s, k) => s + d.counts[k], 0);
		expect(total).toBe(d.entries.length);
	});

	it("identical runs are all same", () => {
		const a = run({ lr: 0.1 }, { acc: 0.9 });
		const d = diffRuns(a, run({ lr: 0.1 }, { acc: 0.9 }));
		expect(d.entries.every((e) => e.status === "same")).toBe(true);
		expect(d.counts.changed).toBe(0);
	});
});

describe("diffRuns — numeric delta", () => {
	it("delta is b-a only when both sides are finite numbers", () => {
		const d = diffRuns(run({ lr: 0.1 }), run({ lr: 0.3 }));
		expect(d.entries[0].delta).toBeCloseTo(0.2, 10);
	});

	it("same numeric values still carry a zero delta", () => {
		const d = diffRuns(run({ n: 5 }), run({ n: 5 }));
		expect(d.entries[0].status).toBe("same");
		expect(d.entries[0].delta).toBe(0);
	});

	it("booleans are not numbers — no delta, changed status", () => {
		const d = diffRuns(run({ flag: true }), run({ flag: false }));
		expect(d.entries[0].status).toBe("changed");
		expect(d.entries[0].delta).toBeNull();
	});

	it("bool vs number is changed with no delta (not coerced)", () => {
		const d = diffRuns(run({ v: true }), run({ v: 1 }));
		expect(d.entries[0].status).toBe("changed");
		expect(d.entries[0].delta).toBeNull();
	});

	it("added / removed never carry a delta", () => {
		const d = diffRuns(run({ a: 1 }), run({ b: 2 }));
		for (const e of d.entries) expect(e.delta).toBeNull();
	});

	it("string / null values are structural, no delta", () => {
		const d = diffRuns(run({ s: "x", n: null }), run({ s: "y", n: 3 }));
		const by = Object.fromEntries(d.entries.map((e) => [e.key, e]));
		expect(by.s.status).toBe("changed");
		expect(by.s.delta).toBeNull();
		expect(by.n.status).toBe("changed");
		expect(by.n.delta).toBeNull(); // null is not a finite number
	});

	it("NaN is not a finite number — no delta", () => {
		const d = diffRuns(run({ v: Number.NaN }), run({ v: 1 }));
		expect(d.entries[0].delta).toBeNull();
	});
});

describe("diffRuns — ordering + sections", () => {
	it("key-set union sorted per section, params before metrics", () => {
		const a = run({ z: 1, a: 2 }, { m2: 1, m1: 2 });
		const b = run({ a: 2, z: 1 }, { m1: 2, m2: 1 });
		const d = diffRuns(a, b);
		expect(d.entries.map((e) => e.section)).toEqual([
			"params",
			"params",
			"metrics",
			"metrics",
		]);
		expect(d.entries.map((e) => e.key)).toEqual(["a", "z", "m1", "m2"]);
	});

	it("params and metrics namespaces stay separate", () => {
		const d = diffRuns(run({ x: 1 }, {}), run({}, { x: 2 }));
		const params = d.entries.find((e) => e.section === "params");
		const metrics = d.entries.find((e) => e.section === "metrics");
		expect(params?.status).toBe("removed");
		expect(metrics?.status).toBe("added");
		expect(d.entries).toHaveLength(2);
	});

	it("DIFF_SECTIONS covers params + metrics", () => {
		expect(DIFF_SECTIONS).toEqual(["params", "metrics"]);
	});
});

describe("diffRuns — total / honest boundaries", () => {
	it("missing section is treated as empty", () => {
		const d = diffRuns({ params: { x: 1 } }, { metrics: { y: 2 } });
		expect(d.counts).toEqual({ same: 0, changed: 0, added: 1, removed: 1 });
	});

	it("non-object section is treated as empty (never throws)", () => {
		const d = diffRuns(
			{ params: "nope", metrics: [1, 2] },
			{ params: null, metrics: 7 },
		);
		expect(d.entries).toHaveLength(0);
	});

	it("empty runs produce an empty diff", () => {
		const d = diffRuns({}, {});
		expect(d.entries).toHaveLength(0);
		expect(d.counts).toEqual({ same: 0, changed: 0, added: 0, removed: 0 });
	});

	it("object values compare structurally, order-independent", () => {
		const a = run({ cfg: { x: 1, y: 2 } });
		const b = run({ cfg: { y: 2, x: 1 } });
		expect(diffRuns(a, b).entries[0].status).toBe("same");
		const c = run({ cfg: { x: 1, y: 3 } });
		expect(diffRuns(a, c).entries[0].status).toBe("changed");
	});

	it("array values compare element-wise", () => {
		expect(
			diffRuns(run({ v: [1, 2] }), run({ v: [1, 2] })).entries[0].status,
		).toBe("same");
		expect(
			diffRuns(run({ v: [1, 2] }), run({ v: [2, 1] })).entries[0].status,
		).toBe("changed");
	});
});
