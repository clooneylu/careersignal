"""SILVER -> GOLD: Indeed Hiring Lab job-postings index -> dim_sector, map_soc_sector,
fact_posting_index_sector, fact_posting_index_state. Idempotent (safe to run weekly or daily).

Daily index values (100 = 2020-02-01) are averaged to months so they join the monthly dim_date.
The SOC -> sector mapping is a HEURISTIC (longest SOC-prefix wins); say so in the demo.
"""
import pandas as pd
from sqlalchemy import text

from common import (chunked_execute, dq_split, finish_run, get_engine, latest_bronze, log_rejects,
                    start_run, write_silver)

# (SOC prefix, Indeed sector). Longest matching prefix wins; unmatched SOC codes stay unmapped.
SOC_TO_SECTOR = [
    ("11", "Management"),
    ("13-1071", "Human Resources"), ("13-1161", "Marketing"), ("13-1082", "Project Management"),
    ("13-1", "Management"),
    ("13-2011", "Accounting"), ("13-2053", "Insurance"), ("13-2", "Banking & Finance"),
    ("15-1211", "IT Systems & Solutions"), ("15-1221", "IT Systems & Solutions"),
    ("15-1299", "IT Systems & Solutions"),
    ("15-1252", "Software Development"), ("15-1253", "Software Development"),
    ("15-1254", "Software Development"), ("15-1255", "Software Development"),
    ("15-1256", "Software Development"), ("15-1257", "Software Development"),
    ("15-1", "IT Infrastructure, Operations & Support"),
    ("15-2", "Data & Analytics"),
    ("17-1", "Architecture"), ("17-2051", "Civil Engineering"),
    ("17-2071", "Electrical Engineering"), ("17-2072", "Electrical Engineering"),
    ("17-2141", "Mechanical Engineering"), ("17-2112", "Industrial Engineering"),
    ("17-3", "Industrial Engineering"),
    ("19-3", "Social Science"), ("19", "Scientific Research & Development"),
    ("21", "Community & Social Service"), ("23", "Legal"), ("25", "Education & Instruction"),
    ("27-3", "Media & Communications"), ("27-4", "Media & Communications"),
    ("27", "Arts & Entertainment"),
    ("29-1141", "Nursing"), ("29-2061", "Nursing"), ("29-1051", "Pharmacy"),
    ("29-2052", "Pharmacy"), ("29-1021", "Dental"), ("29-1022", "Dental"), ("29-1023", "Dental"),
    ("29-1024", "Dental"), ("29-1029", "Dental"), ("29-2021", "Dental"),
    ("29-1122", "Therapy"), ("29-1123", "Therapy"), ("29-1126", "Therapy"),
    ("29-1124", "Therapy"), ("29-1125", "Therapy"),
    ("29-1210", "Physicians & Surgeons"), ("29-1215", "Physicians & Surgeons"),
    ("29-1216", "Physicians & Surgeons"), ("29-1217", "Physicians & Surgeons"),
    ("29-1218", "Physicians & Surgeons"), ("29-1221", "Physicians & Surgeons"),
    ("29-1222", "Physicians & Surgeons"), ("29-1229", "Physicians & Surgeons"),
    ("29-1240", "Physicians & Surgeons"), ("29-1248", "Physicians & Surgeons"),
    ("29-2072", "Medical Information"),
    ("29", "Medical Technician"),
    ("31-9091", "Dental"), ("31-1131", "Nursing"), ("31-9092", "Medical Technician"),
    ("31-2", "Therapy"), ("31", "Personal Care & Home Health"),
    ("33", "Security & Public Safety"), ("35", "Food Preparation & Service"),
    ("37", "Cleaning & Sanitation"),
    ("39-9011", "Childcare"), ("39-6", "Hospitality & Tourism"), ("39-7", "Hospitality & Tourism"),
    ("39", "Personal Care & Home Health"),
    ("41-2", "Retail"), ("41", "Sales"),
    ("43-4051", "Customer Service"), ("43-3", "Accounting"), ("43-5", "Logistic Support"),
    ("43", "Administrative Assistance"),
    ("47", "Construction"), ("49", "Installation & Maintenance"), ("51", "Production & Manufacturing"),
    ("53-2", "Aviation"), ("53-3", "Driving"), ("53-7", "Loading & Stocking"),
    ("53", "Logistic Support"),
]
SOC_TO_SECTOR.sort(key=lambda x: -len(x[0]))


def sector_for(soc):
    for prefix, sector in SOC_TO_SECTOR:
        if soc.startswith(prefix):
            return sector
    return None


def monthly(df, keys):
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    df["date_key"] = df["date"].dt.year * 100 + df["date"].dt.month
    g = df.groupby(keys + ["date_key"])
    out = g.agg(**{c: (c, "mean") for c in df.columns if c.startswith("idx_")}, days=("date", "nunique"))
    return out.reset_index()


def main():
    sec = pd.read_csv(latest_bronze("indeed_sector", "*.csv"))
    st = pd.read_csv(latest_bronze("indeed_state", "*.csv"))

    # --- sector: pivot total/new postings side by side, then monthly mean
    sec["variable"] = sec["variable"].str.lower()
    wide = sec.pivot_table(index=["date", "display_name"], columns="variable",
                           values="indeed_job_postings_index", aggfunc="first").reset_index()
    wide = wide.rename(columns={"total postings": "idx_total", "new postings": "idx_new"})
    wide["sector_name"] = wide["display_name"].str.strip()
    sec_m = monthly(wide[["date", "sector_name", "idx_total", "idx_new"]], ["sector_name"])
    st["state_abbr"] = st["state"].str.upper().str.strip()
    st = st.rename(columns={"indeed_job_postings_index": "idx_total"})
    st_m = monthly(st[["date", "state_abbr", "idx_total"]], ["state_abbr"])

    rng = lambda c: (lambda d: d[c].between(1, 1000))
    sec_good, sec_rej = dq_split(sec_m, {
        "not_null:sector_name": lambda d: d["sector_name"].notna(),
        "range:idx_total_1_1000": rng("idx_total")})
    st_good, st_rej = dq_split(st_m, {
        "not_null:state": lambda d: d["state_abbr"].str.len() == 2,
        "range:idx_total_1_1000": rng("idx_total")})
    write_silver("fact_posting_index_sector", sec_good)
    write_silver("fact_posting_index_state", st_good)

    eng = get_engine()
    with eng.begin() as conn:
        run = start_run(conn, "indeed", "gold")
        chunked_execute(conn, "INSERT IGNORE INTO dim_sector (sector_name) VALUES (:n)",
                        [{"n": n} for n in sorted(sec_good["sector_name"].unique())])
        sectors = dict(conn.execute(text("SELECT sector_name, sector_key FROM dim_sector")).fetchall())
        states = dict(conn.execute(text("SELECT state_abbr, state_key FROM dim_state")).fetchall())

        # SOC -> sector bridge (only sectors that exist in the Indeed data)
        socs = [r[0] for r in conn.execute(text("SELECT DISTINCT soc_code FROM dim_occupation")).fetchall()]
        bridge = [{"s": s, "k": sectors[sector_for(s)]} for s in socs
                  if sector_for(s) in sectors]
        chunked_execute(conn, "INSERT INTO map_soc_sector (soc_code, sector_key) VALUES (:s, :k) "
                              "AS new ON DUPLICATE KEY UPDATE sector_key=new.sector_key", bridge)

        chunked_execute(conn, """
            INSERT INTO fact_posting_index_sector (sector_key, date_key, total_index, new_index, days_in_month)
            VALUES (:k, :d, :t, :n, :c)
            AS new ON DUPLICATE KEY UPDATE total_index=new.total_index, new_index=new.new_index,
              days_in_month=new.days_in_month""",
            [{"k": sectors[r.sector_name], "d": int(r.date_key), "t": round(float(r.idx_total), 2),
              "n": None if pd.isna(r.idx_new) else round(float(r.idx_new), 2), "c": int(r.days)}
             for r in sec_good.itertuples()])
        chunked_execute(conn, """
            INSERT INTO fact_posting_index_state (state_key, date_key, total_index, days_in_month)
            VALUES (:k, :d, :t, :c)
            AS new ON DUPLICATE KEY UPDATE total_index=new.total_index, days_in_month=new.days_in_month""",
            [{"k": states[r.state_abbr], "d": int(r.date_key), "t": round(float(r.idx_total), 2),
              "c": int(r.days)} for r in st_good.itertuples() if r.state_abbr in states])
        log_rejects(conn, run, "fact_posting_index_sector", sec_rej)
        log_rejects(conn, run, "fact_posting_index_state", st_rej)
        n_in = len(sec_m) + len(st_m)
        finish_run(conn, run, n_in, len(sec_good) + len(st_good), len(sec_rej) + len(st_rej))
    print(f"indeed: sector {len(sec_good)} rows ({len(sectors)} sectors), state {len(st_good)} rows; "
          f"{len(bridge)}/{len(socs)} SOC codes mapped to a sector; rejected {len(sec_rej) + len(st_rej)}")


if __name__ == "__main__":
    main()
