"""No-database tests: Indeed SOC->sector mapping, month arithmetic, app modules compile."""
import importlib
import py_compile
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
indeed = importlib.import_module("08_load_indeed")


def test_sector_longest_prefix_wins():
    assert indeed.sector_for("15-1252") == "Software Development"       # specific code
    assert indeed.sector_for("15-1244") == "IT Infrastructure, Operations & Support"  # falls back to 15-1
    assert indeed.sector_for("29-1141") == "Nursing"
    assert indeed.sector_for("99-9999") is None


def test_monthly_aggregation_averages_days():
    import pandas as pd
    df = pd.DataFrame({"date": ["2026-01-01", "2026-01-02", "2026-02-01"],
                       "state_abbr": ["CA"] * 3, "idx_total": [100.0, 110.0, 90.0]})
    out = indeed.monthly(df, ["state_abbr"]).set_index("date_key")
    assert out.loc[202601, "idx_total"] == 105.0 and out.loc[202601, "days"] == 2
    assert out.loc[202602, "idx_total"] == 90.0


def test_app_sources_compile():
    for f in (ROOT / "app").glob("*.py"):
        py_compile.compile(str(f), doraise=True)
    py_compile.compile(str(ROOT / "scripts" / "refresh.py"), doraise=True)
