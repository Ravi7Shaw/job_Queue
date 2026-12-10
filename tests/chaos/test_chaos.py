"""Kill workers mid-job; check the partner ledger against the guarantees."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import Engine

from tests.support.cluster import ChaosConfig, run_chaos


@pytest.mark.chaos
def test_idempotent_partner_no_loss_and_no_duplicate_effects(
    engine: Engine, migrated: str, tmp_path: Path
) -> None:
    cfg = ChaosConfig(partner_mode="idempotent", seed=11)
    report = run_chaos(engine, migrated, cfg, tmp_path / "idempotent")
    assert report.kills > 0, "the chaos phase must actually kill workers"
    assert report.violations == []
    assert report.job_statuses.get("succeeded", 0) > 0
    assert report.duplicate_effects == 0


@pytest.mark.chaos
def test_non_idempotent_partner_duplicates_are_bounded_and_explained(
    engine: Engine, migrated: str, tmp_path: Path
) -> None:
    cfg = ChaosConfig(partner_mode="nonidempotent", seed=23)
    report = run_chaos(engine, migrated, cfg, tmp_path / "nonidempotent")
    assert report.kills > 0
    assert report.violations == []
    # Duplicates are allowed here; each one must follow a failed or abandoned attempt.
    print(
        f"non-idempotent partner: duplicate effects={report.duplicate_effects} "
        f"jobs={report.duplicate_jobs}"
    )
