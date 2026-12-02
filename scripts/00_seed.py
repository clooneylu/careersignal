"""Seed the small conformed dimensions: dim_date, dim_state, dim_industry. Safe to re-run."""
import pandas as pd
import us
from sqlalchemy import text

from common import chunked_execute, get_engine

REGIONS = {
    "Northeast": "CT ME MA NH RI VT NJ NY PA",
    "Midwest": "IL IN MI OH WI IA KS MN MO NE ND SD",
    "South": "DE FL GA MD NC SC VA DC WV AL KY MS TN AR LA OK TX",
    "West": "AZ CO ID MT NV NM UT WY AK CA HI OR WA",
}
REGION_OF = {abbr: reg for reg, s in REGIONS.items() for abbr in s.split()}

# JOLTS industry codes (BLS file jt.industry). Verify against
# https://download.bls.gov/pub/time.series/jt/jt.industry if BLS changes them.
JOLTS_INDUSTRIES = {
    "000000": "Total nonfarm",
    "100000": "Total private",
    "230000": "Construction",
    "300000": "Manufacturing",
    "400000": "Trade, transportation, and utilities",
    "510000": "Information",
    "510099": "Financial activities",
    "540099": "Professional and business services",
    "600000": "Education and health services",
    "700000": "Leisure and hospitality",
    "810000": "Other services",
}


def main():
    eng = get_engine()
    months = pd.date_range("2000-01-01", "2030-12-01", freq="MS")
    dates = [{"k": d.year * 100 + d.month, "m": d.date(), "y": d.year,
              "q": (d.month - 1) // 3 + 1, "mo": d.month} for d in months]
    states = [{"abbr": s.abbr, "name": s.name, "fips": s.fips, "reg": REGION_OF.get(s.abbr)}
              for s in list(us.states.STATES) + [us.states.DC]]
    states.append({"abbr": "US", "name": "United States (national)", "fips": None, "reg": None})
    inds = [{"c": c, "n": n} for c, n in JOLTS_INDUSTRIES.items()]

    with eng.begin() as conn:
        chunked_execute(conn,
            "INSERT IGNORE INTO dim_date (date_key, month_start, year, quarter, month) "
            "VALUES (:k, :m, :y, :q, :mo)", dates)
        chunked_execute(conn,
            "INSERT IGNORE INTO dim_state (state_abbr, state_name, fips_code, region) "
            "VALUES (:abbr, :name, :fips, :reg)", states)
        chunked_execute(conn,
            "INSERT IGNORE INTO dim_industry (naics_sector, sector_name) VALUES (:c, :n)", inds)
        for t in ("dim_date", "dim_state", "dim_industry"):
            n = conn.execute(text(f"SELECT COUNT(*) FROM {t}")).scalar()
            print(f"{t}: {n} rows")


if __name__ == "__main__":
    main()
