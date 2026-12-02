"""Print the columns and first rows of every bronze file so you can confirm the column names
the loaders guess at. Run this once after 01_ingest_bronze.py."""
import zipfile

import pandas as pd

from common import DATA_DIR

pd.set_option("display.width", 200, "display.max_columns", 30)

for f in sorted((DATA_DIR / "bronze").rglob("*")):
    if not f.is_file() or f.name.endswith(".meta.json"):
        continue
    print("=" * 100, f"\n{f}")
    if f.suffix == ".csv":
        print(pd.read_csv(f, nrows=3).T)
    elif f.suffix == ".zip":
        with zipfile.ZipFile(f) as z:
            print([n for n in z.namelist() if n.endswith(".txt")][:60])
    elif f.suffix == ".json":
        print(f.read_text()[:400])
