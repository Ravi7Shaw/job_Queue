"""Long run: thousands of jobs, several workers, random kills.

Skipped unless SOAK_JOBS is set, so the default test run stays short.
Example: SOAK_JOBS=3000 SOAK_CHAOS_SECONDS=600 pytest tests/chaos/test_soak.py -s
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from sqlalchemy import Engine

from tests.support.cluster import ChaosConfig, run_chaos


@pytest.mark.soak
@pytest.mark.parametrize("mode", ["idempotent", "nonidempotent"])
def test_soak(engine: Engine, migrated: str, tmp_path: Path, mode: str) -> None:
    jobs = os.environ.get("SOAK_JOBS")
    if not jobs:
        pytest.skip("set SOAK_JOBS to run the soak test")
    cfg = ChaosConfig(
        jobs=int(jobs),
        workers=int(os.environ.get("SOAK_WORKERS", "4")),
        chaos_seconds=float(os.environ.get("SOAK_CHAOS_SECONDS", "300")),
        partner_mode=mode,
        partner_latency_ms=20.0,
        seed=101,
    )
    report = run_chaos(engine, migrated, cfg, tmp_path / mode)
    print(
        f"{mode}: kills={report.kills} statuses={report.job_statuses} "
        f"duplicate_effects={report.duplicate_effects}"
    )
    assert report.violations == []
