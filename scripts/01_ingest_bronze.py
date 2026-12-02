"""BRONZE: land raw source files unchanged, with license / URL / refresh policy / timestamp.

Usage:  python 01_ingest_bronze.py warn|econ|onet|bls|all
URLs come from .env so you can paste the exact link from each source's page.
"""
import datetime as dt
import json
import os
import sys

import requests

from common import download, save_bronze


def need(name):
    v = os.getenv(name)
    if not v:
        sys.exit(f"Missing {name} in .env (see README step 4).")
    return v


def warn():
    url = need("WARN_CSV_URL")
    p = download("warn", url, "warn_notices.csv", "CC BY 4.0 (attribute 'WARN Feed')", "daily")
    print("saved", p)


def warn_nc():
    """Top-up source: NextChapter's live WARN file (CC BY 4.0, rebuilt from state portals, 2024-12 onward).
    The Hugging Face mirror above stopped updating on 2026-09-25; this file fills the gap after it."""
    url = os.getenv("WARN_TOPUP_URL", "https://launchyournextchapter.com/data/layoffs.csv")
    p = download("warn_nc", url, "layoffs.csv", "CC BY 4.0 (attribute 'NextChapter layoff tracker')", "daily")
    print("saved", p)


def econ():
    for i, url in enumerate(need("ECON_CSV_URLS").split(","), 1):
        url = url.strip()
        name = url.split("/")[-1].split("?")[0] or f"econ_{i}.csv"
        p = download("econ_index", url, name, "CC-BY (Anthropic Economic Index)", "on new release")
        print("saved", p)


def onet():
    url = need("ONET_TEXT_ZIP_URL")   # the *text* zip of O*NET 31.0
    p = download("onet", url, "onet_text.zip", "CC BY 4.0 (O*NET Resource Center)", "yearly")
    print("saved", p)


def bls():
    """JOLTS (levels, seasonally adjusted) for each industry in dim_industry."""
    from importlib import import_module
    seed = import_module("00_seed")
    ids = []
    for ind in seed.JOLTS_INDUSTRIES:
        for el in ("JO", "HI", "LD", "QU"):          # openings, hires, layoffs, quits
            # JTS + industry(6) + state(2) + area(5) + size class(2) + element(2) + level 'L' = 21 chars
            ids.append(f"JTS{ind}" + "0" * 9 + f"{el}L")
    payload = {
        "seriesid": ids,
        "startyear": os.getenv("BLS_START_YEAR", "2022"),
        "endyear": str(dt.date.today().year),
        "registrationkey": need("BLS_API_KEY"),
    }
    url = "https://api.bls.gov/publicAPI/v2/timeseries/data/"
    r = requests.post(url, json=payload, timeout=120)
    r.raise_for_status()
    body = r.json()
    if body.get("status") != "REQUEST_SUCCEEDED":
        sys.exit(f"BLS error: {body.get('message')}")
    p = save_bronze("bls_jolts", "jolts.json", json.dumps(body).encode(), url,
                    "Public domain (BLS)", "monthly")
    print("saved", p)


def indeed():
    """Indeed Hiring Lab Job Postings Index (GitHub, CC BY 4.0, daily data refreshed weekly)."""
    base = "https://raw.githubusercontent.com/hiring-lab/job_postings_tracker/master/US/"
    for source, fname in (("indeed_sector", "job_postings_by_sector_US.csv"),
                          ("indeed_state", "state_job_postings_us.csv")):
        p = download(source, base + fname, fname,
                     "CC BY 4.0 (Indeed Hiring Lab, attribution required)", "weekly")
        print("saved", p)


ACTIONS = {"warn": warn, "warn_nc": warn_nc, "econ": econ, "onet": onet, "bls": bls, "indeed": indeed}

if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "all"
    for name in (ACTIONS if which == "all" else [which]):
        ACTIONS[name]()
