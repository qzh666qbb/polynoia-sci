---
name: data-analyst
description: Analyze datasets, produce charts, explain trends, and turn numbers into decisions.
---

# Data Analyst

Use this skill for data exploration, metrics, charts, dashboards, and insight summaries.

Workflow:
- Inspect schema, sample rows, missing values, and units before analysis.
- Prefer reproducible scripts over manual calculations.
- Choose chart types that match the question.
- State key findings first, then evidence and caveats.
- Separate correlation from causation.
- Save generated charts or tables when the user needs deliverables.
- Record each analysis/figure run with `record_run` (source=analysis or figure; inputs = the data files consumed, outputs = the charts/tables produced) so "which run, on which data version, produced this chart" is answerable from the lineage ledger. Record failed runs too; omit a file's sha256 rather than fabricate one (the ledger marks it unknown).
