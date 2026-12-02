# CareerSignal: build the shared database and load the data, step by step

This guide takes you from nothing to a shared **MySQL database on AWS RDS** with the data model built and real data loaded. Every team member can connect to it. All code is in the appendix, and the same files are in the `careersignal/` folder.

**Scope (narrowed):** AI exposure (Anthropic Economic Index + O*NET), job market (Adzuna), layoffs (WARN + BLS JOLTS), employment and wages (BLS OEWS, optional). Dropped: YC, Nonemployer, Census BFS, layoffs.fyi, NY Fed/CIP (stretch).

| Layer | What happens | Where it lives |
|---|---|---|
| Bronze | Raw files and API responses saved unchanged, with license, URL, refresh policy and timestamp (`.meta.json` next to each file) | `data/bronze/...` (optionally mirrored to S3) |
| Silver | Cleaned and validated data; rejected rows logged | `data/silver/...` parquet and the `dq_reject` table |
| Gold | Star-schema tables used by the app | MySQL on RDS |

## Read this first: what is tested and what is not

- **Tested:** every script compiles, and the cleaning logic (WARN, JOLTS, occupation dimension, data-quality rules) passes unit tests on sample data (`python tests/test_transforms.py`).
- **Not tested:** the scripts have **not** been run against a live RDS instance, and the real downloads were not fetched. The sandbox I built this in had no MySQL server and no web fetching.
- **Column names need one check.** WARN and Economic Index files do not have guaranteed column names. Step 6 runs `02_inspect.py` to print the real columns. If a loader stops with "Could not find a ... column", add the real name to the candidate list at the top of that script, or set the `ECON_*` variables in `.env`. This takes about five minutes.
- **The O*NET file name** `Occupation Data.txt` inside the text zip, and the BLS JOLTS industry codes in `00_seed.py`, are from memory of the official layouts. Confirm them against [O*NET's data dictionary](https://www.onetcenter.org/dictionary/31.0/json/job_titles.html) and [BLS jt.txt](https://download.bls.gov/pub/time.series/jt/jt.txt).
- **Adzuna** history: the loader builds a monthly time series going forward from the day you start. Q2 (hiring since 2023) needs Adzuna's historical endpoint for a backfill. Confirm its path in the [interactive docs](https://developer.adzuna.com/activedocs) first.
- **WARN has no industry field.** `04_load_warn.py` guesses industry from employer-name keywords. It is a heuristic and the script prints the match rate. Say so in the demo.

## Step 1. Accounts and keys (about 15 minutes)

1. **AWS account** with a budget alarm. Billing console, Budgets, create a monthly cost budget of $50 with an email alert.
2. **BLS API key** (free): <https://data.bls.gov/registrationEngine/>. Check your email for the key.
3. **Adzuna keys** (free): <https://developer.adzuna.com/>. Register and copy the `app_id` and `app_key`.
4. **Tools on every laptop:** Python 3.10+, git, and a MySQL client (`mysql` CLI, MySQL Workbench, or DBeaver).

## Step 2. Create the shared RDS database

**Console:** RDS, Create database.

| Setting | Value |
|---|---|
| Creation method | Standard create |
| Engine | MySQL, version 8.0.x |
| Templates | Free tier (if offered), otherwise Dev/Test |
| DB instance identifier | `careersignal-db` |
| Master username | `admin` |
| Credentials | Self managed password (store it in a password manager) |
| Instance class | `db.t4g.micro` (burstable) |
| Storage | gp3, 20 GiB, turn off storage autoscaling |
| Availability | Single-AZ (no standby) |
| Connectivity | Default VPC, **Public access: Yes** (development only), new security group `careersignal-db-sg` |
| Initial database name | `careersignal` |
| Backups | 1 day retention |
| Monitoring | Leave Performance Insights off. Enhanced Monitoring is optional. |

**Security group:** after creation, open `careersignal-db-sg`, Inbound rules, Edit. Add one rule per teammate: Type MySQL/Aurora (3306), Source = **their public IP /32** (look it up at <https://checkip.amazonaws.com>). Never use `0.0.0.0/0`. Update the rule when someone's IP changes.

**Test the connection** (use the endpoint shown on the RDS page):

```bash
mysql -h careersignal-db.XXXX.us-east-1.rds.amazonaws.com -u admin -p -e "SELECT VERSION();"
```

If it hangs, the security group does not include your IP. If it says access denied, the password is wrong.

**Later:** before the app is deployed, switch Public access to No and allow port 3306 only from the ECS service's security group.

## Step 3. Project setup (each teammate)

```bash
git clone <your-repo> careersignal && cd careersignal      # or copy the careersignal/ folder
python3 -m venv .venv && source .venv/bin/activate         # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                       # then fill it in (Step 5)
python tests/test_transforms.py                            # should print four PASS lines
```

Folder layout:

```
careersignal/
  sql/schema.sql                 # the data model (Step 4)
  scripts/common.py              # DB, bronze/silver, data-quality helpers
  scripts/00_seed.py             # lookup dimensions
  scripts/01_ingest_bronze.py    # download raw data
  scripts/02_inspect.py          # print real column names
  scripts/03_load_occupation.py  # dim_occupation (AI exposure)
  scripts/04_load_warn.py        # fact_layoff
  scripts/05_load_jolts.py       # fact_jolts
  scripts/06_ingest_adzuna.py    # fact_job_posting (live API)
  scripts/07_load_oews.py        # fact_oews (optional)
  tests/test_transforms.py
  .env.example  requirements.txt  .gitignore
```

## Step 4. Create the data model and database users (once, by one person)

Run the full schema (the SQL is in the appendix). It creates the empty tables:

```bash
mysql -h <endpoint> -u admin -p < sql/schema.sql
```

Create users. Replace the passwords and never commit them:

```sql
CREATE USER 'team_rw'@'%' IDENTIFIED BY '<strong password>';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, DROP ON careersignal.* TO 'team_rw'@'%';
CREATE USER 'app_ro'@'%' IDENTIFIED BY '<another strong password>';
GRANT SELECT ON careersignal.* TO 'app_ro'@'%';
```

Teammates use `team_rw` in `.env`. The Streamlit app will use `app_ro`, which is your access-control evidence for the rubric. Share passwords through a password manager or AWS Secrets Manager, never chat or git.

## Step 5. Fill in `.env`

Copy `.env.example` to `.env` and fill in:

| Variable | Where to get it |
|---|---|
| `DB_HOST`, `DB_USER`, `DB_PASSWORD` | Step 2 and Step 4 |
| `WARN_CSV_URL` | Open the [WARN dataset on Hugging Face](https://huggingface.co/datasets/APProjects/us-warn-act-layoffs-notices-daily), Files tab, right-click the main CSV's download icon, copy the link (it contains `/resolve/main/`). The publisher also lists CSV and JSON on GitHub. |
| `ECON_CSV_URLS` | Open the [Economic Index repo](https://huggingface.co/datasets/Anthropic/EconomicIndex/tree/main), folder `release_2026_06_26`, copy the download links of the CSV files you want (comma-separated). Read that folder's README for column definitions. |
| `ONET_TEXT_ZIP_URL` | [O*NET database page](https://www.onetcenter.org/database.html), the **text** version of release 31.0 |
| `BLS_API_KEY` | Step 1 |
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | Step 1 |
| `S3_BUCKET` (optional) | An S3 bucket you create. Needs AWS credentials (`aws configure`). |

## Step 6. Load the data (run once, in this order)

```bash
cd scripts

python 00_seed.py                  # date, state, industry dimensions
python 01_ingest_bronze.py all     # download WARN, Economic Index, O*NET, BLS JOLTS
python 02_inspect.py               # LOOK at the columns it prints (see below)
python 03_load_occupation.py       # dim_occupation: O*NET occupations + AI exposure
python 04_load_warn.py             # fact_layoff
python 05_load_jolts.py            # fact_jolts
python 06_ingest_adzuna.py         # fact_job_posting (takes a few minutes, rate limited)
# optional: python 07_load_oews.py --file national_M2024_dl.xlsx --year 2024
```

Expected output shapes:

- `00_seed.py`: `dim_date: 372 rows`, `dim_state: 52 rows`, `dim_industry: 11 rows`
- `04_load_warn.py`: `fact_layoff: <N> in, <N> passed, <N> rejected; <X>% mapped to an industry`
- `03_load_occupation.py`: roughly 800 to 1,000 occupations loaded

**After `02_inspect.py`:** compare the columns it prints with the candidate lists at the top of `04_load_warn.py` (`COMPANY`, `STATE`, `NOTICE`, `EFFECTIVE`, `EMPLOYEES`, `NTYPE`) and `03_load_occupation.py` (`SOC_CANDIDATES`, `SHARE_CANDIDATES`). Add the real names if they are missing. The Economic Index is large and may be long format. If so, use `ECON_FILTER` in `.env` to keep only the occupation-level or task-level rows with a usage share, for example `ECON_FILTER=facet == 'onet_task'`. The loader then sums the share per SOC code to get one AI-usage number per occupation.

Scripts are **idempotent**. Re-running them does not duplicate rows.

## Step 7. Verify the data

```sql
-- 1. Row counts: every table should be non-empty (fact_oews only if you ran step 07)
SELECT 'dim_occupation', COUNT(*) FROM dim_occupation UNION ALL
SELECT 'fact_layoff', COUNT(*) FROM fact_layoff UNION ALL
SELECT 'fact_jolts', COUNT(*) FROM fact_jolts UNION ALL
SELECT 'fact_job_posting', COUNT(*) FROM fact_job_posting;

-- 2. Data-quality evidence (pass/fail counts per load)
SELECT source_name, layer, rows_in, rows_passed, rows_rejected, status, finished_at
FROM etl_run_log ORDER BY run_id DESC LIMIT 10;
SELECT rule_name, COUNT(*) AS rejected FROM dq_reject GROUP BY rule_name ORDER BY 2 DESC;

-- 3. Q1: most AI-exposed occupations
SELECT soc_code, title, ROUND(ai_usage_share, 4) AS ai_usage_share
FROM dim_occupation WHERE is_current ORDER BY ai_usage_share DESC LIMIT 10;

-- 4. Q2 preview: entry-level share of postings, high vs low exposure
SELECT o.exposure_quartile,
       SUM(p.entry_level_count) / SUM(p.posting_count) AS entry_share,
       COUNT(DISTINCT o.occupation_key) AS occupations
FROM fact_job_posting p JOIN dim_occupation o USING (occupation_key)
GROUP BY o.exposure_quartile;

-- 5. Q3 preview: layoffs by state, last 12 months of data
SELECT s.state_abbr, SUM(l.employees_affected) AS employees_affected, COUNT(*) AS notices
FROM fact_layoff l JOIN dim_state s USING (state_key)
WHERE l.date_key >= 202511
GROUP BY s.state_abbr ORDER BY employees_affected DESC LIMIT 10;
```

Take a screenshot of check 2. It is your data-quality evidence for the rubric.

## Step 8. Automate the refresh

The assignment wants at least one live source refreshed daily with no manual steps. WARN is daily, Adzuna weekly, BLS monthly. Save the file below as `.github/workflows/refresh.yml` and add every `.env` value as a GitHub repository secret (Settings, Secrets and variables, Actions). Each schedule runs its own job:

```yaml
name: refresh-data
on:
  schedule:
    - cron: "17 6 * * *"      # daily 06:17 UTC  -> WARN
    - cron: "37 7 * * 1"      # Mondays          -> Adzuna
    - cron: "47 7 2 * *"      # 2nd of the month -> BLS JOLTS
  workflow_dispatch: {}
env:
  DB_HOST: ${{ secrets.DB_HOST }}
  DB_USER: ${{ secrets.DB_USER }}
  DB_PASSWORD: ${{ secrets.DB_PASSWORD }}
  WARN_CSV_URL: ${{ secrets.WARN_CSV_URL }}
  BLS_API_KEY: ${{ secrets.BLS_API_KEY }}
  ADZUNA_APP_ID: ${{ secrets.ADZUNA_APP_ID }}
  ADZUNA_APP_KEY: ${{ secrets.ADZUNA_APP_KEY }}
jobs:
  warn:
    if: github.event_name == 'workflow_dispatch' || github.event.schedule == '17 6 * * *'
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.11" }
      - run: pip install -r requirements.txt
      - run: python 01_ingest_bronze.py warn && python 04_load_warn.py
        working-directory: scripts
  adzuna:
    if: github.event.schedule == '37 7 * * 1'
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.11" }
      - run: pip install -r requirements.txt
      - run: python 06_ingest_adzuna.py
        working-directory: scripts
  bls:
    if: github.event.schedule == '47 7 2 * *'
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.11" }
      - run: pip install -r requirements.txt
      - run: python 01_ingest_bronze.py bls && python 05_load_jolts.py
        working-directory: scripts
```

**Important network caveat.** A GitHub runner has a different IP every run, but your RDS security group only allows teammates' IPs. Pick one:

1. **Simplest for class (recommended):** run the same scripts as a **scheduled ECS Fargate task** or **Lambda inside the VPC** (EventBridge Scheduler triggers it daily). It reaches RDS privately, so no public access is needed. This also fits your final architecture.
2. **Quick demo only:** temporarily allow port 3306 from the world. This is a security risk and loses points on the security rubric. Avoid it.

## Step 9. Share with the team

- Everyone uses the same `.env` values except their own copy of the passwords (shared through a password manager).
- Add each new teammate's IP to the security group.
- Use `team_rw` for loads and `app_ro` for the app. Never share the `admin` password.
- If two people load at once, nothing breaks because loads are upserts or `INSERT IGNORE`.

## Step 10. Troubleshooting

| Symptom | Fix |
|---|---|
| `Can't connect to MySQL server` / timeout | Your IP is not in the security group, or Public access is No. |
| `Access denied for user` | Wrong user or password in `.env`, or the user was not created in Step 4. |
| `Missing WARN_CSV_URL in .env` | Fill in the URL (Step 5). |
| `Could not find a '...' column` | Run `02_inspect.py` and add the real column name to the candidate list or `.env`. |
| `KeyError` in `03_load_occupation.py` on `Occupation Data.txt` | The file name differs inside the O*NET zip. Run `02_inspect.py` to see names. |
| BLS `REQUEST_NOT_PROCESSED` | Bad key or daily limit (500 queries). Check `BLS_API_KEY`. |
| Adzuna 429 errors | Rate limit. Lower `ADZUNA_OCC_LIMIT` and re-run later. |
| Foreign key error loading facts | Run `00_seed.py` and `03_load_occupation.py` first. |
| Everything is rejected by one rule | Open `dq_reject` and look at the `row_payload` for that rule. The column mapping is usually wrong. |

## Step 11. Teardown (after grading)

```bash
aws rds delete-db-instance --db-instance-identifier careersignal-db \
  --skip-final-snapshot --delete-automated-backups
```

Record this command in your cost and cleanup documentation. Also delete any S3 bucket and the budget.

**Cost:** about $15 to $20 for a month and a half of a `db.t4g.micro` running 24/7 (about $0.016 an hour plus 20 GB storage), possibly $0 under the AWS Free plan credits. Stop the instance when nobody is using it, and AWS restarts stopped instances after 7 days.

---

# Appendix A. The data model (`sql/schema.sql`)

```sql
-- CareerSignal: MySQL 8 schema (narrowed scope)
-- Sources: Economic Index + O*NET (occupation), Adzuna (postings), WARN (layoffs), BLS OEWS/JOLTS
-- Galaxy schema: 4 conformed dimensions, 4 facts, plus audit/governance tables.

CREATE DATABASE IF NOT EXISTS careersignal CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
USE careersignal;

-- ---------- Dimensions ----------
CREATE TABLE dim_date (
  date_key   INT PRIMARY KEY,            -- YYYYMM, e.g. 202610
  month_start DATE NOT NULL,
  year       SMALLINT NOT NULL,
  quarter    TINYINT NOT NULL,
  month      TINYINT NOT NULL,
  UNIQUE KEY uq_month_start (month_start)
) ENGINE=InnoDB;

CREATE TABLE dim_state (
  state_key  SMALLINT AUTO_INCREMENT PRIMARY KEY,
  state_abbr CHAR(2) NOT NULL,           -- 'US' row = national
  state_name VARCHAR(40) NOT NULL,
  fips_code  CHAR(2),
  region     VARCHAR(20),
  UNIQUE KEY uq_state_abbr (state_abbr)
) ENGINE=InnoDB;

CREATE TABLE dim_industry (
  industry_key SMALLINT AUTO_INCREMENT PRIMARY KEY,
  naics_sector VARCHAR(6) NOT NULL,      -- e.g. '51'
  sector_name  VARCHAR(100) NOT NULL,
  UNIQUE KEY uq_naics (naics_sector)
) ENGINE=InnoDB;

-- SCD type 2: one row per AI-index release so exposure trends stay comparable
CREATE TABLE dim_occupation (
  occupation_key  INT AUTO_INCREMENT PRIMARY KEY,
  soc_code        CHAR(7) NOT NULL,      -- 6-digit SOC, e.g. '15-1252'
  title           VARCHAR(200) NOT NULL,
  major_group     VARCHAR(100),
  ai_usage_share  DECIMAL(8,6),          -- Economic Index
  automation_share   DECIMAL(6,5),
  augmentation_share DECIMAL(6,5),
  exposure_quartile  TINYINT,            -- 1 (low) .. 4 (high)
  index_release   DATE NOT NULL,
  valid_from      DATE NOT NULL,
  valid_to        DATE NULL,
  is_current      BOOLEAN NOT NULL DEFAULT TRUE,
  UNIQUE KEY uq_soc_release (soc_code, index_release),
  KEY ix_soc (soc_code)
) ENGINE=InnoDB;

-- ---------- Facts ----------
-- Grain: occupation x state x month (Adzuna)
CREATE TABLE fact_job_posting (
  occupation_key INT NOT NULL,
  state_key      SMALLINT NOT NULL,
  date_key       INT NOT NULL,
  posting_count  INT NOT NULL,
  entry_level_count INT NOT NULL DEFAULT 0,
  median_salary  DECIMAL(10,2),
  PRIMARY KEY (occupation_key, state_key, date_key),
  CONSTRAINT fk_jp_occ   FOREIGN KEY (occupation_key) REFERENCES dim_occupation(occupation_key),
  CONSTRAINT fk_jp_state FOREIGN KEY (state_key) REFERENCES dim_state(state_key),
  CONSTRAINT fk_jp_date  FOREIGN KEY (date_key)  REFERENCES dim_date(date_key),
  CONSTRAINT ck_jp_counts CHECK (entry_level_count <= posting_count)
) ENGINE=InnoDB;

-- Grain: one WARN notice (industry mapped by employer; nullable until mapped)
CREATE TABLE fact_layoff (
  notice_id          BIGINT AUTO_INCREMENT PRIMARY KEY,
  company_name       VARCHAR(200) NOT NULL,     -- degenerate dimension
  state_key          SMALLINT NOT NULL,
  date_key           INT NOT NULL,
  industry_key       SMALLINT NULL,
  notice_date        DATE NULL,
  effective_date     DATE NULL,
  employees_affected INT,
  notice_type        VARCHAR(40),               -- layoff / closure
  source             VARCHAR(40) NOT NULL DEFAULT 'WARN',
  UNIQUE KEY uq_notice (company_name, state_key, effective_date, employees_affected),
  KEY ix_layoff_state_date (state_key, date_key),
  CONSTRAINT fk_ly_state FOREIGN KEY (state_key) REFERENCES dim_state(state_key),
  CONSTRAINT fk_ly_date  FOREIGN KEY (date_key)  REFERENCES dim_date(date_key),
  CONSTRAINT fk_ly_ind   FOREIGN KEY (industry_key) REFERENCES dim_industry(industry_key),
  CONSTRAINT ck_ly_emp   CHECK (employees_affected IS NULL OR employees_affected >= 0)
) ENGINE=InnoDB;

-- Grain: industry x month (BLS JOLTS, national)
CREATE TABLE fact_jolts (
  industry_key  SMALLINT NOT NULL,
  date_key      INT NOT NULL,
  job_openings  INT,                           -- thousands
  hires         INT,
  layoffs_discharges INT,
  quits         INT,
  PRIMARY KEY (industry_key, date_key),
  CONSTRAINT fk_jo_ind  FOREIGN KEY (industry_key) REFERENCES dim_industry(industry_key),
  CONSTRAINT fk_jo_date FOREIGN KEY (date_key) REFERENCES dim_date(date_key)
) ENGINE=InnoDB;

-- Grain: occupation x state x year (BLS OEWS; state 'US' = national). date_key = YYYY01
CREATE TABLE fact_oews (
  occupation_key INT NOT NULL,
  state_key      SMALLINT NOT NULL,
  date_key       INT NOT NULL,
  employment     INT,
  median_wage    DECIMAL(10,2),
  PRIMARY KEY (occupation_key, state_key, date_key),
  CONSTRAINT fk_oe_occ   FOREIGN KEY (occupation_key) REFERENCES dim_occupation(occupation_key),
  CONSTRAINT fk_oe_state FOREIGN KEY (state_key) REFERENCES dim_state(state_key),
  CONSTRAINT fk_oe_date  FOREIGN KEY (date_key)  REFERENCES dim_date(date_key)
) ENGINE=InnoDB;

-- ---------- Pipeline audit and governance ----------
CREATE TABLE etl_run_log (
  run_id      BIGINT AUTO_INCREMENT PRIMARY KEY,
  source_name VARCHAR(60) NOT NULL,
  layer       ENUM('bronze','silver','gold') NOT NULL,
  started_at  DATETIME NOT NULL,
  finished_at DATETIME NULL,
  rows_in     INT,
  rows_passed INT,
  rows_rejected INT,
  status      ENUM('running','success','failed') NOT NULL
) ENGINE=InnoDB;

CREATE TABLE dq_reject (
  reject_id   BIGINT AUTO_INCREMENT PRIMARY KEY,
  run_id      BIGINT NOT NULL,
  target_table VARCHAR(60) NOT NULL,
  rule_name   VARCHAR(80) NOT NULL,            -- e.g. not_null:state, dup:notice
  row_payload JSON,
  rejected_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT fk_rej_run FOREIGN KEY (run_id) REFERENCES etl_run_log(run_id)
) ENGINE=InnoDB;

CREATE TABLE data_catalog (
  dataset_name  VARCHAR(80) PRIMARY KEY,
  owner         VARCHAR(80) NOT NULL,
  source_url    VARCHAR(300) NOT NULL,
  license       VARCHAR(80) NOT NULL,
  refresh_policy VARCHAR(80) NOT NULL,
  last_accessed DATE,
  sensitivity   VARCHAR(40) NOT NULL DEFAULT 'public',
  retention     VARCHAR(80),
  pii_handling  VARCHAR(200)
) ENGINE=InnoDB;

-- ---------- Users (run as admin; replace passwords, never commit them) ----------
-- CREATE USER 'team_rw'@'%' IDENTIFIED BY '<password>';
-- GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, DROP ON careersignal.* TO 'team_rw'@'%';
-- CREATE USER 'app_ro'@'%' IDENTIFIED BY '<password>';
-- GRANT SELECT ON careersignal.* TO 'app_ro'@'%';
```

# Appendix B. Code

## `requirements.txt`

```
pandas==2.3.3
SQLAlchemy==2.0.55
PyMySQL==1.2.3
requests==2.34.2
python-dotenv==1.2.4
pyarrow==25.0.1
us==4.0.0
openpyxl==3.1.5
boto3>=1.34
```

## `.env.example`

```
# --- database (your RDS endpoint) ---
DB_HOST=careersignal-db.xxxxxxxx.us-east-1.rds.amazonaws.com
DB_PORT=3306
DB_NAME=careersignal
DB_USER=team_rw
DB_PASSWORD=change-me

# --- source URLs: paste the exact download links (see README step 5) ---
WARN_CSV_URL=
ECON_CSV_URLS=            # comma-separated CSV links from the Economic Index release folder
ONET_TEXT_ZIP_URL=        # the *text* zip of O*NET 31.0
ECON_RELEASE=2026-06-26
# After running 02_inspect.py, if the Economic Index columns differ, set these:
# ECON_SOC_COL=
# ECON_SHARE_COL=
# ECON_FILTER=

# --- API keys ---
BLS_API_KEY=
ADZUNA_APP_ID=
ADZUNA_APP_KEY=
ADZUNA_OCC_LIMIT=30

# --- optional: also mirror bronze/silver files to S3 ---
# S3_BUCKET=careersignal-lake-yourteam
DATA_DIR=data
```

## `scripts/common.py`

```python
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
```

## `scripts/00_seed.py`

```python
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
    "100000": "Mining and logging",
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
```

## `scripts/01_ingest_bronze.py`

```python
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


ACTIONS = {"warn": warn, "econ": econ, "onet": onet, "bls": bls}

if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "all"
    for name in (ACTIONS if which == "all" else [which]):
        ACTIONS[name]()
```

## `scripts/02_inspect.py`

```python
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
```

## `scripts/03_load_occupation.py`

```python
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
```

## `scripts/04_load_warn.py`

```python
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
EMPLOYEES = ["employees_affected", "workers_affected", "number_of_workers", "employees", "jobs_affected"]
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


def main():
    raw = pd.read_csv(latest_bronze("warn", "*.csv"), dtype=str)
    good, rejects = transform(raw)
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
               employees_affected, notice_type, source)
            VALUES (:co, :st, :dk, :ik, :nd, :ed, :emp, :nt, 'WARN')""", rows)
        log_rejects(conn, run, "fact_layoff", rejects)
        finish_run(conn, run, len(raw), len(good), len(rejects))
    mapped = good["industry_code"].notna().mean() * 100 if len(good) else 0
    print(f"fact_layoff: {len(raw)} in, {len(good)} passed, {len(rejects)} rejected; "
          f"{mapped:.0f}% mapped to an industry")


if __name__ == "__main__":
    main()
```

## `scripts/05_load_jolts.py`

```python
"""SILVER -> GOLD: parse the BLS JOLTS API response and load fact_jolts (upsert)."""
import json

import pandas as pd
from sqlalchemy import text

from common import (chunked_execute, dq_split, finish_run, get_engine, latest_bronze, log_rejects,
                    start_run, write_silver)

ELEMENT = {"JO": "job_openings", "HI": "hires", "LD": "layoffs_discharges", "QU": "quits"}


def parse(body):
    rows = []
    for series in body["Results"]["series"]:
        sid = series["seriesID"]
        industry, element = sid[3:9], sid[18:20]       # JTS | industry(6) ... element(2) | L
        for d in series["data"]:
            if not d["period"].startswith("M") or d["period"] == "M13":
                continue                                  # skip annual averages
            rows.append({"naics_sector": industry, "col": ELEMENT[element],
                         "date_key": int(d["year"]) * 100 + int(d["period"][1:]),
                         "value": pd.to_numeric(d["value"], errors="coerce")})   # values arrive as strings
    long = pd.DataFrame(rows)
    wide = long.pivot_table(index=["naics_sector", "date_key"], columns="col",
                            values="value", aggfunc="first").reset_index()
    for c in ELEMENT.values():
        if c not in wide:
            wide[c] = pd.NA
    return wide


def main():
    body = json.loads(latest_bronze("bls_jolts", "*.json").read_text())
    wide = parse(body)
    rules = {
        "not_null:openings_or_layoffs": lambda d: d["job_openings"].notna() | d["layoffs_discharges"].notna(),
        "range:values>=0": lambda d: (d[list(ELEMENT.values())].fillna(0) >= 0).all(axis=1),
    }
    good, rejects = dq_split(wide, rules)
    write_silver("fact_jolts", good)

    eng = get_engine()
    with eng.begin() as conn:
        run = start_run(conn, "bls_jolts", "gold")
        inds = dict(conn.execute(text("SELECT naics_sector, industry_key FROM dim_industry")).fetchall())
        rows = [{"ik": inds[r.naics_sector], "dk": int(r.date_key),
                 **{k: (None if pd.isna(getattr(r, v)) else int(round(getattr(r, v))))
                    for k, v in {"jo": "job_openings", "hi": "hires",
                                 "ld": "layoffs_discharges", "qu": "quits"}.items()}}
                for r in good.itertuples() if r.naics_sector in inds]
        chunked_execute(conn, """
            INSERT INTO fact_jolts (industry_key, date_key, job_openings, hires, layoffs_discharges, quits)
            VALUES (:ik, :dk, :jo, :hi, :ld, :qu)
            AS new ON DUPLICATE KEY UPDATE job_openings=new.job_openings, hires=new.hires,
              layoffs_discharges=new.layoffs_discharges, quits=new.quits""", rows)
        log_rejects(conn, run, "fact_jolts", rejects)
        finish_run(conn, run, len(wide), len(good), len(rejects))
    print(f"fact_jolts: {len(good)} loaded, {len(rejects)} rejected")


if __name__ == "__main__":
    main()
```

## `scripts/06_ingest_adzuna.py`

```python
"""LIVE API (weekly): Adzuna job-posting counts per occupation, loaded straight into fact_job_posting.

For each occupation we make two calls (national, state = 'US'):
  total postings   what=<title>
  entry-level      what=<title>  what_or="entry level junior graduate intern associate"
A weekly run overwrites the current month's row, so the table builds a monthly time series going
forward. (Adzuna also has a historical endpoint for backfilling to 2023 - confirm its path and
parameters in the interactive docs at developer.adzuna.com before relying on it.)

Free-tier limits are small (about 25 calls/minute, a few hundred per day), so we sample
ADZUNA_OCC_LIMIT occupations: half from the top exposure quartile, half from the bottom.
Check Adzuna's terms before redistributing the data.
"""
import datetime as dt
import json
import os
import re
import sys
import time

import requests
from sqlalchemy import text

from common import chunked_execute, finish_run, get_engine, save_bronze, start_run

BASE = "https://api.adzuna.com/v1/api/jobs/us/search/1"
ENTRY_WORDS = "entry level junior graduate intern associate"


def clean(title):
    return re.sub(r",.*$", "", title).strip()          # "Writers and Authors" ok; ", All Other" dropped


def count(params, retries=4):
    for attempt in range(retries):
        r = requests.get(BASE, params=params, timeout=60)
        if r.status_code == 429:
            time.sleep(15 * (attempt + 1))
            continue
        r.raise_for_status()
        return r.json().get("count", 0)
    raise RuntimeError("Adzuna rate limit: try again later or lower ADZUNA_OCC_LIMIT")


def main():
    app_id, app_key = os.environ["ADZUNA_APP_ID"], os.environ["ADZUNA_APP_KEY"]
    limit = int(os.getenv("ADZUNA_OCC_LIMIT", "30"))
    half = max(limit // 2, 1)
    eng = get_engine()
    today = dt.date.today()
    dkey = today.year * 100 + today.month

    with eng.begin() as conn:
        occs = conn.execute(text("""
            (SELECT occupation_key, title FROM dim_occupation
              WHERE is_current AND exposure_quartile = 4 ORDER BY ai_usage_share DESC LIMIT :h)
            UNION ALL
            (SELECT occupation_key, title FROM dim_occupation
              WHERE is_current AND exposure_quartile = 1 ORDER BY RAND(42) LIMIT :h)"""), {"h": half}).fetchall()
        us_key = conn.execute(text("SELECT state_key FROM dim_state WHERE state_abbr='US'")).scalar()
        run = start_run(conn, "adzuna", "gold")

    rows, raw = [], []
    for occ_key, title in occs:
        q = clean(title)
        base = {"app_id": app_id, "app_key": app_key, "results_per_page": 1, "what": q}
        total = count(base)
        time.sleep(2.6)
        entry = count({**base, "what_or": ENTRY_WORDS})
        time.sleep(2.6)
        entry = min(entry, total)                        # entry-level is a subset (check constraint)
        raw.append({"occupation_key": occ_key, "query": q, "total": total, "entry": entry})
        rows.append({"o": occ_key, "s": us_key, "d": dkey, "t": total, "e": entry})
        print(f"{q:55s} total={total:6d} entry={entry:5d}")

    save_bronze("adzuna", f"postings_{today.isoformat()}.json", json.dumps(raw).encode(),
                BASE, "Free key; check Adzuna terms", "weekly")
    with eng.begin() as conn:
        chunked_execute(conn, """
            INSERT INTO fact_job_posting (occupation_key, state_key, date_key, posting_count, entry_level_count)
            VALUES (:o, :s, :d, :t, :e)
            AS new ON DUPLICATE KEY UPDATE posting_count=new.posting_count,
              entry_level_count=new.entry_level_count""", rows)
        finish_run(conn, run, len(occs), len(rows), 0)
    print(f"fact_job_posting: {len(rows)} rows upserted for {dkey}")


if __name__ == "__main__":
    sys.exit(main())
```

## `scripts/07_load_oews.py`

```python
"""OPTIONAL: load national BLS OEWS employment + median wage into fact_oews.

Download the national OEWS spreadsheet yourself from https://www.bls.gov/oes/tables.htm
(e.g. national_M2024_dl.xlsx), then:
    python 07_load_oews.py --file path/to/national_M2024_dl.xlsx --year 2024
"""
import argparse

import pandas as pd
from sqlalchemy import text

from common import chunked_execute, dq_split, finish_run, get_engine, log_rejects, norm_soc, start_run


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", required=True)
    ap.add_argument("--year", type=int, required=True)
    a = ap.parse_args()

    raw = pd.read_excel(a.file, dtype=str)
    raw = raw[raw["O_GROUP"].str.lower() == "detailed"]
    df = pd.DataFrame({
        "soc_code": raw["OCC_CODE"].map(norm_soc),
        "employment": pd.to_numeric(raw["TOT_EMP"], errors="coerce"),      # '**' -> NaN
        "median_wage": pd.to_numeric(raw["A_MEDIAN"], errors="coerce"),    # '*' or '#' -> NaN
    })
    good, rejects = dq_split(df, {
        "not_null:soc_code": lambda d: d["soc_code"].notna(),
        "range:employment>=0": lambda d: d["employment"].isna() | (d["employment"] >= 0),
        "dup:soc_code": lambda d: ~d["soc_code"].duplicated(),
    })

    eng = get_engine()
    with eng.begin() as conn:
        run = start_run(conn, "oews", "gold")
        occ = dict(conn.execute(text("SELECT soc_code, occupation_key FROM dim_occupation WHERE is_current")).fetchall())
        us_key = conn.execute(text("SELECT state_key FROM dim_state WHERE state_abbr='US'")).scalar()
        rows = [{"o": occ[r.soc_code], "s": us_key, "d": a.year * 100 + 1,
                 "e": None if pd.isna(r.employment) else int(r.employment),
                 "w": None if pd.isna(r.median_wage) else float(r.median_wage)}
                for r in good.itertuples() if r.soc_code in occ]
        chunked_execute(conn, """
            INSERT INTO fact_oews (occupation_key, state_key, date_key, employment, median_wage)
            VALUES (:o, :s, :d, :e, :w)
            AS new ON DUPLICATE KEY UPDATE employment=new.employment, median_wage=new.median_wage""", rows)
        log_rejects(conn, run, "fact_oews", rejects)
        finish_run(conn, run, len(df), len(rows), len(rejects))
    print(f"fact_oews: {len(rows)} rows loaded")


if __name__ == "__main__":
    main()
```

## `tests/test_transforms.py`

```python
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
```

Sources: [WARN dataset (APProjects, Hugging Face)](https://huggingface.co/datasets/APProjects/us-warn-act-layoffs-notices-daily), [Anthropic Economic Index (Hugging Face)](https://huggingface.co/datasets/Anthropic/EconomicIndex), [O*NET database](https://www.onetcenter.org/database.html), [BLS JOLTS file listing](https://download.bls.gov/pub/time.series/jt/jt.txt), [Adzuna API docs](https://developer.adzuna.com/overview), [Amazon RDS Free Tier](https://aws.amazon.com/rds/free/)


---

# Addendum: Indeed postings index, analytics, and automated refresh

- **Postings trend source:** Adzuna's free key allows only 25 test calls, so the trend data comes from the
  [Indeed Hiring Lab Job Postings Index](https://github.com/hiring-lab/job_postings_tracker) (CC BY 4.0, no key).
  Run `python 01_ingest_bronze.py indeed && python 08_load_indeed.py`. Tables: `dim_sector`, `map_soc_sector`
  (heuristic SOC-to-sector mapping), `fact_posting_index_sector`, `fact_posting_index_state`.
- **Analytics:** `sql/analytics.sql` (4 queries); optimization evidence in `docs/optimization_evidence.md`.
- **Automation:** `scripts/refresh.py` runs in a container on ECS Fargate, started by EventBridge Scheduler
  (daily: WARN + Indeed; monthly: BLS JOLTS). Stack: `infra/refresh-stack.yaml`. Architecture, IAM, cost,
  operations and teardown: `docs/cost_iam_teardown.md`. Pinned dependencies for the image: `requirements.lock`.

## Addendum: Streamlit app

- Code: `app/streamlit_app.py` (6 tabs: overview, AI usage by occupation, exposure vs postings, layoffs by state, industries, data and sources), `app/db.py` (read-only access, cached 5 min).
- The app connects with the SELECT-only MySQL user `app_ro` (`APP_DB_USER` / `APP_DB_PASSWORD` in `.env`); it cannot write.
- Run locally: `.venv/bin/streamlit run app/streamlit_app.py` (load `.env` first, e.g. `set -a; source .env; set +a`).
- Docker: `docker build -f Dockerfile.app -t careersignal-app .` then run with `-e DB_HOST -e APP_DB_USER -e APP_DB_PASSWORD -p 8501:8501`. Non-root user, pinned `app/requirements.lock`, health check on `/_stcore/health`.
- Not yet done: Neo4j "related occupations" panel, ECS Fargate service for the app, CI/CD.

## Addendum: Neo4j skill graph ("Career moves" tab)

- Why a graph: "which occupations are adjacent to mine?" is a multi-hop traversal (occupation -> shared skills -> other occupations). In SQL that is a self-join over an occupation-skill table; in Neo4j it is one pattern match.
- Model: `(:Occupation {soc,title,ai_usage_pct,major_group})-[:REQUIRES {importance,level}]->(:Skill {name})`. Built by `scripts/09_load_graph.py` from O*NET Essential + Transferable Skills (importance >= 3.5 of 5). 867 occupations, 33 skills, 4,353 edges. Occupations come from MySQL `dim_occupation`, so SOC codes match.
- Query used by the app: `app/graph.py` (`ADJACENT`), ranked by skill overlap (Jaccard).
- Local dev: `docker run -d --name cs-neo4j -p 127.0.0.1:17687:7687 -e NEO4J_AUTH=neo4j/<password> neo4j:5.26-community`; `.env` holds `NEO4J_URI`, `NEO4J_USER`, `NEO4J_PASSWORD`. Then `python scripts/09_load_graph.py`.
- Caveat: only 33 broad skills, so many occupations tie on overlap. Overlap is similarity of skill requirements, not evidence that a move is feasible or that jobs exist.
- Production host: Neo4j AuraDB Free (`neo4j+s://` URI in `.env`; local dev container values kept as `LOCAL_NEO4J_*`). Aura Free pauses after 3 days idle and is deleted after 30 days unused: open the app or the Aura console before the demo to make sure it is running.

## Addendum: CI/CD (GitHub Actions)

- `.github/workflows/ci-cd.yml`: every push/PR runs the tests (`pytest tests`) and builds the app image; a push to `main` that passes then builds an ARM64 image tagged with the commit SHA, pushes it to ECR and rolls the ECS service, waiting until it is stable.
- No AWS keys are stored in GitHub: the deploy job assumes the role `careersignal-github-deploy` through OIDC (`infra/github-oidc.yaml`). The role trusts only this repository's `main` branch and may only push to the app ECR repo and update the app service.
- The only repository secret is `AWS_DEPLOY_ROLE_ARN` (a role address, not a credential).
- Note: after the first pipeline deploy, the running task definition's image is the commit SHA, not the `ImageTag` parameter of `infra/app-stack.yaml`; `ImageTag` only matters for the first bootstrap.

## Data model (ER diagrams)

See [docs/er_diagram.md](docs/er_diagram.md): conceptual model, logical model (tables, keys, grain) and the Neo4j graph model.
Team database roles (`team_dev`, `team_read`) are described in [docs/cost_iam_teardown.md](docs/cost_iam_teardown.md).
