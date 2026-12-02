"""SILVER -> GOLD: parse the BLS JOLTS API response and load fact_jolts (upsert)."""
import json

import pandas as pd
from sqlalchemy import text

from common import (chunked_execute, dq_split, finish_run, get_engine, latest_bronze, log_rejects,
                    start_run, write_silver)

ELEMENT = {"JO": "job_openings", "HI": "hires", "LD": "layoffs_discharges", "QU": "quits"}


def parse(body):
    rows = []
    for series in body["Results"]["series"]:
        sid = series["seriesID"]
        industry, element = sid[3:9], sid[18:20]       # JTS | industry(6) ... element(2) | L
        for d in series["data"]:
            if not d["period"].startswith("M") or d["period"] == "M13":
                continue                                  # skip annual averages
            rows.append({"naics_sector": industry, "col": ELEMENT[element],
                         "date_key": int(d["year"]) * 100 + int(d["period"][1:]),
                         "value": pd.to_numeric(d["value"], errors="coerce")})   # values arrive as strings
    long = pd.DataFrame(rows)
    wide = long.pivot_table(index=["naics_sector", "date_key"], columns="col",
                            values="value", aggfunc="first").reset_index()
    for c in ELEMENT.values():
        if c not in wide:
            wide[c] = pd.NA
    return wide


def main():
    body = json.loads(latest_bronze("bls_jolts", "*.json").read_text())
    wide = parse(body)
    rules = {
        "not_null:openings_or_layoffs": lambda d: d["job_openings"].notna() | d["layoffs_discharges"].notna(),
        "range:values>=0": lambda d: (d[list(ELEMENT.values())].fillna(0) >= 0).all(axis=1),
    }
    good, rejects = dq_split(wide, rules)
    write_silver("fact_jolts", good)

    eng = get_engine()
    with eng.begin() as conn:
        run = start_run(conn, "bls_jolts", "gold")
        inds = dict(conn.execute(text("SELECT naics_sector, industry_key FROM dim_industry")).fetchall())
        rows = [{"ik": inds[r.naics_sector], "dk": int(r.date_key),
                 **{k: (None if pd.isna(getattr(r, v)) else int(round(getattr(r, v))))
                    for k, v in {"jo": "job_openings", "hi": "hires",
                                 "ld": "layoffs_discharges", "qu": "quits"}.items()}}
                for r in good.itertuples() if r.naics_sector in inds]
        chunked_execute(conn, """
            INSERT INTO fact_jolts (industry_key, date_key, job_openings, hires, layoffs_discharges, quits)
            VALUES (:ik, :dk, :jo, :hi, :ld, :qu)
            AS new ON DUPLICATE KEY UPDATE job_openings=new.job_openings, hires=new.hires,
              layoffs_discharges=new.layoffs_discharges, quits=new.quits""", rows)
        log_rejects(conn, run, "fact_jolts", rejects)
        finish_run(conn, run, len(wide), len(good), len(rejects))
    print(f"fact_jolts: {len(good)} loaded, {len(rejects)} rejected")


if __name__ == "__main__":
    main()
