/** Sweep artifact parsing (ErgalicsStudio P1-3).
 *
 * Reads the JSON artifacts the experiment-design / experiment-run skills write
 * (`analysis/sweep-plan-*.json`, `analysis/sweep-surface-*.json`) — i.e. the
 * `plan_sweep` / `sweep_surface` tool output, with or without the `kind` wrapper.
 * Pure: text in, a validated plan/surface or an honest error out. No I/O, no
 * coercion, no silent dropping of malformed rows.
 *
 * Honest boundaries carried through from the server module:
 * - A plan only DESIGNS combinations; it never executes them.
 * - A surface is the MEAN per sampled combination — not a fitted/interpolated
 *   surface. Absent combinations stay absent; non-numeric metrics were skipped
 *   server-side (n_skipped), never coerced here.
 * Malformed JSON / shape is rejected with a message, never half-parsed.
 */

export interface SweepCell {
	params: Record<string, unknown>;
	cell_key: string;
}

export interface SweepAxis {
	name: string;
	values?: unknown[];
	low?: number;
	high?: number;
}

export interface SweepResume {
	n_done: number;
	n_pending: number;
	pending: SweepCell[];
}

export interface SweepPlan {
	method: string;
	axes: SweepAxis[];
	cells: SweepCell[];
	n_cells: number;
	seed: number | null;
	label: string;
	resume: SweepResume | null;
}

export interface SurfacePoint {
	x: unknown;
	y: unknown;
	mean: number;
	n: number;
	min: number;
	max: number;
}

export interface SweepSurface {
	x_axis: string;
	y_axis: string | null;
	metric: string;
	points: SurfacePoint[];
	n_cells: number;
	n_used: number;
	n_skipped: number;
	label: string;
}

export type ParseResult<T> =
	| { ok: true; value: T }
	| { ok: false; error: string };

const SWEEP_METHODS = ["grid", "list", "lhs"];

function isObj(v: unknown): v is Record<string, unknown> {
	return v !== null && typeof v === "object" && !Array.isArray(v);
}

function isNum(v: unknown): v is number {
	return typeof v === "number" && Number.isFinite(v);
}

function isStr(v: unknown): v is string {
	return typeof v === "string";
}

/** Parse JSON text into an object, stripping an optional `kind` wrapper. */
function readObject(text: string): ParseResult<Record<string, unknown>> {
	let raw: unknown;
	try {
		raw = JSON.parse(text);
	} catch {
		return { ok: false, error: "invalid JSON" };
	}
	if (!isObj(raw))
		return { ok: false, error: "artifact must be a JSON object" };
	return { ok: true, value: raw };
}

function parseCell(raw: unknown, i: number): ParseResult<SweepCell> {
	if (!isObj(raw)) return { ok: false, error: `cells[${i}] must be an object` };
	if (!isObj(raw.params))
		return { ok: false, error: `cells[${i}].params must be an object` };
	if (!isStr(raw.cell_key))
		return { ok: false, error: `cells[${i}].cell_key must be a string` };
	return { ok: true, value: { params: raw.params, cell_key: raw.cell_key } };
}

function parseAxis(raw: unknown, i: number): ParseResult<SweepAxis> {
	if (!isObj(raw)) return { ok: false, error: `axes[${i}] must be an object` };
	if (!isStr(raw.name) || raw.name.trim() === "")
		return { ok: false, error: `axes[${i}] needs a non-empty name` };
	const axis: SweepAxis = { name: raw.name };
	if (Array.isArray(raw.values)) axis.values = raw.values;
	if (isNum(raw.low)) axis.low = raw.low;
	if (isNum(raw.high)) axis.high = raw.high;
	return { ok: true, value: axis };
}

/** Validate a sweep-plan artifact (tool output or bare plan). */
export function parseSweepPlan(text: string): ParseResult<SweepPlan> {
	const obj = readObject(text);
	if (!obj.ok) return obj;
	const raw = obj.value;
	if (!isStr(raw.method) || !SWEEP_METHODS.includes(raw.method))
		return { ok: false, error: "plan needs a method of grid / list / lhs" };
	if (!Array.isArray(raw.cells))
		return { ok: false, error: "plan needs a cells array" };

	const cells: SweepCell[] = [];
	for (let i = 0; i < raw.cells.length; i++) {
		const c = parseCell(raw.cells[i], i);
		if (!c.ok) return c;
		cells.push(c.value);
	}

	const axes: SweepAxis[] = [];
	if (raw.axes !== undefined) {
		if (!Array.isArray(raw.axes))
			return { ok: false, error: "plan axes must be an array" };
		for (let i = 0; i < raw.axes.length; i++) {
			const a = parseAxis(raw.axes[i], i);
			if (!a.ok) return a;
			axes.push(a.value);
		}
	}

	let resume: SweepResume | null = null;
	if (raw.resume !== undefined && raw.resume !== null) {
		if (!isObj(raw.resume))
			return { ok: false, error: "plan resume must be an object" };
		const r = raw.resume;
		if (!isNum(r.n_done) || !isNum(r.n_pending) || !Array.isArray(r.pending))
			return { ok: false, error: "resume needs n_done / n_pending / pending" };
		const pending: SweepCell[] = [];
		for (let i = 0; i < r.pending.length; i++) {
			const c = parseCell(r.pending[i], i);
			if (!c.ok) return c;
			pending.push(c.value);
		}
		resume = { n_done: r.n_done, n_pending: r.n_pending, pending };
	}

	return {
		ok: true,
		value: {
			method: raw.method,
			axes,
			cells,
			n_cells: isNum(raw.n_cells) ? raw.n_cells : cells.length,
			seed: isNum(raw.seed) ? raw.seed : null,
			label: isStr(raw.label) ? raw.label : "",
			resume,
		},
	};
}

function parsePoint(raw: unknown, i: number): ParseResult<SurfacePoint> {
	if (!isObj(raw))
		return { ok: false, error: `points[${i}] must be an object` };
	if (!isNum(raw.mean) || !isNum(raw.min) || !isNum(raw.max) || !isNum(raw.n))
		return { ok: false, error: `points[${i}] needs numeric mean/min/max/n` };
	return {
		ok: true,
		value: {
			x: raw.x,
			y: raw.y === undefined ? null : raw.y,
			mean: raw.mean,
			n: raw.n,
			min: raw.min,
			max: raw.max,
		},
	};
}

/** Validate a response-surface artifact (tool output or bare surface). */
export function parseSweepSurface(text: string): ParseResult<SweepSurface> {
	const obj = readObject(text);
	if (!obj.ok) return obj;
	const raw = obj.value;
	if (!isStr(raw.x_axis) || raw.x_axis.trim() === "")
		return { ok: false, error: "surface needs a non-empty x_axis" };
	if (!isStr(raw.metric) || raw.metric.trim() === "")
		return { ok: false, error: "surface needs a non-empty metric" };
	if (
		raw.y_axis !== undefined &&
		raw.y_axis !== null &&
		(!isStr(raw.y_axis) || raw.y_axis.trim() === "")
	)
		return {
			ok: false,
			error: "surface y_axis must be a non-empty string or null",
		};
	if (!Array.isArray(raw.points))
		return { ok: false, error: "surface needs a points array" };

	const points: SurfacePoint[] = [];
	for (let i = 0; i < raw.points.length; i++) {
		const p = parsePoint(raw.points[i], i);
		if (!p.ok) return p;
		points.push(p.value);
	}

	return {
		ok: true,
		value: {
			x_axis: raw.x_axis,
			y_axis: isStr(raw.y_axis) ? raw.y_axis : null,
			metric: raw.metric,
			points,
			n_cells: isNum(raw.n_cells) ? raw.n_cells : points.length,
			n_used: isNum(raw.n_used) ? raw.n_used : points.length,
			n_skipped: isNum(raw.n_skipped) ? raw.n_skipped : 0,
			label: isStr(raw.label) ? raw.label : "",
		},
	};
}

/** Detect which artifact a file holds, by its `kind` wrapper or core shape.
 *  Returns null when it is neither (the view skips it honestly). */
export function sweepArtifactKind(text: string): "plan" | "surface" | null {
	let raw: unknown;
	try {
		raw = JSON.parse(text);
	} catch {
		return null;
	}
	if (!isObj(raw)) return null;
	if (raw.kind === "sweep_plan") return "plan";
	if (raw.kind === "sweep_surface") return "surface";
	if (Array.isArray(raw.cells) && isStr(raw.method)) return "plan";
	if (Array.isArray(raw.points) && isStr(raw.x_axis) && isStr(raw.metric))
		return "surface";
	return null;
}
