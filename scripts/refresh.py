"""Scheduled refresh entrypoint (runs in a container on ECS Fargate, triggered by EventBridge Scheduler).

Usage:  python refresh.py daily | warn | indeed | bls | monthly | catalog

  daily    WARN layoffs, then Indeed postings index (cheap, idempotent, safe to run every day)
  monthly  BLS JOLTS
Every step is idempotent (upserts / INSERT IGNORE), so re-running never duplicates rows.
Each loader writes its own row to etl_run_log; this wrapper adds a freshness check for the source
and exits non-zero if any step failed, so the scheduler / CloudWatch show the failure.
"""
import datetime as dt
import importlib
import sys
import time
import traceback

import pandas as pd

from common import latest_bronze

STALE_AFTER_DAYS = 7      # states post irregularly (weekends, holidays)


def ingest(action):
    importlib.import_module("01_ingest_bronze").ACTIONS[action]()


def load(module):
    importlib.import_module(module).main()


def check_warn_freshness():
    """Report how old the newest WARN notice is. Uses the live top-up file (the main mirror is frozen)."""
    df = pd.read_csv(latest_bronze("warn_nc", "*.csv"), dtype=str, usecols=["notice_date"])
    d = pd.to_datetime(df["notice_date"], errors="coerce")
    newest = d[d <= pd.Timestamp.now()].max()
    age = (pd.Timestamp.now() - newest).days
    flag = "OK" if age <= STALE_AFTER_DAYS else "WARNING: SOURCE LOOKS STALE"
    print(f"[freshness] WARN newest notice_date={newest:%Y-%m-%d}, age={age} days -> {flag}", flush=True)


JOBS = {
    "warn":   [("ingest warn", lambda: ingest("warn")), ("ingest warn top-up", lambda: ingest("warn_nc")),
               ("freshness", check_warn_freshness),
               ("load fact_layoff", lambda: load("04_load_warn"))],
    "indeed": [("ingest indeed", lambda: ingest("indeed")),
               ("load indeed", lambda: load("08_load_indeed"))],
    "bls":    [("ingest bls", lambda: ingest("bls")), ("load fact_jolts", lambda: load("05_load_jolts"))],
}
JOBS["catalog"] = [("data catalog", lambda: load("10_catalog"))]
JOBS["daily"] = JOBS["warn"] + JOBS["indeed"] + JOBS["catalog"]
JOBS["monthly"] = JOBS["bls"] + JOBS["catalog"]


def main():
    job = sys.argv[1] if len(sys.argv) > 1 else "daily"
    if job not in JOBS:
        sys.exit(f"Unknown job '{job}'. Choose from {sorted(JOBS)}")
    print(f"[refresh] job={job} started {dt.datetime.now(dt.timezone.utc).isoformat()}", flush=True)
    failed = []
    for name, fn in JOBS[job]:
        t0 = time.time()
        try:
            fn()
            print(f"[refresh] OK   {name} ({time.time() - t0:.1f}s)", flush=True)
        except (Exception, SystemExit) as e:           # ingest scripts use sys.exit() on errors
            failed.append(name)
            traceback.print_exc()
            print(f"[refresh] FAIL {name}: {e!r}", flush=True)
    print(f"[refresh] job={job} finished; failed steps: {failed or 'none'}", flush=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
