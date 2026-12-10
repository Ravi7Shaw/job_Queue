"""Retention job: deletes succeeded and cancelled jobs older than 30 days.

Runs hourly as its own service in docker compose. Dead jobs are never deleted here.
"""

from __future__ import annotations

import os
import time

from jobqueue import repo
from jobqueue.db import make_engine
from jobqueue.logs import log


def main() -> None:
    engine = make_engine(os.environ["DATABASE_URL"])
    interval = float(os.environ.get("PURGE_INTERVAL_SECONDS", "3600"))
    days = int(os.environ.get("RETENTION_DAYS", "30"))
    while True:
        deleted = repo.purge_terminal(engine, days=days)
        log("purge_finished", deleted=deleted, retention_days=days)
        time.sleep(interval)


if __name__ == "__main__":
    main()
