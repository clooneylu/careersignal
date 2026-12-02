"""No-database tests for the pure transform logic. Run: python tests/test_transforms.py"""
import importlib
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
warn = importlib.import_module("04_load_warn")
jolts = importlib.import_module("05_load_jolts")
occ = importlib.import_module("03_load_occupation")
seed = importlib.import_module("00_seed")


def test_warn():
    raw = pd.DataFrame({
        "Company": ["Acme Steel Products", "Acme Steel Products", "Big Bank NA", "No State Inc",
                    "Bad Count LLC", "", "Old Co"],
        "State": ["CA", "CA", "New York", "ZZ", "TX", "TX", "OH"],
        "Notice_Date": ["2026-05-01", "2026-05-01", "2026-06-10", "2026-06-10", "2026-06-10", "2026-06-10", "1995-01-01"],
        "Effective_Date": ["2026-07-01", "2026-07-01", None, "2026-07-01", "2026-07-01", "2026-07-01", "1995-02-01"],
        "Employees_Affected": ["100", "100", "50", "10", "-5", "10", "20"],
    })
    good, rej = warn.transform(raw)
    assert len(good) == 2, good
    assert set(rej.rule_name) == {"valid:state", "range:employees_0_to_100000",
                                  "not_null:company_name", "range:date_2000_to_next_year",
                                  "dup:company_state_date_count"}, set(rej.rule_name)
    assert good.loc[good.company_name == "Big Bank NA", "date_key"].iloc[0] == 202606   # fell back to notice date
    assert good.loc[good.company_name == "Big Bank NA", "state_abbr"].iloc[0] == "NY"
    assert good.loc[good.company_name == "Big Bank NA", "industry_code"].iloc[0] == "510099"


def test_jolts():
    ids = [f"JTS{i}" + "0" * 9 + f"{e}L" for i in ("000000", "510000") for e in ("JO", "LD")]
    assert all(len(s) == 21 for s in ids)
    assert ids[0] == "JTS000000000000000JOL"          # matches BLS's documented example
    body = {"Results": {"series": [
        {"seriesID": ids[0], "data": [{"year": "2026", "period": "M08", "value": "7200"},
                                      {"year": "2026", "period": "M13", "value": "7000"}]},
        {"seriesID": ids[1], "data": [{"year": "2026", "period": "M08", "value": "1700"}]},
        {"seriesID": ids[2], "data": [{"year": "2026", "period": "M08", "value": "300"}]}]}}
    wide = jolts.parse(body)
    assert len(wide) == 2 and wide.loc[wide.naics_sector == "000000", "job_openings"].iloc[0] == 7200
    assert set(jolts.ELEMENT.values()) <= set(wide.columns)


def test_occupation():
    onet = pd.DataFrame({"soc_code": ["15-1252", "41-2011", "47-2061", "29-1141"],
                         "title": ["Software Developers", "Cashiers", "Construction Laborers", "Registered Nurses"]})
    econ = pd.DataFrame({"soc_code": ["15-1252", "15-1252", "41-2011"], "ai_usage_share": [0.2, 0.1, 0.01]})
    econ = econ.groupby("soc_code", as_index=False)["ai_usage_share"].sum()   # what read_econ_share() does
    good, rej = occ.build(onet, econ, pd.Timestamp("2026-06-26").date())
    assert len(good) == 4 and len(rej) == 0
    top = good.sort_values("ai_usage_share").iloc[-1]
    assert top.soc_code == "15-1252" and abs(top.ai_usage_share - 0.3) < 1e-9 and top.exposure_quartile == 4
    assert set(good.exposure_quartile) == {1, 2, 3, 4}


def test_seed_lists():
    assert len(seed.JOLTS_INDUSTRIES) == 11 and len(seed.REGION_OF) == 51


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
