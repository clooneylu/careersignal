"""OPTIONAL: load national BLS OEWS employment + median wage into fact_oews.

Download the national OEWS spreadsheet yourself from https://www.bls.gov/oes/tables.htm
(e.g. national_M2024_dl.xlsx), then:
    python 07_load_oews.py --file path/to/national_M2024_dl.xlsx --year 2024
"""
import argparse

import pandas as pd
from sqlalchemy import text

from common import chunked_execute, dq_split, finish_run, get_engine, log_rejects, norm_soc, start_run


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", required=True)
    ap.add_argument("--year", type=int, required=True)
    a = ap.parse_args()

    raw = pd.read_excel(a.file, dtype=str)
    raw = raw[raw["O_GROUP"].str.lower() == "detailed"]
    df = pd.DataFrame({
        "soc_code": raw["OCC_CODE"].map(norm_soc),
        "employment": pd.to_numeric(raw["TOT_EMP"], errors="coerce"),      # '**' -> NaN
        "median_wage": pd.to_numeric(raw["A_MEDIAN"], errors="coerce"),    # '*' or '#' -> NaN
    })
    good, rejects = dq_split(df, {
        "not_null:soc_code": lambda d: d["soc_code"].notna(),
        "range:employment>=0": lambda d: d["employment"].isna() | (d["employment"] >= 0),
        "dup:soc_code": lambda d: ~d["soc_code"].duplicated(),
    })

    eng = get_engine()
    with eng.begin() as conn:
        run = start_run(conn, "oews", "gold")
        occ = dict(conn.execute(text("SELECT soc_code, occupation_key FROM dim_occupation WHERE is_current")).fetchall())
        us_key = conn.execute(text("SELECT state_key FROM dim_state WHERE state_abbr='US'")).scalar()
        rows = [{"o": occ[r.soc_code], "s": us_key, "d": a.year * 100 + 1,
                 "e": None if pd.isna(r.employment) else int(r.employment),
                 "w": None if pd.isna(r.median_wage) else float(r.median_wage)}
                for r in good.itertuples() if r.soc_code in occ]
        chunked_execute(conn, """
            INSERT INTO fact_oews (occupation_key, state_key, date_key, employment, median_wage)
            VALUES (:o, :s, :d, :e, :w)
            AS new ON DUPLICATE KEY UPDATE employment=new.employment, median_wage=new.median_wage""", rows)
        log_rejects(conn, run, "fact_oews", rejects)
        finish_run(conn, run, len(df), len(rows), len(rejects))
    print(f"fact_oews: {len(rows)} rows loaded")


if __name__ == "__main__":
    main()
