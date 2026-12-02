# CareerSignal: handoff to Claude Code

Paste or upload this file as the first message in Claude Code, together with the project folder (`careersignal/`) and the reference files listed at the end. It is the full state of the work as of the last confirmed step.

**You are continuing a team final project** for *Cloud Native Data Engineering* (UChicago). The user (zimu) is building the shared database and data pipeline. Work step by step with the user, who is not a developer: give exact commands, one block at a time, and ask them to paste output or errors.

## 1. What the project is

**CareerSignal** is a live data product showing new grads, career switchers and founders where AI is reshaping jobs, where layoffs and hiring are moving, and where to go next. Findings must be stated as correlations, never causes (no source labels a layoff as caused by AI).

Course requirements (from `Final Project.pdf`): ingest from a live API or public dataset (live preferred) with raw data preserved with license, access date and refresh policy; data-quality checks with rejection logging; relational model with 5+ entities; one non-relational database used in a real app query (justified by an access pattern); bronze/silver/gold pipeline and a star schema; at least 4 analytical SQL queries with one optimization proven by before/after numbers; interactive app (Streamlit) that queries live; Docker image (non-root user, pinned deps, health check); deployed to a real cloud target (ECS Fargate or similar) with a CI/CD pipeline showing a green run; cost, IAM least-privilege and cleanup documentation; observability; data catalog (owner, source, license, sensitivity, retention, PII). Final demo is live in Week 10. Check the real deadline with the user. The quarter was expected to end around late Nov / early Dec, so time may be short.

## 2. Scope decision (narrowed from the original plan)

The original plan had 11 sources, which was too many to join. Agreed scope:

| Keep | Role |
|---|---|
| Anthropic Economic Index + O*NET | AI exposure per occupation, tasks, skills (SOC code is the join spine) |
| WARN layoff notices | Layoffs by company, state, date. Updated daily at source (automation requirement) |
| BLS JOLTS (and optional OEWS) | Industry layoffs/openings, wages (monthly) |
| Adzuna API | Job postings and entry-level counts (weekly, live API) |

**Dropped:** Y Combinator, Census Nonemployer, Census BFS, layoffs.fyi. NY Fed by major and the CIP-SOC crosswalk are a stretch goal. Dropped business questions: Q5 (founders) and Q6 (YC). Core questions: Q1 (AI usage by occupation), Q2 (entry-level hiring vs exposure), Q3 (layoffs by industry/state vs exposure). A 4th analytical query is needed, so split one question or revive Q4.

Planned architecture: scheduled Python ingestion → S3 or local bronze/silver parquet → MySQL on RDS (gold, star schema) + Neo4j (occupation → skill → adjacent occupation graph) → Streamlit in Docker on ECS Fargate, deployed by GitHub Actions. Budget under $50 for the quarter.

## 3. What is DONE (confirmed)

**AWS RDS** (region us-east-2, Ohio):
- Instance `careersignal-db`, MySQL Community 8.4.11, `db.t4g.micro`, single-AZ, 20 GiB, public access Yes (development only), security group `careersignal-db-sg`, backups 1 day, encryption on, deletion protection off.
- Endpoint: `careersignal-db.cxgioiemiwap.us-east-2.rds.amazonaws.com`, port 3306, database `careersignal`, master user `admin`.
- Inbound rule allows only the user's current public IP (`/32`). **If connections time out, the IP changed. Update the security group rule.**
- No teammate users yet (skipped on purpose). Planned: `team_dev` role with per-person users, and a read-only `app_ro` user for the app.

**Schema** (`sql/schema.sql`, run successfully, 11 tables):
- Dimensions: `dim_date` (YYYYMM key, 2000-01 to 2030-12), `dim_state` (50 + DC + `US`), `dim_industry` (11 JOLTS industry codes), `dim_occupation` (SCD type 2).
- Facts: `fact_job_posting`, `fact_layoff`, `fact_jolts`, `fact_oews`.
- Audit/governance: `etl_run_log`, `dq_reject`, `data_catalog`.

**Loaded data:**
- `00_seed.py` ran: `dim_date` 372 rows, `dim_state` 52, `dim_industry` 11.
- WARN: bronze file downloaded from `https://huggingface.co/datasets/APProjects/us-warn-act-layoffs-notices-daily/resolve/main/data/warn_notices.csv` (CC BY 4.0). `04_load_warn.py` result: **61,431 in, 58,413 passed, 3,018 rejected, 32% of employers mapped to an industry** (keyword heuristic). Verification queries ran fine (top states by employees affected: PA, WA, TX, NV, ...).
- WARN columns: `id, state, company, company_canonical, company_dba, location, employees_affected, notice_date, effective_date, notice_type, first_seen`. Many `notice_date` values are empty, and `effective_date` can be in the future (advance notices). Consider using `first_seen` for the time axis if charts look odd.

## 4. CURRENT step (in progress when handoff was written)

**BLS JOLTS ingestion:**
1. The user registers for a free BLS API key at https://data.bls.gov/registrationEngine/ (activate via email link).
2. Put `BLS_API_KEY=<key>` in `.env`.
3. From `careersignal/scripts`: `python 01_ingest_bronze.py bls` (expects `saved data/bronze/bls_jolts/<date>/jolts.json`), then `python 05_load_jolts.py` (expects `fact_jolts: ~500 loaded`).

Not yet confirmed whether the user finished this. Ask for the current state first.

## 5. REMAINING work, in order

1. **BLS JOLTS** (above).
2. **O*NET + Economic Index → `dim_occupation`.** Needs two download links in `.env`: `ONET_TEXT_ZIP_URL` (O*NET 31.0 *text* zip from onetcenter.org/database.html) and `ECON_CSV_URLS` (CSV links from the `release_2026_06_26` folder of https://huggingface.co/datasets/Anthropic/EconomicIndex). Run `01_ingest_bronze.py onet`, `... econ`, then `02_inspect.py`. **The Economic Index column names were never verified.** Set `ECON_SOC_COL`, `ECON_SHARE_COL`, `ECON_FILTER` in `.env` (or edit candidate lists in `03_load_occupation.py`) after inspecting, then run `03_load_occupation.py`. Also confirm that `Occupation Data.txt` exists inside the O*NET zip.
3. **Adzuna** (`06_ingest_adzuna.py`): free keys from developer.adzuna.com into `.env`. Needs `dim_occupation` first. The loader builds a monthly series going forward. Q2 needs a backfill to 2023 using Adzuna's historical endpoint, whose exact path and parameters were **not** verified. Check the interactive docs. Check Adzuna's terms too.
4. **Optional:** OEWS (`07_load_oews.py`, needs a manually downloaded BLS xlsx).
5. **Rubric items still missing:** 4 analytical SQL queries (commented, with one optimization shown by `EXPLAIN ANALYZE` before/after, such as an index on `fact_layoff(state_key, date_key)` or a materialized summary table); ER diagram (conceptual + logical, normalized; only the star schema exists so far); Neo4j graph (occupation–skill–occupation from O*NET) with one real app query; Streamlit app reading MySQL and Neo4j live; Dockerfile (non-root, pinned deps, health check); GitHub Actions CI/CD with a green run; ECS Fargate deployment with URL screenshot; cost, IAM and teardown documentation; CloudWatch logs/health checks; fill `data_catalog`; teammate users and roles; automated daily refresh; final slides.

## 6. The code (in `careersignal/`)

```
sql/schema.sql                  data model
scripts/common.py               engine, bronze/silver writers, dq_split, run logging
scripts/00_seed.py              seed dim_date, dim_state, dim_industry
scripts/01_ingest_bronze.py     warn | econ | onet | bls | all  (URLs from .env)
scripts/02_inspect.py           print columns of every bronze file
scripts/03_load_occupation.py   dim_occupation (O*NET titles + Economic Index share, SCD2)
scripts/04_load_warn.py         fact_layoff (clean, dedupe, dq rules, keyword industry guess)
scripts/05_load_jolts.py        fact_jolts (BLS JOLTS API response)
scripts/06_ingest_adzuna.py     fact_job_posting (weekly live API)
scripts/07_load_oews.py         fact_oews (optional)
tests/test_transforms.py        no-DB unit tests (4 PASS)
.env.example  requirements.txt  README.md (full step-by-step guide)
```

Run scripts from `careersignal/scripts` with the venv active. `.env` lives in the project root (git-ignored).

## 7. Gotchas already hit (do not repeat)

- **Python on the user's Mac is 3.9** (conda base + `.venv`). `requirements.txt` was loosened to ranges (`pandas>=2.0,<3` etc.) for this reason. Pinned versions that needed Python 3.11+ failed.
- **pymysql `executemany` batching:** an INSERT with a literal inside `VALUES (...)` (e.g. `'WARN'`) falls back to one round trip per row, which took many minutes for 60k rows. Fixed by removing the literal (`source` column has a default). Keep statements as pure `VALUES (:a, :b, ...)`. Statements with `AS new ON DUPLICATE KEY UPDATE` after the VALUES tuple were checked and still batch.
- **`.env` placeholder host** (`xxxxxxxx.us-east-1`) caused DNS errors. The real host is us-east-2.
- MySQL Workbench shows "Warning - not supported" for 8.4. It is harmless. The user has no `mysql` CLI installed (use Workbench or `brew install mysql-client`).
- Running a whole Workbench tab with a `TRUNCATE` line re-executes it. Remove one-off statements before Cmd+A and run.
- Web fetching was unavailable in the previous environment. Several external details (file names, endpoints, JOLTS industry codes in `00_seed.py`, O*NET file names) are from search results and memory, not verified against the live sources. Verify them as you go.
- WARN source freshness: the Hugging Face mirror's last commit looked about a month old even though it is described as a daily mirror. Check the upstream source before relying on it for the "daily refresh" criterion. The loader does not change if only `WARN_CSV_URL` changes.

## 8. Security notes

- The master DB password was visible in screenshots shared in chat. **Rotate it** (RDS console → Modify → new master password → apply immediately), then update `.env` and Workbench. Do this before adding any teammate IPs.
- Never commit `.env`. Do not give teammates the `admin` password. Create per-person users via a role (see the SQL in the project README or generate it) and keep `app_ro` read-only for the app.
- RDS is publicly accessible only for development. Before deployment, set Public access to No and allow 3306 only from the app's security group. GitHub-hosted runners cannot reach a private RDS, so schedule the daily refresh as an ECS scheduled task or Lambda inside the VPC.
- Teardown command for later: `aws rds delete-db-instance --db-instance-identifier careersignal-db --skip-final-snapshot --delete-automated-backups`
- A stray root-owned `~/Documents/ca.pem` exists on the user's Mac from an unrelated `sudo cp`. It is not needed.

## 9. Cost

About $15 to $20 for ~6 weeks of 24/7 `db.t4g.micro` plus 20 GB storage, possibly covered by AWS Free plan credits. A $50 budget alarm should exist (confirm it was created).

## 10. Files to upload alongside this one

- `careersignal.zip` (or the extracted folder: the code and `README.md` step-by-step guide)
- `Final Project.pdf` (course requirements and rubric)
- `PartA.pptx` and `CareerSignal-project-overview.docx` (the original plan, business questions, data model)

## 11. How to continue

Start by asking the user: (a) did the BLS key and JOLTS load finish, and what did the commands print, (b) has their IP changed (re-check the security group if connections time out), (c) what is the real deadline. Then proceed with the remaining steps in section 5, verifying each load with a short SQL check before moving on.
