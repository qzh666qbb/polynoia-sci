#!/usr/bin/env python3
"""Writing-quality evaluation runner (writing blueprint §7 / §13.4 P1-D).

Drives a versioned writing evaluation set against a live Polynoia backend and
records every case into the SAME benchmark table that feeds the quality panel
(``writing/<set>/<case>`` case keys). The four writing metrics — 引用真实率 /
论断-证据对齐率 / 一致性检查通过率 / 评审收敛轮数 — are computed server-side; this
script just triggers the run and prints the version/variant-stamped aggregate.

RED LINE (blueprint §7): the printed caliber always carries version / variant /
date / alignment-method. Nothing here fabricates results — citation truth-rate
needs network (Crossref/S2); alignment uses human gold > LLM judge > labelled
lexical proxy, and the method is shown so an uncalibrated proxy is never mistaken
for a judged score.

Usage (stdlib only; backend must be running):
    # list available eval sets (bundled seed + disk)
    python3 scripts/testkit/run_writing_eval.py --list

    # build a set from the local literature library, then run it
    python3 scripts/testkit/run_writing_eval.py --build --set-id my-set --version 1.0 \
        --workspace-id <ws> --sample 12
    python3 scripts/testkit/run_writing_eval.py --set my-set --model writing-eval

    # run the bundled format-example seed
    python3 scripts/testkit/run_writing_eval.py --set writing-seed-v1

    --base http://127.0.0.1:7780   (default)
    exit code: 0 = composite ≥ threshold (or no scoreable metric), 1 = below / error
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

DEFAULT_BASE = "http://127.0.0.1:7780"
PASS_THRESHOLD = 0.8


def _request(base: str, method: str, path: str, body: dict | None = None) -> dict:
    url = base.rstrip("/") + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise SystemExit(f"HTTP {exc.code} {method} {path}: {detail[:500]}") from exc
    except urllib.error.URLError as exc:
        raise SystemExit(f"无法连接后端 {url}: {exc.reason}（请先启动服务）") from exc


def _fmt_pct(v: float | None) -> str:
    return f"{round(v * 100, 1)}%" if v is not None else "—（无数据）"


def _print_aggregate(agg: dict) -> None:
    print("=" * 64)
    print("写作质量评测结果（口径随数据标注）")
    print(f"  评测集    : {agg.get('set_id')}")
    print(f"  版本/变体 : v{agg.get('version')} / {agg.get('variant')}")
    print(f"  学科      : {agg.get('discipline')}    schema {agg.get('schema_version')}")
    print(f"  运行时间  : {agg.get('ran_at')}")
    print(f"  用例      : {agg.get('n_cases')}（通过 {agg.get('n_passed')}）")
    m = agg.get("metrics", {})
    print("  ── 四项指标 ──")
    print(f"  引用真实率        : {_fmt_pct(m.get('citation_truth_rate'))}")
    print(f"  论断-证据对齐率   : {_fmt_pct(m.get('claim_evidence_alignment'))}"
          f"    [方法: {', '.join(agg.get('alignment_methods') or []) or '—'}]")
    print(f"  一致性检查通过率  : {_fmt_pct(m.get('consistency_pass'))}")
    rr = agg.get("avg_review_rounds")
    print(f"  评审收敛轮数(均)  : {rr if rr is not None else '—（无记录）'}")
    print(f"  综合分            : {_fmt_pct(agg.get('composite'))}")
    print("=" * 64)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Writing-quality evaluation runner.")
    ap.add_argument("--base", default=DEFAULT_BASE, help="backend base URL")
    ap.add_argument("--list", action="store_true", help="list available eval sets")
    ap.add_argument("--build", action="store_true", help="build a set from the literature library")
    ap.add_argument("--set", dest="set_id", help="eval set id to run")
    ap.add_argument("--set-id", dest="build_set_id", help="new set id when --build")
    ap.add_argument("--version", default="1.0", help="caliber version for --build")
    ap.add_argument("--variant", default="library-built", help="variant label for --build")
    ap.add_argument("--discipline", default="mixed", choices=["stem", "humanities", "mixed"])
    ap.add_argument("--workspace-id", default=None)
    ap.add_argument("--sample", type=int, default=12)
    ap.add_argument("--no-negative-controls", action="store_true")
    ap.add_argument("--model", default="writing-eval")
    ap.add_argument("--agent-id", default="writing-eval")
    args = ap.parse_args(argv)

    if args.list:
        data = _request(args.base, "GET", "/api/writing-eval/sets")
        sets = data.get("sets", [])
        if not sets:
            print("没有可用评测集。")
            return 0
        for s in sets:
            print(f"  {s['set_id']:24} v{s['version']:6} {s['variant']:18} "
                  f"{s['n_cases']:3} 例  [{s['source']}]  {s.get('description', '')[:40]}")
        return 0

    if args.build:
        if not args.build_set_id:
            raise SystemExit("--build 需要 --set-id")
        body = {
            "set_id": args.build_set_id,
            "version": args.version,
            "variant": args.variant,
            "discipline": args.discipline,
            "workspace_id": args.workspace_id,
            "sample": args.sample,
            "negative_controls": not args.no_negative_controls,
            "save": True,
        }
        es = _request(args.base, "POST", "/api/writing-eval/build", body)
        print(f"已构建评测集 {es['set_id']} v{es['version']}（{len(es.get('cases', []))} 例）")
        if not args.set_id:
            args.set_id = es["set_id"]

    if not args.set_id:
        raise SystemExit("需要 --set <id>（或 --build --set-id <id>，或 --list）")

    run_body = {
        "set_id": args.set_id,
        "agent_id": args.agent_id,
        "model": args.model,
        "workspace_id": args.workspace_id,
    }
    agg = _request(args.base, "POST", "/api/writing-eval/run", run_body)
    _print_aggregate(agg)
    composite = agg.get("composite")
    if composite is None:
        print("无可评分指标（用例缺输入）— 不计为失败。")
        return 0
    if composite >= PASS_THRESHOLD:
        print(f"达标（综合分 {round(composite * 100, 1)}% ≥ {round(PASS_THRESHOLD * 100)}%）。")
        return 0
    print(f"未达标（综合分 {round(composite * 100, 1)}% < {round(PASS_THRESHOLD * 100)}%）。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
