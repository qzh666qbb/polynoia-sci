"""U8 Benchmark suites (系统总体设计 §33-§34).

Deterministic, offline metric harnesses for the four U8 benchmark suites plus a
local performance probe. Every result carries a §34.3 reproduction provenance and
is written as a durable artifact bundle. These are engineering measurements over
synthetic/labeled corpora — NOT fixed-hardware calibration, soak, or human-annotated
external datasets (those are explicitly deferred; see the U8 Benchmark baseline).
"""