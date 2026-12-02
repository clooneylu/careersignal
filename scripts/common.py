"""Shared helpers: DB engine, bronze/silver storage, data-quality rules, run logging."""
import datetime as dt
import hashlib
import json
import os
import re
from pathlib import Path
from urllib.parse import quote_plus

import pandas as pd
import requests
from dotenv import load_dotenv
from sqlalchemy import create_engine, text

load_dotenv()
DATA_DIR = Path(os.getenv("DATA_DIR", "data"))
TODAY = dt.date.today().isoformat()


# ---------- database ----------
def get_engine():
    url = "mysql+pymysql://{u}:{p}@{h}:{port}/{db}?charset=utf8mb4".format(
        u=os.environ["DB_USER"],
        p=quote_plus(os.environ["DB_PASSWORD"]),
        h=os.environ["DB_HOST"],
        port=os.getenv("DB_PORT", "3306"),
        db=os.getenv("DB_NAME", "careersignal"),
    )
    return create_engine(url, pool_pre_ping=True)


def start_run(conn, source, layer):
    r = conn.execute(
        text("INSERT INTO etl_run_log (source_name, layer, started_at, status) "
             "VALUES (:s, :l, NOW(), 'running')"), {"s": source, "l": layer})
    return r.lastrowid


def finish_run(conn, run_id, rows_in, rows_passed, rows_rejected, status="success"):
    conn.execute(
        text("UPDATE etl_run_log SET finished_at=NOW(), rows_in=:a, rows_passed=:b, "
             "rows_rejected=:c, status=:s WHERE run_id=:r"),
        {"a": rows_in, "b": rows_passed, "c": rows_rejected, "s": status, "r": run_id})


def log_rejects(conn, run_id, target_table, rejects, limit=5000):
    """rejects: DataFrame with a 'rule_name' column. Stores up to `limit` rows as JSON."""
    rows = []
    for _, r in rejects.head(limit).iterrows():
        payload = r.drop("rule_name").astype(str).to_dict()
        rows.append({"run": run_id, "t": target_table, "rule": r["rule_name"],
                     "p": json.dumps(payload)})
    if rows:
        conn.execute(
            text("INSERT INTO dq_reject (run_id, target_table, rule_name, row_payload) "
                 "VALUES (:run, :t, :rule, :p)"), rows)


def chunked_execute(conn, sql, rows, size=2000):
    for i in range(0, len(rows), size):
        conn.execute(text(sql), rows[i:i + size])


# ---------- bronze / silver ----------
def save_bronze(source, filename, content: bytes, url, license_, refresh_policy):
    """Write the raw file unchanged plus a .meta.json sidecar (catalog evidence)."""
    folder = DATA_DIR / "bronze" / source / TODAY
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / filename
    path.write_bytes(content)
    meta = {
        "source_name": source, "source_url": url, "license": license_,
        "refresh_policy": refresh_policy,
        "ingested_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content),
    }
    Path(str(path) + ".meta.json").write_text(json.dumps(meta, indent=2))
    maybe_upload(path)
    maybe_upload(Path(str(path) + ".meta.json"))
    return path


def download(source, url, filename, license_, refresh_policy, headers=None):
    r = requests.get(url, headers=headers, timeout=300)
    r.raise_for_status()
    return save_bronze(source, filename, r.content, url, license_, refresh_policy)


def latest_bronze(source, pattern="*"):
    files = [p for p in (DATA_DIR / "bronze" / source).rglob(pattern)
             if p.is_file() and not p.name.endswith(".meta.json")]
    if not files:
        raise FileNotFoundError(f"No bronze files for {source}. Run 01_ingest_bronze.py first.")
    return max(files, key=lambda p: p.stat().st_mtime)


def write_silver(name, df):
    folder = DATA_DIR / "silver" / name
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{TODAY}.parquet"
    df.to_parquet(path, index=False)
    maybe_upload(path)
    return path


def maybe_upload(path: Path):
    """Optional: mirror files to S3 when S3_BUCKET is set (needs boto3 + AWS credentials)."""
    bucket = os.getenv("S3_BUCKET")
    if not bucket:
        return
    import boto3
    key = str(path.relative_to(DATA_DIR)).replace(os.sep, "/")
    boto3.client("s3").upload_file(str(path), bucket, key)


# ---------- data quality ----------
def dq_split(df, rules):
    """rules: {rule_name: function(df) -> boolean Series (True = row is good)}.
    Returns (good_df, rejects_df). Each bad row is reported once, under the first rule it fails."""
    remaining = df.copy()
    rejected = []
    for name, fn in rules.items():
        ok = fn(remaining).fillna(False)
        bad = remaining[~ok].copy()
        if len(bad):
            bad["rule_name"] = name
            rejected.append(bad)
        remaining = remaining[ok]
    rejects = pd.concat(rejected) if rejected else pd.DataFrame(columns=list(df.columns) + ["rule_name"])
    return remaining, rejects


def pick(df, candidates, required=True, label=""):
    """Find the first matching column (case-insensitive). Clear error if none."""
    lookup = {c.lower().strip(): c for c in df.columns}
    for cand in candidates:
        if cand.lower() in lookup:
            return lookup[cand.lower()]
    if required:
        raise KeyError(f"Could not find a '{label}' column. Tried {candidates}. "
                       f"Columns present: {list(df.columns)}. "
                       f"Edit the candidate list at the top of the script.")
    return None


def norm_soc(value):
    """'15-1252.00' -> '15-1252'; returns None if no SOC pattern is found."""
    m = re.search(r"(\d{2}-\d{4})", str(value))
    return m.group(1) if m else None


def date_key(ts):
    return int(ts.year) * 100 + int(ts.month) if pd.notna(ts) else None
