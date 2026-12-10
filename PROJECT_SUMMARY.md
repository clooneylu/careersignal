# CareerSignal: full project summary (for Q&A with Claude)

**How to use this file:** give it to Claude as context, then ask questions about the project, the presentation, or the code. It is a summary written by the team's assistant, so when an exact number or command matters, check the file named in brackets, for example `[docs/optimization_evidence.md]`. Sections 12 and 13 list known limits and open items. Be honest about them in any answer.

---

## 1. What the project is

- **Course:** Cloud Native Data Engineering (University of Chicago), final project.
- **Name:** CareerSignal. A live data product on AWS that shows new graduates, career switchers and founders where AI is reshaping jobs, and where layoffs and hiring are moving.
- **Rule:** findings are **correlations only, never causes**. No source labels a layoff as caused by AI.
- **Live app (HTTP only):** http://careersignal-app-34955049.us-east-2.elb.amazonaws.com
- **Repo (public):** https://github.com/clooneylu/careersignal
- **Slides on the web:** https://clooneylu.github.io/careersignal/deck/index.html (speaker script: `.../deck/speaker-script.html`). A 15-page PDF is at `deck/CareerSignal-slides.pdf`.
- **Team:** 5 speakers. The owner of this repo is "zimu", a non-developer who built the pipeline with an AI assistant. Teammates have no database users (not needed).

### The four business questions

| # | Question | Where answered |
|---|---|---|
| Q1 | Which occupations use AI the most? | app tab "AI usage by occupation", `sql/analytics.sql` Q1 |
| Q2 | Do high-AI-exposure sectors post fewer jobs? | tab "Exposure vs postings", Q2 |
| Q3 | Where are layoffs concentrated by state? | tab "Layoffs by state", Q3 |
| Q4 | How do official layoffs (BLS JOLTS) compare with WARN notices by industry? | tab "Industries", Q4 |

Scope was narrowed from 11 data sources to 5. Dropped: Y Combinator, Census, layoffs.fyi. Adzuna (paid API) was replaced by free Indeed Hiring Lab data.

## 2. Data sources

| Source | Gives | License | Refresh |
|---|---|---|---|
| Anthropic Economic Index (Hugging Face) | share of AI (Claude) usage per occupation | CC-BY | per release |
| O*NET 31 (onetcenter.org) | occupation titles, skills (SOC codes) | CC BY 4.0 | yearly |
| WARN layoff notices | layoffs by company/state/date | CC BY 4.0 | daily |
| BLS JOLTS (API) | industry openings, hires, layoffs | public domain | monthly |
| Indeed Hiring Lab postings | job posting index by state and sector (100 = 2020-02-01) | CC BY 4.0 | daily |

**WARN has two parts:** the Hugging Face mirror (`APProjects/us-warn-act-layoffs-notices-daily`) is **frozen at 2026-09-25**. The freshness check caught this. We added a **live top-up** from the NextChapter CSV (`launchyournextchapter.com/data/layoffs.csv`, CC BY 4.0). Rows after the mirror's cutoff date are taken from the live source. The stale-source alarm fires after 7 days.
Result of the most recent WARN load: **62,130 rows in, 59,009 passed (95.0%), 3,121 rejected; 596 new rows came from the live top-up.**

## 3. Architecture

```
Public sources
   └─> EventBridge Scheduler (cron) ──> ECS Fargate task (ARM64, refresh.py)
          daily  06:17 UTC: WARN + Indeed       monthly (2nd, 07:47 UTC): BLS JOLTS
          ├─> S3 lake: bronze (raw file + .meta.json: license, URL, access date) and silver (parquet)
          ├─> RDS MySQL 8.4 (gold: star/galaxy schema)  [private]
          └─> Neo4j Aura Free (occupation–skill graph)
Streamlit app on ECS Fargate behind an Application Load Balancer (reads MySQL as read-only user app_ro; reads Neo4j)
Delivery: GitHub → GitHub Actions (test → build ARM64 image → ECR → ECS rolling deploy), AWS auth via OIDC (no stored keys)
Operate: CloudWatch logs + dashboard, 8 alarms → SNS email, AWS Budget $50
```

- **Region:** us-east-2 (Ohio). **IaC:** CloudFormation stacks `careersignal-refresh`, `careersignal-app`, `careersignal-monitoring`, plus `infra/github-oidc.yaml`. Files in `infra/`.
- **Secrets:** SSM Parameter Store SecureString under `/careersignal/*`.
- **Why Fargate:** no servers to patch; same container image as CI. **Why no NAT gateway:** saves about $32/month; the task sits in a public subnet with no inbound rules.
- **Network:** RDS `PubliclyAccessible=No`; port 3306 is allowed only from the refresh-task and app security groups. To use Workbench from a laptop one must temporarily make RDS public and add the IP, then revert.
- **Medallion layers:** bronze = raw files kept unchanged; silver = cleaned parquet; gold = MySQL star schema (+ Neo4j).

## 4. Relational model (MySQL 8.4, database `careersignal`)

**Galaxy schema (fact constellation):** four facts sharing conformed dimensions. Third normal form. Files: `sql/schema.sql` (also `schema.sql` at repo root), diagrams in `docs/er_diagram.md` (Mermaid: conceptual, logical, Neo4j).

- **Dimensions:** `dim_date` (YYYYMM key, 2000-01..2030-12), `dim_state` (50 + DC + US), `dim_industry` (11 JOLTS codes), `dim_sector` (Indeed sectors), `dim_occupation` (**SCD type 2**, so releases of the AI index stay comparable; `is_current` flag), bridge `map_soc_sector` (SOC code to sector, heuristic).
- **Facts and grain:**
  - `fact_layoff`: one WARN notice (employees affected, notice date, state, industry guess).
  - `fact_jolts`: one industry in one month (openings, hires, layoffs).
  - `fact_posting_index_state`: state × month Indeed index.
  - `fact_posting_index_sector`: sector × month Indeed index.
  - (`fact_job_posting`, `fact_oews` exist from the earlier Adzuna/OEWS plan and are not central.)
- **Audit and governance:** `etl_run_log` (every run with pass/reject counts), `dq_reject` (rejected rows with rule name and raw JSON), `data_catalog` (12 datasets: owner, license, sensitivity, retention, PII).
- **Idempotent loads:** null-safe hash `dedupe_key` + `INSERT IGNORE` for WARN; upserts (`ON DUPLICATE KEY UPDATE`) elsewhere. A rerun does not duplicate rows.
- **Data-quality rules** (examples): not-null company, valid state, date in range 2000..next year, employees between 0 and 100,000, duplicate detection. Failures go to `dq_reject`.
- **Industry for WARN** has no source field: it is guessed from employer-name keywords, so only **about 32% of notices are mapped**.

## 5. Non-relational: Neo4j Aura Free

- **Model:** `(Occupation)-[:REQUIRES]->(Skill)`. **867 occupations, 33 skills, 4,353 edges.** Only 619 of the 867 occupations have any skill link.
- **Why a graph:** the access pattern "which careers are one step from mine" means finding occupations that share skills (a variable-length neighbourhood). In MySQL it is a many-to-many self-join with overlap math; in Cypher it is one pattern. The app's **Career moves** tab runs this query live, ranking by Jaccard overlap.
- **Loaded by** `scripts/09_load_graph.py` from MySQL/silver; app code in `app/graph.py` (query results cached 300 s).
- **Open issue:** the Aura Free instance pauses after idle days and can be deleted. At last check the host name did not resolve (NXDOMAIN). Before any demo, check console.neo4j.io and Resume it. If it was deleted, the graph must be recreated and reloaded (needs MySQL access).

## 6. Analytics and the proven optimization

`sql/analytics.sql` has four commented queries (window: last 12 complete months, date_key 202511..202610):

- **Q1** 4-table join through the SOC→sector bridge, `RANK()`, self-join on the fact for two time points.
- **Q2** CTE chain, per-sector aggregate, `NTILE(4)` to form exposure groups. (Indeed has no entry-level split, so this compares overall postings.)
- **Q3** CTE, two joins, `RANK()`, layoffs by state.
- **Q4** `LEFT JOIN` of JOLTS vs WARN by industry, ratio.

**Optimization** `[docs/optimization_evidence.md]`: the layoff aggregation `WHERE date_key BETWEEN 202511 AND 202610 GROUP BY state_key`. Old index `(state_key, date_key)` could not narrow a date-only range, so MySQL used a range scan on `fk_ly_date` plus table lookups. New covering index `ix_layoff_date_state_emp (date_key, state_key, employees_affected)`.

| Metric | Before | After |
|---|---|---|
| Access path | range scan + table lookups | covering index range scan |
| Optimizer cost | 1736 | 781 |
| Server time (EXPLAIN ANALYZE, whole query) | 9.1 ms | 3.9 ms (about 2.4x faster) |
| Rows read | 3,857 | 3,857 (same result) |

Caveats to state: the table is small (about 59k rows), client wall time is dominated by the ~45 ms network round trip (53.6 ms vs 47.7 ms median), the gain grows with table size, and one extra index slows inserts slightly.

## 7. Findings (correlations, not causes)

- **Q2:** sectors in the most AI-exposed group show postings **−39.3%**, versus −24.0% for the least exposed. **Correlation across 31 sectors: −0.48.** Only 31 sectors, so a pattern to explore, not proof.
- **Q3:** most employees affected by state: **CA 74,116**, WA 27,952, TX 22,969, FL 20,871, IL 19,632. California is large, so big states naturally have more notices.
- Never say "caused by"; say "correlated with" or "associated with".

## 8. The app (Streamlit, `app/streamlit_app.py`)

Tabs: **Overview**, **AI usage by occupation** (Q1), **Exposure vs postings** (Q2), **Layoffs by state** (Q3), **Industries** (Q4, JOLTS vs WARN), **Career moves** (live Neo4j), **Data and sources** (freshness, catalog, reject stats). Reads MySQL through `app/db.py` with the read-only user `app_ro`. Runs as a non-root container with pinned dependencies (`app/requirements.lock`) and a health check (`/_stcore/health`). HTTP only (no domain or certificate yet).

## 9. Automation, CI/CD, operations

- **Refresh job** `scripts/refresh.py` (`daily | monthly | warn | indeed | bls`): ingest, freshness check, load. Prints a freshness line; exits non-zero on any failed step (which triggers an alarm). Current image tag `v3` in the refresh stack.
- **CI/CD** `.github/workflows/ci-cd.yml`: on push to main run pytest, build the ARM64 app image, push to ECR tagged with the commit SHA, update the ECS service and wait until stable (ECS circuit breaker for rollback). Observed: test about 1m17s, deploy about 8 min. Authentication to AWS is **GitHub OIDC**: no long-lived keys.
- **Alarms (8):** no healthy app task, app 5xx, high CPU, refresh step failed, refresh not running, **WARN source stale (7 days)**, DB low storage, DB high CPU; emails via SNS (the email subscription must be confirmed by the owner). CloudWatch dashboard "careersignal".
- **IAM, least privilege** `[docs/cost_iam_teardown.md]`: app task role has no AWS permissions; execution role pulls image, writes logs, reads two SSM secrets; refresh task role has `s3:PutObject` on the lake bucket only; DB user `app_ro` = SELECT only; `etl_rw` = SELECT/INSERT/UPDATE/DELETE, no DDL (CREATE verified denied); GitHub deploy role = ECR push, ECS update, PassRole.
- **Team roles in MySQL** `[scripts/11_team_access.py]`: roles `team_dev` (SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, DROP) and `team_read` (SELECT). Roles exist; no per-person users created (not needed).
- **Cost (estimates from published rates, not a bill):** app about $30/month, RDS `db.t4g.micro` + 20 GB about $15–20/month, refresh automation about $0.10/month, $50 budget alarm.
- **Teardown after grading:** delete CloudFormation stacks `careersignal-monitoring`, `careersignal-app`, `careersignal-refresh`, then `aws rds delete-db-instance --db-instance-identifier careersignal-db --skip-final-snapshot --delete-automated-backups`; also empty and delete the S3 lake bucket and ECR images. Full commands in `docs/cost_iam_teardown.md`.

## 10. Repository map

```
README.md                         long step-by-step build guide
PROJECT_SUMMARY.md                this file
CareerSignal-Handoff-for-Claude-Code.md   early-stage handoff (outdated: describes the middle of the build)
sql/schema.sql, sql/analytics.sql data model and the four queries
scripts/00_seed … 11_team_access  ingest, load, graph, catalog, team roles; refresh.py wrapper; common.py helpers
app/                              Streamlit app (streamlit_app.py, db.py, graph.py)
infra/                            CloudFormation: refresh-stack, app-stack, monitoring-stack, github-oidc
tests/                            pytest unit tests (no DB needed)
docs/                             er_diagram.md, optimization_evidence.md, cost_iam_teardown.md
deck/                             presentation (see next section)
Dockerfile / Dockerfile.app       refresh-job image / app image
```

## 11. The presentation (deck/)

- `deck/index.html`: single-file HTML deck (fixed 1920×1080 stage scaled to the window). Uses GSAP (animations), ECharts (donut and bar charts), Three.js (3D graph; "Explore all 867 occupations" opens the real graph full screen), typewriter code animation, a canvas network background. Local copies of libraries are in `deck/vendor`; real graph data in `deck/vendor/graph-data.js`; screenshots in `deck/img`.
- **Keys:** arrows/Space to move, `F` full screen, `N` notes with timing, `E` edit text, `Esc` closes the 3D explorer.
- **Slides (about 10.5 minutes, 14 + 2 backup):** 1 Title · 2 Problem and four questions · 3 Ingestion and data quality (donut 95.0%) · 4 Architecture · 5 Relational model (galaxy schema) · 6 Why a graph database (Cypher typed, 3D graph) · 7 SQL and optimization (9.1→3.9 ms, 1736→781) · 8 What the data shows · 9 Live demo · 10 Container and CI/CD · 11 Under the hood (real log) · 12 Observability, governance, cost · 13 Trade-offs and limits · 14 Questions · Backup B1 security/cost/cleanup · B2 data-quality rules.
- **Speakers:** A slides 1–3; B 4–5; C 6, then 9, 10, 11; D 7–8; E 12, 13, 14. `deck/speaker-script.html` has per-slide cues, scripts, handoffs, a pre-show checklist, over-time cuts and a Q&A table; names typed into it are stored only in the browser.
- An 8-minute compressed version existed briefly and was reverted by the team because it sounded too clipped. It is in git history (commits `7df21a4`, `cb23ea6`).
- Slide 1 has no team or university line (removed on request).

## 12. Known limits (say these openly)

1. Indeed has no entry-level split, so Q2 compares overall postings by sector exposure.
2. WARN industry is a keyword guess: only about 32% of notices are mapped.
3. The occupation-to-sector (SOC→sector) mapping is heuristic.
4. 31 sectors is a small sample, and large states have more layoffs, so findings are patterns not proof.
5. HTTP only (no domain or certificate); first "next step" is HTTPS.
6. Neo4j Aura Free pauses when idle (and may need to be resumed or rebuilt).
7. The refresh task runs in a public subnet (no NAT, to save about $32/month); there are no inbound rules on it.
8. Costs are estimates from published prices, not a bill.
9. Only 619 of 867 occupations have skill links in the graph; the small 3D graph on slide 6 is a simplified sample, while the full-screen one is real.
10. Optimization gain is modest because the table is small.

## 13. Open items and history

- **Open:** confirm Neo4j Aura is Running; confirm the SNS email subscription; fill nothing on slide 1 (team line removed); take a fresh `ecs_service.png` screenshot (it shows a partial AWS account ID and the repo is public); the real course deadline was never confirmed; tear down AWS after grading to stop costs.
- **Done in later sessions:** ER diagrams and team roles; WARN live top-up and freshness fix (deployed as image v3); full HTML deck with animations; speaker script; public repo + GitHub Pages; PDF export; the account ID and RDS host name were replaced with placeholders in docs before the repo was made public (the old values still exist in git history; the DB is private and password-protected). The admin DB password was rotated on 2026-12-02.
- **Never verified in a real browser by the assistant:** the deck's animations were not visually tested during building (only a final headless screenshot pass for the PDF).

## 14. Likely Q&A (short answers)

- **Why a graph database?** "Which occupations are neighbours" is a shared-skill pattern: a many-to-many self-join in SQL, one pattern in Cypher; the Career moves tab uses it live.
- **Is AI causing the layoffs?** We cannot say. No source labels a cause. Correlation −0.48 across 31 sectors; big states just have more notices.
- **What if a source changes format?** The loader fails loudly, the run is logged, an alarm emails us, and raw files are kept so we can rerun. We already handled a frozen source.
- **How do you avoid duplicates on rerun?** Idempotent loads: null-safe hash key with INSERT IGNORE, and upserts.
- **How is the database protected?** Private; port 3306 only from two task security groups; read-only app user; ETL user without DDL; secrets in SSM; no AWS keys in GitHub (OIDC).
- **How much does it cost?** About $30/month app + $15–20 database (estimates); $50 budget alarm.
- **Why HTTP only?** No domain yet; HTTPS is the first next step.
- **How good is the industry mapping?** Directional only: about 32% mapped by keyword.
- **What next?** HTTPS with a domain, better industry mapping, an entry-level data source, per-capita layoff rates.
