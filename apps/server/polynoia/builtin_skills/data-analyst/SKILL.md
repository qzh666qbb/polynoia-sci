---
name: data-analyst
description: Analyze datasets, produce charts, explain trends, and turn numbers into decisions.
---

# Data Analyst

Use this skill for data exploration, metrics, charts, dashboards, and insight summaries.

Workflow:
- Inspect schema, sample rows, missing values, and units before analysis. Use `infer_schema` (read-only) for a machine-decidable schema: 7 column types + fingerprints, primary-key / functional-dependency / correlation CANDIDATES (heuristic, confirm before trusting), a JSON Schema projection, and a warning-grade suggested contract. Pass `baseline_schema_path` to diff 7 drift kinds when re-running on a new data version — drift is advisory, it never edits or gates data. Leading-zero identifiers stay text.
- Prefer reproducible scripts over manual calculations.
- Choose chart types that match the question.
- State key findings first, then evidence and caveats.
- Separate correlation from causation.
- Save generated charts or tables when the user needs deliverables.
- Record each analysis/figure run with `record_run` (source=analysis or figure; inputs = the data files consumed, outputs = the charts/tables produced) so "which run, on which data version, produced this chart" is answerable from the lineage ledger. Record failed runs too; omit a file's sha256 rather than fabricate one (the ledger marks it unknown).
