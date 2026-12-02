"""Fill / refresh the data_catalog table (owner, source, license, refresh policy, sensitivity, retention, PII).
Static descriptions live here (reviewable in git); last_accessed comes from the bronze .meta.json written at
ingest time when that file is present, otherwise the existing value is kept. Idempotent.
"""
import datetime as dt
import json

from sqlalchemy import text

from common import DATA_DIR, get_engine

PUBLIC = "public"
RAW_RETENTION = "Raw files kept in S3 (careersignal-lake) with .meta.json until project teardown"
GOLD_RETENTION = "Rebuilt from raw by the pipeline; kept while the database exists"

# (dataset_name, owner, source_url, license, refresh_policy, bronze source_name or None, default last_accessed, retention, pii)
CATALOG = [
    ("warn_notices", "WARN Feed (APProjects mirror of state labor agencies)",
     "https://huggingface.co/datasets/APProjects/us-warn-act-layoffs-notices-daily",
     "CC BY 4.0 (attribute 'WARN Feed')", "daily job; this mirror froze on 2026-09-25 (history only)", "warn", None, RAW_RETENTION,
     "Company names and locations only; no employee-level data"),
    ("warn_notices_live", "NextChapter layoff tracker (state labor agencies)",
     "https://launchyournextchapter.com/data/layoffs.csv",
     "CC BY 4.0 (attribute 'NextChapter layoff tracker')", "daily job; fills notices after the mirror's last update",
     "warn_nc", None, RAW_RETENTION, "Company names and locations only; no employee-level data"),
    ("bls_jolts", "US Bureau of Labor Statistics",
     "https://api.bls.gov/publicAPI/v2/timeseries/data/", "Public domain (BLS)", "monthly", "bls_jolts",
     "2026-11-29", RAW_RETENTION, "None (national aggregates)"),
    ("indeed_postings_sector", "Indeed Hiring Lab",
     "https://github.com/hiring-lab/job_postings_tracker", "CC BY 4.0 (attribution to Indeed Hiring Lab)",
     "daily job; published weekly", "indeed_sector", None, RAW_RETENTION, "None (aggregate index)"),
    ("indeed_postings_state", "Indeed Hiring Lab",
     "https://github.com/hiring-lab/job_postings_tracker", "CC BY 4.0 (attribution to Indeed Hiring Lab)",
     "daily job; published weekly", "indeed_state", None, RAW_RETENTION, "None (aggregate index)"),
    ("anthropic_economic_index", "Anthropic",
     "https://huggingface.co/datasets/Anthropic/EconomicIndex", "CC-BY (Anthropic Economic Index)",
     "on new release (2026-06-26 loaded)", "econ_index", "2026-11-29", RAW_RETENTION,
     "None (aggregated, anonymised usage shares)"),
    ("onet_database", "O*NET Resource Center (US Dept. of Labor)",
     "https://www.onetcenter.org/database.html", "CC BY 4.0 (O*NET Resource Center)", "yearly (v31.0 loaded)",
     "onet", "2026-11-29", RAW_RETENTION, "None (occupation-level ratings)"),
    ("adzuna_sample", "Adzuna", "https://api.adzuna.com/v1/api/jobs/us/search/1",
     "Free API key; Adzuna terms apply", "not scheduled (small test sample, not used in the analysis)", "adzuna",
     "2026-11-29", RAW_RETENTION, "None (counts only)"),
    ("gold.fact_layoff", "CareerSignal team", "derived from warn_notices + warn_notices_live", "Inherits CC BY 4.0",
     "daily job", None, None, GOLD_RETENTION, "Company names only; industry is a keyword guess (about 32% mapped)"),
    ("gold.fact_jolts", "CareerSignal team", "derived from bls_jolts", "Public domain", "monthly job", None, None,
     GOLD_RETENTION, "None"),
    ("gold.fact_posting_index", "CareerSignal team", "derived from indeed_postings_*", "Inherits CC BY 4.0",
     "daily job", None, None, GOLD_RETENTION, "None; SOC-to-sector mapping is a heuristic"),
    ("gold.dim_occupation", "CareerSignal team", "derived from onet_database + anthropic_economic_index",
     "Inherits CC BY 4.0", "when a new release is loaded (SCD type 2)", None, None, GOLD_RETENTION, "None"),
    ("neo4j.skill_graph", "CareerSignal team", "derived from onet_database (Essential + Transferable Skills)",
     "Inherits CC BY 4.0", "rebuilt with scripts/09_load_graph.py", None, None,
     "Neo4j Aura Free; deleted after 30 days unused", "None"),
]


def accessed_from_meta(source):
    metas = sorted((DATA_DIR / "bronze" / source).rglob("*.meta.json")) if (DATA_DIR / "bronze" / source).exists() else []
    if not metas:
        return None
    return json.loads(metas[-1].read_text())["ingested_at"][:10]


def main():
    rows = []
    for name, owner, url, lic, refresh, src, default, retention, pii in CATALOG:
        acc = (accessed_from_meta(src) if src else None) or default
        rows.append({"n": name, "o": owner, "u": url, "l": lic, "r": refresh, "a": acc,
                     "ret": retention, "pii": pii})
    sql = """INSERT INTO data_catalog (dataset_name, owner, source_url, license, refresh_policy, last_accessed,
                                       sensitivity, retention, pii_handling)
             VALUES (:n, :o, :u, :l, :r, :a, 'public', :ret, :pii)
             AS new ON DUPLICATE KEY UPDATE owner=new.owner, source_url=new.source_url, license=new.license,
               refresh_policy=new.refresh_policy, last_accessed=COALESCE(new.last_accessed, data_catalog.last_accessed),
               retention=new.retention, pii_handling=new.pii_handling"""
    with get_engine().begin() as conn:
        conn.execute(text(sql), rows)
    print(f"catalog: {len(rows)} datasets upserted at {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M} UTC")


if __name__ == "__main__":
    main()
