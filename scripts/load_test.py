#!/usr/bin/env python3
"""Load test for a running job queue: submit N jobs, replay some, wait, check.

Usage:
  python3 scripts/load_test.py --jobs 200
  python3 scripts/load_test.py --url http://localhost:8000 --key-file .local/api_key --jobs 200

Checks:
  - every submission returns 201, every replay returns 200 with the same job id;
  - every job reaches 'succeeded' within the timeout (none dead or cancelled);
  - the namespace gained exactly N jobs, so replays created no duplicates.
Exit code 0 means all checks passed.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

TERMINAL = {"succeeded", "dead", "cancelled"}
# GET /stats is cached for 5 seconds in the API (design C-16).
# Wait longer than that before each read, or the counts are stale.
STATS_CACHE_WAIT_SECONDS = 6


def call(
    method: str, url: str, key: str, body: dict[str, Any] | None = None, idem: str | None = None
) -> tuple[int, dict[str, Any]]:
    headers = {"X-API-Key": key}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    if idem is not None:
        headers["Idempotency-Key"] = idem
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")


def job_body(i: int) -> dict[str, Any]:
    if i % 2 == 0:
        return {
            "job_name": "send_email",
            "payload": {"to": f"user{i}@example.com", "template": "load"},
        }
    return {"job_name": "resize_image", "payload": {"width": 100 + i}}


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--key", default=None, help="client API key (or use --key-file)")
    parser.add_argument("--key-file", default=".local/api_key")
    parser.add_argument("--jobs", type=int, default=200)
    parser.add_argument("--replays", type=int, default=40)
    parser.add_argument("--timeout", type=int, default=300, help="seconds to wait for all jobs")
    parser.add_argument("--workers", type=int, default=20)
    args = parser.parse_args()

    key = args.key or Path(args.key_file).read_text().strip()
    run = uuid.uuid4().hex[:8]
    base = args.url.rstrip("/")

    time.sleep(STATS_CACHE_WAIT_SECONDS)
    status, before = call("GET", f"{base}/stats", key)
    if status != 200:
        print(f"FAIL: cannot read stats (HTTP {status})")
        return 1
    total_before = sum(before["counts"].values())

    print(f"Submitting {args.jobs} jobs (run {run}) ...")
    started = time.monotonic()

    def submit(i: int) -> tuple[int, str]:
        code, body = call("POST", f"{base}/jobs", key, job_body(i), idem=f"load-{run}-{i}")
        return code, body.get("id", "")

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(submit, range(args.jobs)))
    refused = [code for code, _ in results if code != 201]
    job_ids = [job_id for _, job_id in results]
    if refused:
        print(f"FAIL: {len(refused)} submissions were not 201 (first: {refused[0]})")
        return 1
    print(f"  {len(job_ids)} jobs accepted (HTTP 201)")

    sample = random.Random(run).sample(range(args.jobs), min(args.replays, args.jobs))
    print(f"Replaying {len(sample)} submissions with their original keys ...")

    def replay(i: int) -> tuple[int, str]:
        code, body = call("POST", f"{base}/jobs", key, job_body(i), idem=f"load-{run}-{i}")
        return code, body.get("id", "")

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        replays = list(pool.map(replay, sample))
    bad_replays = [
        i
        for i, (code, job_id) in zip(sample, replays, strict=True)
        if code != 200 or job_id != job_ids[i]
    ]
    if bad_replays:
        print(
            f"FAIL: {len(bad_replays)} replays did not return the original job "
            f"(first index {bad_replays[0]})"
        )
        return 1
    print(f"  all {len(sample)} replays returned HTTP 200 with the original job id")

    print(f"Waiting for all jobs to finish (timeout {args.timeout}s) ...")
    final: dict[str, str] = {}
    deadline = time.monotonic() + args.timeout

    def state(job_id: str) -> tuple[str, str]:
        code, body = call("GET", f"{base}/jobs/{job_id}", key)
        return job_id, body.get("status", f"http-{code}")

    while time.monotonic() < deadline:
        pending = [j for j in job_ids if j not in final]
        if not pending:
            break
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for job_id, status_value in pool.map(state, pending):
                if status_value in TERMINAL:
                    final[job_id] = status_value
        done = len(final)
        print(f"  {done}/{len(job_ids)} finished", flush=True)
        if done < len(job_ids):
            time.sleep(2)
    elapsed = time.monotonic() - started

    counts: dict[str, int] = {}
    for status_value in final.values():
        counts[status_value] = counts.get(status_value, 0) + 1
    not_finished = len(job_ids) - len(final)

    time.sleep(STATS_CACHE_WAIT_SECONDS)
    _, after = call("GET", f"{base}/stats", key)
    created = sum(after["counts"].values()) - total_before

    print()
    print(f"Result after {elapsed:.1f}s:")
    for name in ("succeeded", "dead", "cancelled"):
        print(f"  {name:10} {counts.get(name, 0)}")
    print(f"  {'unfinished':10} {not_finished}")
    print(f"  jobs created in namespace: {created} (expected {args.jobs})")

    failures: list[str] = []
    if not_finished:
        failures.append(f"{not_finished} jobs did not finish within {args.timeout}s")
    if counts.get("dead", 0) or counts.get("cancelled", 0):
        failures.append("some jobs ended dead or cancelled")
    if created != args.jobs:
        failures.append(f"namespace gained {created} jobs, expected {args.jobs}")
    if failures:
        print("FAIL: " + "; ".join(failures))
        return 1
    print(
        f"PASS: {args.jobs} jobs succeeded, {len(sample)} replays were idempotent, no duplicates."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
