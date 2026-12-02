"""SILVER -> GOLD: build dim_occupation (SCD type 2) from O*NET titles + Anthropic Economic Index.

 * O*NET 'Occupation Data.txt' gives the list of occupations (SOC code + title).
 * The Economic Index gives AI usage; we sum its share per SOC code to one row per occupation.

THE ONE STEP THAT NEEDS YOUR EYES: Economic Index column names change between releases.
Run 02_inspect.py, then set ECON_SOC_COL / ECON_SHARE_COL (and optionally ECON_FILTER) in .env,
or edit the candidate lists below.

Usage: python 03_load_occupation.py [--release 2026-06-26]
"""
import argparse
import os
import zipfile

import pandas as pd
from sqlalchemy import text

from common import (chunked_execute, dq_split, finish_run, get_engine, latest_bronze, log_rejects,
                    norm_soc, pick, start_run, write_silver)

SOC_CANDIDATES = ["soc_code", "soc", "occ_code", "onet_soc_code", "o*net-soc code", "occupation_code"]
SHARE_CANDIDATES = ["ai_usage_share", "pct", "share", "usage_share", "percentage", "value"]


def read_onet_occupations():
    z = latest_bronze("onet", "*.zip")
    with zipfile.ZipFile(z) as zf:
        name = next(n for n in zf.namelist() if n.endswith("Occupation Data.txt"))
        df = pd.read_csv(zf.open(name), sep="\t", dtype=str)
    df["soc_code"] = df["O*NET-SOC Code"].map(norm_soc)
    df["is_base"] = df["O*NET-SOC Code"].str.endswith(".00")
    df = df.sort_values("is_base", ascending=False).drop_duplicates("soc_code")
    return df[["soc_code", "Title"]].rename(columns={"Title": "title"}).dropna()


def read_econ_share():
    """Sum the Economic Index share per SOC code. Uses the largest bronze CSV unless ECON_FILE is set."""
    path = os.getenv("ECON_FILE")
    if path is None:
        csvs = [p for p in (latest_bronze("econ_index", "*.csv").parent).glob("*.csv")]
        path = max(csvs, key=lambda p: p.stat().st_size)
    df = pd.read_csv(path)
    if os.getenv("ECON_FILTER"):                       # e.g. "facet == 'onet_task'"
        df = df.query(os.environ["ECON_FILTER"])
    soc = os.getenv("ECON_SOC_COL") or pick(df, SOC_CANDIDATES, label="SOC code")
    share = os.getenv("ECON_SHARE_COL") or pick(df, SHARE_CANDIDATES, label="usage share")
    out = pd.DataFrame({"soc_code": df[soc].map(norm_soc),
                        "ai_usage_share": pd.to_numeric(df[share], errors="coerce")})
    out = out.dropna().groupby("soc_code", as_index=False)["ai_usage_share"].sum()
    return out


def build(onet, econ, release):
    df = onet.merge(econ, on="soc_code", how="left")
    df["ai_usage_share"] = df["ai_usage_share"].fillna(0.0)    # 0 = no observed usage
    ranks = df["ai_usage_share"].rank(method="first")
    df["exposure_quartile"] = pd.qcut(ranks, 4, labels=[1, 2, 3, 4]).astype(int)
    df["major_group"] = df["soc_code"].str[:2]
    df["index_release"] = release
    rules = {
        "not_null:soc_code": lambda d: d["soc_code"].notna(),
        "not_null:title": lambda d: d["title"].notna() & (d["title"].str.len() > 0),
        "range:ai_usage_share>=0": lambda d: d["ai_usage_share"] >= 0,
        "dup:soc_code": lambda d: ~d["soc_code"].duplicated(),
    }
    return dq_split(df, rules)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--release", default=os.getenv("ECON_RELEASE", "2026-06-26"))
    release = pd.to_datetime(ap.parse_args().release).date()

    good, rejects = build(read_onet_occupations(), read_econ_share(), release)
    write_silver("dim_occupation", good)
    rows = [{"soc": r.soc_code, "title": r.title[:200], "mg": r.major_group,
             "ai": float(r.ai_usage_share), "q": int(r.exposure_quartile), "rel": release}
            for r in good.itertuples()]

    eng = get_engine()
    with eng.begin() as conn:
        run = start_run(conn, "dim_occupation", "gold")
        # SCD2: close out rows from older releases, then upsert this release
        conn.execute(text("UPDATE dim_occupation SET is_current=FALSE, valid_to=:rel "
                          "WHERE is_current=TRUE AND index_release < :rel"), {"rel": release})
        chunked_execute(conn, """
            INSERT INTO dim_occupation
              (soc_code, title, major_group, ai_usage_share, exposure_quartile,
               index_release, valid_from, is_current)
            VALUES (:soc, :title, :mg, :ai, :q, :rel, :rel, TRUE)
            AS new ON DUPLICATE KEY UPDATE
              title=new.title, ai_usage_share=new.ai_usage_share,
              exposure_quartile=new.exposure_quartile""", rows)
        log_rejects(conn, run, "dim_occupation", rejects)
        finish_run(conn, run, len(good) + len(rejects), len(good), len(rejects))
    print(f"dim_occupation: {len(good)} loaded, {len(rejects)} rejected "
          f"({(good.ai_usage_share > 0).sum()} with observed AI usage)")


if __name__ == "__main__":
    main()
