---
name: data-analyst
description: Analyze datasets, produce charts, explain trends, and turn numbers into decisions.
---

# Data Analyst

Use this skill for data exploration, metrics, charts, dashboards, and insight summaries.

Workflow:
- Inspect schema, sample rows, missing values, and units before analysis. Use `infer_schema` (read-only) for a machine-decidable schema: 7 column types + fingerprints, primary-key / functional-dependency / correlation CANDIDATES (heuristic, confirm before trusting), a JSON Schema projection, and a warning-grade suggested contract. Pass `baseline_schema_path` to diff 7 drift kinds when re-running on a new data version — drift is advisory, it never edits or gates data. Leading-zero identifiers stay text.
- Validate dimensions before converting or combining physical quantities: use `check_units` (read-only) to parse a unit expression (`J/(mol·K)`, `Pa·m^3`, `km/h` — recursive descent, longest-first SI prefixes), test compatibility (`compatible_with`), convert a value (`value`+`to`, `difference=true` for deltas), or count significant figures (`sigfigs`). It catches agent unit errors (e.g. treating `J/(mol·K)` as energy). The `unit` expectation in `check_data_quality` reuses the same engine: a plain number is taken as the declared unit, a quantity string (`"5 J"`) must parse AND be dimensionally compatible. Honest boundaries: linear dimensional algebra only (mul/div/power over 7 SI exponents), not full quantity calculus; °C/°F are affine — difference-only conversion (Δ°C=ΔK, Δ°F=5/9·ΔK), absolute offset conversion is intentionally refused (EUNSUPPORTED, never a fabricated number); factors are exact SI definitions, not measured uncertainty; sigfigs decompose the written string (integer trailing zeros without a decimal point are NOT significant: `100`→1, `100.`→3 — a stated convention, never invented precision).
- Prefer reproducible scripts over manual calculations.
- Tidy data through an auditable step chain, not opaque bash: use `run_etl` (read-only) with serializable steps (filter/map/reduce/join/groupBy/pivot/melt/impute/normalize/coerceType). It returns the transformed rows (capped preview, truthful row_count), a per-step rows/ms trace, and exported pandas/R/SQL code (SQL pivot/melt are honest placeholders). `map` runs in a restricted host evaluator — never eval/exec, no attribute access or imports. CSV stays raw text so leading-zero identifiers survive; cast types explicitly with coerceType. Save the artifact as `analysis/etl-<name>.json` and `record_run` (source=etl) so the chain feeds lineage.
- Choose chart types that match the question.
- State key findings first, then evidence and caveats.
- Separate correlation from causation.
- Save generated charts or tables when the user needs deliverables.
- Record each analysis/figure run with `record_run` (source=analysis or figure; inputs = the data files consumed, outputs = the charts/tables produced) so "which run, on which data version, produced this chart" is answerable from the lineage ledger. Record failed runs too; omit a file's sha256 rather than fabricate one (the ledger marks it unknown).
