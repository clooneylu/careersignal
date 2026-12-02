"""LIVE API (weekly): Adzuna job-posting counts per occupation, loaded straight into fact_job_posting.

For each occupation we make two calls (national, state = 'US'):
  total postings   what=<title>
  entry-level      what=<title>  what_or="entry level junior graduate intern associate"
A weekly run overwrites the current month's row, so the table builds a monthly time series going
forward. (Adzuna also has a historical endpoint for backfilling to 2023 - confirm its path and
parameters in the interactive docs at developer.adzuna.com before relying on it.)

Free-tier limits are small (about 25 calls/minute, a few hundred per day), so we sample
ADZUNA_OCC_LIMIT occupations: half from the top exposure quartile, half from the bottom.
Check Adzuna's terms before redistributing the data.
"""
import datetime as dt
import json
import os
import re
import sys
import time

import requests
from sqlalchemy import text

from common import chunked_execute, finish_run, get_engine, save_bronze, start_run

BASE = "https://api.adzuna.com/v1/api/jobs/us/search/1"
ENTRY_WORDS = "entry level junior graduate intern associate"


def clean(title):
    return re.sub(r",.*$", "", title).strip()          # "Writers and Authors" ok; ", All Other" dropped


def count(params, retries=4):
    for attempt in range(retries):
        r = requests.get(BASE, params=params, timeout=60)
        if r.status_code == 429:
            time.sleep(15 * (attempt + 1))
            continue
        r.raise_for_status()
        return r.json().get("count", 0)
    raise RuntimeError("Adzuna rate limit: try again later or lower ADZUNA_OCC_LIMIT")


def main():
    app_id, app_key = os.environ["ADZUNA_APP_ID"], os.environ["ADZUNA_APP_KEY"]
    limit = int(os.getenv("ADZUNA_OCC_LIMIT", "30"))
    half = max(limit // 2, 1)
    eng = get_engine()
    today = dt.date.today()
    dkey = today.year * 100 + today.month

    with eng.begin() as conn:
        occs = conn.execute(text("""
            (SELECT occupation_key, title FROM dim_occupation
              WHERE is_current AND exposure_quartile = 4 ORDER BY ai_usage_share DESC LIMIT :h)
            UNION ALL
            (SELECT occupation_key, title FROM dim_occupation
              WHERE is_current AND exposure_quartile = 1 ORDER BY RAND(42) LIMIT :h)"""), {"h": half}).fetchall()
        us_key = conn.execute(text("SELECT state_key FROM dim_state WHERE state_abbr='US'")).scalar()
        run = start_run(conn, "adzuna", "gold")

    rows, raw = [], []
    for occ_key, title in occs:
        q = clean(title)
        base = {"app_id": app_id, "app_key": app_key, "results_per_page": 1, "what": q}
        total = count(base)
        time.sleep(2.6)
        entry = count({**base, "what_or": ENTRY_WORDS})
        time.sleep(2.6)
        entry = min(entry, total)                        # entry-level is a subset (check constraint)
        raw.append({"occupation_key": occ_key, "query": q, "total": total, "entry": entry})
        rows.append({"o": occ_key, "s": us_key, "d": dkey, "t": total, "e": entry})
        print(f"{q:55s} total={total:6d} entry={entry:5d}")

    save_bronze("adzuna", f"postings_{today.isoformat()}.json", json.dumps(raw).encode(),
                BASE, "Free key; check Adzuna terms", "weekly")
    with eng.begin() as conn:
        chunked_execute(conn, """
            INSERT INTO fact_job_posting (occupation_key, state_key, date_key, posting_count, entry_level_count)
            VALUES (:o, :s, :d, :t, :e)
            AS new ON DUPLICATE KEY UPDATE posting_count=new.posting_count,
              entry_level_count=new.entry_level_count""", rows)
        finish_run(conn, run, len(occs), len(rows), 0)
    print(f"fact_job_posting: {len(rows)} rows upserted for {dkey}")


if __name__ == "__main__":
    sys.exit(main())
