"""SILVER -> GOLD: clean WARN layoff notices and load fact_layoff. Idempotent (safe to run daily).

Column names are guessed from the candidate lists; edit them if 02_inspect.py shows different ones.
"""
import re

import pandas as pd
import us
from sqlalchemy import text

from common import (chunked_execute, date_key, dq_split, finish_run, get_engine, latest_bronze,
                    log_rejects, pick, start_run, write_silver)

COMPANY = ["company", "company_name", "employer", "employer_name"]
STATE = ["state", "state_abbr"]
NOTICE = ["notice_date", "received_date", "date_received"]
EFFECTIVE = ["effective_date", "layoff_date", "layoff_start_date"]
EMPLOYEES = ["employees_affected", "workers_affected", "number_of_workers", "workers", "employees", "jobs_affected"]
NTYPE = ["notice_type", "type", "layoff_type"]

NAME_TO_ABBR = {s.name.lower(): s.abbr for s in list(us.states.STATES) + [us.states.DC]}

# Heuristic employer -> JOLTS industry (WARN has no industry field). Unmatched stay NULL.
# This is a keyword guess, not ground truth: report the match rate and say so in the demo.
INDUSTRY_RULES = [
    (r"hospital|health|medical|nursing|clinic|pharma|care center|university|college|school", "600000"),
    (r"bank|financial|insurance|credit|mortgage|capital|bancorp", "510099"),
    (r"software|technolog|data|cloud|telecom|communications|media|google|amazon|microsoft|meta platforms|broadcast", "510000"),
    (r"manufactur|steel|plastic|foods|industries|products|motors|paper|mills|chemical|packaging", "300000"),
    (r"hotel|resort|restaurant|casino|hospitality|entertainment|cinema|airlines|cruise", "700000"),
    (r"stores|retail|walmart|target|logistics|distribution|trucking|freight|warehouse|transport|grocery", "400000"),
    (r"construction|builders|contracting|roofing", "230000"),
    (r"consulting|staffing|services|solutions|engineering|marketing|advertising", "540099"),
]


VALID_ABBR = set(NAME_TO_ABBR.values())


def norm_state(v):
    s = str(v).strip()
    if s.upper() in VALID_ABBR:
        return s.upper()
    return NAME_TO_ABBR.get(s.lower())      # None when unknown -> rejected by 'valid:state'


def guess_industry(name):
    for pattern, code in INDUSTRY_RULES:
        if re.search(pattern, str(name), flags=re.I):
            return code
    return None


def transform(raw):
    """Pure function: raw WARN DataFrame -> (good, rejects). No database access."""
    c, s = pick(raw, COMPANY, label="company"), pick(raw, STATE, label="state")
    n = pick(raw, NOTICE, required=False)
    e = pick(raw, EFFECTIVE, required=False)
    emp = pick(raw, EMPLOYEES, label="employees affected")
    t = pick(raw, NTYPE, required=False)

    df = pd.DataFrame({
        "company_name": raw[c].astype("string").str.strip(),
        "state_abbr": raw[s].map(norm_state),
        "notice_date": pd.to_datetime(raw[n], errors="coerce") if n else pd.NaT,
        "effective_date": pd.to_datetime(raw[e], errors="coerce") if e else pd.NaT,
        "employees_affected": pd.to_numeric(raw[emp], errors="coerce"),
        "notice_type": raw[t].astype("string").str[:40] if t else None,
    })
    # use effective_date, fall back to notice_date (pipeline design: slide 6, step 3)
    df["when"] = df["effective_date"].fillna(df["notice_date"])
    df["date_key"] = df["when"].map(date_key)
    df["industry_code"] = df["company_name"].map(guess_industry)

    key = ["company_name", "state_abbr", "effective_date", "employees_affected"]
    rules = {
        "not_null:company_name": lambda d: d["company_name"].notna() & (d["company_name"] != ""),
        "valid:state": lambda d: d["state_abbr"].notna(),
        "not_null:date": lambda d: d["when"].notna(),
        "range:date_2000_to_next_year": lambda d: d["when"].between("2000-01-01", pd.Timestamp.today() + pd.DateOffset(years=1)),
        "range:employees_0_to_100000": lambda d: d["employees_affected"].isna() | d["employees_affected"].between(0, 100000),
        "dup:company_state_date_count": lambda d: ~d.duplicated(subset=key, keep="first"),
    }
    return dq_split(df, rules)


def topup_rows():
    """Notices from the live top-up file that are newer than the main mirror's last update.
    Cutting at the mirror's newest first_seen date avoids counting the same notice twice
    (the two files spell some employer names differently, so exact de-duplication would miss them)."""
    main_df = pd.read_csv(latest_bronze("warn", "*.csv"), dtype=str, usecols=["first_seen"])
    cutoff = pd.to_datetime(main_df["first_seen"], errors="coerce", utc=True).max().tz_localize(None).normalize()
    try:
        nc = pd.read_csv(latest_bronze("warn_nc", "*.csv"), dtype=str)
    except FileNotFoundError:
        return nc_empty()
    d = pd.to_datetime(nc["notice_date"], errors="coerce")
    return nc[d > cutoff]


def nc_empty():
    return pd.DataFrame(columns=["employer", "state", "notice_date", "effective_date", "workers", "layoff_type"])


def main():
    raw = pd.read_csv(latest_bronze("warn", "*.csv"), dtype=str)
    top = topup_rows()
    print(f"top-up rows after mirror cutoff: {len(top)}")
    good, rejects = transform(raw)
    if len(top):
        g2, r2 = transform(top)
        good = pd.concat([good, g2], ignore_index=True)
        rejects = pd.concat([rejects, r2], ignore_index=True)
    write_silver("fact_layoff", good)

    eng = get_engine()
    with eng.begin() as conn:
        run = start_run(conn, "warn", "gold")
        states = dict(conn.execute(text("SELECT state_abbr, state_key FROM dim_state")).fetchall())
        inds = dict(conn.execute(text("SELECT naics_sector, industry_key FROM dim_industry")).fetchall())
        rows = []
        for r in good.itertuples():
            rows.append({
                "co": r.company_name[:200], "st": states[r.state_abbr], "dk": int(r.date_key),
                "ik": inds.get(r.industry_code),
                "nd": None if pd.isna(r.notice_date) else r.notice_date.date(),
                "ed": None if pd.isna(r.effective_date) else r.effective_date.date(),
                "emp": None if pd.isna(r.employees_affected) else int(r.employees_affected),
                "nt": None if r.notice_type is None or pd.isna(r.notice_type) else r.notice_type})
        chunked_execute(conn, """
            INSERT IGNORE INTO fact_layoff
              (company_name, state_key, date_key, industry_key, notice_date, effective_date,
               employees_affected, notice_type)
            VALUES (:co, :st, :dk, :ik, :nd, :ed, :emp, :nt)""", rows)
        log_rejects(conn, run, "fact_layoff", rejects)
        finish_run(conn, run, len(raw) + len(top), len(good), len(rejects))
    mapped = good["industry_code"].notna().mean() * 100 if len(good) else 0
    print(f"fact_layoff: {len(raw) + len(top)} in, {len(good)} passed, {len(rejects)} rejected; "
          f"{mapped:.0f}% mapped to an industry")


if __name__ == "__main__":
    main()
