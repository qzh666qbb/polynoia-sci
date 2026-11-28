"""Dev fixture: record a small experiment chain into the REAL scientific ledger
(scientific_runs / run_artifacts) through the same validation + storage path the
authenticated record_run callback uses, so Lineage / Runs / Repro / science-output
UI can be exercised against genuine ledger data. Run once:
    uv run python scripts/dev_seed_lineage_runs.py
"""

import asyncio
import hashlib
from datetime import datetime, timedelta, timezone

from polynoia.research.lineage import run_record_from_dict
from polynoia.research.science_output import from_run
from polynoia.runtime import recorder
from polynoia.storage import repo as storage_repo
from polynoia.storage.db import SessionLocal

CONV = "01M7HJ14ZHDQM0X013QRHVQEH7"  # 实验数据验证
WORKSPACE = "01M7HHY3VGDSEDKZB92200RF17"


def ref(path: str) -> dict:
    return {
        "file_id": "devseed-" + hashlib.sha256(path.encode()).hexdigest()[:16],
        "path": path,
        "sha256": hashlib.sha256(path.encode()).hexdigest(),
    }


def payloads() -> list[dict]:
    t0 = datetime.now(timezone.utc) - timedelta(minutes=40)

    def ts(i: int) -> str:
        return (t0 + timedelta(minutes=8 * i)).isoformat()

    return [
        {
            "run_id": "devseed-run-import",
            "source": "import",
            "label": "导入原始观测 CSV",
            "status": "ok",
            "inputs": [],
            "outputs": [ref("analysis/raw.csv")],
            "params": {"rows": 480},
            "metrics": {},
            "created_at": ts(0),
        },
        {
            "run_id": "devseed-run-etl",
            "source": "etl",
            "label": "清洗：去重 + 单位归一",
            "status": "ok",
            "inputs": [ref("analysis/raw.csv")],
            "outputs": [ref("analysis/clean.csv")],
            "params": {"dropped_duplicates": 12, "unit": "SI"},
            "metrics": {"rows_in": 480, "rows_out": 468},
            "created_at": ts(1),
        },
        {
            "run_id": "devseed-run-fit",
            "source": "experiment",
            "label": "最小二乘拟合 y = a·x + b",
            "status": "ok",
            "inputs": [ref("analysis/clean.csv")],
            "outputs": [ref("analysis/results.csv")],
            "params": {
                "model": "ols",
                "metric_contract": {
                    "metrics": {
                        "r2": {
                            "description": "决定系数（held-out 20%）",
                            "source_ref": "analysis/fit.py:L42",
                        }
                    }
                },
            },
            "metrics": {"r2": 0.934, "rmse": 0.041, "mae": 0.033, "n": 468},
            "seed": "42",
            "created_at": ts(2),
        },
        {
            "run_id": "devseed-run-figure",
            "source": "figure",
            "label": "绘制拟合散点图",
            "status": "ok",
            "inputs": [ref("analysis/results.csv")],
            "outputs": [ref("figures/fit.png")],
            "params": {"dpi": 160},
            "metrics": {},
            "parent_run": "devseed-run-fit",
            "created_at": ts(3),
        },
        {
            "run_id": "devseed-run-failed",
            "source": "analysis",
            "label": "非线性拟合（未收敛）",
            "status": "failed",
            "inputs": [ref("analysis/clean.csv")],
            "outputs": [],
            "params": {"model": "nls", "max_iter": 200},
            "metrics": {},
            "error": "convergence failed after 200 iterations",
            "created_at": ts(4),
        },
    ]


async def main() -> None:
    for body in payloads():
        record = run_record_from_dict(body)
        if record is None:
            raise SystemExit(f"invalid fixture payload: {body.get('run_id')}")
        async with SessionLocal() as session:
            out = await storage_repo.record_run(
                session,
                scope_id=WORKSPACE,
                workspace_id=WORKSPACE,
                conv_id=CONV,
                record=record,
            )
            await session.commit()
        await recorder.observe_science_output(conv_id=CONV, output=from_run(record))
        print(f"recorded {record.run_id} ({record.status}) -> {out}")


if __name__ == "__main__":
    asyncio.run(main())